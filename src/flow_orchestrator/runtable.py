"""One line per stored run: what diagnose says of it, and its final numbers."""

from __future__ import annotations

import os
import textwrap
from collections import Counter
from dataclasses import dataclass

from . import compare, period, report
from .diagnosis import cause, cause_action, first_failure, format_hold, short_status
from .ingest import FoundRun, ingest, run_dirs
from .model import Run

_GROUPS = {"OK": "OK", "OK SO FAR": "OK SO FAR", "FAILURE FOUND": "failed", "INCOMPLETE, FAILURE FOUND": "failed",
           "INCOMPLETE": "incomplete", "NOT VERIFIED": "not verified"}
WIDTH = 110  # when stdout is not a terminal
_MIN_STATUS = 20
_SETUP_CAUSE = "setup timing"
# the largest miss, as a share of the clock period, that each bucket holds
_BUCKETS = (
    (0.01, "missed by 1% of the clock period or less"),
    (0.1, "by 1% to 10%"),
    (float("inf"), "by more than 10%"),
)
_UNKNOWN_SIZE = "size unknown"
_SETTINGS_ACTION = "(inferred) settings to try; they may not meet timing"
_LARGE_MISS_ACTION = "(inferred) where no setting is known, change the design or period"
_NOT_READ_ACTION = "see the reason given for each one"
_PASSING = ("OK", "OK SO FAR")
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
    cause: str | None  # None if the run passes
    miss: float | None = None  # setup miss as a share of the clock period, if it is a miss and both are known
    action: str | None = None  # what to do about the cause; this module's or the catalog's text, never a log's
    timing_step: str | None = None  # report.timing_step, for a run counted under setup timing
    period_reached: bool = False  # no setting is known, and period.reached gives a figure


def escaped(text: str) -> str:
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in text)


def _setup_miss(run: Run) -> float | None:
    ws, clock_period = compare.own_setup(run)
    if ws is None or ws >= 0 or clock_period is None:
        return None
    return -ws / clock_period


def read(found: FoundRun, label: str) -> tuple[Row, str | None]:
    """The row of one run, and why it could not be read if it could not."""
    name = f"{found.platform}/{found.design}/{found.tag}"
    try:
        logs, reports = run_dirs(found.flow_dir, found.platform, found.design, found.tag)
        run = ingest(found.platform, found.design, found.tag, logs, reports)
        dx = first_failure(run)
        summary = report.summarize(run, dx)
        group = _GROUPS[summary.status]
        why_not_passing = cause(dx)
        step = report.timing_step(run, dx) if why_not_passing == _SETUP_CAUSE else None
        row = Row(label, name, short_status(run, dx), group, summary.exit_code, compare.own_numbers(run),
                  period.time_unit(run), bool(run.stale), group == "OK" and run.layout is None,
                  why_not_passing, _setup_miss(run), cause_action(dx),
                  step, step == report.NO_SETTING and period.reached(run) is not None)
    except Exception as e:  # one bad run must not hide the others
        kind = type(e).__name__
        return Row(label, name, f"not read: {kind}", "not read", 3, None, None, False, False, "not read",
                   action=_NOT_READ_ACTION), str(e)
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


def grouped(rows: list[Row], design_column: bool = False) -> tuple[list[str], list[tuple[str | None, list[tuple[list[str], str]]]]]:
    """The column titles but status, and under each heading the cells and status of each run.

    With a design column there is one heading for each folder; without, one for each folder and design.
    """
    folders = _folders(rows)
    mixed = len({r.name for r in rows}) > 1
    # one group per folder and design, so that no design column takes width from the status
    groups: dict[tuple[str, str], list[tuple[str, Row]]] = {}
    for folder, group in folders.items():
        for run, row in sorted(group, key=lambda entry: entry[1].name):  # stable: runs keep their order
            groups.setdefault((folder, "" if design_column else row.name), []).append((run, row))
    entries = [entry for group in groups.values() for entry in group]
    titles, cells = ["run"], [[run] for run, _ in entries]
    if design_column and mixed:
        titles.append("design")
        for line, (_, row) in zip(cells, entries):
            line.append(_design(row.name))
    for title, field, shown in _COLUMNS:
        column = [_cell(r, field, shown) for _, r in entries]
        if any(cell != "-" for cell in column):
            titles.append(title)
            for line, cell in zip(cells, column):
                line.append(cell)

    headed = list(folders) != [""] or (mixed and not design_column)
    out, at = [], 0
    for (folder, name), group in groups.items():
        heading = None
        if headed:
            parts = [escaped(os.path.join(folder or ".", ""))] if list(folders) != [""] else []
            heading = "  ".join(parts + ([_design(name)] if mixed and not design_column else []))
        out.append((heading, [(line, escaped(row.status) + ("; has older files" if row.stale else ""))
                              for line, (_, row) in zip(cells[at:], group)]))
        at += len(group)
    return titles, out


def _table(rows: list[Row], width: int) -> list[str]:
    titles, groups = grouped(rows)
    table = _padded(titles, [cells for _, runs in groups for cells, _ in runs], 1)
    indent = "" if groups[0][0] is None else "  "
    out, at = [f"{indent}{table[0]}  status"], 1
    for heading, runs in groups:
        if heading is not None:
            out.append(heading)
        for line, (_, status) in zip(table[at:], runs):
            out += _wrapped(f"{indent}{line}  ", status, width)
        at += len(runs)
    return out


def listed(rows: list[Row], failures: bool) -> list[Row]:
    return [r for r in rows if r.group not in _PASSING] if failures else rows


def intro(rows: list[Row], failures: bool = False) -> list[str]:
    """The lines above the table."""
    counts = [f"{n} {group}" for group in _COUNTED if (n := sum(r.group == group for r in rows))]
    shown = listed(rows, failures)
    out = [f"{len(rows)} run{'' if len(rows) == 1 else 's'}: {', '.join(counts)}"]
    if hidden := len(rows) - len(shown):
        out.append(f"OK and OK SO FAR runs not listed: {hidden}")
    if not shown:
        return [*out, "No runs left to list"]
    names = {r.name for r in shown}
    times = period.times_of(r.unit for r in shown)
    return [*out, f"{_design(min(names))}, {times}" if len(names) == 1 else times]


def _largest_first(values) -> list[tuple[int, str]]:
    return sorted(((n, value) for value, n in Counter(values).items()), key=lambda entry: (-entry[0], entry[1]))


def causes(rows: list[Row]) -> list[tuple[int, str]]:
    """How many runs do not pass for each cause, the largest count first."""
    return _largest_first(r.cause for r in rows if r.cause is not None)


def action(rows: list[Row], text: str) -> str | None:
    """What to do about a cause."""
    if text == _SETUP_CAUSE:
        named = any(r.cause == text and r.timing_step.startswith("try ") for r in rows)
        return _SETTINGS_ACTION if named else None
    return next(r.action for r in rows if r.cause == text)


def _bucket(miss: float | None) -> str:
    if miss is None:
        return _UNKNOWN_SIZE
    # float noise must not move a miss of exactly a limit into the next bucket
    return next(text for limit, text in _BUCKETS if miss <= limit * (1 + 1e-9))


def sizes(rows: list[Row], text: str) -> list[tuple[int, str, list[tuple[int, str]], str | None]]:
    """How many of the runs counted under a setup timing cause miss by how much, what fix would try for how many
    of each size, and what else to do about it.

    Empty for other causes.
    """
    if text != _SETUP_CAUSE:
        return []
    groups = {}
    for r in rows:
        if r.cause == text:
            groups.setdefault(_bucket(r.miss), []).append(r)
    large = _BUCKETS[-1][1]
    return [(len(groups[name]), name, _largest_first(r.timing_step for r in groups[name]),
             _LARGE_MISS_ACTION if name == large and any(r.period_reached for r in groups[name]) else None)
            for name in (*(name for _, name in _BUCKETS), _UNKNOWN_SIZE) if name in groups]


def _cause_lines(rows: list[Row], width: int) -> list[str]:
    counts = causes(rows)
    if not counts:
        return []
    digits = len(str(counts[0][0]))
    out = ["Causes:"]
    for n, text in counts:
        out += _wrapped(f"  {n:>{digits}}  ", escaped(text), width)
        if do := action(rows, text):
            out += _wrapped(f"  {'':>{digits}}    next: ", do, width)
        for part, size, steps, do in sizes(rows, text):
            out += _wrapped(f"  {'':>{digits}}    {part:>{digits}}  ", size, width)
            for m, step in steps:
                out += _wrapped(f"  {'':>{digits}}    {'':>{digits}}  {m:>{digits}}  ", escaped(step), width)
            if do:
                out += _wrapped(f"  {'':>{digits}}    {'':>{digits}}  next: ", do, width)
    return out


def footnotes(rows: list[Row], failures: bool = False) -> list[str]:
    """The lines below the table."""
    shown = listed(rows, failures)
    every = " (counting all runs)" if len(shown) < len(rows) else ""
    out = []
    if stale := sum(r.stale for r in rows):
        out.append(f"Runs with files left from an earlier run: {stale}; no numbers are taken from those files{every}")
    if unchecked := sum(r.layout_unchecked for r in rows):
        out.append(f"OK runs whose merged layout was not checked: {unchecked}{every}")
    if shown:
        out += [_KEY, _DETAILS.format("DIR/RUN" if list(_folders(shown)) == [""] else "DIR/FOLDER/RUN")]
    return out


def lines(rows: list[Row], width: int = WIDTH, failures: bool = False) -> list[str]:
    shown = listed(rows, failures)
    table = _table(shown, width) if shown else []
    return [*intro(rows, failures), *_cause_lines(rows, width), *table, *footnotes(rows, failures)]


def exit_code(rows: list[Row], complete: bool) -> int:
    codes = {r.exit_code for r in rows}
    if 1 in codes:
        return 1
    if 3 in codes or not complete:
        return 3
    return 0 if rows else 2
