from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import catalog, causes, trend
from .diagnosis import first_failure
from .ingest import ingest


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

    logs = a.flow_dir / "logs" / a.platform / a.design / a.tag
    reports = a.flow_dir / "reports" / a.platform / a.design / a.tag
    if not logs.is_dir():
        print(f"no logs at {logs}", file=sys.stderr)
        return 2
    run = ingest(a.platform, a.design, a.tag, logs, reports)
    if a.cmd == "stages":
        print(f"{a.platform}/{a.design}/{a.tag}: slack and skew in the platform's time unit")
        for line in trend.table_lines(trend.stage_rows(run, a.threshold)):
            print(line)
        return 0
    dx = first_failure(run)
    print(f"{a.platform}/{a.design}/{a.tag}: {len(run.stages)} stages, {len(run.findings)} findings")
    if dx.first_failure is None:
        print(f"OK: {dx.reason}")
        return 0
    print(f"FIRST FAILURE: {dx.first_failure} — {dx.reason}")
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
    for link in causes.find_links(run, dx):
        for line in causes.link_lines(link):
            print(line)
    for r in causes.find_repairs(run, dx):
        for line in causes.repair_lines(r):
            print(line)
    return 1
