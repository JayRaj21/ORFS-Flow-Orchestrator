from __future__ import annotations

import argparse
import os
import shlex
import sys
import uuid
from pathlib import Path

from . import catalog, causes, designfiles, fixes, timing, trend, verify
from .diagnosis import Diagnosis, cut_lines, first_failure, hold_lines, ok_lines
from .ingest import ingest, run_dirs
from .model import FINAL_STAGE, Run, Severity
from .runner import docker

_SETTINGS_NOTE = ("Settings the original run used are not known from its logs; "
                  "pass any non-default ones as VAR=value.")
_MAKE_CONTROL_VARS = {"MAKEFLAGS", "GNUMAKEFLAGS", "MFLAGS", "MAKEFILES", "MAKE", "SHELL"}
_VERDICT_EXIT = {"fixed": 0, "still_fails": 1, "not_fixed": 1, "inconclusive": 3}
_NOT_CHANGED = "The clock period and I/O delays are not changed."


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
        logs, reports = run_dirs(work_dir, a.platform, a.design, a.tag)
        if logs.is_dir():
            return outcome, ingest(a.platform, a.design, a.tag, logs, reports)
        return outcome, Run(a.platform, a.design, a.tag, logs, reports)
    except OSError as e:
        print(f"error: {e}", file=sys.stderr)
        return None


def _command(a, work_dir: Path, make_vars: dict[str, str],
             user: docker.UserDesign | None) -> tuple[str, list[str]]:
    container = f"flow-orch-{uuid.uuid4().hex[:12]}"
    return container, docker.docker_command(work_dir, a.platform, a.design, make_vars, a.image,
                                            os.getuid(), os.getgid(), name=container, user=user)


def _print_command(work_dir: Path, cmd: list[str]) -> None:
    print(f"COMMAND: {shlex.join(['mkdir', '-p', str(work_dir)])} && {shlex.join(cmd)}")


def _fix_timing(a, run: Run, dx: Diagnosis, changes: list[fixes.TimingChange], make_vars: dict[str, str],
                user: docker.UserDesign | None) -> int:
    top = _work_dir(a, user)
    if top is None:
        return 2
    if a.tag != "base" or user:
        make_vars["FLOW_VARIANT"] = a.tag
    tries, reports, blocked = [], [], []
    for change in changes:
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
        for _, message in blocked:
            print(f"error: {message}", file=sys.stderr)
        return 2

    print(f"{a.platform}/{a.design}/{a.tag}: FIRST FAILURE {dx.first_failure}: {dx.reason}")
    path = timing.worst_path(run, FINAL_STAGE)
    if path is not None and path.detail is not None:
        for line in timing.io_lines(path):
            print(line)
    print(_NOT_CHANGED)
    for change, message in blocked:
        print(f"NOTE: skipping {change.variable} -> {change.new}: {message}")
    for n, (change, work_dir, _, cmd) in enumerate(tries, 1):
        print(f"TRY {n} of {len(tries)}: {change.variable} -> {change.new}")
        for o in change.observed:
            print(f"  observed {o.source.name}:{o.line}: {o.text}")
        print(f"  (inferred) {change.why}")
        _print_command(work_dir, cmd)
    print(_SETTINGS_NOTE)
    if user:
        _print_design(user, reports)
    print(f"Up to {len(tries)} run{'s' if len(tries) > 1 else ''}, one after another, "
          f"at most {a.timeout} seconds each")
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

    kinds, best, drawbacks = [], None, []
    try:
        if _image(a) is None:
            return 2
        for n, (change, work_dir, container, cmd) in enumerate(tries, 1):
            ran = _run_and_ingest(a, work_dir, cmd, container)
            if ran is None:
                if not kinds:
                    return 2
                break
            outcome, rerun = ran
            verdict = verify.judge_timing(run, change, rerun, outcome.status, outcome.timed_out)
            _print_verdict(verdict)
            kinds.append(verdict.kind)
            if verdict.kind == "worse_elsewhere":
                drawbacks.append(f"{change.variable} -> {change.new}: {verdict.headline}")
            if verdict.kind in ("fixed", "improved"):
                rank = (verdict.kind == "fixed", rerun.metric(FINAL_STAGE, "timing__setup__ws"))
                if best is None or rank > best[0]:
                    best = rank, f"{change.variable} -> {change.new}: {verdict.headline}"
            if verdict.kind == "fixed":
                break
            if verdict.synth_differs and n < len(tries):
                print("NOTE: the next change acts after synthesis too, so it is not run")
                break
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    if best:
        print(f"BEST: {best[1]}")
    elif drawbacks:
        print(f"BEST: no change without a drawback; {'; '.join(drawbacks)}")
    else:
        print("BEST: none of the changes clearly helped")
    if "fixed" in kinds:
        return 0
    return 3 if all(k == "inconclusive" for k in kinds) else 1


def _print_verdict(verdict: verify.Verdict) -> None:
    print(f"VERDICT: {verdict.headline}")
    for note in verdict.notes:
        print(f"  {note}")


def _fix(a) -> int:
    for label in ("platform", "design", "tag"):
        if not docker.NAME_RE.match(getattr(a, label)):
            print(f"--{label} must match [A-Za-z0-9_-]+: {getattr(a, label)!r}", file=sys.stderr)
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
    proposal = None if dx.cut else fixes.propose(run, dx)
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
        print(" ".join([f"{name}: FIRST FAILURE {dx.first_failure}", *codes]))
        print("NO KNOWN FIX APPLIES")
        return 4
    target, change = proposal
    if change.variable in make_vars:
        print(f"error: {change.variable} is the variable the fix sets; do not pass it", file=sys.stderr)
        return 2
    work_dir = _work_dir(a, user)
    if work_dir is None:
        return 2
    if a.tag != "base" or user:
        make_vars["FLOW_VARIANT"] = a.tag
    make_vars[change.variable] = change.new
    if user:
        report = _check_design(a, user, make_vars, change.variable)
        if report is None:
            return 2
        if report.blocked:
            print(f"error: {report.blocked}", file=sys.stderr)
            return 2
    container, cmd = _command(a, work_dir, make_vars, user)

    print(f"{name}: FIRST FAILURE {target.stage} [ERROR {target.code}]")
    print(f"PROPOSED CHANGE: {change.variable} {change.old} -> {change.new}")
    for o in change.observed:
        print(f"  observed {o.source.name}:{o.line}: {o.text}")
    print(f"  (inferred) {change.why}")
    print(_SETTINGS_NOTE)
    if user:
        _print_design(user, [report])
    _print_command(work_dir, cmd)
    if not a.execute:
        print("DRY RUN: nothing was run; add --execute to run it")
        return 0

    try:
        if _image(a) is None:
            return 2
        ran = _run_and_ingest(a, work_dir, cmd, container)
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    if ran is None:
        return 2
    outcome, rerun = ran
    verdict = verify.judge(run, target, change, rerun, outcome.status, outcome.timed_out)
    _print_verdict(verdict)
    return _VERDICT_EXIT[verdict.kind]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="flow-orch")
    sub = ap.add_subparsers(dest="cmd", required=True)
    run_args = argparse.ArgumentParser(add_help=False)
    run_args.add_argument("--flow-dir", type=Path, default=Path("flow"))
    run_args.add_argument("--platform", required=True)
    run_args.add_argument("--design", required=True)
    run_args.add_argument("--tag", default="base")
    sub.add_parser("diagnose", parents=[run_args], help="find where a finished run first goes wrong")
    s = sub.add_parser("stages", parents=[run_args], help="timing, skew, DRC and antenna at every stage, and where they got worse")
    s.add_argument("--threshold", type=float, default=trend.DEFAULT_THRESHOLD,
                   help="percent growth in TNS, minimum period or clock skew that gets flagged (default: %(default)s)")
    f = sub.add_parser("fix", parents=[run_args], help="propose one change for a failed run and, with --execute, re-run and judge it")
    f.add_argument("--work-dir", type=Path, required=True, help="new or empty directory for the re-run")
    f.add_argument("--image", default=docker.DEFAULT_IMAGE, help="default: %(default)s")
    f.add_argument("--timeout", type=_positive_int, default=1800, help="seconds (default: %(default)s)")
    f.add_argument("--execute", action="store_true", help="run the flow; without it nothing is run or written")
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

    logs, reports = run_dirs(a.flow_dir, a.platform, a.design, a.tag)
    if not logs.is_dir():
        print(f"no logs at {logs}", file=sys.stderr)
        return 2
    run = ingest(a.platform, a.design, a.tag, logs, reports)
    if a.cmd == "stages":
        print(f"{a.platform}/{a.design}/{a.tag}: slack and skew in the platform's time unit")
        for line in trend.table_lines(trend.stage_rows(run, a.threshold)):
            print(line)
        return 0
    if not run.stages:
        print(f"no logs at {logs}", file=sys.stderr)
        return 2
    dx = first_failure(run)
    print(f"{a.platform}/{a.design}/{a.tag}: {len(run.stages)} stages, {len(run.findings)} findings")
    if dx.cut:
        for line in cut_lines(dx.cut):
            print(line)
    if dx.first_failure is None:
        if dx.cut:
            return 3
        if dx.unverified:
            print(f"NOT VERIFIED: {dx.unverified}")
            return 3
        for line in ok_lines(run, dx):
            print(line)
        return 0
    print(f"FIRST FAILURE: {dx.first_failure} — {dx.reason}")
    for line in hold_lines(run, dx):
        print(line)
    logged = {f.stage for f in dx.evidence}
    if dx.onset is not None and dx.first_failure not in logged:
        neither = dx.onset != dx.first_failure and dx.onset not in logged
        where = f"{dx.first_failure} or {dx.onset}" if neither else dx.first_failure
        print(f"  no known timing-related message was logged at {where}")
    seen = set()
    for f in dx.evidence[:5]:
        print(f"  [{f.severity.name} {f.code}] {f.message}  ({f.source.name}:{f.line})")
        e = catalog.lookup(f.code, f.severity)
        if e is not None and f.code not in seen:
            seen.add(f.code)
            for line in catalog.hint_lines(e):
                print(f"      {line}")
    for line in timing.explain_lines(run, dx):
        print(line)
    for link in causes.find_links(run, dx):
        for line in causes.link_lines(link):
            print(line)
    for r in causes.find_repairs(run, dx):
        for line in causes.repair_lines(r):
            print(line)
    return 1
