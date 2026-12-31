"""Turn an ORFS result directory into a Run, in one pass.

Stages are discovered from the log file names (ORFS's own numbering), so the
tool follows whatever stages this ORFS version actually ran. Findings come from
the tool message ids in the logs; numbers come from the per-stage metrics JSON
that ORFS already writes, not from scraping report text. A few log and report lines
are also read as observations, for the rules about causes and fixes and for the note on ABC failures.
Stage metrics still come from the JSON; report text supplies only setup and hold path detail and the final
routing DRC and antenna violations.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from .model import (PHASES, AntennaViolation, DrcViolation, Finding, Measurement, Observation, PathCell, PathDetail,
                    Run, Sdc, SetupPath, Severity, Stage, run_order)

_STAGE_RE = re.compile(r"^(\d+)(?:_(\d+))?_(.+)$")
_MSG_RE = re.compile(r"^\[(ERROR|WARNING)\s+([A-Z]+-\d+)\]\s*(.*)$")
_YOSYS_RE = re.compile(r"^(?:(?P<loc>\S+?:\d[\d.\-]*):\s+)?ERROR:\s*(?P<text>\S.*)$")
_TCL_RE = re.compile(r"^Error: (?P<text>[^\s,]+, \d+ \S.*)$")
_SCRIPT_RE = re.compile(r"^\[ERROR\]\s*(?P<text>.*)$")  # ORFS utility scripts give no id
_ID_RE = re.compile(r"\b[A-Z]+-\d+\b")
_OBS_PATTERNS = (
    ("IFP-0107", re.compile(r"^\[INFO IFP-0107\] Defining die area using utilization: ([\d.]+)%")),
    ("IFP-0102", re.compile(r"^\[INFO IFP-0102\] Core area:\s+([\d.]+) um\^2")),
    ("IFP-0104", re.compile(r"^\[INFO IFP-0104\] Effective utilization:\s+([\d.]+)")),
    ("DPL-0006", re.compile(
        r"^\[INFO DPL-0006\] Core area: ([\d.]+) um\^2, Instances area: ([\d.]+) um\^2, Utilization: ([\d.]+)%")),
    ("design_area", re.compile(r"^Design area ([\d.]+) um\^2 ([\d.]+)% utilization\.")),
    ("GRT-0020", re.compile(r"^\[INFO GRT-0020\] Min routing layer: (\S+)")),
    ("GRT-0021", re.compile(r"^\[INFO GRT-0021\] Max routing layer: (\S+)")),
    ("DRT-0155", re.compile(
        r"^\[ERROR DRT-0155\] .*? uses layer (\S+) \(\d+\) that is outside the allowed routing range"
        r" \[(\S+) \(\d+\), (\S+) \(\d+\)\]")),
    ("repair_cmd", re.compile(r"^repair_timing (-.*)$")),
    ("clock_period", re.compile(r"^Setting clock period to (\S+)")),
    ("RSZ-0026", re.compile(r"^\[INFO RSZ-0026\] Removed (\d+) buffers")),
    ("openroad_version", re.compile(r"^OpenROAD (v?\d\S*)")),
    ("abc_script", re.compile(r"^Using ABC (speed|area) script\.")),
    ("abc_pass_number", re.compile(r"^(\d+)\. Executing ABC pass")),
    ("rtlil_sha1", re.compile(r"^1_1_yosys_canonicalize\s+\.rtlil\s.*\s([0-9a-f]{20})$")),
    ("fastroute_tcl", re.compile(r"^source (/(?:\S*/)?[^/\s]*fastroute[^/\s]*\.tcl)\s*$")),
    ("GRT-0704", re.compile(r"^\[WARNING GRT-0704\] Try reduce the layer adjustment from ([\d.]+)% to ([\d.]+)%")),
    ("yosys_module", re.compile(r"^(\d+(?:\.\d+)*)\. Mapping module '(.+)'\.")),
    ("abc9_step", re.compile(r"^(\d+(?:\.\d+)*)\. Executing ABC9\.")),
    ("abc_failed", re.compile(r'^Warning: ABC: execution of command ".*" failed: return code (-?\d+)\.')),
    ("sdc_source", re.compile(r"^exec cp (\S+) \S+/1_synth\.sdc\s*$")),
)
_TMP_SUFFIX = ".tmp.log"  # ORFS renames it to .log when the step ends
_TABLE_RE = re.compile(r"^Log\s.*\bElapsed\b.*Peak Memory")  # ORFS appends it only after success
_NO_TABLE_RE = re.compile(r"_yosys_metrics$|^6_(1_merge|merge_|drc|lvs|cdl|write_net_rc|write_segment_rc)")
_SYNTH_SH_RE = re.compile(r"_yosys(_canonicalize)?$")  # synth.sh got the table much later than flow.sh
_ROW = r"^\s*{}\s*\|(?:[^|]*\|){{5}}\s*([+-][\d.]+)%\s*\|\s*(-?[\d.]+)\s*\|[^|]*\|[^|]*\|\s*(\d+)\s*\|"
_OBS_PATTERNS += (
    # repair_timing progress table: first row (iteration 0) and the "final" row;
    # values are area growth %, worst negative slack (as logged), violating endpoints
    ("repair_start", re.compile(_ROW.format(r"0[*+]?"))),
    ("repair_final", re.compile(_ROW.format("final"))),
)
_OUTPUT_DIRS = ("logs", "results", "reports", "objects")
_STR_KINDS = {"GRT-0020", "GRT-0021", "DRT-0155", "repair_cmd", "openroad_version", "abc_script", "rtlil_sha1", "fastroute_tcl",
              "yosys_module", "abc9_step", "abc_failed", "sdc_source"}

REPORTS = {
    "2_1_floorplan": "2_floorplan_final.rpt",
    "3_3_place_gp": "3_global_place.rpt",
    "3_4_place_resized": "3_resizer.rpt",
    "3_5_place_dp": "3_detailed_place.rpt",
    "4_1_cts": "4_cts_final.rpt",
    "5_1_grt": "5_global_route.rpt",
    "6_report": "6_finish.rpt",
}
# these two are not in REPORTS, which fix fingerprints; mid-route 5_route_drc.rpt-N.rpt files are never read
DRC_REPORT = "5_route_drc.rpt"
ANTENNA_REPORT = "drt_antennas.log"
SYNTH_FILES = ("1_synth.sdc", "1_2_yosys.v")  # the constraints and the netlist synthesis wrote
_LAYOUTS = ("6_final.gds", "6_final.oas")  # copied from the merge output, so written after its log
# constraints written after synthesis, latest first, each with the step that wrote it
_LATE_SDC_STAGES = {
    "6_final.sdc": "6_report",
    "6_1_fill.sdc": "6_1_fill",
    "5_route.sdc": "5_3_fillcell",
    "5_1_grt.sdc": "5_1_grt",
    "4_cts.sdc": "4_1_cts",
    "3_place.sdc": "3_5_place_dp",
    "2_floorplan.sdc": "2_4_floorplan_pdn",
    "2_1_floorplan.sdc": "2_1_floorplan",
}
LATE_SDCS = tuple(_LATE_SDC_STAGES)
SDC_STAGES = {**_LATE_SDC_STAGES, SYNTH_FILES[0]: "1_synth"}
STALE_SECONDS = 60
LAYOUT_SECONDS = 2
_MERGE_STAGE = "6_1_merge"
# any of these shows that the results of the finish phase are there
_FINAL_DATABASES = ("6_final.odb", "6_final.def")  # written before the merge
_FINAL_RESULTS = (*_LAYOUTS, *_FINAL_DATABASES)
# the netlist records where each source file was
_SRC_ATTR = rb'\(\* src = "[^"\\\n]*(?:\\.[^"\\\n]*)*" \*\)'
_SRC_ATTR_RE = re.compile(rb"(?m)^[ \t]*" + _SRC_ATTR + rb"\r?\n|" + _SRC_ATTR + rb" ?")
_OBJECTS_RE = re.compile(r"\[get_(?:ports|pins|nets|cells)\s+(?:\{[^{}]*\}|[^\[\]{}\s]+)\s*\]")
_EMPTY_LIST_RE = re.compile(r"\[list\s*\]")
_CLOCK_NAME_RE = re.compile(r"\s-name\s+(\S+)")
_CLOCK_PERIOD_RE = re.compile(r"\s-period\s+(\S+)")
_CLOCK_COMMANDS = ("create_clock", "create_generated_clock")
_CLOCK_COMMAND_RE = re.compile("|".join(_CLOCK_COMMANDS))
_REPORT_LIMIT = 8 * 1024 * 1024
_LINE_LIMIT = 4096
_DRC_TYPE_RE = re.compile(r"^violation type: (\S.*)$")
# each source is "kind:name"; OpenROAD writes an obstruction without a name, as "obstruction: "
_DRC_SRCS_RE = re.compile(r"^\tsrcs:((?: +[^\s:]+:\S*)*)$")
_DRC_COMMENT_RE = re.compile(r"^\tcomment:(?: .*)?$")
_DRC_BBOX_RE = re.compile(r"^\tbbox = \((\S+), (\S+)\) - \((\S+), (\S+)\) on Layer (\S+)$")
_ANTENNA_NET_RE = re.compile(r"^Net: *(\S+)$")
_ANTENNA_PIN_RE = re.compile(r"^  Pin: *(\S+) \((\S+)\)$")
_ANTENNA_LAYER_RE = re.compile(r"^    Layer: *(\S+)$")
_ANTENNA_RATIO_RE = re.compile(r"^      (Partial|Cumulative) area ratio: *(-?\d+(?:\.\d+)?)$")
_ANTENNA_REQUIRED_RE = re.compile(r"^      Required ratio: *(-?\d+(?:\.\d+)?)"
                                  r" \(((?:Gate|Side|Cumulative|Cumulative side) area)\)( \(VIOLATED\))?$")
_SECTIONS = {"report_checks -path_delay max": "max", "report_checks -path_delay max reg to reg": "reg_to_reg",
             "report_checks -path_delay min": "min", "report_checks -path_delay min reg to reg": "min_reg_to_reg"}
_SLACK_RE = re.compile(r"^\s*(-?\d+\.\d\d)\s+slack \((?:MET|VIOLATED)\)\s*$")
_END_RE = re.compile(r"^(\S+) \((.+)\)$")
_ROW_RE = re.compile(r"^(?P<nums>(?:-?\d+(?:\.\d+)?\s+)*)(?:(?P<edge>[\^v])\s+)?(?P<desc>\S.*)$")
_CLOCK_EDGE_RE = re.compile(r"^clock \S+ \((?:rise|fall) edge\)$")
_PIN_RE = re.compile(r"^(\S+) \((\S+)\)$")
_NET_RE = re.compile(r"^\S+ \(net\)$")
_TWO_DECIMALS_RE = re.compile(r"^-?\d+\.\d\d$")
_ADJUSTMENTS = ("clock reconvergence pessimism", "clock uncertainty", "output external delay",
                "library setup time", "library recovery time", "clock gating setup time",
                "library hold time", "library removal time", "clock gating hold time")
_TOTALS = ("data arrival time", "data required time")
_NAMED_ROWS = {"clock network delay (ideal)", "clock network delay (propagated)", "clock source latency",
               "input external delay", *_ADJUSTMENTS, *_TOTALS}


def discover_stages(logs_dir: Path) -> list[Stage]:
    stages: dict[str, Stage] = {}
    for p in logs_dir.iterdir():
        if p.suffix not in (".log", ".json"):
            continue
        sid = p.name.removesuffix(_TMP_SUFFIX) if p.name.endswith(_TMP_SUFFIX) else p.stem
        m = _STAGE_RE.match(sid)
        if not m:
            continue
        major, minor = int(m.group(1)), int(m.group(2) or 0)
        old = stages.get(sid)
        log = old.log if old else None
        js = old.metrics_json if old else None
        if p.suffix == ".json":
            js = p
        elif not (log and log.name.endswith(_TMP_SUFFIX)):
            log = p
        if log and log.name.endswith(_TMP_SUFFIX):
            js = None  # the JSON is from an older attempt
        stages[sid] = Stage(
            sid, (major, minor, sid), PHASES.get(major, f"phase{major}"), log, js
        )
    return sorted(stages.values(), key=lambda s: s.order)


@dataclass(frozen=True)
class FoundRun:
    flow_dir: Path
    platform: str
    design: str
    tag: str


def _natural(name: str) -> tuple:
    return tuple(int(part) if i % 2 else part for i, part in enumerate(re.split(r"(\d+)", name)))


def _found_order(run: FoundRun) -> tuple:
    names = ("logs", run.platform, run.design, run.tag)
    linked = any(os.path.islink(run.flow_dir.joinpath(*names[:n])) for n in range(1, len(names) + 1))
    return (linked, [_natural(part) for part in run.flow_dir.parts], *map(_natural, names[1:]))


def _runs_in(flow_dir: Path, unlisted: Callable[[OSError], None]) -> list[FoundRun]:
    def subdirs(path: Path) -> list[Path]:
        dirs = []
        try:
            with os.scandir(path) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir():
                            dirs.append(path / entry.name)
                    except OSError as e:
                        unlisted(e)
        except OSError as e:
            unlisted(e)
        return dirs

    found = []
    for platform in subdirs(flow_dir / "logs"):
        for design in subdirs(platform):
            for tag in subdirs(design):
                try:
                    has_logs = bool(discover_stages(tag))
                except OSError:
                    has_logs = True  # listed, so that it shows as unreadable
                if has_logs:
                    found.append(FoundRun(flow_dir, platform.name, design.name, tag.name))
    return found


def find_runs(root: Path) -> tuple[list[FoundRun], list[str], bool]:
    """The runs at or below root, what was not searched, and whether every directory could be listed."""
    found, problems, links = [], [], 0

    def unlisted(e: OSError) -> None:
        problems.append(str(e))

    for top, dirs, _ in os.walk(root, followlinks=False, onerror=unlisted):
        here = _runs_in(Path(top), unlisted) if "logs" in dirs else []
        if here:
            found += here
            dirs[:] = [d for d in dirs if d not in _OUTPUT_DIRS]
        links += sum(os.path.islink(os.path.join(top, d)) for d in dirs)
    problems = list(dict.fromkeys(problems))
    listed = not problems
    if links:
        problems.append(f"symlinked directories under {root} not searched: {links}")
    return sorted(found, key=_found_order), problems, listed


def stale_stages(stages: list[Stage], seconds: float = STALE_SECONDS) -> tuple[str, ...]:
    newest, out = 0.0, []
    for stage in sorted(stages, key=run_order):
        written = max(p.stat().st_mtime for p in (stage.log, stage.metrics_json) if p)
        if written < newest - seconds:
            out.append(stage.id)
        newest = max(newest, written)
    return tuple(out)


def without_stages(run: Run, ids: tuple[str, ...]) -> Run:
    def kept(items):
        return [x for x in items if x.stage not in ids]

    return replace(run, stages=[s for s in run.stages if s.id not in ids], findings=kept(run.findings),
                   measurements=kept(run.measurements), observations=kept(run.observations), paths=kept(run.paths))


def writes_table(stage_id: str) -> bool:
    return not _NO_TABLE_RE.search(stage_id)


def run_by_synth_sh(stage_id: str) -> bool:
    return bool(_SYNTH_SH_RE.search(stage_id))


def has_finished_log(stage: Stage) -> bool:
    return (stage.log.parent / f"{stage.id}.log").is_file()


def _log_end(stage: Stage) -> str | None:
    if not stage.log or stage.id.endswith("_lec_check"):
        return None
    if stage.log.name.endswith(_TMP_SUFFIX):
        return "tmp"
    footer = table = False
    with open(stage.log, errors="replace") as f:
        for line in f:
            footer = footer or line.startswith("Elapsed time:")
            table = table or bool(_TABLE_RE.match(line))
    if not footer:
        return "no_footer"
    return "done" if table or not writes_table(stage.id) else "no_table"


def _log_findings(stage: Stage) -> list[Finding]:
    out = []
    tcl = []
    if not stage.log:
        return out
    with open(stage.log, errors="replace") as f:
        for n, line in enumerate(f, 1):
            m = _MSG_RE.match(line)
            if m:
                out.append(
                    Finding(stage.id, Severity[m.group(1)], m.group(2),
                            m.group(3).strip(), stage.log, n)
                )
                continue
            m = _YOSYS_RE.match(line.rstrip())
            if m:
                msg = f"{m['loc']}: {m['text']}" if m["loc"] else m["text"]
                out.append(
                    Finding(stage.id, Severity.ERROR, "YOSYS-ERROR", msg, stage.log, n)
                )
                continue
            m = _SCRIPT_RE.match(line.rstrip())
            if m:
                out.append(
                    Finding(stage.id, Severity.ERROR, "SCRIPT-ERROR", m["text"], stage.log, n)
                )
                continue
            m = _TCL_RE.match(line.rstrip())
            if m:
                tcl.append((n, m["text"]))
    errs = {f.code for f in out if f.severity == Severity.ERROR}
    for n, text in tcl:
        if not set(_ID_RE.findall(text)) & errs:
            out.append(
                Finding(stage.id, Severity.ERROR, "TCL-ERROR", text, stage.log, n)
            )
    return sorted(out, key=lambda f: f.line)


def _log_observations(stage: Stage) -> list[Observation]:
    out = []
    if not stage.log:
        return out
    with open(stage.log, errors="replace") as f:
        for n, line in enumerate(f, 1):
            for kind, pat in _OBS_PATTERNS:
                m = pat.match(line)
                if not m:
                    continue
                try:
                    values = m.groups() if kind in _STR_KINDS else tuple(float(g) for g in m.groups())
                except ValueError:
                    break
                out.append(Observation(stage.id, kind, values, " ".join(line.split()), stage.log, n))
                break
    return out


def _json_measurements(stage: Stage) -> list[Measurement]:
    if not stage.metrics_json:
        return []
    try:
        data = json.loads(stage.metrics_json.read_text())
        if not isinstance(data, dict):
            return []
        return [
            Measurement(stage.id, k, float(v))
            for k, v in data.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
        ]
    except (OSError, ValueError, OverflowError):
        return []


def _path_row(line: str) -> tuple | None:
    """(kind, numbers, name, cell) for a row of a path listing, or None if unfamiliar."""
    m = _ROW_RE.match(line.strip())
    if not m:
        return None
    nums, desc = m["nums"].split(), m["desc"]
    cell = None
    if _NET_RE.match(desc):
        return ("net", (), desc, None) if not nums else None
    if _CLOCK_EDGE_RE.match(desc):
        kind, counts, name = "edge", (2, 3), desc
    elif desc in _NAMED_ROWS:
        kind, counts, name = "named", (1,) if desc in _TOTALS else (2,), desc
    elif m["edge"] and (pin := _PIN_RE.match(desc)):
        kind, counts, (name, cell) = "pin", (1, 3, 5), pin.groups()
    else:
        return None
    if len(nums) not in counts or not all(_TWO_DECIMALS_RE.match(n) for n in nums[-2:]):
        return None
    values = tuple(float(n) for n in nums)
    if not all(map(math.isfinite, values)):
        return None
    return kind, values, name, cell


def _instance(pin: str) -> str:
    return pin.rsplit("/", 1)[0]


def _named(rows: list[tuple], label: str) -> float:
    return sum(nums[0] for kind, nums, name, _ in rows if kind == "named" and name == label)


def _is_driver(row: tuple) -> bool:
    kind, nums, _, cell = row
    return kind == "pin" and len(nums) == 5 and cell not in ("in", "out")


def _merged_cells(drivers: list[tuple]) -> tuple[PathCell, ...]:
    cells: list[PathCell] = []
    for _, nums, pin, cell in drivers:
        inst, fanout, delay = _instance(pin), int(nums[0]), nums[-2]
        if cells and cells[-1].instance == inst:
            delay += cells.pop().delay
        cells.append(PathCell(inst, cell, delay, fanout))
    return tuple(cells)


def _path_detail(lines: list[str], startpoint: str, start_desc: str, slack: float,
                 hold: bool) -> PathDetail | None:
    rows = []
    for line in lines:
        if not line.strip("- "):
            continue
        row = _path_row(line)
        if row is None:
            return None
        rows.append(row)
    totals = [next((i for i, r in enumerate(rows) if r[2] == label), None) for label in _TOTALS]
    a, r = totals
    if a is None or r is None or r < a:
        return None
    launch, capture = rows[:a], rows[a + 1:r]
    launch_edge = next((row[1][-1] for row in launch if row[0] == "edge"), None)
    capture_edge = next((row[1][-1] for row in capture if row[0] == "edge"), None)
    if launch_edge is None or capture_edge is None:
        return None

    input_port = start_desc.startswith("input port")
    start = next((i for i, (kind, _, pin, cell) in enumerate(launch)
                  if kind == "pin" and (pin == startpoint and cell == "in" if input_port
                                        else _instance(pin) == startpoint)), None)
    if start is None:
        return None
    drivers = [row for row in launch[start + 1:] if _is_driver(row)]
    port_delay = 0.0
    if input_port:
        # With -reference_pin the clock arrives through expanded clock-tree rows, not a named delay row.
        at = next((i for i, row in enumerate(launch) if row[2] == "input external delay"), start)
        before = next((row[1][-1] for row in reversed(launch[:at]) if row[1]), None)
        if before is None:
            return None
        launch_clock = before - launch_edge
        clk_to_output = 0.0
        if len(launch[start][1]) > 1:
            port_delay = launch[start][1][-2]
    else:
        launch_clock = launch[start][1][-1] - launch_edge
        own = [row for row in drivers if _instance(row[2]) == startpoint]
        if not own:
            return None
        clk_to_output = sum(row[1][-2] for row in own)
        drivers = [row for row in drivers if _instance(row[2]) != startpoint]

    first = next((i for i, row in enumerate(capture) if row[2] in _ADJUSTMENTS), len(capture))
    if first < next(i for i, row in enumerate(capture) if row[0] == "edge"):
        return None
    capture_clock = next(row[1][-1] for row in reversed(capture[:first]) if row[1]) - capture_edge
    arrival, required = rows[a][1][0], rows[r][1][0]
    if abs((arrival - required if hold else required - arrival) - slack) > 0.015:
        return None
    return PathDetail(
        launch_edge, launch_clock, _named(launch, "input external delay"), port_delay, clk_to_output, arrival,
        capture_edge, capture_clock, required,
        tuple((row[2], row[1][0]) for row in capture if row[2] in _ADJUSTMENTS),
        _merged_cells(drivers))


def _path_block(stage: str, section: str, source: Path, lineno: int, block: list[str]) -> SetupPath | None:
    def find(prefix):
        return next((i for i, x in enumerate(block) if x.startswith(prefix)), None)

    e, g, t = find("Endpoint:"), find("Path Group:"), find("Path Type:")
    s = next((i for i, x in enumerate(block) if _SLACK_RE.match(x)), None)
    path_type = "min" if section.startswith("min") else "max"
    if None in (e, g, t, s) or not e < g < t < s or block[t].split(":", 1)[1].strip() != path_type:
        return None

    def end(lines):
        return _END_RE.match(" ".join(x.strip() for x in lines).split(":", 1)[1].strip())

    start, stop = end(block[:e]), end(block[e:g])
    if not start or not stop:
        return None
    slack = float(_SLACK_RE.match(block[s])[1])
    detail = None
    if section in ("max", "min"):
        rule = next((i for i in range(t + 1, s) if block[i].startswith("---")), None)
        if rule is not None:
            detail = _path_detail(block[rule + 1:s], start[1], start[2], slack, section == "min")
    return SetupPath(stage, section, block[g].split(":", 1)[1].strip(), start[1], start[2], stop[1], stop[2],
                     slack, source, lineno, detail)


def _parse_report(stage: str, source: Path, text: str) -> list[SetupPath]:
    lines = [x if len(x) <= _LINE_LIMIT else "?" for x in text.split("\n")]
    blocks = []  # (section, index of the Startpoint: line, lines)
    section = block = None
    for i, line in enumerate(lines):
        if line.startswith("===="):
            block = None
            title = lines[i + 1].rstrip() if i + 2 < len(lines) and lines[i + 2].startswith("----") else ""
            section = next((v for k, v in _SECTIONS.items() if title.endswith(k)), None)
        elif section and line.startswith("Startpoint:"):
            block = [line]
            blocks.append((section, i, block))
        elif block is not None:
            block.append(line)
    paths = (_path_block(stage, sec, source, i + 1, b) for sec, i, b in blocks)
    return [p for p in paths if p is not None]


def _report_paths(run: Run) -> list[SetupPath]:
    paths = []
    for st in run.stages:
        if st.id not in REPORTS:
            continue
        report = run.reports_dir / REPORTS[st.id]
        try:
            if not report.is_file():
                continue
            with open(report, "rb") as f:
                text = f.read(_REPORT_LIMIT).decode(errors="replace")
        except OSError:
            continue
        paths += _parse_report(st.id, report, text)
    return paths


def _report_lines(path: Path) -> list[str] | None:
    """The report's lines, right-stripped, or None if it is missing, unreadable or too large."""
    try:
        if not path.is_file():
            return None
        with open(path, "rb") as f:
            data = f.read(_REPORT_LIMIT + 1)
    except OSError:
        return None
    if len(data) > _REPORT_LIMIT:
        return None
    lines = data.decode(errors="replace").split("\n")
    if any(len(line) > _LINE_LIMIT for line in lines):
        return None
    return [line.rstrip() for line in lines]


def _read_drc(path: Path) -> tuple[DrcViolation, ...] | None:
    """Every violation the report lists, or None unless all of it is understood."""
    if (lines := _report_lines(path)) is None:
        return None
    out, entry = [], []  # entry: (line number, match) of each line of the entry so far
    commented = False  # one comment may come between the sources and the box
    for n, line in enumerate(lines, 1):
        if not line:
            continue
        if len(entry) == 2 and not commented and _DRC_COMMENT_RE.match(line):
            commented = True
            continue
        m = (_DRC_TYPE_RE, _DRC_SRCS_RE, _DRC_BBOX_RE)[len(entry)].match(line)
        if not m:
            return None
        entry.append((n, m))
        if len(entry) < 3:
            continue
        (start, kind), (_, srcs), (_, bbox) = entry
        try:
            x1, y1, x2, y2 = (float(g) for g in bbox.groups()[:4])
        except ValueError:
            return None
        if not all(map(math.isfinite, (x1, y1, x2, y2))) or x1 > x2 or y1 > y2:
            return None
        out.append(DrcViolation(kind[1], bbox[5], (x1, y1, x2, y2), tuple(srcs[1].split()), path, start))
        entry, commented = [], False
    return None if entry else tuple(out)


def _read_antennas(path: Path) -> tuple[AntennaViolation, ...] | None:
    """Every ratio the report marks as violated, or None unless all of it is understood."""
    if (lines := _report_lines(path)) is None:
        return None
    out = []
    nets, pins, layers = set(), set(), set()
    net = pin = cell = layer = None
    pending = None  # (label, value) of an area ratio whose required ratio comes next
    for n, line in enumerate(lines, 1):
        if not line:
            continue
        if pending:
            m = _ANTENNA_REQUIRED_RE.match(line)
            label, ratio = pending
            if not m or m[2].startswith("Cumulative") != (label == "Cumulative"):
                return None
            required = float(m[1])
            if not math.isfinite(required):
                return None
            if m[3]:
                if required <= 0 or ratio < required:
                    return None
                out.append(AntennaViolation(net, pin, cell, layer, m[2].lower(), ratio, required, path, n))
            pending = None
        elif layer and (m := _ANTENNA_RATIO_RE.match(line)):
            pending = m[1], float(m[2])
            if not math.isfinite(pending[1]):
                return None
        elif pin and (m := _ANTENNA_LAYER_RE.match(line)):
            if m[1] in layers:
                return None
            layer = m[1]
            layers.add(layer)
        elif net and (m := _ANTENNA_PIN_RE.match(line)):
            if m[1] in pins:
                return None
            pin, cell = m.groups()
            pins.add(pin)
            layer, layers = None, set()
        elif m := _ANTENNA_NET_RE.match(line):
            if m[1] in nets:
                return None
            net = m[1]
            nets.add(net)
            pin, layer, pins = None, None, set()
        else:
            return None
    return None if pending else tuple(out)


def _synth_digests(results_dir: Path) -> dict[str, str]:
    out = {}
    for name in (*SYNTH_FILES, *LATE_SDCS):
        path = results_dir / name
        try:
            if path.is_file():
                data = path.read_bytes()
                if name.endswith(".v"):
                    data = _SRC_ATTR_RE.sub(b"", data)
                out[name] = hashlib.sha256(data).hexdigest()
        except OSError:
            continue
    return out


def _period(command: str) -> float | None:
    period = _CLOCK_PERIOD_RE.search(command)
    if not period:
        return None
    try:
        value = float(period[1])
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


def _only_clock(commands: list[str]) -> tuple[str, float] | None:
    if len(commands) != 1:
        return None
    name, value = _CLOCK_NAME_RE.search(commands[0]), _period(commands[0])
    return (name[1], value) if name and value else None


def shortest_period(sdc: Sdc) -> float | None:
    """None if the SDC has no clock, or a clock whose period is not known."""
    if not sdc.clocks_known:
        return None
    for command in sdc.commands:
        words = command.split()
        mentions = len(_CLOCK_COMMAND_RE.findall(command))
        if mentions and (mentions > 1 or words[0] not in _CLOCK_COMMANDS):
            return None
        # a multiplied or edge-defined generated clock can be faster than any period written; options may be shortened
        if words[0] == "create_generated_clock" and any(w.startswith(("-mu", "-e")) for w in words):
            return None
    periods = [_period(c) for c in sdc.commands if c.split()[0] == "create_clock"]
    return min(periods) if periods and all(periods) else None


def _read_sdc(path: Path) -> Sdc | None:
    try:
        if not path.is_file():
            return None
        with open(path, "rb") as f:
            data = f.read(_REPORT_LIMIT + 1)
    except OSError:
        return None
    text = data[:_REPORT_LIMIT].decode(errors="replace")
    commands, depth, clocks_known = [], 0, len(data) <= _REPORT_LIMIT
    for line in text.replace("\\\n", " ").split("\n"):
        words = _EMPTY_LIST_RE.sub("", _OBJECTS_RE.sub("", line)).split()
        if words and not words[0].startswith("#"):
            command = " ".join(words)
            commands.append(command)
            # a clock created inside braces may not be created at all
            clocks_known = clocks_known and not (depth > 0 and _CLOCK_COMMAND_RE.search(command))
            depth += command.count("{") - command.count("}")
    clocks = [c for c in commands if c.split()[0] == "create_clock"]
    return Sdc(frozenset(commands), len(clocks), _only_clock(clocks), clocks_known)


def run_dirs(flow_dir: Path, platform: str, design: str, tag: str) -> tuple[Path, Path]:
    return (flow_dir / "logs" / platform / design / tag,
            flow_dir / "reports" / platform / design / tag)


def _results_dir(logs_dir: Path, platform: str, design: str, tag: str) -> Path:
    # logs_dir is <flow>/logs/<platform>/<design>/<tag>
    return logs_dir.parent.parent.parent.parent / "results" / platform / design / tag


def has_layout(run: Run, merge_log: Path, tolerance: float) -> bool:
    """A complete merged layout no older than the merge log and the final database."""
    results = _results_dir(run.logs_dir, run.platform, run.design, run.tag)
    written = [merge_log, *(p for name in _FINAL_DATABASES if (p := results / name).is_file())]
    since = max(p.stat().st_mtime for p in written) - tolerance
    return any(_complete_layout(results / name, since) for name in _LAYOUTS)


def _complete_layout(layout: Path, since: float) -> bool:
    if not layout.is_file():
        return False
    st = layout.stat()
    merged = layout.with_name(f"6_1_merged{layout.suffix}")  # what the layout is copied from
    return st.st_size > 0 and st.st_mtime >= since and (not merged.is_file() or merged.stat().st_size == st.st_size)


def _layout_state(run: Run) -> bool | None:
    log = next((s.log for s in run.stages if s.id == _MERGE_STAGE and s.log), None)
    if log is None:
        return None
    if _MERGE_STAGE in run.stale:
        return False
    try:
        if has_layout(run, log, LAYOUT_SECONDS):
            return True
        results = _results_dir(run.logs_dir, run.platform, run.design, run.tag)
        return False if any((results / name).is_file() for name in _FINAL_RESULTS) else None
    except OSError:
        return None


def ingest(platform: str, design: str, tag: str, logs_dir: Path, reports_dir: Path) -> Run:
    run = Run(platform, design, tag, Path(logs_dir), Path(reports_dir))
    run.stages = [replace(st, log_end=_log_end(st)) for st in discover_stages(run.logs_dir)]
    for st in run.stages:
        run.findings += _log_findings(st)
        run.measurements += _json_measurements(st)
        run.observations += _log_observations(st)
    run.paths = _report_paths(run)
    run.drc = _read_drc(run.reports_dir / DRC_REPORT)
    run.antennas = _read_antennas(run.reports_dir / ANTENNA_REPORT)
    results = _results_dir(run.logs_dir, platform, design, tag)
    run.synth = _synth_digests(results)
    run.sdcs = {name: sdc for name in SDC_STAGES if (sdc := _read_sdc(results / name))}
    latest = next((run.sdcs[name] for name in LATE_SDCS if name in run.sdcs), None)
    run.clock = latest and latest.clock
    run.stale = stale_stages(run.stages)
    run.layout = _layout_state(run)
    return run


def ingest_rerun(work_dir: Path, platform: str, design: str, tag: str) -> Run:
    """The Run a re-run left in its work directory, empty if it wrote no logs."""
    logs, reports = run_dirs(work_dir, platform, design, tag)
    if logs.is_dir():
        return ingest(platform, design, tag, logs, reports)
    return Run(platform, design, tag, logs, reports)
