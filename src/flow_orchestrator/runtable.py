"""One line per stored run: what diagnose says of it, and its final numbers."""

from __future__ import annotations

import os
import textwrap
from dataclasses import dataclass

from . import compare, period, report
from .diagnosis import first_failure, format_hold, short_status
from .ingest import FoundRun, ingest, run_dirs

_GROUPS = {"OK": "OK", "OK SO FAR": "OK SO FAR", "FAILURE FOUND": "failed", "INCOMPLETE, FAILURE FOUND": "failed",
           "INCOMPLETE": "incomplete", "NOT VERIFIED": "not verified"}
WIDTH = 110  # when stdout is not a terminal
_MIN_STATUS = 20
_COUNTED = (*dict.fromkeys(_GROUPS.values()), "not read")
_COLUMNS = (
    ("clock", "clock", "{:g}".format),
    ("util", "core_util", "{:g}%".format),
    ("setup", "setup", format_hold),
    ("hold", "hold", format_hold),
    ("area", "area", "{:.0f}".format),
)
_KEY = "KEY: util = requested core utilization; setup, hold = final worst slack, negative is a miss"
_DETAILS = "Details of one run: flow-orch diagnose --flow-dir {} --platform P --design D --tag T"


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


def _design(name: str) -> str:
    return escaped(name.removesuffix("/base"))


def _folders(rows: list[Row]) -> dict[str, list[tuple[str, Row]]]:
    """The runs of each parent folder, each with the last part of its label."""
    folders = {}
    for row in rows:
        folder, run = os.path.split(row.label)
        folders.setdefault(folder, []).append((escaped(run), row))
    return folders


def _padded(titles: list[str], cells: list[list[str]], left: int) -> list[str]:
    """The title line and one line for each row of cells; the first `left` columns are aligned left."""
    widths = [max(map(len, column)) for column in zip(titles, *cells)]
    return ["  ".join(cell.ljust(w) if i < left else cell.rjust(w) for i, (cell, w) in enumerate(zip(line, widths)))
            for line in (titles, *cells)]


def _wrapped(start: str, status: str, width: int) -> list[str]:
    first, *rest = textwrap.wrap(status, max(width - len(start), _MIN_STATUS),
                                 break_long_words=False, break_on_hyphens=False)
    return [start + first, *(" " * len(start) + part for part in rest)]


def _table(folders: dict[str, list[tuple[str, Row]]], mixed: bool, width: int) -> list[str]:
    # one group per folder and design, so that no design column takes width from the status
    groups: dict[tuple[str, str], list[tuple[str, Row]]] = {}
    for folder, group in folders.items():
        for run, row in sorted(group, key=lambda entry: entry[1].name):  # stable: runs keep their order
            groups.setdefault((folder, row.name), []).append((run, row))
    entries = [entry for group in groups.values() for entry in group]
    titles, cells = ["run"], [[run] for run, _ in entries]
    for title, field, shown in _COLUMNS:
        column = [_cell(r, field, shown) for _, r in entries]
        if any(cell != "-" for cell in column):
            titles.append(title)
            for line, cell in zip(cells, column):
                line.append(cell)
    table = _padded(titles, cells, 1)

    headed = list(folders) != [""] or mixed
    indent = "  " if headed else ""
    out, at = [f"{indent}{table[0]}  status"], 1
    for (folder, name), group in groups.items():
        if headed:
            heading = [escaped(os.path.join(folder or ".", ""))] if list(folders) != [""] else []
            out.append("  ".join(heading + ([_design(name)] if mixed else [])))
        for line, (_, row) in zip(table[at:], group):
            status = escaped(row.status) + ("; has older files" if row.stale else "")
            out += _wrapped(f"{indent}{line}  ", status, width)
        at += len(group)
    return out


def lines(rows: list[Row], width: int = WIDTH) -> list[str]:
    counts = [f"{n} {group}" for group in _COUNTED if (n := sum(r.group == group for r in rows))]
    names = {r.name for r in rows}
    times = period.times_of(r.unit for r in rows)
    folders = _folders(rows)
    out = [f"{len(rows)} run{'' if len(rows) == 1 else 's'}: {', '.join(counts)}",
           f"{_design(min(names))}, {times}" if len(names) == 1 else times,
           *_table(folders, len(names) > 1, width)]
    if stale := sum(r.stale for r in rows):
        out.append(f"Runs with files left from an earlier run: {stale}; no numbers are taken from those files")
    if unchecked := sum(r.layout_unchecked for r in rows):
        out.append(f"OK runs whose merged layout was not checked: {unchecked}")
    return [*out, _KEY, _DETAILS.format("DIR/RUN" if list(folders) == [""] else "DIR/FOLDER/RUN")]


def exit_code(rows: list[Row], complete: bool) -> int:
    codes = {r.exit_code for r in rows}
    if 1 in codes:
        return 1
    if 3 in codes or not complete:
        return 3
    return 0 if rows else 2
