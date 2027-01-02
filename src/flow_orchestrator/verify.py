"""Judge a re-run against the original run. Pure comparison of two ingested Runs."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from .diagnosis import (ANTENNA_COUNT, DRC_COUNT, first_failure, format_hold, routing_counts, unmeasured_routing,
                        unwritten_layout, why_unverified)
from .fixes import Change, TimingChange
from .ingest import LATE_SDCS, SYNTH_FILES
from .model import FINAL_STAGE, Finding, Observation, Run, Severity
from .sdcperiod import CONTAINER_PATH

_SLACK = "timing__setup__ws"
_HOLD_SLACK = "timing__hold__ws"
REL_TOL = 1e-6
_ALLOWED_AS = {"GRT-0116": "GRT-0115"}  # the same failure, logged as a warning when allowed
_GONE = "ORIGINAL ERROR GONE; A DIFFERENT FAILURE REMAINS"
_IO_DELAYS = ("set_input_delay", "set_output_delay")
_AREA = "design__instance__area"
_REPEATED_EVERY_STAGE = (_SLACK, "timing__setup__tns", _HOLD_SLACK, _AREA, "design__io")
_REPRODUCED = "a control run without the change reproduced the original"
NO_BEST = "no BEST: the control run did not reproduce the original"
NO_BEST_INPUTS = "no BEST: the design files were not shown to stay unchanged"
_REPORTED = (
    ("setup WS", FINAL_STAGE, _SLACK),
    ("setup TNS", FINAL_STAGE, "timing__setup__tns"),
    ("hold WS", FINAL_STAGE, _HOLD_SLACK),
    ("area", FINAL_STAGE, _AREA),
    ("routed DRC", "5_2_route", DRC_COUNT),
    ("antenna nets", "5_2_route", ANTENNA_COUNT),
)
MIN_GAIN = 0.05  # share of the original setup miss
MAX_TNS_GROWTH = 0.05
MAX_AREA_GROWTH = 0.05


@dataclass(frozen=True)
class Verdict:
    # "fixed", "still_fails", "not_fixed", "inconclusive", "improved", "not_improved", "worse_elsewhere",
    # "slower_met", "slower_missed", "slower_fails"
    kind: str
    headline: str
    notes: tuple[str, ...] = ()
    synth_differs: bool = False  # before any timing change acts, so another re-run would differ too


@dataclass(frozen=True)
class Control:
    """A re-run made without the change."""
    run: Run
    status: int | None
    timed_out: bool


MET_UNCOMPARED = "INCONCLUSIVE: setup timing is met, but routing results cannot be compared"


def _inconclusive(why: str, *notes: str) -> Verdict:
    return Verdict("inconclusive", f"INCONCLUSIVE: {why}", notes)


def untrusted_inputs(why: str = "design files changed while fix was running, or could not be checked") -> Verdict:
    return _inconclusive(why)


def _cannot_show(target: Finding) -> str:
    return (f"the original run stopped at {target.stage}, so it cannot show whether this was there "
            f"before the change")


def _shown(run: Run, stage: str, suffix: str) -> str:
    value = run.metric(stage, suffix)
    return "-" if value is None else f"{value:g}"


def _hold_lost(run: Run) -> bool:
    # a design constrained only by set_max_delay has no hold paths at any stage
    return (run.metric(FINAL_STAGE, _HOLD_SLACK) is None
            and any(run.metric(s.id, _HOLD_SLACK) is not None for s in run.stages))


def _took_effect(change: Change, checks: list[Observation]) -> bool:
    if change.script:
        return bool(checks) and all(o.values[0] == change.rerun_script for o in checks)
    return bool(checks) and all(math.isclose(o.values[0], float(change.new)) for o in checks)


def _same_design(original: Run, change: Change, stage: str, rerun: Run) -> tuple[bool, list[str], list[str]]:
    """Whether anything could be compared, what differs, and notes on what could not."""
    compared, differs = _observation_differences(original, change.same_obs, rerun)
    notes: list[str] = []
    for suffix in change.same_design:
        a, b = original.recorded(stage, suffix), rerun.recorded(stage, suffix)
        if a is None or b is None:
            notes = ["same-design check not possible"]
        else:
            compared = True
            if not math.isclose(a, b, rel_tol=REL_TOL):
                was, now = (_shown(run, stage, suffix) for run in (original, rerun))
                differs.append(f"{suffix} at {stage} was {was} originally and {now} in the re-run")
    return compared, differs, notes


def _routing_cleared(original: Run, target: Finding, change: Change, rerun: Run) -> bool:
    """Whether a re-run of the same design with the change got through the failing stage."""
    checks = [o for o in rerun.observations if o.kind == change.check_kind]
    if not _took_effect(change, checks) or any(f.severity == Severity.ERROR for f in rerun.findings):
        return False
    compared, differs, notes = _same_design(original, change, checks[0].stage, rerun)
    return (compared and not differs and not notes
            and any(s.id == target.stage and s.log_end == "done" for s in rerun.stages))


def _allowed_failure(target: Finding, rerun: Run) -> Finding | None:
    return next((f for f in rerun.findings if f.code == _ALLOWED_AS.get(target.code)), None)


def same_error_again(target: Finding, verdict: Verdict, rerun: Run) -> bool:
    return verdict.kind == "not_fixed" and (_allowed_failure(target, rerun) is not None or any(
        f.code == target.code and f.severity == Severity.ERROR for f in rerun.findings))


def judge(original: Run, target: Finding, change: Change, rerun: Run, status: int | None,
          timed_out: bool) -> Verdict:
    allowed = _allowed_failure(target, rerun)
    if timed_out:
        if allowed:
            return _inconclusive(f"the re-run timed out; global routing finished with overflow ({allowed.code} at "
                                 f"{allowed.stage}), so the congestion was not cleared")
        if change.script and _routing_cleared(original, target, change, rerun):
            return _inconclusive(f"the re-run timed out, but global routing finished without {target.code}; "
                                 f"the rest is unknown")
        return _inconclusive("the re-run timed out")
    if not any(s.log for s in rerun.stages):
        return _inconclusive("the re-run wrote no stage logs; see make.out")

    order = {s.id: s.order for s in rerun.stages}
    errors = sorted((f for f in rerun.findings if f.severity == Severity.ERROR),
                    key=lambda f: order[f.stage])

    checks = [o for o in rerun.observations if o.kind == change.check_kind]
    if not _took_effect(change, checks):
        notes = (f"the re-run logged an error at {errors[0].stage}",) if errors else ()
        return _inconclusive(f"the change to {change.variable} did not take effect", *notes)

    compared, differs, notes = _same_design(original, change, checks[0].stage, rerun)
    if differs:
        return _inconclusive("not the same design or constraints as the original run, "
                             "probably a missing VAR=value", *differs)

    same = next((f for f in errors if f.code == target.code), None)
    if same is not None:
        return Verdict("not_fixed", f"NOT FIXED: {target.code} is still logged at {same.stage}", tuple(notes))
    if allowed:
        also = [f"the re-run also logged [ERROR {e.code}] at {e.stage}" for e in errors[:1]]
        return Verdict("not_fixed", f"NOT FIXED: the congestion was not cleared: global routing finished with "
                                    f"overflow ({allowed.code} at {allowed.stage})", (*notes, *also))
    if errors:
        e = errors[0]
        failing = next(s.order for s in original.stages if s.id == target.stage)
        if order[e.stage] <= failing:
            return Verdict("not_fixed", f"NOT FIXED: stopped by a different error before getting past that "
                                        f"stage ([ERROR {e.code}] at {e.stage})", tuple(notes))
        return Verdict("still_fails", f"{_GONE}: [ERROR {e.code}] at {e.stage}",
                       (*notes, _cannot_show(target)))
    if status != 0:
        return _inconclusive(f"make exited with status {status} but no error was logged; see make.out", *notes)
    finish = [s.id for s in rerun.stages if s.phase == "finish"]
    if all(rerun.metric(s, _SLACK) is None for s in finish):
        if any(rerun.recorded(s, _SLACK) is not None for s in finish):
            return _inconclusive("the re-run has no constrained timing paths, so no setup slack was measured", *notes)
        return _inconclusive("no setup slack was recorded at any finish stage", *notes)

    dx = first_failure(rerun)
    also_routing = f"the re-run also fails routing: {dx.routing}"
    if dx.hold is not None and dx.onset is None:
        before = original.metric(dx.first_failure, _HOLD_SLACK)
        if before is not None and before < 0:
            note = (f"the original run already had negative hold slack at {dx.first_failure} "
                    f"({format_hold(before)}), so this was there before the change")
        else:
            note = _cannot_show(target)
        if dx.routing is not None:
            notes.append(also_routing)
        return Verdict("still_fails", f"{_GONE}: hold timing at {dx.first_failure}: {dx.reason}",
                       (*notes, note))
    if dx.routing is not None and dx.onset is None:
        return Verdict("still_fails", f"{_GONE}: {dx.routing}", (*notes, _cannot_show(target)))
    if dx.first_failure is not None:
        if dx.hold is not None:
            notes.append(f"the re-run also fails hold: {dx.hold}")
        if dx.routing is not None:
            notes.append(also_routing)
        before = original.metric(dx.onset, _SLACK)
        if before is not None and before < 0:
            note = (f"the original run already had negative setup slack at {dx.onset} ({before:.3f}), "
                    f"so this was there before the change")
        else:
            note = _cannot_show(target)
        return Verdict("still_fails", f"{_GONE}: setup timing at {dx.first_failure}: {dx.reason}",
                       (*notes, note))
    if not compared:
        return _inconclusive("nothing shows that this is the same design as the original run", *notes)
    if (rerun.metric(FINAL_STAGE, _SLACK) is None or rerun.recorded(FINAL_STAGE, _HOLD_SLACK) is None
            or _hold_lost(rerun)):
        return _inconclusive(f"setup and hold slack were not both measured at {FINAL_STAGE}", *notes)
    if dx.cut:
        return _inconclusive(f"a step of the re-run did not finish or did not succeed: {dx.cut.stage}", *notes)
    if unwritten := unwritten_layout(rerun):
        return _inconclusive(f"the re-run is not verified: {unwritten}", *notes)
    if unmeasured := unmeasured_routing(rerun):
        return _inconclusive(f"the re-run is not verified: {unmeasured}", *notes)
    return Verdict("fixed", f"FIXED: {target.code} is gone and no error, setup, hold, routing DRC or antenna "
                            f"failure was found", tuple(notes))


def _missing_synth_files(run: Run) -> list[str]:
    return [name for name in SYNTH_FILES if name not in run.synth]


def missing_synth(run: Run) -> list[str]:
    late = [] if any(name in run.synth for name in LATE_SDCS) else [LATE_SDCS[0]]
    return _missing_synth_files(run) + late


def _differing(original: Run, rerun: Run, names: tuple[str, ...]) -> list[str]:
    return [name for name in names
            if name in original.synth and name in rerun.synth and original.synth[name] != rerun.synth[name]]


def final_sdc(original: Run, rerun: Run) -> str | None:
    return next((name for name in LATE_SDCS if name in original.synth and name in rerun.synth), None)


def _worse(suffix: str, a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return False
    if suffix == _HOLD_SLACK:
        return b < 0 and b < a
    if suffix in (DRC_COUNT, ANTENNA_COUNT):
        return b > a
    return suffix == _AREA and b > a * (1 + MAX_AREA_GROWTH)


def _value(suffix: str, value: float | None) -> str:
    if value is None:
        return "-"
    if suffix in (DRC_COUNT, ANTENNA_COUNT):
        return f"{value:.0f}"
    return f"{value:.1f}" if suffix == _AREA else format_hold(value)


def _reported(run: Run, stage: str, suffix: str) -> float | None:
    if suffix not in (DRC_COUNT, ANTENNA_COUNT):
        return run.metric(stage, suffix)
    count = routing_counts(run)[suffix]
    return None if count is None else count[1]


def _metric_lines(original: Run, rerun: Run) -> list[str]:
    out = []
    for label, stage, suffix in _REPORTED:
        a, b = (_reported(run, stage, suffix) for run in (original, rerun))
        line = f"{label}: {_value(suffix, a)} -> {_value(suffix, b)}"
        if suffix == _AREA and a and b is not None:
            line += f" ({(b / a - 1) * 100:+.1f}%)"
        if _worse(suffix, a, b):
            line += " WORSE"
        out.append(line)
    return out


def _worse_elsewhere(original: Run, rerun: Run) -> list[str]:
    out = []
    for label, stage, suffix in _REPORTED:
        a, b = (_reported(run, stage, suffix) for run in (original, rerun))
        if suffix in (_HOLD_SLACK, DRC_COUNT, ANTENNA_COUNT) and _worse(suffix, a, b):
            out.append(f"{label} {_value(suffix, a)} -> {_value(suffix, b)}")
    return out


def _unmeasured_routing(original: Run, rerun: Run) -> list[str]:
    return [f"{label} was not measured at {stage} in {where}"
            for label, stage, suffix in _REPORTED if suffix in (DRC_COUNT, ANTENNA_COUNT)
            for run, where in ((original, "the original run"), (rerun, "the re-run"))
            if _reported(run, stage, suffix) is None]


def observed_values(run: Run, kind: str) -> list:
    return sorted({o.values[0] for o in run.observations if o.kind == kind})


def _observation_differences(original: Run, kinds: tuple[str, ...], rerun: Run) -> tuple[bool, list[str]]:
    compared, differs = False, []
    for kind in kinds:
        a, b = (observed_values(run, kind) for run in (original, rerun))
        if not a and not b:
            continue
        compared = True
        if len(a) != len(b) or not all(math.isclose(x, y, rel_tol=REL_TOL) for x, y in zip(a, b)):
            was, now = (", ".join(f"{x:g}" for x in values) or "not logged" for values in (a, b))
            differs.append(f"{kind} was {was} originally and {now} in the re-run")
    return compared, differs


def _design_differences(original: Run, change: TimingChange, rerun: Run) -> tuple[bool, list[str]]:
    """Whether any logged line or metric could be compared, and what differs."""
    compared, differs = _observation_differences(original, change.same_obs, rerun)
    for stage, suffix in change.same_metrics:
        a, b = original.recorded(stage, suffix), rerun.recorded(stage, suffix)
        if a is None and b is None:
            continue
        compared = True
        if a is None or b is None or not math.isclose(a, b, rel_tol=REL_TOL):
            was, now = (_shown(run, stage, suffix) for run in (original, rerun))
            differs.append(f"{suffix} at {stage} was {was} originally and {now} in the re-run")
    final = final_sdc(original, rerun)
    differs += [f"{name} differs between the original run and the re-run"
                for name in _differing(original, rerun, (*SYNTH_FILES, *([final] if final else [])))]
    return compared, differs


def best_try(tried: list[tuple[TimingChange, Verdict, Run]]) -> tuple[TimingChange, Verdict, Run] | None:
    """The try that helped most, if any clearly did."""
    best = None
    for item in tried:
        _, verdict, rerun = item
        if verdict.kind in ("fixed", "improved"):
            rank = (verdict.kind == "fixed", rerun.metric(FINAL_STAGE, _SLACK))
            if best is None or rank > best[0]:
                best = rank, item
    return best[1] if best else None


def best_line(tried: list[tuple[TimingChange, Verdict, Run]]) -> str:
    if best := best_try(tried):
        change, verdict, _ = best
        return f"BEST: {change.variable} -> {change.new}: {verdict.headline}"
    drawbacks = [f"{change.variable} -> {change.new}: {verdict.headline}"
                 for change, verdict, _ in tried if verdict.kind == "worse_elsewhere"]
    if drawbacks:
        return f"BEST: no change without a drawback; {'; '.join(drawbacks)}"
    return "BEST: none of the changes clearly helped"


def judged_not_fixed(verdict: Verdict) -> bool:
    return verdict.kind not in ("fixed", "inconclusive")


def best_utilization(tried: list[tuple[Change, Verdict, Run]]) -> str | None:
    """The highest utilization that is FIXED; unlike best_try, slack does not rank it."""
    fixed = sorted((item for item in tried if item[1].kind == "fixed"), key=lambda item: float(item[0].new))
    if not fixed:
        return None
    change, _, rerun = fixed[-1]
    line = f"BEST: {change.variable} -> {change.new}: "
    if len(fixed) == 1:
        return f"{line}the only one tried that is FIXED"
    runs = (fixed[0][2], rerun)
    numbers = []
    areas = [observed_values(run, "IFP-0102") for run in runs]
    if all(areas):
        numbers.append(f"core area {areas[0][-1]:.0f} -> {areas[1][-1]:.0f} um^2")
    for label, suffix in (("setup WS", _SLACK), ("hold WS", _HOLD_SLACK)):
        a, b = (run.metric(FINAL_STAGE, suffix) for run in runs)
        if a is not None and b is not None:
            numbers.append(f"{label} {format_hold(a)} -> {format_hold(b)}")
    shown = f" ({', '.join(numbers)})" if numbers else ""
    return f"{line}the highest tried that is FIXED{shown}"


def _not_reproduced(*differs: str) -> Verdict:
    return Verdict("inconclusive", "INCONCLUSIVE: the control run, made without the change, did not reproduce the "
                                   "original run",
                   (*differs, "the cause is a missing setting, a different file, or a flow that does not repeat exactly",
                    "earlier verdicts in this fix run used a partial check and may be affected too"),
                   synth_differs=True)


def _metric_differences(original: Run, control: Run) -> list[str]:
    out = []
    stages = {s.id: s.order for run in (original, control) for s in run.stages}
    for stage in sorted(stages, key=stages.get):
        for suffix in _REPEATED_EVERY_STAGE:
            a, b = original.recorded(stage, suffix), control.recorded(stage, suffix)
            if a is None and b is None:
                continue
            if a is None or b is None or not math.isclose(a, b, rel_tol=REL_TOL):
                was, now = (_shown(run, stage, suffix) for run in (original, control))
                out.append(f"{suffix} at {stage} was {was} originally and {now} in the control run")
    for label, suffix in (("routed DRC", DRC_COUNT), ("antenna nets", ANTENNA_COUNT)):
        a, b = (_reported(run, "5_2_route", suffix) for run in (original, control))
        if a != b:
            out.append(f"{label} was {_value(suffix, a)} originally and {_value(suffix, b)} in the control run")
    return out


def judge_control(original: Run, control: Control) -> Verdict | None:
    """None if the control run reproduced the original, else why nothing can be judged against it."""
    rerun = control.run
    if control.timed_out:
        return _inconclusive("the control run timed out")
    if not any(s.log for s in rerun.stages):
        return _inconclusive("the control run wrote no stage logs; see make.out")
    was, now = (observed_values(run, "openroad_version") for run in (original, rerun))
    if was and now and was != now:
        return _inconclusive("the control run used a different OpenROAD version",
                             f"{', '.join(was)} originally and {', '.join(now)} in the control run")
    final = final_sdc(original, rerun)
    if files := _differing(original, rerun, (*SYNTH_FILES, *([final] if final else []))):
        return _not_reproduced(*(f"{name} differs between the original run and the control run" for name in files))
    order = {s.id: s.order for s in rerun.stages}
    errors = sorted((f for f in rerun.findings if f.severity == Severity.ERROR), key=lambda f: order[f.stage])
    if errors:
        return _inconclusive(f"the control run stopped with [ERROR {errors[0].code}] at {errors[0].stage}")
    if control.status != 0:
        return _inconclusive(f"the control run's make exited with status {control.status} but no error was logged; "
                             f"see make.out")
    if cut := first_failure(rerun).cut:
        return _inconclusive(f"a step of the control run did not finish or did not succeed: {cut.stage}")
    if unverified := why_unverified(rerun):
        return _inconclusive(f"the control run is not verified: {unverified}")
    if unwritten := unwritten_layout(rerun):
        return _inconclusive(f"the control run is not verified: {unwritten}")
    missing = [f"{name} is missing from the results of {where}"
               for run, where in ((original, "the original run"), (rerun, "the control run"))
               for name in missing_synth(run)]
    if not missing and final is None:
        missing = ["no SDC written after synthesis is in the results of both runs"]
    if missing:
        return _inconclusive("the control run cannot be compared with the original run", *missing)
    if differs := _metric_differences(original, rerun):
        return _not_reproduced(*differs)
    return None


def judge_timing(original: Run, change: TimingChange, rerun: Run, status: int | None,
                 timed_out: bool, control: Control | None = None) -> Verdict:
    if change.keeps_netlist:
        return _judge_change(original, change, rerun, status, timed_out)
    if control is None:
        return _inconclusive("no control run shows that the original can be reproduced")
    if failed := judge_control(original, control):
        return failed
    verdict = _judge_change(original, change, rerun, status, timed_out, control.run)
    return replace(verdict, notes=(*verdict.notes, _REPRODUCED))


def _unusable(rerun: Run, status: int | None) -> Verdict | None:
    """Why a run that logged no error still cannot be judged."""
    if status != 0:
        return _inconclusive(f"make exited with status {status} but no error was logged; see make.out")
    if cut := first_failure(rerun).cut:
        return _inconclusive(f"a step of the re-run did not finish or did not succeed: {cut.stage}")
    if unverified := why_unverified(rerun):
        return _inconclusive(f"the re-run is not verified: {unverified}")
    if unwritten := unwritten_layout(rerun):
        return _inconclusive(f"the re-run is not verified: {unwritten}")
    if rerun.metric(FINAL_STAGE, _SLACK) is None:
        return _inconclusive(f"no setup slack was measured at {FINAL_STAGE}")
    if rerun.recorded(FINAL_STAGE, _HOLD_SLACK) is None or _hold_lost(rerun):
        return _inconclusive(f"setup and hold slack were not both measured at {FINAL_STAGE}")
    return None


def _not_at_period(baseline: Run, change: TimingChange | None, clock: str, asked: float, period: float,
                   rerun: Run, stopped: bool) -> tuple[str, ...]:
    """Why the run is not shown to be the same design at the new period; empty if it is."""
    if observed_values(rerun, "sdc_source") != [CONTAINER_PATH]:
        return ("the run did not log that it read the copy of the SDC",)
    was, now = (observed_values(run, "openroad_version") for run in (baseline, rerun))
    if was and now and was != now:
        return ("the runs used different OpenROAD versions",
                f"{', '.join(was)} before and {', '.join(now)} at the slower clock")
    was, now = (observed_values(run, "rtlil_sha1") for run in (baseline, rerun))
    if not was or not now:
        return ("the RTLIL sha1 of 1_1_yosys_canonicalize was not logged in both runs",)
    if was != now:
        return ("the RTLIL sha1 of 1_1_yosys_canonicalize differs, so synthesis did not read the same design",)
    if change:
        stage, kind, value = change.effect
        seen = [o for o in rerun.observations if o.stage == stage and o.kind == kind]
        if not seen or (value is not None and any(o.values[0] != value for o in seen)):
            return (f"the change to {change.variable} did not take effect",)
    if SYNTH_FILES[0] not in rerun.sdcs:
        return (f"{SYNTH_FILES[0]} is missing from the results of the run",)
    for name, sdc in rerun.sdcs.items():
        if not (sdc.clocks_known and sdc.clock and sdc.clock[0] == clock
                and math.isclose(sdc.clock[1], period, rel_tol=REL_TOL)):
            return (f"{name} does not show {clock} at the new period",)
    if not stopped and not any(name in rerun.sdcs for name in LATE_SDCS):
        return ("no SDC written after synthesis is in the results of the run",)
    logged, new = (observed_values(run, "clock_period") for run in (baseline, rerun))
    if (logged and all(math.isclose(x, asked, rel_tol=REL_TOL) for x in logged)
            and not (new and all(math.isclose(x, period, rel_tol=REL_TOL) for x in new))):
        return ("the run did not log the new clock period",)
    return ()


def _constraint_notes(baseline: Run, rerun: Run) -> list[str]:
    before, after = (run.sdcs.get(SYNTH_FILES[0]) for run in (baseline, rerun))
    if before is None or after is None:
        return []
    delays = [{c for c in sdc.commands if c.split()[0] in _IO_DELAYS} for sdc in (before, after)]
    if not any(delays):
        out = ["I/O delays are not set"]
    elif delays[0] == delays[1]:
        out = ["I/O delays stayed fixed"]
    else:
        out = ["I/O delays changed with the period"]
    others = {c.split()[0] for c in before.commands ^ after.commands} - {"create_clock", *_IO_DELAYS}
    if others:
        out.append(f"also changed with the period: {', '.join(sorted(others))}")
    return out


def judge_slower_clock(original: Run, baseline: Run, change: TimingChange | None, clock: str, asked: float,
                       period: str, unit: str | None, rerun: Run, status: int | None,
                       timed_out: bool) -> Verdict:
    """Judge the run made at a slower clock than asked; baseline is a run of the same design at the asked one."""
    if timed_out:
        return _inconclusive("the slower-clock run timed out")
    if not any(s.log for s in rerun.stages):
        return _inconclusive("the slower-clock run wrote no stage logs; see make.out")
    order = {s.id: s.order for s in rerun.stages}
    errors = sorted((f for f in rerun.findings if f.severity == Severity.ERROR), key=lambda f: order[f.stage])
    stopped = f"the run stopped with [ERROR {errors[0].code}] at {errors[0].stage}" if errors else None
    if why := _not_at_period(baseline, change, clock, asked, float(period), rerun, bool(errors)):
        return _inconclusive(*why, *([stopped] if stopped else []))

    at = f"{period} {unit}" if unit else period
    notes = (f"clock period: {asked:g} -> {period}", *_metric_lines(original, rerun),
             *_constraint_notes(baseline, rerun))
    if stopped:
        return Verdict("slower_fails", f"NOT SHOWN TO MEET A SLOWER CLOCK: {stopped}", notes)
    if unusable := _unusable(rerun, status):
        return unusable
    dx = first_failure(rerun)
    ws = rerun.metric(FINAL_STAGE, _SLACK)
    also = [text for text in (f"hold: {dx.hold}" if dx.hold else None, dx.routing) if text]
    if ws < 0:
        failing = f", and it also fails {'; '.join(also)}" if also else ""
        return Verdict("slower_missed", f"STILL MISSES SETUP AT A SLOWER CLOCK: WS {format_hold(ws)} at {at}, "
                                        f"{asked:g} asked{failing}", notes)
    if also:
        return Verdict("slower_fails", f"SETUP MET AT A SLOWER CLOCK, BUT STILL FAILS: {'; '.join(also)}", notes)
    if unmeasured := _unmeasured_routing(original, rerun):
        return Verdict("inconclusive", MET_UNCOMPARED, (*unmeasured, *notes))
    return Verdict("slower_met", f"MEETS A SLOWER CLOCK, NOT THE ONE ASKED: setup timing is met at {at}, "
                                 f"{asked:g} asked (WS {format_hold(ws)})", notes)


def _judge_change(original: Run, change: TimingChange, rerun: Run, status: int | None,
                  timed_out: bool, control: Run | None = None) -> Verdict:
    if timed_out:
        return _inconclusive("the re-run timed out")
    if not any(s.log for s in rerun.stages):
        return _inconclusive("the re-run wrote no stage logs; see make.out")

    order = {s.id: s.order for s in rerun.stages}
    errors = sorted((f for f in rerun.findings if f.severity == Severity.ERROR),
                    key=lambda f: order[f.stage])
    stage, kind, value = change.effect
    seen = [o for o in rerun.observations if o.stage == stage and o.kind == kind]
    if not seen or (value is not None and any(o.values[0] != value for o in seen)):
        notes = (f"the re-run logged an error at {errors[0].stage}",) if errors else ()
        return _inconclusive(f"the change to {change.variable} did not take effect", *notes)
    was, now = (observed_values(run, "openroad_version") for run in (original, rerun))
    if was and now and was != now:
        return _inconclusive("the two runs used different OpenROAD versions",
                             f"{', '.join(was)} originally and {', '.join(now)} in the re-run")
    if control is not None:
        # the same command and paths as the control run, so only the design can change this hash
        was, now = (observed_values(run, "rtlil_sha1") for run in (control, rerun))
        if not was or not now:
            return _inconclusive("the RTLIL sha1 of 1_1_yosys_canonicalize was not logged in both the control run "
                                 "and the re-run")
        if was != now:
            return _inconclusive("the RTLIL sha1 of 1_1_yosys_canonicalize differs between the control run and "
                                 "the re-run", "synthesis did not read the same design in both runs")
    # a re-run that stopped with an error may not have got as far as writing a later SDC
    needed = _missing_synth_files if errors else missing_synth
    missing = [f"{name} is missing from the results of {where}"
               for names, where in ((missing_synth(original), "the original run"), (needed(rerun), "the re-run"))
               for name in names]
    if not missing and not errors and final_sdc(original, rerun) is None:
        missing = ["no SDC written after synthesis is in the results of both runs"]
    if missing:
        return _inconclusive("the constraints and netlist of the two runs cannot be compared", *missing)
    compared, differs = _design_differences(original, change, rerun)
    if not change.keeps_netlist:
        constraints = ("1_synth.sdc", *filter(None, [final_sdc(original, rerun)]))
        if changed := _differing(original, rerun, constraints):
            return _inconclusive(f"the change also changed the constraints: {' and '.join(changed)}",
                                 "this change can rename cells, so an SDC that names cells differs too")
    elif synth := _differing(original, rerun, SYNTH_FILES):
        return Verdict("inconclusive", f"INCONCLUSIVE: not the same design or constraints as the original run: "
                                       f"{' and '.join(synth)} differ{'s' if len(synth) == 1 else ''}",
                       tuple(differs), synth_differs=True)
    if change.keeps_netlist and differs:
        return _inconclusive("not the same design or constraints as the original run, "
                             "probably a missing VAR=value", *differs)
    if change.keeps_netlist and not compared:
        return _inconclusive("nothing shows that this is the same design as the original run")

    if errors:
        e = errors[0]
        return Verdict("not_fixed", f"NOT FIXED: the re-run stopped with [ERROR {e.code}] at {e.stage}")

    if unusable := _unusable(rerun, status):
        return unusable
    dx = first_failure(rerun)
    new = rerun.metric(FINAL_STAGE, _SLACK)

    notes = tuple(_metric_lines(original, rerun))
    old = original.metric(FINAL_STAGE, _SLACK)
    slacks = f"WS {format_hold(old)} -> {format_hold(new)}"
    worse = _worse_elsewhere(original, rerun)
    if new >= 0 and dx.hold is None:
        if worse:
            return Verdict("worse_elsewhere", f"TIMING MET, BUT WORSE ELSEWHERE: {', '.join(worse)}", notes)
        if dx.routing:
            return Verdict("improved", f"IMPROVED, STILL FAILS: setup timing is met ({slacks}), but {dx.routing}",
                           notes)
        if unmeasured := _unmeasured_routing(original, rerun):
            return Verdict("inconclusive", MET_UNCOMPARED, (*unmeasured, *notes))
        return Verdict("fixed", f"FIXED: setup timing is met ({slacks})", notes)
    also_routing = f", and it also fails routing: {dx.routing}" if dx.routing else ""
    gain = new - old
    old_tns, new_tns = (run.metric(FINAL_STAGE, "timing__setup__tns") for run in (original, rerun))
    if not (gain >= MIN_GAIN * -old and old_tns is not None and new_tns is not None
            and new_tns >= old_tns - MAX_TNS_GROWTH * abs(old_tns)):
        return Verdict("not_improved", f"NO CLEAR IMPROVEMENT{also_routing}", notes)
    measured = f"setup {slacks} ({gain:+.3f}, {gain / -old * 100:.1f}% of the miss)"
    if worse:
        return Verdict("worse_elsewhere", f"SETUP BETTER, BUT WORSE ELSEWHERE: {', '.join(worse)}; {measured}",
                       notes)
    return Verdict("improved", f"IMPROVED, STILL FAILS: {measured}{also_routing}", notes)
