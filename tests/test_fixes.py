from pathlib import Path

import pytest

from flow_orchestrator.diagnosis import first_failure
from flow_orchestrator.fixes import propose
from flow_orchestrator.ingest import ingest, run_dirs

FIXTURES = Path(__file__).parent / "fixtures"

UTIL = "[INFO IFP-0107] Defining die area using utilization: {}% and aspect ratio: 1.\n"
AREA = "Design area 2785 um^2 {}% utilization.\n"
ERROR = "[ERROR GPL-0301] Utilization 132.117 % exceeds 100%.\n"


def _propose(run):
    return propose(run, first_failure(run))


def _fixture(name):
    logs, reports = run_dirs(FIXTURES / name, "nangate45", "gcd", "base")
    return ingest("nangate45", "gcd", "base", logs, reports)


def _synthetic(tmp_path, floorplan, place=ERROR):
    (tmp_path / "2_1_floorplan.log").write_text(floorplan)
    (tmp_path / "3_1_place_gp_skip_io.log").write_text(place)
    return ingest("sky130hd", "gcd", "base", tmp_path, tmp_path / "reports")


def test_high_util_fixture():
    finding, change = _propose(_fixture("nangate45_gcd_high_util"))
    assert finding.code == "FLW-0024"
    assert (change.variable, change.old, change.new) == ("CORE_UTILIZATION", "95", "45")
    assert [(o.source.name, o.line) for o in change.observed] == [
        ("2_1_floorplan.log", 15), ("2_4_floorplan_pdn.log", 11)]
    assert "95*50/102" in change.why


def test_sky130_gpl_0301(tmp_path):
    finding, change = _propose(_synthetic(tmp_path, UTIL.format("95.00") + AREA.format(124)))
    assert finding.code == "GPL-0301"
    assert (change.old, change.new) == ("95", "35")


@pytest.mark.parametrize("floorplan", [
    AREA.format(124),
    UTIL.format("95.00"),
    UTIL.format("95.00") + AREA.format(0),
    UTIL.format("10.00") + AREA.format(124),
    UTIL.format("40.00") + AREA.format(40),
    UTIL.format("40.00") + AREA.format(50),
], ids=["no IFP-0107", "no design area", "zero area", "new below 5", "new higher", "new equal"])
def test_does_not_apply(tmp_path, floorplan):
    assert _propose(_synthetic(tmp_path, floorplan)) is None


def test_last_utilization_line_counts(tmp_path):
    _, change = _propose(_synthetic(tmp_path, UTIL.format("50.00") + UTIL.format("95.00") + AREA.format(124)))
    assert (change.old, change.new) == ("95", "35")


def test_lines_after_failing_stage_do_not_count(tmp_path):
    run = _synthetic(tmp_path, "", ERROR + UTIL.format("95.00") + AREA.format(124))
    assert _propose(run) is None


def test_other_error_has_no_fix():
    assert _propose(_fixture("nangate45_gcd_util_75")) is None
