"""What got worse and better between an old and a new run of one design. Pure comparison of two ingested Runs."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from . import verify
from .diagnosis import (ANTENNA_COUNT, DRC_COUNT, Diagnosis, first_failure, format_hold, ok_status, routing_counts,
                        short_status, unwritten_layout, why_unverified)
from .ingest import LATE_SDCS, SDC_STAGES, SYNTH_FILES, shortest_period, without_stages
from .model import FINAL_STAGE, Run, Severity, Stage, run_order

_AREA = "design__instance__area"
_UTIL = "design__instance__utilization"
_COUNTS = (DRC_COUNT, ANTENNA_COUNT)
_TIMING = (
    ("setup WS", "timing__setup__ws"),
    ("setup TNS", "timing__setup__tns"),
    ("hold WS", "timing__hold__ws"),
    ("hold TNS", "timing__hold__tns"),
)
_TIMING_LABELS = frozenset(label for label, _ in _TIMING)
_PER_STAGE = (*_TIMING, ("area", _AREA))
_FINAL = (*_PER_STAGE, ("utilization", _UTIL), ("routed DRC", DRC_COUNT), ("antenna nets", ANTENNA_COUNT))
_SUFFIX = dict(_FINAL)
_SLACK_LIMIT = {suffix: verify.MAX_TNS_GROWTH if suffix.endswith("tns") else verify.MIN_GAIN
                for _, suffix in _TIMING}
_FIRST_HOLD_PHASE = 4  # hold is only repaired at CTS, so earlier negative hold is expected


@dataclass(frozen=True)
class Change:
    label: str
    old: float | None
    new: float | None
    kind: str  # "worse", "better" or ""


@dataclass(frozen=True)
class Comparison:
    blocked: str | None  # why no number of the two runs can be compared
    worse: tuple[str, ...]
    better: tuple[str, ...]
    missing: tuple[str, ...]
    inputs: str
    status: tuple[tuple[str, str], tuple[str, str]]  # (short status, logs directory) of the old and the new run
    final: tuple[Change, ...]
    stages: tuple[tuple[str, tuple[Change, ...]], ...]  # labelled changes only
    layout_unchecked: bool  # the new run is OK without its merged layout having been checked


@dataclass(frozen=True)
class Numbers:
    clock: float | None
    core_util: float | None
    setup: float | None
    hold: float | None
    area: float | None


@dataclass(frozen=True)
class _Side:
    run: Run
    dx: Diagnosis
    stop: Stage | None  # the step that was cut off, else the one that logged an error
    codes: str  # "[ERROR X]" of the logged error, else ""

    def reached(self, stage_id: str) -> bool:
        stage = next((s for s in self.run.stages if s.id == stage_id), None)
        return stage is not None and (self.stop is None or run_order(stage) < run_order(self.stop))

    def passed(self, stage: Stage) -> bool:
        return (any(run_order(s) >= run_order(stage) for s in self.run.stages)
                and (self.stop is None or run_order(self.stop) > run_order(stage)))

    def has_sdc(self, name: str) -> bool:
        """Whether the SDC exists and is not left over from a step this run did not get to."""
        return name in self.run.sdcs and self.reached(SDC_STAGES[name])

    @property
    def error_stop(self) -> Stage | None:
        return self.stop if self.codes and not self.dx.cut else None


def _side(run: Run) -> _Side:
    run = without_stages(run, run.stale)
    dx = first_failure(run)
    logged = any(f.severity == Severity.ERROR for f in run.findings)
    stop_id = dx.cut.stage if dx.cut else dx.first_failure if logged else None
    codes = " ".join(dict.fromkeys(f"[ERROR {f.code}]" for f in dx.evidence if f.severity == Severity.ERROR))
    side = _Side(run, dx, next((s for s in run.stages if s.id == stop_id), None), codes)
    latest = next((run.sdcs[name] for name in LATE_SDCS if side.has_sdc(name)), None)
    return replace(side, run=replace(run, clock=latest and latest.clock))


def _status(side: _Side) -> tuple[str, str]:
    return short_status(side.run, side.dx), str(side.run.logs_dir)


def _clock(old: Run, new: Run) -> tuple[str | None, str | None]:
    """(how the period changed, the period both runs used); both None if it is not known."""
    sources = (
        [[run.clock[1]] if run.clock else [] for run in (old, new)],
        [verify.observed_values(run, "clock_period") for run in (old, new)],
    )
    known = None
    for a, b in sources:
        if not a or not b:
            continue
        was, now = (", ".join(f"{x:g}" for x in values) for values in (a, b))
        if len(a) != len(b) or not all(math.isclose(x, y, rel_tol=verify.REL_TOL) for x, y in zip(a, b)):
            return f"{was} -> {now}", None
        known = known or was
    return None, known


def _constraints_differ(old: _Side, new: _Side) -> bool:
    shared = [name for name in SDC_STAGES if old.has_sdc(name) and new.has_sdc(name)]
    if any(side.run.sdcs[name].clocks > 1 for side in (old, new) for name in SDC_STAGES if side.has_sdc(name)):
        # without the object lists, a change of which ports belong to which clock would not show
        return not shared or any(old.run.synth.get(name) != new.run.synth.get(name) for name in shared)
    return any(old.run.sdcs[name].commands != new.run.sdcs[name].commands for name in shared)


def _kind(suffix: str, a: float | None, b: float | None) -> str:
    if a is None or b is None or suffix == _UTIL:
        return ""
    if suffix in _COUNTS:
        return "worse" if b > a else "better" if b < a else ""
    if suffix == _AREA:
        limit = verify.MAX_AREA_GROWTH * a
        return "worse" if b - a > limit else "better" if a - b > limit else ""
    if a >= 0 and b >= 0:
        return ""
    if a < 0 and b < 0 and abs(b - a) <= _SLACK_LIMIT[suffix] * -a:
        return ""
    return "worse" if b < a else "better"


def _final_value(side: _Side, suffix: str) -> float | None:
    if suffix in _COUNTS:
        count = routing_counts(side.run)[suffix]
        return count[1] if count and side.reached(count[0]) else None
    return side.run.metric(FINAL_STAGE, suffix) if side.reached(FINAL_STAGE) else None


def _final(old: _Side, new: _Side, labelled: bool, unlabelled: frozenset[str]) -> tuple[Change, ...]:
    out = []
    for label, suffix in _FINAL:
        a, b = (_final_value(side, suffix) for side in (old, new))
        if a is not None or b is not None:
            out.append(Change(label, a, b, _kind(suffix, a, b) if labelled and label not in unlabelled else ""))
    return tuple(out)


def _by_stage(old: _Side, new: _Side, unlabelled: frozenset[str]) -> tuple[tuple[str, tuple[Change, ...]], ...]:
    out = []
    for stage in sorted(old.run.stages, key=run_order):
        if stage.id == FINAL_STAGE or not (old.reached(stage.id) and new.reached(stage.id)):
            continue
        changes = []
        for label, suffix in _PER_STAGE:
            if label in unlabelled:
                continue
            if label.startswith("hold") and stage.order[0] < _FIRST_HOLD_PHASE:
                continue
            a, b = (side.run.metric(stage.id, suffix) for side in (old, new))
            if kind := _kind(suffix, a, b):
                changes.append(Change(label, a, b, kind))
        if changes:
            out.append((stage.id, tuple(changes)))
    return tuple(out)


def _stop_changes(old: _Side, new: _Side) -> tuple[list[str], list[str]]:
    worse, better = [], []
    if (stop := new.error_stop) and old.passed(stop):
        worse.append(f"stops at {stop.id} {new.codes}")
    if (stop := old.error_stop) and new.passed(stop):
        better.append(f"no longer stops at {stop.id} {old.codes}")
    return worse, better


def _missing(old: _Side, new: _Side, clock_known: bool) -> tuple[str, ...]:
    sides = (("old", old), ("new", new))
    out = []
    for who, side in sides:
        if side.dx.cut:
            out.append(f"the {who} run did not finish {side.stop.id}")
        elif side.stop:
            out.append(f"the {who} run stops at {side.stop.id}")
        elif not side.reached(FINAL_STAGE):
            out.append(f"the {who} run has no {FINAL_STAGE}")
        if why := why_unverified(side.run):
            out.append(f"the {who} run is not verified: {why}")
        if side.run.stale:
            out.append(f"the {who} run has files left from an earlier run, not counted: {', '.join(side.run.stale)}")
    if not new.stop and new.reached(FINAL_STAGE):
        if ok_status(new.run) != "OK":
            out.append("the new run has no log of the GDS merge")
        if why := unwritten_layout(new.run):
            out.append(f"the new run is not verified: {why}")
    ended = [(who, side) for who, side in sides if side.reached(FINAL_STAGE)]
    for label, suffix in _FINAL:
        if suffix == _UTIL:
            continue
        no_paths = [side.run.recorded(FINAL_STAGE, suffix) is not None and side.run.metric(FINAL_STAGE, suffix) is None
                    for _, side in ended]
        if len(ended) == 2 and all(no_paths):
            continue
        if lacking := [f"the {who} run" for who, side in ended if _final_value(side, suffix) is None]:
            out.append(f"{label} was not measured in {' and '.join(lacking)}")
    if not clock_known:
        out.append("the clock period is not known in both runs")
    return tuple(out)


def _same(a: object, b: object) -> str:
    if a is None or b is None:
        return "not known"
    return "same" if a == b else "differs"


def _requested_utilization(side: _Side) -> float | None:
    order = {s.id: run_order(s) for s in side.run.stages}
    logged = [o for o in side.run.observations if o.kind == "IFP-0107"
              and (side.stop is None or order[o.stage] <= run_order(side.stop))]
    return logged[-1].values[0] if logged else None


def _core_utilization(old: _Side, new: _Side) -> str | None:
    was, now = (None if used is None else f"{used:g}%" for used in map(_requested_utilization, (old, new)))
    if was is None and now is None:
        return None
    if was == now:
        return f"core utilization {was} in both"
    return f"core utilization {was or 'not known'} -> {now or 'not known'}"


def _inputs(old: _Side, new: _Side, changed: str | None, period: str | None) -> str:
    sides = (old, new)
    clock = "differs" if changed else f"{period} in both" if period else "not known"
    synth_stopped = any(side.stop and side.stop.phase == "synth" for side in sides)
    sdc, netlist_file = SYNTH_FILES
    if not all(sdc in side.run.synth for side in sides):
        final = verify.final_sdc(old.run, new.run)
        sdc = final if all(side.reached(FINAL_STAGE) for side in sides) else None
    netlist, constraints = ("not known" if synth_stopped else _same(*(side.run.synth.get(name) for side in sides))
                            for name in (netlist_file, sdc))
    version = _same(*(verify.observed_values(side.run, "openroad_version") or None for side in sides))
    rest = f"clock period {clock}, netlist {netlist}, constraints {constraints}, OpenROAD {version}"
    return ", ".join(filter(None, (_core_utilization(old, new), rest)))


def _value(label: str, value: float | None) -> str:
    if value is None:
        return "-"
    suffix = _SUFFIX[label]
    if suffix in _COUNTS:
        return f"{value:.0f}"
    if suffix == _UTIL:
        return f"{value * 100:.1f}%"
    return f"{value:.1f}" if suffix == _AREA else format_hold(value)


def _arrow(change: Change) -> str:
    return f"{_value(change.label, change.old)} -> {_value(change.label, change.new)}"


def _text(change: Change) -> str:
    return f"{change.label} {_arrow(change)}"


def own_numbers(run: Run) -> Numbers:
    """The final numbers of one run, without those of steps it did not reach."""
    side = _side(run)
    clock = side.run.clock[1] if side.run.clock else None
    if clock is None and not any(sdc.clocks > 1 for sdc in side.run.sdcs.values()):
        logged = verify.observed_values(side.run, "clock_period")
        clock = logged[0] if len(logged) == 1 else None
    setup, hold, area = (_final_value(side, suffix) for suffix in ("timing__setup__ws", "timing__hold__ws", _AREA))
    return Numbers(clock, _requested_utilization(side), setup, hold, area)


def own_setup(run: Run) -> tuple[float | None, float | None]:
    """The last setup worst slack and the shortest late clock period of one run, without steps it did not reach."""
    side = _side(run)
    slack = next((v for s in reversed(side.run.stages)
                  if side.reached(s.id) and (v := side.run.metric(s.id, "timing__setup__ws")) is not None), None)
    sdc = next((side.run.sdcs[name] for name in LATE_SDCS if side.has_sdc(name)), None)
    return slack, sdc and shortest_period(sdc)


def compare(old: Run, new: Run) -> Comparison:
    a, b = _side(old), _side(new)
    changed, period = _clock(a.run, b.run)
    differ = _constraints_differ(a, b)
    unlabelled = _TIMING_LABELS if differ else frozenset()
    final = _final(a, b, period is not None, unlabelled)
    worse, better = ([], []) if changed else _stop_changes(a, b)
    worse += [_text(c) for c in final if c.kind == "worse"]
    better += [_text(c) for c in final if c.kind == "better"]
    missing = _missing(a, b, bool(changed or period)) + (("timing not compared: constraints differ",) if differ else ())
    status = (_status(a), _status(b))
    return Comparison(changed and f"clock period {changed}", tuple(worse), tuple(better), missing,
                      _inputs(a, b, changed, period), status, final,
                      _by_stage(a, b, unlabelled) if period else (),
                      b.run.layout is None and status[1][0] == "OK")


def exit_code(c: Comparison) -> int:
    if c.blocked:
        return 3
    if c.worse:
        return 1
    return 3 if c.missing else 0


def status_lines(c: Comparison) -> list[str]:
    out = [line for who, (status, logs) in zip(("OLD", "NEW"), c.status)
           for line in (f"{who}: {status}", f"  {logs}")]
    return [*out, "  merged layout not checked"] if c.layout_unchecked else out


def final_rows(c: Comparison) -> list[tuple[str, str, str, str, str]]:
    """(label, old, new, growth, kind) of each final number both runs have."""
    out = []
    for change in c.final:
        if change.old is None or change.new is None:
            continue
        grown = change.label == "area" and change.old
        growth = f"({(change.new / change.old - 1) * 100:+.1f}%)" if grown else ""
        old, new = (_value(change.label, value) for value in (change.old, change.new))
        out.append((change.label, old, new, growth, change.kind))
    return out


def one_sided_lines(c: Comparison) -> list[str]:
    out = []
    for who, values in (("old", [(x.label, x.old) for x in c.final if x.new is None]),
                        ("new", [(x.label, x.new) for x in c.final if x.old is None])):
        if values:
            out.append(f"  only in the {who} run: "
                       + ", ".join(f"{label} {_value(label, value)}" for label, value in values))
    return out


def _final_lines(c: Comparison) -> list[str]:
    out = ["FINAL"] if c.final else []
    for label, old, new, growth, kind in final_rows(c):
        line = f"  {label:<13}{old} -> {new}"
        if growth:
            line += f" {growth}"
        out.append(f"{line}  {kind}" if kind else line)
    return out + one_sided_lines(c)


def stage_lines(c: Comparison) -> list[str]:
    out = ["BY STAGE (labelled changes only)"] if c.stages else []
    for stage, changes in c.stages:
        parts = [f"{kind.upper()} {', '.join(found)}" for kind in ("worse", "better")
                 if (found := [_text(x) for x in changes if x.kind == kind])]
        out.append(f"  {stage}: {'; '.join(parts)}")
    return out


def _verdict(c: Comparison, kind: str, found: tuple[str, ...]) -> str:
    if found:
        return ", ".join(found)
    earlier = sum(any(x.kind == kind for x in changes) for _, changes in c.stages)
    count = f"{earlier} earlier stage{'s' if earlier > 1 else ''}, below"
    if kind == "worse" and c.missing:
        nothing = "nothing found in what could be compared"
        return f"{nothing} ({count})" if earlier else nothing
    return f"nothing at the final stage ({count})" if earlier else "nothing beyond the thresholds"


_KEY = "KEY: WS = worst slack, TNS = sum of negative slacks, negative is a miss"
_LABELLED = "  Labelled: slack or TNS changing sign or by over 5%, area by over 5%, any DRC or antenna change"


def _missing_lines(c: Comparison) -> list[str]:
    return ["INCOMPLETE COMPARISON:", *(f"  {why}" for why in c.missing)] if c.missing else []


def key_lines(c: Comparison) -> list[str]:
    return [_KEY] if c.blocked else [_KEY, _LABELLED]


def verdict_lines(c: Comparison) -> list[str]:
    if c.blocked:
        return [f"NOT COMPARABLE: {c.blocked}", *_missing_lines(c)]
    return [f"WORSE: {_verdict(c, 'worse', c.worse)}", f"BETTER: {_verdict(c, 'better', c.better)}", *_missing_lines(c)]


def lines(c: Comparison) -> list[str]:
    if c.blocked:
        return [*verdict_lines(c), *status_lines(c), *_final_lines(c), *key_lines(c)]
    return [*verdict_lines(c), f"INPUTS: {c.inputs}", *status_lines(c), *_final_lines(c), *stage_lines(c), *key_lines(c)]
