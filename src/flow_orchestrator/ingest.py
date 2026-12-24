"""Turn an ORFS result directory into a Run, in one pass.

Stages are discovered from the log file names (ORFS's own numbering), so the
tool follows whatever stages this ORFS version actually ran. Findings come from
the tool message ids in the logs; numbers come from the per-stage metrics JSON
that ORFS already writes, not from scraping report text. A few INFO and report lines
are also read as observations, which only the cause-versus-symptom rules use.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .model import PHASES, Finding, Measurement, Observation, Run, Severity, Stage

_STAGE_RE = re.compile(r"^(\d+)(?:_(\d+))?_(.+)$")
_MSG_RE = re.compile(r"^\[(ERROR|WARNING)\s+([A-Z]+-\d+)\]\s*(.*)$")
_YOSYS_RE = re.compile(r"^(?:(?P<loc>\S+?:\d[\d.\-]*):\s+)?ERROR:\s*(?P<text>\S.*?)\s*$")
_TCL_RE = re.compile(r"^Error: (?P<text>[^\s,]+, \d+ \S.*?)\s*$")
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
)
_ROW = r"^\s*{}\s*\|(?:[^|]*\|){{5}}\s*([+-][\d.]+)%\s*\|\s*(-?[\d.]+)\s*\|[^|]*\|[^|]*\|\s*(\d+)\s*\|"
_OBS_PATTERNS += (
    # repair_timing progress table: first row (iteration 0) and the "final" row;
    # values are area growth %, worst negative slack (as logged), violating endpoints
    ("repair_start", re.compile(_ROW.format(r"0[*+]?"))),
    ("repair_final", re.compile(_ROW.format("final"))),
)
_STR_KINDS = {"GRT-0020", "GRT-0021", "DRT-0155"}


def discover_stages(logs_dir: Path) -> list[Stage]:
    stages: dict[str, Stage] = {}
    for p in logs_dir.iterdir():
        if p.suffix not in (".log", ".json"):
            continue
        m = _STAGE_RE.match(p.stem)
        if not m:
            continue
        major, minor = int(m.group(1)), int(m.group(2) or 0)
        sid = p.stem
        old = stages.get(sid)
        log = p if p.suffix == ".log" else (old.log if old else None)
        js = p if p.suffix == ".json" else (old.metrics_json if old else None)
        stages[sid] = Stage(
            sid, (major, minor, sid), PHASES.get(major, f"phase{major}"), log, js
        )
    return sorted(stages.values(), key=lambda s: s.order)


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
            m = _YOSYS_RE.match(line)
            if m:
                msg = f"{m['loc']}: {m['text']}" if m["loc"] else m["text"]
                out.append(
                    Finding(stage.id, Severity.ERROR, "YOSYS-ERROR", msg, stage.log, n)
                )
                continue
            m = _TCL_RE.match(line)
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
    except (OSError, json.JSONDecodeError):
        return []
    return [
        Measurement(stage.id, k, float(v))
        for k, v in data.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    ]


def run_dirs(flow_dir: Path, platform: str, design: str, tag: str) -> tuple[Path, Path]:
    return (flow_dir / "logs" / platform / design / tag,
            flow_dir / "reports" / platform / design / tag)


def ingest(platform: str, design: str, tag: str, logs_dir: Path, reports_dir: Path) -> Run:
    run = Run(platform, design, tag, Path(logs_dir), Path(reports_dir))
    run.stages = discover_stages(run.logs_dir)
    for st in run.stages:
        run.findings += _log_findings(st)
        run.measurements += _json_measurements(st)
        run.observations += _log_observations(st)
    return run
