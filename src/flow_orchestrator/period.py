"""Say what clock period a finished run that misses setup reached, from its fmax at the final stage.

When nothing tried closes timing, also suggest a period to ask for. Nothing is edited.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil
from typing import Iterable

from . import fixes, timing, verify
from .diagnosis import first_failure, format_hold, unmeasured_routing, unwritten_layout, why_unverified
from .fixes import Change, TimingChange
from .ingest import LATE_SDCS, shortest_period
from .model import FINAL_STAGE, Run, Severity

_SETUP = "timing__setup__ws"
_HOLD = "timing__hold__ws"
_NEAR_MISS = 0.01  # of the clock period
_FMAX_CLOCK = "timing__fmax__clock:"
_PER_SECOND = (1e9, 1e12)  # ns, ps
_TOLERANCE = 2e-4  # of the asked period
_DELAY_ROUNDING = 0.01  # the path report prints delays to two decimals
_SCALED_LIMIT = 0.01
_LARGE_MISS = 0.5  # of the asked period
_IN_IMAGE = "in /OpenROAD-flow-scripts/"


@dataclass(frozen=True)
class Reached:
    """Times are in the platform's time unit."""
    clock: str
    asked: float
    period: float
    io_delay: float
    scaled: float | None  # what the worst path needs if its I/O delay grows with the period


def time_unit(run: Run) -> str | None:
    """"ns" or "ps", if at some stage the clock period less setup slack is 1/fmax in that unit and only that one."""
    if run.clock:
        asked = run.clock[1]
    else:
        logged = verify.observed_values(run, "clock_period")
        if len(logged) != 1:
            return None
        asked = logged[0]
    if asked <= 0:
        return None
    measured = [(run.metric(s.id, _SETUP), run.metric(s.id, "timing__fmax")) for s in run.stages]
    units = {unit for unit, per_second in zip(("ns", "ps"), _PER_SECOND)
             for ws, fmax in measured
             if ws is not None and fmax is not None and fmax > 0
             and abs(per_second / fmax - (asked - ws)) <= _TOLERANCE * asked}
    return units.pop() if len(units) == 1 else None


def times_of(units: Iterable[str | None]) -> str:
    units = set(units)
    unit = units.pop() if len(units) == 1 else None
    return "times in " + (unit or "the platform's unit")


def times(*runs: Run) -> str:
    return times_of(time_unit(run) for run in runs)


def reached(run: Run) -> Reached | None:
    ws = run.metric(FINAL_STAGE, _SETUP)
    if ws is None or ws >= 0:
        return None
    dx = first_failure(run)
    if dx.onset is None or dx.cut is not None:
        return None
    path = timing.worst_path(run, FINAL_STAGE)
    if path is None or path.detail is None:
        return None
    d = path.detail
    fmax = [m for m in run.measurements if m.stage == FINAL_STAGE and _FMAX_CLOCK in m.name]
    if run.clock is None or len(fmax) != 1 or fmax[0].value <= 0:
        return None
    clock, asked = run.clock
    if not clock == path.group == fmax[0].name.split(_FMAX_CLOCK, 1)[1]:
        return None
    # fmax is in Hz, and the report does not name its time unit
    period = next((p for unit in _PER_SECOND
                   if abs((p := unit / fmax[0].value) - (asked - ws)) <= _TOLERANCE * asked), None)
    if period is None or float(f"{period:.3f}") <= float(_asked(asked)):
        return None
    io_delay = d.input_delay - sum(v for label, v in d.adjustments if label == "output external delay")
    scaled = _scaled(asked, ws, io_delay)
    if scaled is not None and float(f"{scaled:.3f}") < float(f"{period:.3f}"):
        scaled = None
    return Reached(clock, asked, period, io_delay, scaled)


def _scaled(asked: float, ws: float, io_delay: float) -> float | None:
    """None without I/O delay, or if the delay's rounding alone would move the figure too far."""
    delays = (io_delay, io_delay - _DELAY_ROUNDING, io_delay + _DELAY_ROUNDING)
    if io_delay <= 0 or any(asked - delay <= 0 for delay in delays):
        return None
    scaled, low, high = (asked - ws * asked / (asked - delay) for delay in delays)
    if max(abs(low - scaled), abs(high - scaled)) > _SCALED_LIMIT * scaled:
        return None
    return scaled


def _asked(value: float) -> str:
    return next((text for n in (2, 3) if float(text := f"{value:.{n}f}") == value), f"{value:.4f}")


def lines(run: Run, who: str = "this run") -> list[str]:
    r = reached(run)
    if r is None:
        return []
    out = [f"CLOCK PERIOD REACHED by {who}: {r.period:.3f} for {r.clock}, {_asked(r.asked)} asked "
           f"(setup only, from fmax at {FINAL_STAGE})"]
    if r.scaled is not None:
        out.append(f"  (inferred) This assumes the {r.io_delay:.2f} I/O delay on the worst path stays fixed. "
                   f"If it grows with the period, that path needs about {r.scaled:.3f}")
    out.append("  (inferred) This describes the finished layout. A new run at that period can still miss. "
               "Half-cycle, multicycle and cross-clock paths, and other I/O delays that grow with the period, "
               "may need longer")
    return out


def brief(run: Run) -> list[str]:
    r = reached(run)
    if r is None:
        return []
    out = [f"CLOCK PERIOD REACHED: {r.period:.3f}, asked {_asked(r.asked)} ({r.clock}, setup only)",
           "  (inferred) A new run at that period can still miss"]
    if r.scaled is not None:
        out.append(f"  (inferred) About {r.scaled:.3f} if the {r.io_delay:.2f} I/O delay grows with the period")
    return out


def target(run: Run) -> float | None:
    """The period to suggest, rounded up to three decimals."""
    r = reached(run)
    if r is None or FINAL_STAGE in run.stale or (r.io_delay > 0 and r.scaled is None):
        return None
    period = r.period if r.scaled is None else max(r.period, r.scaled)
    return ceil(period * 1000 - 0.001) / 1000  # the offset stops float noise from adding a step


def _sdc_place(run: Run) -> str:
    sources = [o for o in run.observations if o.kind == "sdc_source"]
    synth = run.sdcs.get("1_synth.sdc")
    if len({o.values[0] for o in sources}) != 1 or (synth and synth.clock != run.clock):
        return "in the design's SDC"
    first = sources[0]
    return f"in {first.values[0]}  ({first.source.name}:{first.line})"


def suggestion(run: Run, original: Run, keep: str | None = None) -> list[str]:
    """A period to ask for, from run's layout. original names the SDC to set it in."""
    period = target(run)
    if period is None:
        return []
    r = reached(run)
    unit = time_unit(run)
    amount = f"{period:.3f}" + (f" {unit}" if unit else "")
    keeping = f", keeping {keep}" if keep else ""
    place = _sdc_place(original)
    out = [f"SUGGESTED CLOCK PERIOD: (inferred) about {amount} for {r.clock}{keeping}, if the design allows it",
           f"  set it where create_clock gets its period, {place}; fix does not edit it"]
    if place.startswith(_IN_IMAGE):
        out.append("  That file is inside the image: changing it needs your own copy of the design (--design-config)")
    out.append("  (inferred) A new run at that period can still miss slightly")
    miss = (r.period - r.asked) / r.asked
    if miss >= _LARGE_MISS:
        out.append(f"  (inferred) The miss is {miss:.0%} of the period. In 4 stored designs with misses this large, "
                   f"a looser run reached 1 to 7% more, so expect to need longer")
    dx = first_failure(run)
    if also := " and ".join(name for name, why in (("hold", dx.hold), ("routing", dx.routing)) if why):
        out.append(f"  (inferred) It also fails {also}, which a longer period is not known to fix")
    return out


def _met_setup(verdict: verify.Verdict, rerun: Run) -> bool:
    if verdict.kind not in ("fixed", "improved", "worse_elsewhere") and verdict.headline != verify.MET_UNCOMPARED:
        return False
    ws = rerun.metric(FINAL_STAGE, _SETUP)
    return ws is not None and ws >= 0


def _best_layout(original: Run, tried: list[tuple[TimingChange, verify.Verdict, Run]]
                 ) -> tuple[Run, TimingChange | None]:
    """The run a period is suggested from, and the change it was made with."""
    if best := verify.best_try(tried):
        change, _, run = best
        return run, change
    return original, None


def _all_judged(tried: list[tuple[TimingChange, verify.Verdict, Run]], planned: int) -> bool:
    return len(tried) == planned and all(verdict.kind != "inconclusive" for _, verdict, _ in tried)


@dataclass(frozen=True)
class Suggested:
    clock: str
    asked: float
    period: str  # three decimals
    unit: str | None
    change: TimingChange | None  # the setting to keep
    baseline: Run  # the best try's run, else the last try's run


def suggested(original: Run, tried: list[tuple[TimingChange, verify.Verdict, Run]],
              planned: int) -> Suggested | None:
    """The period after_tries suggests, as data."""
    if not tried or any(_met_setup(verdict, rerun) for _, verdict, rerun in tried) or not _all_judged(tried, planned):
        return None
    run, change = _best_layout(original, tried)
    period = target(run)
    if period is None:
        return None
    r = reached(run)
    return Suggested(r.clock, r.asked, f"{period:.3f}", time_unit(run), change, run if change else tried[-1][2])


def unsuggested(tried: list[tuple[TimingChange, verify.Verdict, Run]], planned: int) -> str:
    """Why suggested gives no period."""
    if any(_met_setup(verdict, rerun) for _, verdict, rerun in tried):
        return "a try already meets setup timing"
    if not _all_judged(tried, planned):
        return "not every try was judged"
    return "no clock period was suggested"


def slower_label(s: Suggested) -> str:
    amount = f"{s.period} {s.unit}" if s.unit else s.period
    keeping = f", keeping {fixes.setting(s.change.variable, s.change.new)}" if s.change else ""
    return f"SLOWER CLOCK: {amount} for {s.clock}, {_asked(s.asked)} asked{keeping}"


def after_tries(original: Run, tried: list[tuple[TimingChange, verify.Verdict, Run]], planned: int) -> list[str]:
    """The period of the best run after fix's tries, unless one of them already met setup.

    A period is suggested only if every planned try was run and judged.
    """
    if any(_met_setup(verdict, rerun) for _, verdict, rerun in tried):
        return []
    run, change = _best_layout(original, tried)
    who, keep = "the original run", None
    if change:
        who = f"{change.variable} -> {change.new}"
        keep = fixes.setting(change.variable, change.new)
    out = lines(run, who)
    if _all_judged(tried, planned):
        suggested = suggestion(run, original, keep)
        out += suggested
        if suggested and (untried := _untried(original, tried)):
            out.append(f"  (inferred) not tried: {', '.join(untried)}, which might meet the period you asked for")
    return out


def _untried(original: Run, tried: list[tuple[TimingChange, verify.Verdict, Run]]) -> list[str]:
    done = {(change.variable, change.new) for change, _, _ in tried}
    return [fixes.setting(c.variable, c.new) for c in fixes.applicable_timing(original, first_failure(original))
            if (c.variable, c.new) not in done]


def _only_timing_judged(run: Run) -> bool:
    return (all(run.recorded(FINAL_STAGE, suffix) is not None for suffix in (_SETUP, _HOLD))
            and not any(f.severity == Severity.ERROR for f in run.findings)
            and not ((dx := first_failure(run)).cut or dx.routing)
            and not (why_unverified(run) or unwritten_layout(run) or unmeasured_routing(run)))


def late_period(run: Run) -> float | None:
    """The shortest clock period of the latest SDC, or None if it is not known."""
    sdc = next((run.sdcs[name] for name in LATE_SDCS if name in run.sdcs), None)
    return sdc and shortest_period(sdc)


def _near_miss(change: Change, run: Run) -> str | None:
    period = late_period(run)
    if period is None or not _only_timing_judged(run):
        return None
    final = {kind: -ws for kind, suffix in (("setup", _SETUP), ("hold", _HOLD))
             if (ws := run.metric(FINAL_STAGE, suffix)) is not None and ws < 0}
    limit = _NEAR_MISS * period * (1 + 1e-9)  # float noise must not exclude a miss of exactly the limit
    if not final or max(final.values()) > limit:  # earlier stages may miss by more: the flow can repair that
        return None
    kind, miss = max(final.items(), key=lambda item: item[1])
    unit = time_unit(run)
    amount = format_hold(-miss).removeprefix("-") + (f" {unit}" if unit else "")
    share = miss / period * 100
    percent = f"{share:.1f}%" if share >= 0.05 else "under 0.1%"
    return (f"NEAR MISS: {change.variable} {change.new} missed {kind} by {amount} ({percent} of the clock period); "
            f"no errors, DRC or antenna failures")


def near_misses(tried: list[tuple[Change, verify.Verdict, Run]]) -> list[str]:
    """A line for each value above the highest FIXED one that missed only timing, and by little."""
    best = max((float(change.new) for change, verdict, _ in tried if verdict.kind == "fixed"), default=None)
    if best is None:
        return []
    higher = sorted((item for item in tried if item[1].kind == "still_fails" and float(item[0].new) > best),
                    key=lambda item: float(item[0].new), reverse=True)
    return list(dict.fromkeys(line for change, _, run in higher if (line := _near_miss(change, run))))
