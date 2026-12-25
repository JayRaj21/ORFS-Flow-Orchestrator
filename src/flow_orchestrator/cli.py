from __future__ import annotations

import argparse
import os
import shlex
import sys
import uuid
from pathlib import Path

from . import catalog, causes, designfiles, fixes, timing, trend, verify
from .diagnosis import cut_lines, first_failure, hold_lines, ok_lines
from .ingest import ingest, run_dirs
from .model import Run, Severity
from .runner import docker

_SETTINGS_NOTE = ("Settings the original run used are not known from its logs; "
                  "pass any non-default ones as VAR=value.")
_MAKE_CONTROL_VARS = {"MAKEFLAGS", "GNUMAKEFLAGS", "MFLAGS", "MAKEFILES", "MAKE", "SHELL"}
_VERDICT_EXIT = {"fixed": 0, "still_fails": 1, "not_fixed": 1, "inconclusive": 3}


def _positive_int(value: str) -> int:
    if not value.isdecimal() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"must be a positive whole number: {value!r}")
    return int(value)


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
    # each level may be a symlink that leads outside flow_dir
    outputs = [a.flow_dir.joinpath(*parts[:n])
               for parts in ((top, a.platform, a.design, a.tag)
                             for top in ("logs", "results", "reports", "objects"))
               for n in range(1, len(parts) + 1)]
    try:
        work_dir = docker.check_work_dir(a.work_dir, [a.flow_dir, *outputs], user.mounts if user else ())
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if a.tag != "base" or user:
        make_vars["FLOW_VARIANT"] = a.tag
    make_vars[change.variable] = change.new
    report = None
    if user:
        try:
            report = designfiles.check(user, a.platform, a.design, make_vars, change.variable)
        except Exception as e:
            print(f"error: could not check the makefiles: {type(e).__name__}: {e}", file=sys.stderr)
            return 2
        if report.errors:
            for message in report.errors:
                print(f"error: {message}", file=sys.stderr)
            return 2
    container = f"flow-orch-{uuid.uuid4().hex[:12]}"
    cmd = docker.docker_command(work_dir, a.platform, a.design, make_vars, a.image,
                                os.getuid(), os.getgid(), name=container, user=user)

    print(f"{name}: FIRST FAILURE {target.stage} [ERROR {target.code}]")
    print(f"PROPOSED CHANGE: {change.variable} {change.old} -> {change.new}")
    for o in change.observed:
        print(f"  observed {o.source.name}:{o.line}: {o.text}")
    print(f"  (inferred) {change.why}")
    print(_SETTINGS_NOTE)
    if user:
        print(f"DESIGN CONFIG: {user.config}")
        for source, destination in docker.mount_pairs(user):
            print(f"MOUNTED READ-ONLY: {source} -> {destination}")
        for message in report.warnings:
            print(f"WARNING: {message}")
        names = f" ({', '.join(report.unchecked)})" if report.unchecked else ""
        print(f"FILES: {report.checked} checked, {len(report.unchecked)} not checked{names}")
    print(f"COMMAND: {shlex.join(['mkdir', '-p', str(work_dir)])} && {shlex.join(cmd)}")
    if not a.execute:
        print("DRY RUN: nothing was run; add --execute to run it")
        return 0

    try:
        image = docker.image_id(a.image)
        if image is None:
            print(f"error: Docker is not available or image {a.image} is not present", file=sys.stderr)
            return 2
        print(f"IMAGE: {image}")
        print(f"WORK DIR: {work_dir}", flush=True)
        try:
            outcome = docker.run_container(work_dir, cmd, container, a.timeout)
        except OSError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130

    if outcome.timed_out:
        print(f"MAKE: timed out after {outcome.seconds} seconds")
    else:
        print(f"MAKE: status {outcome.status}, {outcome.seconds} seconds")
    new_logs, new_reports = run_dirs(work_dir, a.platform, a.design, a.tag)
    if new_logs.is_dir():
        rerun = ingest(a.platform, a.design, a.tag, new_logs, new_reports)
    else:
        rerun = Run(a.platform, a.design, a.tag, new_logs, new_reports)
    verdict = verify.judge(run, target, change, rerun, outcome.status, outcome.timed_out)
    print(f"VERDICT: {verdict.headline}")
    for note in verdict.notes:
        print(f"  {note}")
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
