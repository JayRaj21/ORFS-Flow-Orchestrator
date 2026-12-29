"""Follow an ORFS run on disk: one line per finished step, and early word of failure. It only reads."""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

from . import report
from .diagnosis import ANTENNA_COUNT, DRC_COUNT, NO_LAYOUT, cut_lines, first_failure, format_hold
from .ingest import has_layout, ingest, stale_stages, without_stages
from .model import FINAL_STAGE, Run, Severity, Stage, run_order

POLL_SECONDS = 5
SETTLE_SECONDS = 30
LEFTOVER_SECONDS = 2  # tighter than Run.stale: a new run overwrites an old one while it is watched
LIKELY_RATIO = 0.20
_OLD_SECONDS = 60
_LARGEST_GAIN = 0.12
_ROUTE_STAGE = "5_2_route"
_MERGE_STAGE = "6_1_merge"
_NOT_CONFIRMED = f"NOT CONFIRMED: {NO_LAYOUT}"
_SDCS = {"4_1_cts": "4_cts.sdc", "5_1_grt": "5_1_grt.sdc"}  # each step and the SDC it writes


def current(run: Run) -> Run:
    # watch checks the layout itself: it may still be being copied when the logs are complete
    return replace(without_stages(run, stale_stages(run.stages, LEFTOVER_SECONDS)), layout=True)


def ended(run: Run) -> list[Stage]:
    stages = sorted(run.stages, key=run_order)
    return [s for i, s in enumerate(stages)
            if s.log_end == "done" or (s.log_end == "no_table" and i + 1 < len(stages))]


def failure(run: Run) -> tuple[str, str] | None:
    """(stage, reason) once the run has failed."""
    dx = first_failure(run)
    if any(f.severity == Severity.ERROR for f in run.findings):
        return dx.first_failure, dx.reason
    done = {s.id for s in ended(run)}
    if _ROUTE_STAGE in done and dx.routing:
        return _ROUTE_STAGE, dx.routing
    if FINAL_STAGE in done and dx.first_failure:
        return dx.first_failure, dx.reason
    return None


def finished(run: Run) -> bool:
    return {FINAL_STAGE, _MERGE_STAGE} <= {s.id for s in ended(run)}


def _merged(run: Run) -> bool:
    log = next(s.log for s in run.stages if s.id == _MERGE_STAGE)
    return has_layout(run, log, LEFTOVER_SECONDS)


def likely(run: Run) -> tuple[str, float, float] | None:
    """(stage, setup worst slack, period) if the setup miss is too large to be expected to recover."""
    stage = next((s.id for s in reversed(ended(run)) if s.id in _SDCS), None)
    if stage is None:
        return None
    # before repair_timing has run, a large miss says little
    if stage == "4_1_cts" and not any(o.stage == stage and o.kind == "repair_cmd" for o in run.observations):
        return None
    sdc = run.sdcs.get(_SDCS[stage])
    ws = run.metric(stage, "timing__setup__ws")
    if ws is None or sdc is None or sdc.clock is None or -ws < LIKELY_RATIO * sdc.clock[1]:
        return None
    return stage, ws, sdc.clock[1]


def _numbers(run: Run, stage_id: str) -> str:
    parts = [f"{label} {format_hold(v)}"
             for label, suffix in (("setup", "timing__setup__ws"), ("hold", "timing__hold__ws"))
             if (v := run.metric(stage_id, suffix)) is not None]
    if stage_id == _ROUTE_STAGE:
        parts += [f"{label} {v:.0f}" for label, suffix in (("DRC", DRC_COUNT), ("antenna", ANTENNA_COUNT))
                  if (v := run.metric(stage_id, suffix)) is not None]
    return f"  {', '.join(parts)}" if parts else ""


def _signature(logs: Path) -> tuple[tuple[str, int, int], ...]:
    if not logs.exists():
        return ()
    return tuple(sorted((p.name, (st := p.stat()).st_size, st.st_mtime_ns) for p in logs.iterdir()))


def _newest_log(signature: tuple[tuple[str, int, int], ...]) -> int | None:
    return max((mtime for name, _, mtime in signature if name.endswith(".log")), default=None)


def watch(platform: str, design: str, tag: str, logs: Path, reports: Path, idle_timeout: int,
          exit_on_likely: bool, *, sleep, monotonic, wall, out) -> int:
    out(f"WATCHING {logs} (Ctrl-C stops watching, not the run)")
    seen: dict[str, int] = {}  # Stage.id -> mtime of the log already reported
    signature = run = None
    held = None  # mtime of the newest log at attach, while nothing newer has been written
    previous = (None, None, None)
    first, dirty, waiting, warned = True, True, False, False
    changed_at = monotonic()
    while True:
        try:
            now = _signature(logs)
            newest = _newest_log(now)
            if signature is None and newest is not None and wall() - newest / 1e9 > _OLD_SECONDS:
                held = newest
                out(f"NOTE: no output for {wall() - newest / 1e9:.0f} s; not judging these files until "
                    f"something new is written (use diagnose for them)")
            elif held is not None and newest is not None and newest > held:
                held = None
            if now != signature:
                signature, changed_at, dirty = now, monotonic(), True
            if dirty and held is None:
                run = current(ingest(platform, design, tag, logs, reports)) if signature else None
                if run is None or not run.stages:
                    if not waiting:
                        out(f"WAITING for {logs}")
                        waiting = True
                    seen.clear()
                    previous, warned, dirty = (None, None, None), False, False
                else:
                    done_at = {s.id: s.log.stat().st_mtime_ns for s in ended(run)}
                    # a reported step that was rewritten or removed means a new run
                    if gone := [sid for sid, mtime in seen.items() if done_at.get(sid) != mtime]:
                        for sid in gone:
                            del seen[sid]
                        previous, warned = (None, None, None), False
                    new = [(s, mtime) for s in ended(run)
                           if seen.get(s.id) != (mtime := s.log.stat().st_mtime_ns)]
                    seen.update((s.id, mtime) for s, mtime in new)
                    if first and new:
                        last = new[-1][0].id
                        out(f"ALREADY DONE: {len(new)} steps, up to {last}{_numbers(run, last)}")
                    else:
                        for s, _ in new:
                            out(f"{s.id}{_numbers(run, s.id)}")
                    found = (failure(run), finished(run) or None, None if warned else likely(run))
                    failed, done, miss = (x if x == y else None for x, y in zip(found, previous))
                    previous = found
                    dx = first_failure(run)
                    unsettled = dx.cut is not None and dx.cut.kind == "no_table"
                    dirty = any(found) or unsettled
                    if failed:
                        out(f"FAILED at {failed[0]}: {failed[1]}")
                        if any(f.severity == Severity.ERROR for f in run.findings):
                            for line in report.summarize(run, dx).messages:
                                out(line)
                        out("The run was not stopped by this tool.")
                        return 1
                    if done:
                        summary = report.summarize(run, dx)
                        if summary.exit_code or _merged(run):
                            for line in [*summary.head, *summary.notes]:
                                out(line)
                            return summary.exit_code
                        if monotonic() - changed_at >= SETTLE_SECONDS:
                            out(_NOT_CONFIRMED)
                            return 3
                    if miss:
                        stage, ws, period = miss
                        out(f"LIKELY TO FAIL: setup misses by {-ws / period * 100:.0f}% of the {period:g} "
                            f"clock period at {stage}. The largest later gain seen in stored runs was about "
                            f"{_LARGEST_GAIN * 100:.0f}%.")
                        warned = True
                        if exit_on_likely:
                            return 4
                    if unsettled and monotonic() - changed_at >= SETTLE_SECONDS:
                        for line in cut_lines(dx.cut):
                            out(line)
                        return 3
                first = False
        except FileNotFoundError:
            dirty = True  # a log was renamed or removed while it was read
        except OSError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        if monotonic() - changed_at >= idle_timeout:
            out(f"NO NEW OUTPUT for {idle_timeout} s" + (": nothing new was written" if held is not None else ""))
            if run is not None and run.stages:
                summary = report.summarize(run, first_failure(run))
                unmerged = summary.exit_code == 0 and finished(run) and not _merged(run)
                for line in [_NOT_CONFIRMED] if unmerged else [*summary.head, *summary.notes]:
                    out(line)
            return 3
        sleep(POLL_SECONDS)
