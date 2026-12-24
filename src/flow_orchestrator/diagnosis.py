"""Deterministic diagnosis: where does this run first go wrong?

No LLM here. The later LLM layer receives this result and the Findings, so its
explanations are anchored to evidence this module already located.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import catalog
from .model import Finding, Run, Severity

MATERIAL_RATIO = 2.0
MATERIAL_PERIOD_GROWTH = 0.01


@dataclass
class Diagnosis:
    first_failure: str | None  # Stage.id, or None if the run looks clean
    reason: str
    evidence: list[Finding] = field(default_factory=list)
    onset: str | None = None  # timing failures only: Stage.id where slack turned negative for good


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


def first_failure(run: Run) -> Diagnosis:
    for st in run.stages:  # flow order
        errors = [f for f in run.findings if f.stage == st.id and f.severity == Severity.ERROR]
        if errors:
            return Diagnosis(st.id, f"{len(errors)} error message(s) logged", errors)

    ws = [(st.id, v) for st in run.stages
          if (v := run.metric(st.id, "timing__setup__ws")) is not None]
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
