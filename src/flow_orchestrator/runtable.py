"""One line per stored run: what diagnose says of it, and its final numbers."""

from __future__ import annotations

from dataclasses import dataclass

from . import compare, period, report
from .diagnosis import first_failure, format_hold, short_status
from .ingest import FoundRun, ingest, run_dirs

_GROUPS = {"OK": "OK", "OK SO FAR": "OK SO FAR", "FAILURE FOUND": "failed", "INCOMPLETE, FAILURE FOUND": "failed",
           "INCOMPLETE": "incomplete", "NOT VERIFIED": "not verified"}
_COUNTED = (*dict.fromkeys(_GROUPS.values()), "not read")
_COLUMNS = (
    ("clock", "clock", "{:g}".format),
    ("util", "core_util", "{:g}%".format),
    ("setup", "setup", format_hold),
    ("hold", "hold", format_hold),
    ("area", "area", "{:.0f}".format),
)
_KEY = "KEY: util = requested core utilization; setup, hold = final worst slack, negative is a miss"
_DETAILS = "Details of one run: flow-orch diagnose --flow-dir DIR/RUN --platform P --design D --tag T"


@dataclass(frozen=True)
class Row:
    label: str
    name: str  # platform/design/tag
    status: str
    group: str
    exit_code: int  # as diagnose
    numbers: compare.Numbers | None
    unit: str | None
    stale: bool
    layout_unchecked: bool


def escaped(text: str) -> str:
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in text)


def read(found: FoundRun, label: str) -> tuple[Row, str | None]:
    """The row of one run, and why it could not be read if it could not."""
    name = f"{found.platform}/{found.design}/{found.tag}"
    try:
        logs, reports = run_dirs(found.flow_dir, found.platform, found.design, found.tag)
        run = ingest(found.platform, found.design, found.tag, logs, reports)
        dx = first_failure(run)
        summary = report.summarize(run, dx)
        group = _GROUPS[summary.status]
        row = Row(label, name, short_status(run, dx), group, summary.exit_code, compare.own_numbers(run),
                  period.time_unit(run), bool(run.stale), group == "OK" and run.layout is None)
    except Exception as e:  # one bad run must not hide the others
        kind = type(e).__name__
        return Row(label, name, f"not read: {kind}", "not read", 3, None, None, False, False), str(e)
    return row, None


def _cell(row: Row, field: str, shown) -> str:
    value = getattr(row.numbers, field) if row.numbers else None
    return "-" if value is None else shown(value)


def _table(rows: list[Row], mixed: bool) -> list[str]:
    left = [["run", *(escaped(r.label) for r in rows)]]
    if mixed:
        left.append(["design", *(escaped(r.name) for r in rows)])
    right = []
    for title, field, shown in _COLUMNS:
        cells = [_cell(r, field, shown) for r in rows]
        if any(cell != "-" for cell in cells):
            right.append([title, *cells])
    status = ["status", *(escaped(r.status) + ("; has older files" if r.stale else "") for r in rows)]
    padded = [[cell.ljust(max(map(len, column))) for cell in column] for column in left]
    padded += [[cell.rjust(max(map(len, column))) for cell in column] for column in right]
    return ["  ".join(cells) for cells in zip(*padded, status)]


def lines(rows: list[Row]) -> list[str]:
    counts = [f"{n} {group}" for group in _COUNTED if (n := sum(r.group == group for r in rows))]
    names = {r.name for r in rows}
    times = period.times_of(r.unit for r in rows)
    out = [f"{len(rows)} run{'' if len(rows) == 1 else 's'}: {', '.join(counts)}",
           f"{escaped(min(names))}, {times}" if len(names) == 1 else times,
           *_table(rows, len(names) > 1)]
    if stale := sum(r.stale for r in rows):
        out.append(f"Runs with files left from an earlier run: {stale}; no numbers are taken from those files")
    if unchecked := sum(r.layout_unchecked for r in rows):
        out.append(f"OK runs whose merged layout was not checked: {unchecked}")
    return [*out, _KEY, _DETAILS]


def exit_code(rows: list[Row], complete: bool) -> int:
    codes = {r.exit_code for r in rows}
    if 1 in codes:
        return 1
    if 3 in codes or not complete:
        return 3
    return 0 if rows else 2
