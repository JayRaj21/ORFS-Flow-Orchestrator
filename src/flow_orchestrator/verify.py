"""Judge a re-run against the original run. Pure comparison of two ingested Runs."""

from __future__ import annotations

import math
from dataclasses import dataclass

from .diagnosis import first_failure
from .fixes import Change
from .model import Finding, Run, Severity

_SLACK = "timing__setup__ws"
_REL_TOL = 1e-6
_GONE = "ORIGINAL FAILURE GONE, BUT THE RUN STILL FAILS"


@dataclass(frozen=True)
class Verdict:
    kind: str  # "fixed", "still_fails", "not_fixed", "inconclusive"
    headline: str
    notes: tuple[str, ...] = ()


def _inconclusive(why: str, *notes: str) -> Verdict:
    return Verdict("inconclusive", f"INCONCLUSIVE: {why}", notes)


def _cannot_show(target: Finding) -> str:
    return (f"the original run stopped at {target.stage}, so it cannot show whether this was there "
            f"before the change")


def judge(original: Run, target: Finding, change: Change, rerun: Run, status: int | None,
          timed_out: bool) -> Verdict:
    if timed_out:
        return _inconclusive("the re-run timed out")
    if not any(s.log for s in rerun.stages):
        return _inconclusive("the re-run wrote no stage logs; see make.out")

    order = {s.id: s.order for s in rerun.stages}
    errors = sorted((f for f in rerun.findings if f.severity == Severity.ERROR),
                    key=lambda f: order[f.stage])

    checks = [o for o in rerun.observations if o.kind == change.check_kind]
    if not checks or not all(math.isclose(o.values[0], float(change.new)) for o in checks):
        notes = (f"the re-run logged an error at {errors[0].stage}",) if errors else ()
        return _inconclusive(f"the change to {change.variable} did not take effect", *notes)

    notes: list[str] = []
    differs = []
    compared = False
    check = checks[0]
    for suffix in change.same_design:
        a, b = original.metric(check.stage, suffix), rerun.metric(check.stage, suffix)
        if a is None or b is None:
            notes = ["same-design check not possible"]
        else:
            compared = True
            if not math.isclose(a, b, rel_tol=_REL_TOL):
                differs.append(f"{suffix} at {check.stage} was {a:g} originally and {b:g} in the re-run")
    if differs:
        return _inconclusive("not the same design or constraints as the original run, "
                             "probably a missing VAR=value", *differs)

    same = next((f for f in errors if f.code == target.code), None)
    if same is not None:
        return Verdict("not_fixed", f"NOT FIXED: {target.code} is still logged at {same.stage}", tuple(notes))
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
    if not any(s.phase == "finish" and rerun.metric(s.id, _SLACK) is not None for s in rerun.stages):
        return _inconclusive("no setup slack was recorded at any finish stage", *notes)

    dx = first_failure(rerun)
    if dx.first_failure is not None:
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
    return Verdict("fixed", f"FIXED: {target.code} is gone and no error or setup timing failure was found",
                   tuple(notes))
