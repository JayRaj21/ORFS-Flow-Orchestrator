"""Registry of fixes: one make-variable change proposed for a logged error id or a setup timing failure."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, replace

from .diagnosis import Diagnosis
from .model import FINAL_STAGE, Finding, Observation, Run, Severity

SETTINGS_NOTE = ("Settings the original run used are not known from its logs; "
                 "pass any non-default ones as VAR=value.")
_TARGET_UTILIZATION = 50
# a judgment: below this a legalization failure is not put down to a full core
_FULL_CORE = 90
_MAX_TRIES = 2
_REPEATED_METRICS = ("timing__setup__ws", "timing__setup__tns", "design__instance__area", "design__io")
_SCRIPT_VARIABLE = "FASTROUTE_TCL"
_ADJUSTMENT_TRIES = ("0.2", "0.1")


@dataclass(frozen=True)
class Change:
    variable: str
    old: str
    new: str
    why: str  # one sentence with the arithmetic; printed as inferred
    observed: tuple[Observation, ...]
    check_kind: str  # observation whose first value in the re-run must equal new
    same_design: tuple[str, ...]  # metric suffixes that must match at the check_kind stage
    script: str = ""  # path of the script the original run sourced
    rerun_script: str = ""  # path the re-run must source instead of a value equal to new
    same_obs: tuple[str, ...] = ()  # observation kinds that must match the original
    then: Change | None = None  # tried only if this one hits the same error again
    higher: Change | None = None  # tried only if this one is FIXED
    between: Change | None = None  # tried only if this one is judged and is not FIXED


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
           f"aiming for about {_TARGET_UTILIZATION}% at {area.stage}.")
    change = Change("CORE_UTILIZATION", f"{old:g}", str(new), why, (util, area), "IFP-0107",
                    ("design__instance__area", "timing__setup__ws"))
    higher = math.floor((old + new) / 2 / 5) * 5
    if higher <= new:
        return change
    why = (f"Halfway between {new}, the safe value, and {old:g}, which failed, rounded down to a multiple of 5 "
           f"gives {higher}, a smaller core if it builds.")
    second = replace(change, new=str(higher), why=why)
    between = math.floor((new + higher) / 2 / 5) * 5
    if between > new:
        why = (f"Halfway between {new}, the safe value, and {higher}, rounded down to a multiple of 5 "
               f"gives {between}, for use if {higher} fails.")
        second = replace(second, between=replace(change, new=str(between), why=why))
    return replace(change, higher=second)


def full_core(run: Run, finding: Finding) -> Change | None:
    logged = [o for o in run.observations
              if o.kind == "DPL-0006" and o.stage == finding.stage and o.line < finding.line]
    if not logged or logged[-1].values[2] < _FULL_CORE:
        return None
    change = lower_core_utilization(run, finding)
    if change is None:
        return None
    return replace(change, observed=(*change.observed, logged[-1]))


def lower_adjustment(run: Run, finding: Finding) -> Change | None:
    scripts = _observed(run, "2_1_floorplan", "fastroute_tcl")
    logged = [o for o in run.observations
              if o.kind == "GRT-0704" and o.stage == finding.stage and o.line < finding.line]
    if len(scripts) != 1 or not logged:
        return None
    percent = logged[-1].values[0]
    change = None
    for value in reversed([v for v in _ADJUSTMENT_TRIES if float(v) * 100 < percent]):
        why = (f"{finding.stage} overflowed with a layer adjustment of {percent:g}%, set by the script "
               f"2_1_floorplan sourced; {value} removes less of the routing capacity.")
        change = Change(_SCRIPT_VARIABLE, f"{percent / 100:g}", value, why, (scripts[0], logged[-1]), "fastroute_tcl",
                        ("design__instance__area", "timing__setup__ws", "timing__setup__tns", "design__io"),
                        script=scripts[0].values[0], rerun_script=f"/work/fastroute_{value}.tcl",
                        same_obs=("IFP-0107", "IFP-0102", "clock_period"), then=change)
    return change


def shown_name(variable: str) -> str:
    return f"routing adjustment in {variable}" if variable == _SCRIPT_VARIABLE else variable


def setting(variable: str, value: str) -> str:
    if variable == _SCRIPT_VARIABLE:
        return f"adjustment {value} in a copy of the routing script, passed as {variable}"
    return f"{variable}={value}"


FIXES: dict[str, Callable[[Run, Finding], Change | None]] = {
    "FLW-0024": lower_core_utilization,
    "GPL-0301": lower_core_utilization,
    "DPL-0036": full_core,
    "GRT-0116": lower_adjustment,
}


def propose(run: Run, dx: Diagnosis) -> tuple[Finding, Change] | None:
    if dx.cut:
        return None
    for f in dx.evidence:
        if f.severity != Severity.ERROR or f.code not in FIXES:
            continue
        change = FIXES[f.code](run, f)
        if change is not None:
            return f, change
    return None


@dataclass(frozen=True)
class TimingChange:
    variable: str
    new: str
    why: str  # printed as inferred
    observed: tuple[Observation, ...]
    effect: tuple[str, str, object]  # (Stage.id, observation kind, value or None) the re-run must show
    same_obs: tuple[str, ...]  # observation kinds that must match the original
    same_metrics: tuple[tuple[str, str], ...]  # (Stage.id, metric suffix) that must match
    keeps_netlist: bool = True  # False: judged only after a control run reproduced the original


def _observed(run: Run, stage: str, kind: str) -> list[Observation]:
    return [o for o in run.observations if o.stage == stage and o.kind == kind]


def incremental_repair(run: Run) -> TimingChange | None:
    stage = "5_1_grt"
    if not any(s.id == stage and s.log_end == "done" for s in run.stages) or _observed(run, stage, "repair_cmd"):
        return None
    why = (f"{stage} finished without logging a repair_timing command, so timing repair after global routing "
           f"seems to have been skipped; SKIP_INCREMENTAL_REPAIR=0 turns it on.")
    # the setting acts only at this stage, so everything measured before it must repeat
    order = next(s.order for s in run.stages if s.id == stage)
    earlier = tuple((s.id, suffix) for s in run.stages if s.order < order for suffix in _REPEATED_METRICS)
    return TimingChange("SKIP_INCREMENTAL_REPAIR", "0", why, (), (stage, "repair_cmd", None),
                        ("clock_period", "IFP-0107", "IFP-0102"), earlier)


def keep_abc_buffers(run: Run) -> TimingChange | None:
    stage = "2_1_floorplan"
    removed = _observed(run, stage, "RSZ-0026")
    if not removed or _observed(run, stage, "repair_cmd"):
        return None
    why = (f"{stage} removed {removed[-1].values[0]:g} buffers and logged no repair_timing command; "
           f"REMOVE_ABC_BUFFERS=0 keeps the buffers and runs repair_timing there instead.")
    return TimingChange("REMOVE_ABC_BUFFERS", "0", why, (removed[-1],), (stage, "repair_cmd", None),
                        ("clock_period", "IFP-0107", "IFP-0102"), ((stage, "design__io"),))


def area_script(run: Run) -> TimingChange | None:
    stage = "1_2_yosys"
    scripts = _observed(run, stage, "abc_script")
    passes = _observed(run, stage, "abc_pass_number")
    if not scripts or any(o.values[0] != "speed" for o in scripts) or not passes:
        return None
    why = (f"{stage} mapped the logic with ABC's speed script; ABC_AREA=1 uses the area script, which writes a "
           f"different netlist. It gave better setup slack on some designs and worse on others.")
    return TimingChange("ABC_AREA", "1", why, (*scripts, *passes), (stage, "abc_script", "area"), (), (),
                        keeps_netlist=False)


TIMING_FIXES: dict[str, Callable[[Run], TimingChange | None]] = {  # in the order they are tried
    "SKIP_INCREMENTAL_REPAIR": incremental_repair,
    "REMOVE_ABC_BUFFERS": keep_abc_buffers,
    "ABC_AREA": area_script,
}


def propose_timing(run: Run, dx: Diagnosis) -> list[TimingChange]:
    """The changes to try for a setup failure."""
    return applicable_timing(run, dx)[:_MAX_TRIES]


def applicable_timing(run: Run, dx: Diagnosis) -> list[TimingChange]:
    """Every change that applies to a setup failure, including those beyond the number tried."""
    if (dx.onset is None or dx.cut or run.metric(FINAL_STAGE, "timing__setup__ws") is None
            or any(f.severity == Severity.ERROR for f in run.findings)):
        return []
    return [c for fix in TIMING_FIXES.values() if (c := fix(run)) is not None]
