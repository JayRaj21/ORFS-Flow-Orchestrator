"""Deterministic diagnosis: where does this run first go wrong?

No LLM here. The later LLM layer receives this result and the Findings, so its
explanations are anchored to evidence this module already located.
"""

from __future__ import annotations

import signal
from dataclasses import dataclass, field, replace

from . import catalog
from .ingest import ANTENNA_REPORT, DRC_REPORT, has_finished_log, run_by_synth_sh, writes_table
from .model import FINAL_STAGE, PHASES, Finding, Observation, Run, Severity, Stage, run_order

MATERIAL_RATIO = 2.0
MATERIAL_PERIOD_GROWTH = 0.01
_SETUP = "timing__setup__ws"
_HOLD = "timing__hold__ws"
DRC_COUNT = "route__drc_errors"
ANTENNA_COUNT = "antenna__violating__nets"
ANTENNA_PINS = "antenna__violating__pins"
ROUTE_STAGE = "5_2_route"
_ROUTE_PREFIX = "detailedroute__"
_MERGE_STAGE = "6_1_merge"
NO_LAYOUT = f"{_MERGE_STAGE} has a log, but the results hold no complete merged layout from this run"
_FIRST_HOLD_PHASE = 4  # hold is only repaired at CTS, so earlier negative hold is expected
_MODULES_SHOWN = 3


@dataclass(frozen=True)
class CutOff:
    stage: str  # Stage.id
    kind: str  # Stage.log_end: "tmp", "no_footer" or "no_table"
    only_tmp: bool
    stale_later: bool  # logs exist that may be left from an earlier run


@dataclass
class Diagnosis:
    first_failure: str | None  # Stage.id, or None if the run looks clean
    reason: str
    evidence: list[Finding] = field(default_factory=list)
    onset: str | None = None  # setup failures only: Stage.id where slack turned negative for good
    hold: str | None = None  # why hold fails, whether or not setup also does
    routing: str | None = None  # why routing fails, whether or not timing also does
    cut: CutOff | None = None
    unverified: str | None = None  # why a run without a failure still cannot be called OK


def _worsened(run: Run, ws: list[tuple[str, float]], i: int) -> int | None:
    """Index in ws of the largest material worsening after the onset i, or None."""
    best, best_drop = None, 0.0
    for k in range(i + 1, len(ws)):
        (prev, prev_v), (stage, v) = ws[k - 1], ws[k]
        if v > MATERIAL_RATIO * prev_v:
            continue
        prev_fmax = run.metric(prev, "timing__fmax")
        fmax = run.metric(stage, "timing__fmax")
        if prev_fmax is None or fmax is None or prev_fmax <= 0 or fmax <= 0:
            continue
        if prev_fmax / fmax - 1 < MATERIAL_PERIOD_GROWTH:
            continue
        if any(later >= prev_v for _, later in ws[k + 1:]):
            continue
        if prev_v - v > best_drop:
            best, best_drop = k, prev_v - v
    return best


def _timing_findings(run: Run, stage: str) -> list[Finding]:
    return [f for f in run.findings
            if f.stage == stage
            and (e := catalog.lookup(f.code, f.severity)) is not None
            and e.category == "timing"]


def _unfinished_stages(run: Run) -> list[Stage]:
    judged = [s for s in run.stages if s.log_end is not None]
    any_footer = any(s.log_end in ("no_table", "done") for s in judged)
    has_table = {run_by_synth_sh(s.id) for s in judged if s.log_end == "done" and writes_table(s.id)}

    def unfinished(s: Stage) -> bool:
        if s.log_end == "tmp":
            return True
        if s.log_end == "no_footer":
            return any_footer or len(judged) < 2
        return s.log_end == "no_table" and run_by_synth_sh(s.id) in has_table

    return list(filter(unfinished, judged))


def cut_off(run: Run, before: Stage | None = None) -> CutOff | None:
    candidates = [s for s in _unfinished_stages(run) if before is None or run_order(s) < run_order(before)]
    stage = next((s for s in candidates if s.log_end == "tmp"), candidates[0] if candidates else None)
    if stage is None:
        return None
    return CutOff(stage.id, stage.log_end, not has_finished_log(stage),
                  any(s.order[0] > stage.order[0] for s in run.stages))


def cut_lines(cut: CutOff) -> list[str]:
    s = cut.stage
    guess = "  (inferred) The step is still running, or it was killed (for example a timeout or out of memory)"
    if cut.kind == "tmp":
        only = "only " if cut.only_tmp else ""
        out = [f"INCOMPLETE: {s} did not finish: {only}{s}.tmp.log exists, which ORFS renames when the step ends",
               guess]
    elif cut.kind == "no_footer":
        out = [f'INCOMPLETE: {s} did not finish: {s}.log has no "Elapsed time" line, '
               f"which ORFS writes when the step ends", guess]
    else:
        out = [f"INCOMPLETE: {s} did not succeed: {s}.log has no result table, "
               f"which ORFS adds after a successful step",
               "  (inferred) The step was killed, interrupted, or stopped with an error this tool does not recognise"]
    if cut.stale_later:
        out.append("  (inferred) Later logs exist and may be from an earlier run")
    return out


def why_unverified(run: Run) -> str | None:
    if not any(s.id == FINAL_STAGE for s in run.stages):
        return None
    present = {s.order[0] for s in run.stages}
    missing = [f"there are no logs for the {name} phase, although earlier and later phases have logs"
                for n, name in PHASES.items() if min(present) < n < max(present) and n not in present]
    if run.metric(FINAL_STAGE, _SETUP) is None:
        why = "" if run.recorded(FINAL_STAGE, _SETUP) is None else "there are no constrained timing paths, so "
        missing.append(f"{why}no setup slack was measured at {FINAL_STAGE}")
    if run.metric(FINAL_STAGE, _HOLD) is None and _hold_slacks(run):
        missing.append(f"no hold slack was measured at {FINAL_STAGE}, although earlier stages measured it")
    return "; ".join(missing) or None


def unwritten_layout(run: Run) -> str | None:
    if run.layout is False and any(s.id == _MERGE_STAGE for s in run.stages):
        return NO_LAYOUT
    return None


def ok_status(run: Run) -> str:
    """"OK" or "OK SO FAR", for a run with no failure."""
    return "OK" if {FINAL_STAGE, _MERGE_STAGE} <= {s.id for s in run.stages} else "OK SO FAR"


def ok_lines(run: Run, dx: Diagnosis) -> list[str]:
    status = ok_status(run)
    if status == "OK":
        unchecked = ["  merged layout not checked: the results have no final layout or database"]
        return [f"OK: {dx.reason}", *(unchecked if run.layout is None else [])]
    if any(s.id == FINAL_STAGE for s in run.stages):
        return [f"{status}: {dx.reason}",
                f"  there is no {_MERGE_STAGE} log: the GDS merge was not run, or the flow was stopped before it"]
    return [f"{status}: {dx.reason}",
            f"  the logs reach only the {run.stages[-1].phase} phase and there is no {FINAL_STAGE} log: "
            f"the flow was stopped there or interrupted between steps"]


def _last_before(run: Run, failure: Observation, kind: str) -> Observation | None:
    return next((o for o in reversed(run.observations)
                 if o.kind == kind and o.stage == failure.stage and o.line < failure.line), None)


def _abc9_step(run: Run, failure: Observation) -> Observation | None:
    return _last_before(run, failure, "abc9_step")


def _abc_module(run: Run, failure: Observation) -> str | None:
    """The module Yosys was mapping when ABC failed, if the log tells."""
    module = _last_before(run, failure, "yosys_module")
    step = _abc9_step(run, failure)
    if module and step and step.values[0].startswith(f"{module.values[0]}."):
        return module.values[1]
    return None


def abc_failure_lines(run: Run) -> list[str]:
    stages: dict[str, list[Observation]] = {}
    for o in run.observations:
        if o.kind == "abc_failed":
            stages.setdefault(o.stage, []).append(o)
    out = []
    for stage, failures in stages.items():
        codes = list(dict.fromkeys(int(o.values[0]) for o in failures))
        times = f" {len(failures)} times" if len(failures) > 1 else ""
        what = f"return code{'s' if len(codes) > 1 else ''} {', '.join(map(str, codes))}"
        first = f"{'first at ' if times else ''}{failures[0].source.name}:{failures[0].line}"
        out.append(f"NOTE: ABC failed{times} in {stage} with {what}, and Yosys only warned  ({first})")
        modules = list(dict.fromkeys(m for o in failures if (m := _abc_module(run, o))))
        if modules:
            more = len(modules) - _MODULES_SHOWN
            rest = f" and {more} more" if more > 0 else ""
            out.append(f"  while mapping: {', '.join(modules[:_MODULES_SHOWN])}{rest}")
        for code in codes:
            if code > 128 and code - 128 in set(signal.Signals):
                name = signal.Signals(code - 128).name
                out.append(f"  (inferred) {code} is 128 + {code - 128}: ABC was stopped by {name}")
        if any(int(o.values[0]) == 134 and _abc9_step(run, o) for o in failures):
            out += ["  seen once elsewhere (sky130hd ibex): code 134 came from ABC's self-check,",
                    "    after the result was written; this run was not checked"]
        out.append("  not judged: the log does not say whether this changed the netlist")
    return out


def format_hold(v: float) -> str:
    text = f"{v:.3f}"
    return f"{v:.3g}" if text == "-0.000" else text


def _hold_slacks(run: Run) -> list[tuple[Stage, float]]:
    return [(st, v) for st in run.stages if (v := run.metric(st.id, _HOLD)) is not None]


def _hold_failure(run: Run) -> tuple[str, str] | None:
    """(onset stage, reason) if the final measured hold slack is negative at CTS or later."""
    ws = _hold_slacks(run)
    if not ws or ws[-1][0].order[0] < _FIRST_HOLD_PHASE or ws[-1][1] >= 0:
        return None
    i = len(ws) - 1
    while i > 0 and ws[i - 1][1] < 0 and ws[i - 1][0].order[0] >= _FIRST_HOLD_PHASE:
        i -= 1
    (onset, onset_v), (final, final_v) = ws[i], ws[-1]
    if onset.id != final.id:
        reason = (f"hold worst slack is negative from {onset.id} ({format_hold(onset_v)}) "
                  f"through the final measured stage {final.id} ({format_hold(final_v)})")
    else:
        reason = f"hold worst slack is negative at the final measured stage {final.id} ({format_hold(final_v)})"
    return onset.id, reason


def hold_lines(run: Run, dx: Diagnosis) -> list[str]:
    if dx.hold is None:
        return []
    out = [] if dx.onset is None else [f"ALSO FAILS HOLD: {dx.hold}"]
    final = _hold_slacks(run)[-1][0].id
    tns = run.metric(final, "timing__hold__tns")
    count = run.metric(final, "timing__drv__hold_violation_count")
    numbers = []
    if tns is not None:
        numbers.append(f"TNS {format_hold(tns)}")
    if count is not None:
        numbers.append(f"{count:.0f} violating endpoints")
    if numbers:
        out.append(f"  hold at {final}: {', '.join(numbers)}")
    return out


def routing_counts(run: Run) -> dict[str, tuple[str, float] | None]:
    """(stage, count) of the latest final measurement of each routing count, or None."""
    cut = {s.id for s in _unfinished_stages(run)}
    out: dict[str, tuple[str, float] | None] = {DRC_COUNT: None, ANTENNA_COUNT: None}
    routed = False
    for st in sorted(run.stages, key=run_order):
        # a hook that routes again in a later step records its counts without the detailed routing prefix
        later, routed = routed, routed or st.id == ROUTE_STAGE
        if st.id in cut:
            continue
        for m in run.measurements:
            if m.stage != st.id or m.name.startswith("globalroute__"):
                continue
            if not (later or m.name.startswith(_ROUTE_PREFIX)):
                continue
            for suffix in out:
                if m.name.endswith(suffix):
                    out[suffix] = st.id, m.value
    return out


def _routing_failure(run: Run) -> tuple[str, str] | None:
    """(stage, reason) if detailed routing left violations."""
    left: dict[str, list[str]] = {}
    counts = routing_counts(run)
    for suffix, what in ((DRC_COUNT, "routing DRC violation(s)"), (ANTENNA_COUNT, "net(s) with antenna violations")):
        if counts[suffix] is not None and counts[suffix][1] > 0:
            stage, n = counts[suffix]
            left.setdefault(stage, []).append(f"{n:.0f} {what}")
    if not left:
        return None
    stages = [s.id for s in sorted(run.stages, key=run_order) if s.id in left]
    return stages[0], " and ".join(f"detailed routing at {s} left {' and '.join(left[s])}" for s in stages)


def unmeasured_routing(run: Run) -> str | None:
    counts = routing_counts(run)
    missing = [name for name, suffix in (("routing DRC", DRC_COUNT), ("antenna", ANTENNA_COUNT))
               if counts[suffix] is None]
    if not missing:
        return None
    return f"no {' or '.join(missing)} count was recorded after detailed routing"


def routing_lines(run: Run, dx: Diagnosis) -> list[str]:
    if dx.routing is None:
        return []
    out = [] if dx.reason == dx.routing else [f"ALSO FAILS ROUTING: {dx.routing}"]
    counts = routing_counts(run)
    files = " and ".join(name for suffix, name in ((DRC_COUNT, DRC_REPORT), (ANTENNA_COUNT, ANTENNA_REPORT))
                         if counts[suffix] is not None and counts[suffix][0] == ROUTE_STAGE and counts[suffix][1])
    return [*out, f"  listed in {files} in the reports directory"] if files else out


def shown_stage(dx: Diagnosis) -> str | None:
    """The stage to name as the first failure: where setup slack turned negative, if it did."""
    return dx.onset or dx.first_failure


def headline(run: Run, dx: Diagnosis) -> list[str]:
    stage = shown_stage(dx)
    if dx.onset is not None:
        kind, suffix, fmt = "setup", _SETUP, "{:.3f}".format
    elif dx.hold is not None:
        kind, suffix, fmt = "hold", _HOLD, format_hold
    else:
        return [f"{stage} — {dx.reason}"]
    ws = [(st.id, v) for st in run.stages if (v := run.metric(st.id, suffix)) is not None]
    values = dict(ws)
    final, final_v = ws[-1]
    last = "" if final == FINAL_STAGE else ", the last stage measured"
    if stage == final:
        at = f" at {final}{last}" if last else ""
        text = f"is negative ({fmt(final_v)}){at}"
    else:
        text = f"is negative from there ({fmt(values[stage])}) to {final} ({fmt(final_v)}){last}"
    out = [f"{stage} — {kind} worst slack {text}"]
    if dx.first_failure != stage:
        before = ws[list(values).index(dx.first_failure) - 1][1]
        out.append(f"  got much worse at {dx.first_failure}: {fmt(before)} -> {fmt(values[dx.first_failure])}")
    return out


def _short_failure(dx: Diagnosis) -> str | None:
    if dx.first_failure is None:
        return None
    codes = dict.fromkeys(f"[ERROR {f.code}]" for f in dx.evidence if f.severity == Severity.ERROR)
    if codes:
        return f"stops at {dx.first_failure} {' '.join(codes)}"
    kinds = [kind for kind, failed in (("setup", dx.onset), ("hold", dx.hold), ("routing", dx.routing)) if failed]
    also = f"; also fails {', '.join(kinds[1:])}" if kinds[1:] else ""
    return f"fails at {shown_stage(dx)} ({kinds[0]}){also}"


def short_status(run: Run, dx: Diagnosis) -> str:
    failure = _short_failure(dx)
    if dx.cut:
        what = "did not succeed at" if dx.cut.kind == "no_table" else "did not finish"
        return "; ".join(filter(None, (f"{what} {dx.cut.stage}", failure)))
    if failure:
        return failure
    return "not verified" if dx.unverified else ok_status(run)


def cause(dx: Diagnosis) -> str | None:
    """What a run that does not pass is counted under: its first failure, or None if it passes."""
    if dx.first_failure is not None:
        error = next((f for f in dx.evidence if f.severity == Severity.ERROR), None)
        if error is not None:
            e = catalog.lookup(error.code, error.severity)
            return f"{e.short.removesuffix(' (tool-made id)')} ({error.code})" if e else f"error {error.code}"
        if dx.onset is not None:
            return "setup timing"
        return "hold timing" if dx.hold is not None else "routing DRC or antenna violations"
    if dx.cut:
        return "did not succeed" if dx.cut.kind == "no_table" else "did not finish"
    return "not verified" if dx.unverified else None


def cause_action(dx: Diagnosis) -> str | None:
    """What to do next about cause(dx). None if it passes, or for setup timing, where it depends on the miss."""
    see = "run flow-orch diagnose on one"
    if dx.first_failure is not None:
        error = next((f for f in dx.evidence if f.severity == Severity.ERROR), None)
        if error is not None:
            e = catalog.lookup(error.code, error.severity)
            return catalog.short_advice(e) if e else f"{see} to read the message"
        if dx.onset is not None:
            return None
        if dx.hold is not None:
            return f"{see} to see where hold slack is negative"
        return f"{see} to see the violation counts"
    if dx.cut:
        return f"{see} to see where it stopped"
    return f"{see} to see what is missing" if dx.unverified else None


def first_failure(run: Run) -> Diagnosis:
    for st in run.stages:  # flow order
        errors = [f for f in run.findings if f.stage == st.id and f.severity == Severity.ERROR]
        if errors:
            cut = cut_off(run, st)
            if cut is not None:
                cut = replace(cut, stale_later=True)
            return Diagnosis(st.id, f"{len(errors)} error message(s) logged", errors, cut=cut)

    dx = _setup_failure(run)
    hold = _hold_failure(run)
    if hold is not None:
        stage, reason = hold
        if dx.first_failure is None:
            dx = Diagnosis(stage, reason)
        dx.hold = reason
    cut = cut_off(run)
    routing = _routing_failure(run)
    if routing is not None:
        stage, reason = routing
        if dx.first_failure is None:
            dx = Diagnosis(stage, reason)
        dx.routing = reason
    dx.cut = cut
    if dx.first_failure is None:
        routed = any(s.id == FINAL_STAGE for s in run.stages) and any(s.phase == "route" for s in run.stages)
        unmeasured = unmeasured_routing(run) if routed else None
        dx.unverified = "; ".join(filter(None, (why_unverified(run), unmeasured, unwritten_layout(run)))) or None
    return dx


def _setup_failure(run: Run) -> Diagnosis:
    ws = [(st.id, v) for st in run.stages
          if (v := run.metric(st.id, _SETUP)) is not None]
    if not ws:
        return Diagnosis(None, "no errors and no setup slack measurements found")

    final, final_v = ws[-1]
    if final_v >= 0:
        return Diagnosis(
            None, f"no errors; setup worst slack at the final measured stage {final} is {final_v:.3f}")

    # Onset: earliest stage from which every later measured stage is also negative.
    i = len(ws) - 1
    while i > 0 and ws[i - 1][1] < 0:
        i -= 1
    onset, onset_v = ws[i]
    k = _worsened(run, ws, i)
    if k is None:
        stage = onset
        if onset != final:
            reason = (f"setup worst slack is negative from {onset} ({onset_v:.3f}) "
                      f"through the final measured stage {final} ({final_v:.3f})")
        else:
            reason = f"setup worst slack is negative at the final measured stage {final} ({final_v:.3f})"
    else:
        (prev, prev_v), (stage, v) = ws[k - 1], ws[k]
        if stage != final:
            tail = f" and stayed worse through the final measured stage {final} ({final_v:.3f})"
        else:
            tail = ", the final measured stage"
        reason = (f"setup worst slack got materially worse from {prev} ({prev_v:.3f}) to {stage} ({v:.3f})"
                  f"{tail}; it was already negative from {onset} ({onset_v:.3f})")
    evidence = _timing_findings(run, stage)
    if onset != stage:
        evidence += _timing_findings(run, onset)
    return Diagnosis(stage, reason, evidence, onset)
