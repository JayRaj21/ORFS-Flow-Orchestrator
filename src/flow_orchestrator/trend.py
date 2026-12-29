"""Stage-by-stage timing, clock skew, DRC and antenna counts, and where they got worse.

This is a report, not a verdict: diagnosis.first_failure still decides whether a
run failed. A flag compares a stage with the previous stage that measured the
same number, so a dip that later recovers is still shown.
"""

from __future__ import annotations

from dataclasses import dataclass

from .model import Run, Severity

DEFAULT_THRESHOLD = 5.0  # percent

ABC_FLAG = "ABC failed"
_METRICS = ("setup__ws", "setup__tns", "hold__ws", "hold__tns")


@dataclass(frozen=True)
class Row:
    stage: str
    setup_ws: float | None
    setup_tns: float | None
    hold_ws: float | None
    hold_tns: float | None
    min_period: float | None  # 1/fmax, in seconds; only ever compared as a ratio
    errors: int
    skew: float | None  # setup clock skew, platform time unit
    drc: float | None  # routing DRC violations left after detailed routing
    antenna: float | None  # nets with antenna violations
    flags: tuple[str, ...]


def _worse_slack(name, value, prev):
    if value is None or value >= 0:
        return None
    if prev is None:
        return f"{name} negative at first measurement"
    if prev >= 0:
        return f"{name} turned negative"
    return None


def _worse_tns(name, value, prev, threshold):
    # only a total that was already negative; the crossing is covered by the slack flag
    if value is None or prev is None or prev >= 0 or value >= 0:
        return None
    grew = (value / prev - 1) * 100
    return f"{name} TNS {grew:.0f}% worse" if grew > threshold else None


def stage_rows(run: Run, threshold: float = DEFAULT_THRESHOLD) -> list[Row]:
    """Stages that measured something in the table, logged an error or had ABC fail, in flow order."""
    rows = []
    last: dict[str, float] = {}
    for st in run.stages:
        v = {m: run.metric(st.id, f"timing__{m}") for m in _METRICS}
        fmax = run.metric(st.id, "timing__fmax")
        period = 1 / fmax if fmax and fmax > 0 else None
        errors = sum(f.stage == st.id and f.severity == Severity.ERROR for f in run.findings)
        skew = run.metric(st.id, "clock__skew__setup")
        drc = run.metric(st.id, "route__drc_errors")
        antenna = run.metric(st.id, "antenna__violating__nets")
        abc = sum(o.stage == st.id and o.kind == "abc_failed" for o in run.observations)
        if all(x is None for x in (*v.values(), skew, drc, antenna)) and not errors and not abc:
            continue
        flags = [
            _worse_slack("setup", v["setup__ws"], last.get("setup__ws")),
            _worse_slack("hold", v["hold__ws"], last.get("hold__ws")),
            _worse_tns("setup", v["setup__tns"], last.get("setup__tns"), threshold),
            _worse_tns("hold", v["hold__tns"], last.get("hold__tns"), threshold),
        ]
        if period is not None and "period" in last:
            up = (period / last["period"] - 1) * 100
            if up > threshold:
                flags.append(f"min period up {up:.1f}%")
        if skew is not None and "skew" in last:
            if last["skew"] == 0:
                if skew != 0:
                    flags.append("clock skew appeared")
            else:
                up = (abs(skew / last["skew"]) - 1) * 100
                if up > threshold:
                    flags.append(f"clock skew up {up:.0f}%")
        # counts are flagged whenever nonzero, not only when they grow
        if drc:
            flags.append(f"{drc:.0f} routing DRC violation(s)")
        if antenna:
            flags.append(f"{antenna:.0f} net(s) with antenna violations")
        if errors:
            flags.append(f"{errors} error(s) logged")
        if abc:
            flags.append(f"{ABC_FLAG} {abc} time(s)")
        rows.append(Row(st.id, v["setup__ws"], v["setup__tns"], v["hold__ws"], v["hold__tns"],
                        period, errors, skew, drc, antenna, tuple(f for f in flags if f)))
        last.update({k: x for k, x in v.items() if x is not None})
        if period is not None:
            last["period"] = period
        if skew is not None:
            last["skew"] = skew
    return rows


def table_cells(rows: list[Row]) -> tuple[tuple[str, ...], list[tuple[str, ...]]]:
    headers = ("stage", "setup WS", "setup TNS", "hold WS", "hold TNS", "skew", "DRC", "antenna", "got worse")
    cells = [(r.stage,
              *("-" if x is None else f"{x:.4g}"
                for x in (r.setup_ws, r.setup_tns, r.hold_ws, r.hold_tns, r.skew)),
              *("-" if x is None else f"{x:.0f}" for x in (r.drc, r.antenna)),
              "; ".join(r.flags)) for r in rows]
    return headers, cells


def table_lines(rows: list[Row]) -> list[str]:
    if not rows:
        return ["no stage measured anything or logged an error"]
    headers, cells = table_cells(rows)
    widths = [max(len(c[i]) for c in [headers, *cells]) for i in range(len(headers) - 1)]

    def line(c):
        cols = [c[0].ljust(widths[0])] + [x.rjust(w) for x, w in zip(c[1:-1], widths[1:])]
        return "  ".join(cols + ([c[-1]] if c[-1] else []))

    return [line(c) for c in [headers, *cells]]
