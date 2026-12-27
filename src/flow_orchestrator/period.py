"""Say what clock period a finished run that misses setup reached, from its fmax at the final stage."""

from __future__ import annotations

from dataclasses import dataclass

from . import timing, verify
from .diagnosis import first_failure
from .fixes import TimingChange
from .model import FINAL_STAGE, Run

_SETUP = "timing__setup__ws"
_FMAX_CLOCK = "timing__fmax__clock:"
_PER_SECOND = (1e9, 1e12)  # ns, ps
_TOLERANCE = 2e-4  # of the asked period
_DELAY_ROUNDING = 0.01  # the path report prints delays to two decimals
_SCALED_LIMIT = 0.01


@dataclass(frozen=True)
class Reached:
    """Times are in the platform's time unit."""
    clock: str
    asked: float
    period: float
    io_delay: float
    scaled: float | None  # what the worst path needs if its I/O delay grows with the period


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


def _met_setup(verdict: verify.Verdict, rerun: Run) -> bool:
    if verdict.kind not in ("fixed", "improved", "worse_elsewhere") and verdict.headline != verify.MET_UNCOMPARED:
        return False
    ws = rerun.metric(FINAL_STAGE, _SETUP)
    return ws is not None and ws >= 0


def after_tries(original: Run, tried: list[tuple[TimingChange, verify.Verdict, Run]]) -> list[str]:
    """The period of the best run after fix's tries, unless one of them already met setup."""
    if any(_met_setup(verdict, rerun) for _, verdict, rerun in tried):
        return []
    if best := verify.best_try(tried):
        change, _, rerun = best
        return lines(rerun, f"{change.variable} -> {change.new}")
    return lines(original, "the original run")
