"""Link a first-failure error to an earlier stage whose own log lines explain it.

Only a few message ids have a rule. Each rule needs every one of its required
observations (numbers that earlier logs actually print) and returns None when
one is missing, so a missing or reworded line gives silence, not a guess.
Anything reasoned rather than observed is kept apart and printed as inferred.
"""

from __future__ import annotations

from dataclasses import dataclass

from .diagnosis import Diagnosis
from .model import Finding, Observation, Run, Severity

_CORE_TOLERANCE = 0.006
_REPAIR_COLUMNS = ("iteration | removed buffers | resized | inserted buffers | cloned | pin swaps | area | WNS | "
                   "StTNS | EnTNS | violating endpoints | worst endpoint")


@dataclass(frozen=True)
class Link:
    symptom: Finding  # the evidence finding being explained
    cause_stage: str  # Stage.id, strictly earlier than symptom.stage
    summary: str  # built only from observed values
    observed: tuple[Observation, ...]  # printed in flow order (stage index, line)
    inferred: tuple[str, ...]  # printed with "(inferred) " prefix


def _of_kind(run, kind):
    return [o for o in run.observations if o.kind == kind]


def _last(run, kind, before, idx):
    found = [o for o in _of_kind(run, kind) if idx[o.stage] < before]
    return found[-1] if found else None


def _floorplan_support(run, before, idx, kinds):
    return [o for o in (_last(run, k, before, idx) for k in kinds) if o is not None]


def _in_flow_order(observed, idx):
    return tuple(sorted(observed, key=lambda o: (idx[o.stage], o.line)))


def _dpl_0038(run, symptom, idx):
    s = symptom.stage
    before = idx[s]
    fails = [o for o in _of_kind(run, "DPL-0006") if o.stage == s and o.line < symptom.line]
    if not fails or not fails[-1].values[2] > 100:
        return None
    fail = fails[-1]
    fp = _last(run, "IFP-0102", before, idx)
    if fp is None or abs(fp.values[0] - fail.values[0]) > _CORE_TOLERANCE:
        return None
    prev = _last(run, "DPL-0006", before, idx)
    observed = _floorplan_support(run, before, idx, ("IFP-0107", "IFP-0104")) + [fp, fail]
    if prev is not None:
        observed.append(prev)
    summary = (f"core area {fp.values[0]:g} um^2 logged at {fp.stage} is unchanged at {s}, "
               f"where utilization reached {fail.values[2]:g}%")
    inferred = (f"The core size fixed at {fp.stage} did not change, and cell area added up to {s} no longer "
                f"fit in it; both a small core (floorplan sizing) and cell-area growth inside {s} are likely "
                f"contributors",)
    return Link(symptom, fp.stage, summary, _in_flow_order(observed, idx), inferred)


def _flw_0024(run, symptom, idx):
    s = symptom.stage
    before = idx[s]
    da = [o for o in _of_kind(run, "design_area") if idx[o.stage] < before]
    if not da or not da[-1].values[1] >= 100:
        return None
    last = da[-1]
    i = len(da) - 1
    while i > 0 and da[i - 1].values[1] >= 100:
        i -= 1
    onset = da[i]
    if onset is last:
        summary = f"logged design utilization was {last.values[1]:g}% at {last.stage}, before {s}"
    else:
        summary = (f"logged design utilization was {onset.values[1]:g}% at {onset.stage} "
                   f"and {last.values[1]:g}% at {last.stage}, before {s}")
    observed = _floorplan_support(run, before, idx, ("IFP-0107", "IFP-0102", "IFP-0104")) + [onset]
    if last is not onset:
        observed.append(last)
    inferred = (f"A core already logged as full at {onset.stage} is a likely cause; "
                f"{s} is where ORFS computes the placement density and refuses it",)
    return Link(symptom, onset.stage, summary, _in_flow_order(observed, idx), inferred)


def _drt_0155(run, symptom, idx):
    s = symptom.stage
    before = idx[s]
    d = next((o for o in _of_kind(run, "DRT-0155")
              if o.source == symptom.source and o.line == symptom.line), None)
    if d is None:
        return None
    for stage in reversed([st for st in run.stages if idx[st.id] < before]):
        lo = [o for o in _of_kind(run, "GRT-0020") if o.stage == stage.id]
        hi = [o for o in _of_kind(run, "GRT-0021") if o.stage == stage.id]
        if not lo or not hi:
            continue
        gmin, gmax = lo[-1].values[0], hi[-1].values[0]
        if (gmin, gmax) == (d.values[1], d.values[2]):
            return None
        summary = (f"global routing logged layers {gmin} to {gmax}, "
                   f"but detailed routing allows {d.values[1]} to {d.values[2]}")
        inferred = (f"The rejected guide was written by global routing at {stage.id}, which used a "
                    f"different layer range, so the layer settings seen there are a likely cause",)
        return Link(symptom, stage.id, summary, (lo[-1], hi[-1]), inferred)
    return None


@dataclass(frozen=True)
class Repair:
    """What repair_timing logged in the failing stage itself, before it gave up."""
    warning: Finding  # RSZ-0062
    summary: str  # built only from observed values
    observed: tuple[Observation, ...]


def _rsz_0062(run, warning):
    s = warning.stage
    finals = [o for o in _of_kind(run, "repair_final") if o.stage == s and o.line < warning.line]
    if not finals:
        return None
    final = finals[-1]
    starts = [o for o in _of_kind(run, "repair_start") if o.stage == s and o.line < final.line]
    if not starts:
        return None
    start = starts[-1]
    summary = (f"repair_timing at {s} started at WNS {start.values[1]:g} with {start.values[2]:g} violating "
               f"endpoints and stopped at WNS {final.values[1]:g} with {final.values[2]:g}, "
               f"after growing area {final.values[0]:+g}%")
    return Repair(warning, summary, (start, final))


def find_repairs(run: Run, dx: Diagnosis) -> list[Repair]:
    repairs = []
    for stage in dict.fromkeys((dx.first_failure, dx.onset)):
        if stage is None:
            continue
        warning = next((f for f in dx.evidence
                        if f.severity == Severity.WARNING and f.code == "RSZ-0062" and f.stage == stage), None)
        if warning is not None and (r := _rsz_0062(run, warning)) is not None:
            repairs.append(r)
    return repairs


def repair_brief(r: Repair) -> list[str]:
    start, final = r.observed
    w = r.warning
    return [f"REPAIR GAVE UP at {w.stage} ({w.source.name}:{w.line}, RSZ-0062): "
            f"worst slack {start.values[1]:.3f} -> {final.values[1]:.3f}"]


def repair_lines(r: Repair) -> list[str]:
    w = r.warning
    out = [f"REPAIR GAVE UP AT {w.stage} (RSZ-0062): {r.summary}", f"  columns: {_REPAIR_COLUMNS}"]
    out += [f"  observed {o.source.name}:{o.line}: {o.text}" for o in r.observed]
    out.append(f"  observed {w.source.name}:{w.line}: [WARNING RSZ-0062] {w.message}")
    return out


_RULES = {"DPL-0038": _dpl_0038, "FLW-0024": _flw_0024, "DRT-0155": _drt_0155}


def find_links(run: Run, dx: Diagnosis) -> list[Link]:
    if dx.first_failure is None:
        return []
    idx = {s.id: i for i, s in enumerate(run.stages)}
    links = []
    done = set()
    for f in dx.evidence:
        if (f.severity != Severity.ERROR or f.stage != dx.first_failure
                or f.code not in _RULES or f.code in done):
            continue
        done.add(f.code)
        link = _RULES[f.code](run, f, idx)
        if link is not None:
            links.append(link)
    return links


def link_lines(link: Link) -> list[str]:
    s = link.symptom
    out = [f"LIKELY SET EARLIER: {link.cause_stage} (for {s.code} at {s.stage}): {link.summary}"]
    out += [f"  observed {o.source.name}:{o.line}: {o.text}" for o in link.observed]
    out += [f"  (inferred) {t}" for t in link.inferred]
    return out


def link_brief(link: Link) -> list[str]:
    seen = ", ".join(f"{o.source.name}:{o.line}" for o in link.observed)
    return [f"LIKELY SET EARLIER (inferred): {link.cause_stage}", f"  {link.summary}", f"  see {seen}"]
