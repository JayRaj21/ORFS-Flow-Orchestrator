from __future__ import annotations

import argparse
import errno
import functools
import os
import shlex
import shutil
import sys
import time
import uuid
from dataclasses import replace
from importlib import metadata
from pathlib import Path

from . import (catalog, compare, designfiles, fixes, fixresult, inputs, period, report, routingscript, runtable,
               sdcperiod, timing, trend, verify)
from .diagnosis import Diagnosis, cut_lines, first_failure, headline, ok_lines, shown_stage
from .ingest import find_runs, ingest, ingest_rerun, run_dirs
from .model import FINAL_STAGE, Finding, Run, Severity
from .runner import docker
from .watch import watch

_MAKE_CONTROL_VARS = {"MAKEFLAGS", "GNUMAKEFLAGS", "MFLAGS", "MAKEFILES", "MAKE", "SHELL"}
_VERDICT_EXIT = {"fixed": 0, "still_fails": 1, "not_fixed": 1, "inconclusive": 3}
_TIMEOUT = 1800
_SCRIPT_TIMEOUT = 7200
_NOT_CHANGED = "The clock period and I/O delays are not changed."
_TRIES_DO_NOT_CHANGE = "The tries do not change the clock period and I/O delays."
_NO_SLOWER_CLOCK = "NOTE: --confirm-period needs a setup timing try, so no slower clock is run"
_SLOW_ROUTE = ("detailed routing can take much longer: on sky130hd aes, two of four re-runs did not finish in "
               "3600 seconds")


def _positive_int(value: str) -> int:
    if not value.isdecimal() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"must be a positive whole number: {value!r}")
    return int(value)


def _work_dir(a, user: docker.UserDesign | None) -> Path | None:
    # each level may be a symlink that leads outside flow_dir
    outputs = [a.flow_dir.joinpath(*parts[:n])
               for parts in ((top, a.platform, a.design, a.tag)
                             for top in ("logs", "results", "reports", "objects"))
               for n in range(1, len(parts) + 1)]
    try:
        return docker.check_work_dir(a.work_dir, [a.flow_dir, *outputs], user.mounts if user else ())
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return None


def _check_design(a, user: docker.UserDesign, make_vars: dict[str, str],
                  variable: str) -> designfiles.Report | None:
    try:
        report = designfiles.check(user, a.platform, a.design, make_vars, variable)
    except Exception as e:
        print(f"error: could not check the makefiles: {type(e).__name__}: {e}", file=sys.stderr)
        return None
    errors = [m for m in report.errors if m != report.blocked]
    if errors:
        for message in report.errors:
            print(f"error: {message}", file=sys.stderr)
        return None
    return report


def _print_design(user: docker.UserDesign, reports: list[designfiles.Report]) -> None:
    print(f"DESIGN CONFIG: {user.config}")
    for source, destination in docker.mount_pairs(user):
        print(f"MOUNTED READ-ONLY: {source} -> {destination}")
    for message in dict.fromkeys(m for r in reports for m in r.warnings):
        print(f"WARNING: {message}")
    report = reports[0]
    names = f" ({', '.join(report.unchecked)})" if report.unchecked else ""
    print(f"FILES: {report.checked} checked, {len(report.unchecked)} not checked{names}")


def _image(a) -> str | None:
    image = docker.image_id(a.image)
    if image is None:
        print(f"error: Docker is not available or image {a.image} is not present", file=sys.stderr)
    else:
        print(f"IMAGE: {image}")
    return image


def _run_and_ingest(a, work_dir: Path, cmd: list[str], container: str) -> tuple[docker.Outcome, Run] | None:
    print(f"WORK DIR: {work_dir}", flush=True)
    try:
        outcome = docker.run_container(work_dir, cmd, container, a.timeout)
        if outcome.timed_out:
            print(f"MAKE: timed out after {outcome.seconds} seconds")
        else:
            print(f"MAKE: status {outcome.status}, {outcome.seconds} seconds")
        return outcome, ingest_rerun(work_dir, a.platform, a.design, a.tag)
    except OSError as e:
        print(f"error: {e}", file=sys.stderr)
        return None


def _command(a, work_dir: Path, make_vars: dict[str, str], user: docker.UserDesign | None,
             readonly: tuple[tuple[Path, str], ...] = ()) -> tuple[str, list[str]]:
    container = f"flow-orch-{uuid.uuid4().hex[:12]}"
    return container, docker.docker_command(work_dir, a.platform, a.design, make_vars, a.image,
                                            os.getuid(), os.getgid(), name=container, user=user,
                                            readonly=readonly)


def _print_command(work_dir: Path, cmd: list[str]) -> None:
    print(f"COMMAND: {shlex.join(['mkdir', '-p', str(work_dir)])} && {shlex.join(cmd)}")


def _original_fingerprint(run: Run) -> str | None:
    try:
        return fixresult.fingerprint(run)
    except OSError as e:
        print(f"warning: {fixresult.RESULT_NAME} will not be written: {e}", file=sys.stderr)
        return None


def _save(top: Path, run: Run, original_fp: str, runs: list[dict], planned: int, finished: bool,
          slower_clock: dict | None = None) -> None:
    try:
        fixresult.save(top, run, original_fp, runs, planned, finished, slower_clock)
    except OSError as e:
        print(f"warning: could not write {fixresult.RESULT_NAME}: {e}", file=sys.stderr)


def _record(top: Path, run: Run, original_fp: str | None, runs: list[dict], change: fixes.Change | fixes.TimingChange,
            directory: str, outcome: docker.Outcome, rerun: Run, planned: int, finished: bool,
            inputs_changed: bool = False) -> bool:
    """Whether the run was added to the record."""
    if original_fp is None:
        return False
    try:
        runs.append({"variable": change.variable, "value": change.new, "dir": directory, "status": outcome.status,
                     "timed_out": outcome.timed_out, "rerun": fixresult.fingerprint(rerun),
                     **({"inputs_changed": True} if inputs_changed else {})})
    except OSError as e:
        print(f"warning: could not write {fixresult.RESULT_NAME}: {e}", file=sys.stderr)
        return False
    _save(top, run, original_fp, runs, planned, finished)
    return True


def _print_left_out(limit: int, left_out: list[fixes.Change] | list[fixes.TimingChange]) -> None:
    if left_out:
        print(f"NOTE: --max-tries {limit} leaves out {', '.join(fixes.setting(c.variable, c.new) for c in left_out)}")


def _fix_timing(a, run: Run, dx: Diagnosis, changes: list[fixes.TimingChange], make_vars: dict[str, str],
                user: docker.UserDesign | None) -> int:
    top = _work_dir(a, user)
    if top is None:
        return 2
    if a.tag != "base" or user:
        make_vars["FLOW_VARIANT"] = a.tag
    tries, reports, blocked, left_out = [], [], [], []
    for change in changes:
        if len(tries) == a.max_tries:
            left_out.append(change)
            continue
        changed = {**make_vars, change.variable: change.new}
        if user:
            report = _check_design(a, user, changed, change.variable)
            if report is None:
                return 2
            if report.blocked:
                blocked.append((change, report.blocked))
                continue
            reports.append(report)
        n = len(tries) + 1
        work_dir = top / f"try{n}_{change.variable}"
        tries.append((change, work_dir, *_command(a, work_dir, changed, user)))
    if not tries:
        for line in period.after_tries(run, [], 0):
            print(line)
        for _, message in blocked:
            print(f"error: {message}", file=sys.stderr)
        if a.confirm_period:
            print(_NO_SLOWER_CLOCK)
        return 2
    controlled = next((n for n, (change, *_) in enumerate(tries, 1) if not change.keeps_netlist), None)
    if controlled:
        control_dir = top / "control"
        control_container, control_cmd = _command(a, control_dir, make_vars, user)
    refusal = None
    if a.confirm_period and user:
        report = _check_design(a, user, {**make_vars, "SDC_FILE": sdcperiod.CONTAINER_PATH}, "SDC_FILE")
        if report is None:
            return 2
        reports.append(report)
        refusal = report.blocked
    confirm = a.confirm_period and not refusal

    failure = [f"{dx.first_failure}: {dx.reason}"] if shown_stage(dx) == dx.first_failure else headline(run, dx)
    print(f"{a.platform}/{a.design}/{a.tag}: FIRST FAILURE {failure[0]}")
    for line in failure[1:]:
        print(line)
    path = timing.worst_path(run, FINAL_STAGE)
    if path is not None and path.detail is not None:
        for line in timing.io_lines(path):
            print(line)
    print(_TRIES_DO_NOT_CHANGE if a.confirm_period else _NOT_CHANGED)
    for change, message in blocked:
        print(f"NOTE: skipping {change.variable} -> {change.new}: {message}")
    for n, (change, work_dir, _, cmd) in enumerate(tries, 1):
        if n == controlled:
            print(f"CONTROL for TRY {n}: the same command without the change; TRY {n} runs only if this reproduces "
                  f"the original run")
            _print_command(control_dir, control_cmd)
        print(f"TRY {n} of {len(tries)}: {change.variable} -> {change.new}")
        for o in change.observed:
            print(f"  observed {o.source.name}:{o.line}: {o.text}")
        print(f"  (inferred) {change.why}")
        _print_command(work_dir, cmd)
    _print_left_out(a.max_tries, left_out)
    print(fixes.SETTINGS_NOTE)
    if user:
        _print_design(user, reports)
    if refusal:
        print(f"SLOWER CLOCK not run: {refusal}")
    elif confirm:
        print(f"SLOWER CLOCK, only if every try is judged, none meets setup timing and a period is suggested: one run "
              f"at that period, keeping the setting it is suggested for, in {top / fixresult.SLOWER_DIR}")
    runs = len(tries) + bool(controlled) + confirm
    of_them = " (1 of them a control run)" if controlled else ""
    print(f"Up to {runs} run{'s' if runs > 1 else ''}{of_them}, one after another, at most {a.timeout} seconds each")
    missing = verify.missing_synth(run)
    if missing:
        results = a.flow_dir / "results" / a.platform / a.design / a.tag
        print(f"NOTE: the original run has no readable {' or '.join(missing)} in {results}, so a re-run "
              f"cannot be shown to have the same constraints and netlist; --execute will not run it")
    if not a.execute:
        print("DRY RUN: nothing was run; add --execute to run it")
        return 0
    if missing:
        return 4

    tried, records = [], []
    control, control_failed, all_recorded = None, False, True
    inputs_failed = False
    try:
        if _image(a) is None:
            return 2
        original_fp = _original_fingerprint(run)
        snapshot = inputs.Snapshot(user.mounts) if user and (controlled or a.confirm_period) else None
        for n, (change, work_dir, container, cmd) in enumerate(tries, 1):
            if n == controlled:
                ran = _run_and_ingest(a, control_dir, control_cmd, control_container)
                if ran is None:
                    if not tried:
                        return 2
                    break
                outcome, rerun = ran
                control = verify.Control(rerun, outcome.status, outcome.timed_out)
                all_recorded &= _record(top, run, original_fp, records, change, control_dir.name, outcome, rerun,
                                        len(tries), False)
                if failed := verify.judge_control(run, control):
                    _print_verdict(failed)
                    tried.append((change, failed, rerun))
                    control_failed = True
                    break
            ran = _run_and_ingest(a, work_dir, cmd, container)
            if ran is None:
                if not tried:
                    return 2
                break
            outcome, rerun = ran
            verdict = verify.judge_timing(run, change, rerun, outcome.status, outcome.timed_out, control)
            why = snapshot.why_not_unchanged() if snapshot and not change.keeps_netlist else None
            if why:
                verdict, inputs_failed = verify.untrusted_inputs(why), True
            _print_verdict(verdict)
            tried.append((change, verdict, rerun))
            all_recorded &= _record(top, run, original_fp, records, change, work_dir.name, outcome, rerun,
                                    len(tries), False, bool(why))
            if verdict.kind == "fixed":
                break
            if verdict.synth_differs and n < len(tries):
                why = "acts after synthesis too" if tries[n][0].keeps_netlist else "could not be compared either"
                print(f"NOTE: the next change {why}, so it is not run")
                break
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    if control_failed:
        print(verify.NO_BEST)
    elif inputs_failed:
        print(verify.NO_BEST_INPUTS)
    else:
        for line in period.after_tries(run, tried, len(tries)):
            print(line)
        print(verify.best_line(tried))
    if records:
        _save(top, run, original_fp, records, len(tries), all_recorded)
    if confirm and not (control_failed or inputs_failed):
        try:
            entry = _run_slower_clock(a, run, top, tried, len(tries), make_vars, user, snapshot)
        except KeyboardInterrupt:
            print("interrupted", file=sys.stderr)
            return 130
        if entry and records:
            _save(top, run, original_fp, records, len(tries), all_recorded, entry)
    kinds = [verdict.kind for _, verdict, _ in tried]
    if "fixed" in kinds:
        return 0
    return 3 if all(k == "inconclusive" for k in kinds) else 1


def _run_slower_clock(a, run: Run, top: Path, tried: list[tuple[fixes.TimingChange, verify.Verdict, Run]],
                      planned: int, make_vars: dict[str, str], user: docker.UserDesign | None,
                      snapshot: inputs.Snapshot | None) -> dict | None:
    """Run the design once at the suggested period; the entry to record, if a run was judged."""
    found = period.suggested(run, tried, planned)
    if found is None:
        print(f"SLOWER CLOCK not run: {period.unsuggested(tried, planned)}")
        return None
    sources = verify.observed_values(found.baseline, "sdc_source")
    if len(sources) != 1 or not sources[0].startswith("/"):
        print("SLOWER CLOCK not run: the re-run did not log one SDC file with an absolute path")
        return None
    why = snapshot.why_not_unchanged() if snapshot else None
    if why:
        print(f"SLOWER CLOCK not run: {why}")
        return None
    try:
        text = docker.read_file(a.image, sources[0], os.getuid(), os.getgid(), user)
        text = sdcperiod.replace(text, found.asked, found.period)
    except ValueError as e:
        print(f"SLOWER CLOCK not run: {e}")
        return None
    copy = top / sdcperiod.COPY_NAME
    try:
        with open(copy, "x", encoding="utf-8", newline="") as f:
            f.write(text)
    except OSError as e:
        print(f"error: {e}", file=sys.stderr)
        return None
    kept = {found.change.variable: found.change.new} if found.change else {}
    changed = {**make_vars, **kept, "SDC_FILE": sdcperiod.CONTAINER_PATH}
    work_dir = top / fixresult.SLOWER_DIR
    container, cmd = _command(a, work_dir, changed, user, ((copy, sdcperiod.CONTAINER_PATH),))
    print(period.slower_label(found))
    print(f"  SDC copied from {sources[0]}")
    _print_command(work_dir, cmd)
    ran = _run_and_ingest(a, work_dir, cmd, container)
    if ran is None:
        return None
    outcome, rerun = ran
    verdict = verify.judge_slower_clock(run, found.baseline, found.change, found.clock, found.asked, found.period,
                                        found.unit, rerun, outcome.status, outcome.timed_out)
    why = snapshot.why_not_unchanged() if snapshot else None
    if why:
        verdict = verify.untrusted_inputs(why)
    _print_verdict(verdict)
    try:
        digest = fixresult.fingerprint(rerun)
    except OSError as e:
        print(f"warning: could not write {fixresult.RESULT_NAME}: {e}", file=sys.stderr)
        return None
    return {"period": found.period, "variable": found.change and found.change.variable,
            "value": found.change and found.change.new, "status": outcome.status, "timed_out": outcome.timed_out,
            "rerun": digest, **({"inputs_changed": True} if why else {})}


def _print_verdict(verdict: verify.Verdict) -> None:
    print(f"VERDICT: {verdict.headline}")
    for note in verdict.notes:
        print(f"  {note}")


def _fix_script(a, run: Run, target: Finding, change: fixes.Change, make_vars: dict[str, str],
                user: docker.UserDesign | None) -> int:
    top = _work_dir(a, user)
    if top is None:
        return 2
    if a.tag != "base" or user:
        make_vars["FLOW_VARIANT"] = a.tag
    steps = [change]
    while steps[-1].then:
        steps.append(steps[-1].then)
    kept = steps[:a.max_tries]
    tries, reports = [], []
    for n, step in enumerate(kept, 1):
        changed = {**make_vars, step.variable: step.rerun_script}
        if user:
            report = _check_design(a, user, changed, step.variable)
            if report is None:
                return 2
            if report.blocked:
                print(f"error: {report.blocked}", file=sys.stderr)
                return 2
            reports.append(report)
        work_dir = top / f"try{n}_{step.variable}"
        tries.append((step, work_dir, *_command(a, work_dir, changed, user)))

    name = f"{a.platform}/{a.design}/{a.tag}"
    print(f"{name}: FIRST FAILURE {target.stage} [ERROR {target.code}]")
    print(f"SCRIPT: {change.script}")
    for o in change.observed:
        print(f"  observed {o.source.name}:{o.line}: {o.text}")
    for n, (step, work_dir, _, cmd) in enumerate(tries, 1):
        only = f", only if TRY {n - 1} still overflows" if n > 1 else ""
        print(f"TRY {n} of {len(tries)}: {fixes.shown_name(step.variable)} {step.old} -> {step.new}{only}")
        print(f"  (inferred) {step.why}")
        _print_command(work_dir, cmd)
    _print_left_out(a.max_tries, steps[len(kept):])
    print("The copy of the script is made only with --execute, so a printed command does not work alone.")
    print("The script's content has not been checked yet.")
    print(f"NOTE: {_SLOW_ROUTE}; --timeout is {a.timeout}")
    print(fixes.SETTINGS_NOTE)
    if user:
        _print_design(user, reports)
    if not a.execute:
        print("DRY RUN: nothing was run; add --execute to run it")
        return 0

    records, kinds, all_recorded = [], [], True
    try:
        if _image(a) is None:
            return 2
        try:
            text = docker.read_file(a.image, change.script, os.getuid(), os.getgid(), user)
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            print("For a script of your own, add --design-config, and --mount-dir for its directory.", file=sys.stderr)
            return 4
        try:
            copies = [routingscript.lower(text, float(step.old) * 100, step.new) for step, *_ in tries]
        except ValueError as e:
            print(f"error: {change.script} is not changed: {e}", file=sys.stderr)
            return 4
        original_fp = _original_fingerprint(run)
        for copy, (step, work_dir, container, cmd) in zip(copies, tries):
            try:
                work_dir.mkdir(parents=True)
                with open(work_dir / Path(step.rerun_script).name, "x", encoding="utf-8", newline="") as f:
                    f.write(copy)
            except OSError as e:
                print(f"error: {e}", file=sys.stderr)
                ran = None
            else:
                ran = _run_and_ingest(a, work_dir, cmd, container)
            if ran is None:
                if not kinds:
                    return 2
                break
            outcome, rerun = ran
            verdict = verify.judge(run, target, step, rerun, outcome.status, outcome.timed_out)
            _print_verdict(verdict)
            kinds.append(verdict.kind)
            all_recorded &= _record(top, run, original_fp, records, step, work_dir.name, outcome, rerun,
                                    len(tries), False)
            if not verify.same_error_again(target, verdict, rerun):
                break
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    if records:
        _save(top, run, original_fp, records, len(tries), all_recorded)
    if "fixed" in kinds:
        return 0
    return 3 if all(k == "inconclusive" for k in kinds) else 1


def _fix(a) -> int:
    if refusal := docker.name_refusal(a.platform, a.design, a.tag):
        print(refusal, file=sys.stderr)
        return 2
    try:
        make_vars = docker.parse_make_vars(a.make_vars)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if "FLOW_VARIANT" in make_vars:
        print("error: use --tag instead of FLOW_VARIANT", file=sys.stderr)
        return 2
    control = sorted(_MAKE_CONTROL_VARS & make_vars.keys())
    if control:
        print(f"error: {control[0]} changes how make itself runs and cannot be passed", file=sys.stderr)
        return 2
    if a.image.startswith("-"):
        print(f"error: --image must not begin with '-': {a.image!r}", file=sys.stderr)
        return 2
    user = None
    if a.design_config is None:
        if a.design_home or a.make_dir or a.mount_dir:
            print("error: --design-home, --make-dir and --mount-dir need --design-config", file=sys.stderr)
            return 2
    else:
        if "DESIGN_HOME" in make_vars:
            print("error: use --design-home instead of DESIGN_HOME", file=sys.stderr)
            return 2
        try:
            user = docker.user_design(a.design_config, a.platform, a.design_home, a.mount_dir, a.make_dir)
        except (ValueError, OSError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 2

    logs, reports = run_dirs(a.flow_dir, a.platform, a.design, a.tag)
    run = ingest(a.platform, a.design, a.tag, logs, reports) if logs.is_dir() else None
    if run is None or not run.stages:
        print(f"no logs at {logs}", file=sys.stderr)
        return 2
    name = f"{a.platform}/{a.design}/{a.tag}"
    dx = first_failure(run)
    if dx.first_failure is None:
        if dx.cut:
            lines = cut_lines(dx.cut)
        elif dx.unverified:
            lines = [f"NOT VERIFIED: {dx.unverified}"]
        else:
            lines = ok_lines(run, dx)
        print(f"{name}: {lines[0]}")
        for line in lines[1:]:
            print(line)
        if dx.cut or dx.unverified:
            print("NO KNOWN FIX APPLIES")
            return 4
        return 0
    proposal = fixes.propose(run, dx)
    if a.confirm_period and (proposal or not fixes.propose_timing(run, dx)):
        print(_NO_SLOWER_CLOCK)
    if a.timeout is None:
        a.timeout = _SCRIPT_TIMEOUT if proposal and proposal[1].script else _TIMEOUT
    if proposal is None:
        changes = fixes.propose_timing(run, dx)
        if changes:
            return _fix_timing(a, run, dx, changes, make_vars, user)
        if dx.cut:
            first, *rest = cut_lines(dx.cut)
            print(f"{name}: {first}")
            for line in rest:
                print(line)
        codes = dict.fromkeys(f"[ERROR {f.code}]" for f in dx.evidence if f.severity == Severity.ERROR)
        print(" ".join([f"{name}: FIRST FAILURE {shown_stage(dx)}", *codes]))
        for line in [*period.lines(run), *period.suggestion(run, run)]:
            print(line)
        print("NO KNOWN FIX APPLIES")
        return 4
    target, change = proposal
    if change.variable in make_vars:
        print(f"error: {change.variable} is the variable the fix sets; do not pass it", file=sys.stderr)
        return 2
    if change.script:
        return _fix_script(a, run, target, change, make_vars, user)
    top = _work_dir(a, user)
    if top is None:
        return 2
    if a.tag != "base" or user:
        make_vars["FLOW_VARIANT"] = a.tag
    higher = change.higher
    steps = [step for step in (change, higher, higher and higher.between) if step]
    kept = steps[:a.max_tries]
    tries, reports = [], []
    for n, step in enumerate(kept, 1):
        changed = {**make_vars, step.variable: step.new}
        if user:
            report = _check_design(a, user, changed, step.variable)
            if report is None:
                return 2
            if report.blocked:
                print(f"error: {report.blocked}", file=sys.stderr)
                return 2
            reports.append(report)
        directory = f"try{n}_{step.variable}" if change.higher else "."
        work_dir = top / directory
        tries.append((step, directory, work_dir, *_command(a, work_dir, changed, user)))

    print(f"{name}: FIRST FAILURE {target.stage} [ERROR {target.code}]")
    print(f"PROPOSED CHANGE: {change.variable} {change.old} -> {change.new}")
    for o in change.observed:
        print(f"  observed {o.source.name}:{o.line}: {o.text}")
    print(f"  (inferred) {change.why}")
    print(fixes.SETTINGS_NOTE)
    if user:
        _print_design(user, reports)
    for n, (step, _, work_dir, _, cmd) in enumerate(tries, 1):
        if n > 1:
            condition = "that is FIXED" if step is higher else f"{higher.new} is judged and is not FIXED"
            print(f"THEN, only if {condition}: {step.variable} {step.old} -> {step.new}")
            print(f"  (inferred) {step.why}")
        _print_command(work_dir, cmd)
    _print_left_out(a.max_tries, steps[len(kept):])
    if len(tries) > 1:
        print(f"Up to {len(tries)} runs, one after another, at most {a.timeout} seconds each")
    if not a.execute:
        print("DRY RUN: nothing was run; add --execute to run it")
        return 0

    tried, records, all_recorded = [], [], True
    try:
        if _image(a) is None:
            return 2
        original_fp = _original_fingerprint(run)
        for step, directory, work_dir, container, cmd in tries:
            ran = _run_and_ingest(a, work_dir, cmd, container)
            if ran is None:
                if not tried:
                    return 2
                break
            outcome, rerun = ran
            verdict = verify.judge(run, target, step, rerun, outcome.status, outcome.timed_out)
            _print_verdict(verdict)
            tried.append((step, verdict, rerun))
            all_recorded &= _record(top, run, original_fp, records, step, directory, outcome, rerun, len(tries),
                                    False)
            if not (verify.judged_not_fixed(verdict) if step is higher else verdict.kind == "fixed"):
                break
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    if change.higher and (best := verify.best_utilization(tried)):
        print(best)
        for line in period.near_misses(tried):
            print(line)
    if records:
        _save(top, run, original_fp, records, len(tries), all_recorded)
    return _VERDICT_EXIT[tried[0][1].kind]


def _refusal(output: Path, force: bool) -> str | None:
    """Why the report must not be written to output, if it must not."""
    if output.suffix != ".html":
        return f"the output name must end in .html: {output}"
    if not output.parent.is_dir():
        return f"no such directory: {output.parent}"
    if output.is_symlink():
        return f"the output is a symlink: {output}"
    if not output.exists():
        return None
    if not force:
        return f"{output} exists; add --force to replace an earlier report"
    marker = report.MARKER.encode()
    if output.is_file():
        with open(output, "rb") as f:
            if f.read(len(marker)) == marker:
                return None
    return f"{output} is not a flow-orch report and is not replaced"


def _publish(tmp: Path, output: Path, force: bool) -> None:
    if force:
        if refusal := _refusal(output, force):
            raise OSError(refusal)
        os.replace(tmp, output)
        return
    try:
        try:
            os.link(tmp, output)
        except OSError as e:
            if e.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS):
                raise
            _copy_new(tmp, output)
    except FileExistsError:
        raise OSError(f"{output} was created while the report was being made and is not replaced") from None


def _copy_new(source: Path, output: Path) -> None:
    """For filesystems without hard links."""
    with open(source, "rb") as src:
        dst = open(output, "xb")
        try:
            with dst:
                shutil.copyfileobj(src, dst)
        except BaseException:
            output.unlink()
            raise


def _fix_command(a) -> str:
    tag = [] if a.tag == "base" else ["--tag", a.tag]
    return shlex.join(["flow-orch", "fix", "--flow-dir", str(a.flow_dir), "--platform", a.platform,
                       "--design", a.design, *tag, "--work-dir", "NEW_DIR"])


def _report(a) -> int:
    try:
        refusal = _refusal(a.output, a.force)
        if refusal:
            print(f"error: {refusal}", file=sys.stderr)
            return 2
        logs, reports = run_dirs(a.flow_dir, a.platform, a.design, a.tag)
        run = ingest(a.platform, a.design, a.tag, logs, reports) if logs.is_dir() else None
        if run is None or not run.stages:
            print(f"no logs at {logs}", file=sys.stderr)
            return 2
        results = None
        if a.fix_dir is not None:
            try:
                results = fixresult.load(a.fix_dir, run)
            except ValueError as e:
                print(f"error: {e}", file=sys.stderr)
                return 2
        dx = first_failure(run)
        summary = report.summarize(run, dx)
        rows = trend.stage_rows(run)
        todo = report.actions(run, dx, summary, rows, results, _fix_command(a),
                              docker.name_refusal(a.platform, a.design, a.tag))
        places = [("FLOW_DIR", a.flow_dir), *([("FIX_DIR", a.fix_dir)] if a.fix_dir else [])]
        page = report.to_html(run, dx, summary, rows, todo, results, time.strftime("%Y-%m-%d %H:%M"), places)
        fixresult.write_atomic(a.output, page, functools.partial(_publish, force=a.force))
    except OSError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if results and results.problem:
        print(f"Fix results not shown: {results.problem}", file=sys.stderr)
    print(f"{a.platform}/{a.design}/{a.tag}: {summary.head[0]}")
    print(f"REPORT: {a.output}")
    return 0


def _compare(a) -> int:
    if a.force and a.html is None:
        print("error: --force needs --html", file=sys.stderr)
        return 2
    try:
        if a.html is not None and (refusal := _refusal(a.html, a.force)):
            print(f"error: {refusal}", file=sys.stderr)
            return 2
        new_tag = a.tag if a.new_tag is None else a.new_tag
        dirs = [run_dirs(a.flow_dir, a.platform, a.design, a.tag),
                run_dirs(a.new_flow_dir or a.flow_dir, a.platform, a.design, new_tag)]
        if dirs[0][0].resolve() == dirs[1][0].resolve():
            print(f"error: both runs are {dirs[0][0]}", file=sys.stderr)
            return 2
        runs = []
        for (logs, reports), tag in zip(dirs, (a.tag, new_tag)):
            run = ingest(a.platform, a.design, tag, logs, reports) if logs.is_dir() else None
            if run is None or not run.stages:
                print(f"no logs at {logs}", file=sys.stderr)
                return 2
            runs.append(run)
        result = compare.compare(*runs)
        heading = f"{a.platform}/{a.design}, old -> new, {period.times(*runs)}"
        if a.html is not None:
            if a.new_flow_dir in (None, a.flow_dir):
                places = [("FLOW_DIR", a.flow_dir)]
            else:
                places = [("OLD_FLOW_DIR", a.flow_dir), ("NEW_FLOW_DIR", a.new_flow_dir)]
            page = report.compare_html(result, heading, time.strftime("%Y-%m-%d %H:%M"), places)
            fixresult.write_atomic(a.html, page, functools.partial(_publish, force=a.force))
    except OSError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    written = [] if a.html is None else [f"REPORT: {a.html}"]
    for line in (heading, *compare.lines(result), *written):
        # a path that is not valid UTF-8 must not replace the exit code with a traceback
        print(line.encode(errors="backslashreplace").decode())
    return compare.exit_code(result)


def _shared_label(root: Path, placeholder: str, run_dir: Path) -> str:
    """The label on the shared page of a run named by its path: only a DIR given as a bare name is shown."""
    if not root.is_absolute() and len(root.parts) < 2:
        return str(run_dir)
    return str(placeholder / run_dir.relative_to(root))


def _summary(a) -> int:
    if a.force and a.html is None:
        print("error: --force needs --html", file=sys.stderr)
        return 2
    try:
        if a.html is not None and (refusal := _refusal(a.html, a.force)):
            print(f"error: {refusal}", file=sys.stderr)
            return 2
    except OSError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if missing := [d for d in a.dirs if not os.path.isdir(d)]:
        for d in missing:
            print(f"error: no such directory: {runtable.escaped(str(d))}", file=sys.stderr)
        return 2
    rows, seen, complete = [], set(), True
    places = [("DIR" if len(a.dirs) == 1 else f"DIR_{i}", d) for i, d in enumerate(a.dirs, 1)]
    shared, unread = [], []
    try:
        for placeholder, root in places:
            found, problems, listed = find_runs(root)
            complete = complete and listed
            for problem in problems:
                print(f"warning: {runtable.escaped(problem)}", file=sys.stderr)
            for run in found:
                logs = run_dirs(run.flow_dir, run.platform, run.design, run.tag)[0].resolve()
                if logs in seen:
                    continue
                seen.add(logs)
                label = run.flow_dir.relative_to(root) if len(a.dirs) == 1 else run.flow_dir
                row, why = runtable.read(run, str(label))
                if why is not None:
                    print(f"warning: {runtable.escaped(f'{row.label} {row.name}: {why}')}", file=sys.stderr)
                rows.append(row)
                if len(a.dirs) > 1:
                    row = replace(row, label=_shared_label(root, placeholder, run.flow_dir))
                shared.append(row)
                if why is not None:
                    unread.append((row, why))
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    if rows:
        if a.html is not None:
            try:
                page = report.summary_html(shared, unread, time.strftime("%Y-%m-%d %H:%M"), places, a.failures, complete)
                fixresult.write_atomic(a.html, page, functools.partial(_publish, force=a.force))
            except OSError as e:
                print(f"error: {e}", file=sys.stderr)
                return 2
        width = shutil.get_terminal_size().columns if sys.stdout.isatty() else runtable.WIDTH
        written = [] if a.html is None else [f"REPORT: {a.html}"]
        for line in (*runtable.lines(rows, width, a.failures), *written):
            # a path that is not valid UTF-8 must not replace the exit code with a traceback
            print(line.encode(errors="backslashreplace").decode())
    else:
        print("error: no runs found", file=sys.stderr)
    if not complete:
        print("warning: some directories could not be listed; runs may be missing", file=sys.stderr)
    return runtable.exit_code(rows, complete)


def _watch(a) -> int:
    if not a.flow_dir.is_dir():
        print(f"error: no such directory: {a.flow_dir}", file=sys.stderr)
        return 2
    logs, reports = run_dirs(a.flow_dir, a.platform, a.design, a.tag)
    try:
        return watch(a.platform, a.design, a.tag, logs, reports, a.idle_timeout, a.exit_on_likely,
                     sleep=time.sleep, monotonic=time.monotonic, wall=time.time,
                     out=functools.partial(print, flush=True))
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


def _version() -> str:
    try:
        return metadata.version("orfs-flow-orchestrator")
    except metadata.PackageNotFoundError:
        return "unknown (package not installed)"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="flow-orch")
    ap.add_argument("--version", action="version", version=f"%(prog)s {_version()}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    run_args = argparse.ArgumentParser(add_help=False)
    run_args.add_argument("--flow-dir", type=Path, default=Path("flow"))
    run_args.add_argument("--platform", required=True)
    run_args.add_argument("--design", required=True)
    run_args.add_argument("--tag", default="base")
    d = sub.add_parser("diagnose", parents=[run_args], help="find where a finished run first goes wrong")
    d.add_argument("--verbose", action="store_true", help="print all the evidence behind the answer")
    s = sub.add_parser("stages", parents=[run_args], help="timing, skew, DRC and antenna at every stage, and where they got worse")
    s.add_argument("--threshold", type=float, default=trend.DEFAULT_THRESHOLD,
                   help="percent growth in TNS, minimum period or clock skew that gets flagged (default: %(default)s)")
    r = sub.add_parser("report", parents=[run_args], help="write one readable HTML page about a run")
    r.add_argument("-o", "--output", type=Path, required=True, metavar="FILE.html")
    r.add_argument("--force", action="store_true", help="replace an earlier report at that path")
    r.add_argument("--fix-dir", type=Path, help="work directory of a fix --execute run, to include its results")
    m = sub.add_parser("compare", parents=[run_args], help="what got worse and better between an old and a new run")
    m.add_argument("--new-flow-dir", type=Path, help="flow directory of the new run (default: --flow-dir)")
    m.add_argument("--new-tag", help="tag of the new run (default: --tag)")
    m.add_argument("--html", type=Path, metavar="FILE.html", help="also write the comparison as one HTML page")
    m.add_argument("--force", action="store_true", help="replace an earlier report at the --html path")
    u = sub.add_parser("summary", help="one table over every run found under some directories")
    u.add_argument("dirs", nargs="+", type=Path, metavar="DIR")
    u.add_argument("--failures", action="store_true", help="list only the runs that are not OK or OK SO FAR")
    u.add_argument("--html", type=Path, metavar="FILE.html", help="also write the table as one HTML page")
    u.add_argument("--force", action="store_true", help="replace an earlier report at the --html path")
    w = sub.add_parser("watch", parents=[run_args], help="follow a run and say early when it failed or probably will")
    w.add_argument("--idle-timeout", type=_positive_int, default=900,
                   help="give up after this many seconds without new output (default: %(default)s)")
    w.add_argument("--exit-on-likely", action="store_true", help="exit 4 as soon as the run is likely to fail")
    f = sub.add_parser("fix", parents=[run_args], help="propose one change for a failed run and, with --execute, re-run and judge it")
    f.add_argument("--work-dir", type=Path, required=True, help="new or empty directory for the re-run")
    f.add_argument("--image", default=docker.DEFAULT_IMAGE, help="default: %(default)s")
    f.add_argument("--timeout", type=_positive_int,
                   help=f"seconds per run (default: {_TIMEOUT}; {_SCRIPT_TIMEOUT} for the GRT-0116 routing adjustment)")
    f.add_argument("--execute", action="store_true", help="run the flow; without it nothing is run or written")
    f.add_argument("--max-tries", type=_positive_int, metavar="N",
                   help="make at most N re-runs with a change (default: no limit); the ABC_AREA control run and "
                        "the --confirm-period run are not counted")
    f.add_argument("--confirm-period", action="store_true",
                   help="if every setup timing try misses and a clock period is suggested, run once at that period")
    f.add_argument("--design-config", type=Path, help="your own config.mk; its files are mounted read-only")
    f.add_argument("--design-home", type=Path, help="directory that $(DESIGN_HOME) stands for")
    f.add_argument("--make-dir", type=Path, help="directory the original make ran in, if not ORFS flow/")
    f.add_argument("--mount-dir", type=Path, action="append", default=[],
                   help="extra directory to mount for absolute references; repeatable")
    f.add_argument("make_vars", nargs="*", metavar="VAR=value")
    c = sub.add_parser("catalog", help="list known message ids with categories and likely fixes")
    g = c.add_mutually_exclusive_group()
    g.add_argument("--markdown", action="store_true")
    g.add_argument("--compact", action="store_true", help="short table used in README.md")
    a = ap.parse_args(argv)

    if a.cmd == "catalog":
        if a.markdown:
            sys.stdout.write(catalog.to_markdown())
        elif a.compact:
            sys.stdout.write(catalog.to_markdown_compact())
        else:
            sys.stdout.write(catalog.to_text())
        return 0
    if a.cmd == "fix":
        return _fix(a)
    if a.cmd == "report":
        return _report(a)
    if a.cmd == "compare":
        return _compare(a)
    if a.cmd == "summary":
        return _summary(a)
    if a.cmd == "watch":
        return _watch(a)

    logs, reports = run_dirs(a.flow_dir, a.platform, a.design, a.tag)
    if not logs.is_dir():
        print(f"no logs at {logs}", file=sys.stderr)
        return 2
    run = ingest(a.platform, a.design, a.tag, logs, reports)
    if a.cmd == "stages":
        print(f"{a.platform}/{a.design}/{a.tag}: slack and skew, {period.times(run)}")
        for line in trend.table_lines(trend.stage_rows(run, a.threshold)):
            print(line)
        print("KEY: slack = time to spare, negative is a miss; TNS = sum of negative slacks")
        return 0
    if not run.stages:
        print(f"no logs at {logs}", file=sys.stderr)
        return 2
    summary = report.summarize(run, first_failure(run), _fix_command(a))
    print(f"{a.platform}/{a.design}/{a.tag}: {len(run.stages)} stages, "
          f"errors and numbered warnings: {len(run.findings)}")
    if a.verbose:
        shown = (summary.head, summary.todo, summary.key, summary.messages, summary.detail, summary.notes)
    else:
        key, pointer = summary.key, "Full detail: --verbose"
        if summary.messages + summary.detail != summary.brief:
            key = [*key[:-1], f"{key[-1]} {pointer}"] if key else [pointer]
        shown = (summary.head, summary.brief, summary.notes, summary.todo, key)
    for line in (x for part in shown for x in part):
        # a path that is not valid UTF-8 must not replace the exit code with a traceback
        print(line.encode(errors="backslashreplace").decode())
    return summary.exit_code
