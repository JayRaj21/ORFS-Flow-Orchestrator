"""The single data model every part of the tool shares.

A Run is one ORFS result directory pair (logs + reports). Ingest fills it with
Stages (in flow order), Findings (things the flow said about itself) and
Measurements (numbers the flow recorded). Diagnosis reads a Run; fixes are
chosen by Finding.code and judged by re-ingesting the Run and comparing.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from pathlib import Path

# ORFS numbers its stages by phase: 1_* synth, 2_* floorplan, ... 
PHASES = {1: "synth", 2: "floorplan", 3: "place", 4: "cts", 5: "route", 6: "finish"}
FINAL_STAGE = "6_report"
_NO_PATHS = 1e38  # OpenSTA reports the slack of no paths as +/-1e39
# these have no step number, so they sort before steps that run earlier
_RUN_ORDER = {"1_synth": (1, 3, ""), FINAL_STAGE: (6, 1, "6_1_fill~")}


class Severity(enum.IntEnum):
    INFO = 0
    WARNING = 1
    ERROR = 2


@dataclass(frozen=True)
class Stage:
    id: str  # e.g. "3_3_place_gp"
    order: tuple  # sortable flow position
    phase: str  # "place", "cts", ...
    log: Path | None = None
    metrics_json: Path | None = None
    log_end: str | None = None  # "tmp", "no_footer", "no_table", "done"; None: not judged


def run_order(stage: Stage) -> tuple:
    return _RUN_ORDER.get(stage.id, stage.order)


@dataclass(frozen=True)
class Finding:
    stage: str  # Stage.id
    severity: Severity
    code: str  # tool message id, e.g. "FLW-0024" (stable key for the fix registry)
    message: str
    source: Path
    line: int


@dataclass(frozen=True)
class Measurement:
    stage: str
    name: str  # ORFS key, e.g. "cts__timing__setup__ws"
    value: float


@dataclass(frozen=True)
class Observation:
    stage: str  # Stage.id
    kind: str  # "IFP-0107", "IFP-0102", "IFP-0104", "DPL-0006", "design_area", "GRT-0020", "GRT-0021", "DRT-0155", "repair_start", "repair_final", "repair_cmd", "clock_period", "RSZ-0026", "openroad_version", "abc_script", "abc_pass_number", "rtlil_sha1", "fastroute_tcl", "GRT-0704", "yosys_module", "abc9_step", "abc_failed", "sdc_source"
    values: tuple  # parsed values (float or str) in the order the line prints them
    text: str  # the log line with whitespace collapsed
    source: Path
    line: int


@dataclass(frozen=True)
class PathCell:
    instance: str
    cell: str
    delay: float
    fanout: int


@dataclass(frozen=True)
class PathDetail:
    launch_edge: float
    launch_clock: float  # clock arrival at the startpoint, after the launch edge
    input_delay: float
    input_port_delay: float  # the port row's own delay, e.g. from set_driving_cell
    clk_to_output: float
    arrival: float
    capture_edge: float
    capture_clock: float
    required: float
    adjustments: tuple[tuple[str, float], ...]
    cells: tuple[PathCell, ...]


@dataclass(frozen=True)
class SetupPath:
    stage: str  # Stage.id
    section: str  # setup: "max" or "reg_to_reg"; hold: "min" or "min_reg_to_reg"
    group: str
    startpoint: str
    start_desc: str
    endpoint: str
    end_desc: str
    slack: float
    source: Path
    line: int  # the Startpoint: line
    detail: PathDetail | None


@dataclass(frozen=True)
class Sdc:
    commands: frozenset[str]  # without the port and object lists
    clocks: int  # create_clock commands
    clock: tuple[str, float] | None  # name and period, if there is exactly one
    clocks_known: bool  # False if the file was cut at the read limit, or a clock is created inside braces


@dataclass(frozen=True)
class DrcViolation:
    rule: str
    layer: str
    box: tuple[float, float, float, float]  # x1, y1, x2, y2
    sources: tuple[str, ...]  # as written, e.g. "net:clk"
    source: Path
    line: int  # the "violation type:" line


@dataclass(frozen=True)
class AntennaViolation:
    net: str
    pin: str  # instance/pin
    cell: str
    layer: str
    kind: str  # e.g. "side area"
    ratio: float
    required: float
    source: Path
    line: int  # the line marked (VIOLATED)


@dataclass
class Run:
    platform: str
    design: str
    tag: str
    logs_dir: Path
    reports_dir: Path
    stages: list[Stage] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    measurements: list[Measurement] = field(default_factory=list)
    observations: list[Observation] = field(default_factory=list)
    paths: list[SetupPath] = field(default_factory=list)
    synth: dict[str, str] = field(default_factory=dict)  # file name -> SHA-256, only for files that exist
    clock: tuple[str, float] | None = None  # name and period, if the latest SDC creates exactly one clock
    sdcs: dict[str, Sdc] = field(default_factory=dict)  # file name -> content, only for files that exist
    stale: tuple[str, ...] = ()  # Stage.id of steps whose files predate an earlier step's
    layout: bool | None = None  # whether the GDS merge wrote its layout; None: not checked
    # final routing DRC violations; None: the report is missing, unreadable or not understood
    drc: tuple[DrcViolation, ...] | None = None
    # final antenna violations; None: the report is missing, unreadable or not understood
    antennas: tuple[AntennaViolation, ...] | None = None

    def metric(self, stage_id: str, suffix: str) -> float | None:
        """The measured value; None if it was not recorded or there were no paths to measure."""
        value = self.recorded(stage_id, suffix)
        return None if value is None or abs(value) >= _NO_PATHS else value

    def recorded(self, stage_id: str, suffix: str) -> float | None:
        """The value as the flow wrote it, including the no-paths sentinel."""
        for m in self.measurements:
            if m.stage == stage_id and m.name.endswith(suffix):
                return m.value
        return None
