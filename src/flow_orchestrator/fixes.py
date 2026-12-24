"""Registry of fixes: one make-variable change proposed for a logged error id."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from .diagnosis import Diagnosis
from .model import Finding, Observation, Run, Severity

_TARGET_UTILIZATION = 50


@dataclass(frozen=True)
class Change:
    variable: str
    old: str
    new: str
    why: str  # one sentence with the arithmetic; printed as inferred
    observed: tuple[Observation, ...]
    check_kind: str  # observation whose first value in the re-run must equal new
    same_design: tuple[str, ...]  # metric suffixes that must match at the check_kind stage


def lower_core_utilization(run: Run, finding: Finding) -> Change | None:
    idx = {s.id: i for i, s in enumerate(run.stages)}
    before = [o for o in run.observations if idx[o.stage] < idx[finding.stage]]
    utils = [o for o in before if o.kind == "IFP-0107"]
    areas = [o for o in before if o.kind == "design_area"]
    if not utils or not areas:
        return None
    util, area = utils[-1], areas[-1]
    old, filled = util.values[0], area.values[1]
    if filled <= 0:
        return None
    new = math.floor(old * _TARGET_UTILIZATION / filled / 5) * 5
    if new < 5 or new >= old:
        return None
    why = (f"Design area was {filled:g}% at {area.stage} with utilization {old:g}, so "
           f"{old:g}*{_TARGET_UTILIZATION}/{filled:g} rounded down to a multiple of 5 gives {new}, "
           f"aiming for about {_TARGET_UTILIZATION}% before placement.")
    return Change("CORE_UTILIZATION", f"{old:g}", str(new), why, (util, area), "IFP-0107",
                  ("design__instance__area", "timing__setup__ws"))


FIXES: dict[str, Callable[[Run, Finding], Change | None]] = {
    "FLW-0024": lower_core_utilization,
    "GPL-0301": lower_core_utilization,
}


def propose(run: Run, dx: Diagnosis) -> tuple[Finding, Change] | None:
    for f in dx.evidence:
        if f.severity != Severity.ERROR or f.code not in FIXES:
            continue
        change = FIXES[f.code](run, f)
        if change is not None:
            return f, change
    return None
