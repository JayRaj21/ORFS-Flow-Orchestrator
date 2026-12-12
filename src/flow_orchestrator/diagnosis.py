"""Deterministic diagnosis: where does this run first go wrong?

No LLM here. The later LLM layer receives this result and the Findings, so its
explanations are anchored to evidence this module already located.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .model import Finding, Run, Severity


@dataclass
class Diagnosis:
    first_failure: str | None  # Stage.id, or None if the run looks clean
    reason: str
    evidence: list[Finding] = field(default_factory=list)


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
    evidence = [f for f in run.findings if f.stage == onset]
    if onset != final:
        reason = (f"setup worst slack is negative from {onset} ({onset_v:.3f}) "
                  f"through the final measured stage {final} ({final_v:.3f})")
    else:
        reason = f"setup worst slack is negative at the final measured stage {final} ({final_v:.3f})"
    return Diagnosis(onset, reason, evidence)
