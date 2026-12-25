import shutil
from pathlib import Path

import pytest

from flow_orchestrator.diagnosis import first_failure
from flow_orchestrator.fixes import TIMING_FIXES, incremental_repair, keep_abc_buffers, propose, propose_timing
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


def _load(root):
    platform, design, tag = next(root.glob("logs/*/*/*")).parts[-3:]
    logs, reports = run_dirs(root, platform, design, tag)
    return ingest(platform, design, tag, logs, reports)


def _timing(root):
    run = _load(root)
    return propose_timing(run, first_failure(run))


def test_timing_fixes_set_only_these_variables():
    assert list(TIMING_FIXES) == ["SKIP_INCREMENTAL_REPAIR", "REMOVE_ABC_BUFFERS"]


def test_incremental_repair_is_proposed():
    changes = _timing(FIXTURES / "nangate45_aes_base")
    assert [(c.variable, c.new) for c in changes] == [("SKIP_INCREMENTAL_REPAIR", "0")]


@pytest.mark.parametrize("name", ["nangate45_gcd_base", "asap7_gcd_base", "nangate45_ibex_tight_clock",
                                  "nangate45_gcd_hold", "nangate45_gcd_util_75"])
def test_no_timing_fix(name):
    assert _timing(FIXTURES / name) == []


def _aes_log(tmp_path, stage):
    shutil.copytree(FIXTURES / "nangate45_aes_base", tmp_path / "run")
    return run_dirs(tmp_path / "run", "nangate45", "aes", "base")[0] / f"{stage}.log"


def test_unfinished_route_stage_gives_no_incremental_repair(tmp_path):
    log = _aes_log(tmp_path, "5_1_grt")
    log.write_text("".join(x for x in log.read_text().splitlines(True) if not x.startswith("Elapsed time:")))
    assert incremental_repair(_load(tmp_path / "run")) is None


def test_repair_at_floorplan_gives_no_abc_fix(tmp_path):
    log = _aes_log(tmp_path, "2_1_floorplan")
    with open(log, "a") as f:
        f.write("[INFO RSZ-0026] Removed 5 buffers.\n")
    run = _load(tmp_path / "run")
    assert any(o.kind == "repair_cmd" and o.stage == "2_1_floorplan" for o in run.observations)
    assert keep_abc_buffers(run) is None


def test_logged_error_stops_timing_fixes(tmp_path):
    with open(_aes_log(tmp_path, "5_2_route"), "a") as f:
        f.write("[ERROR XYZ-0001] broken\n")
    assert _timing(tmp_path / "run") == []


def test_cut_off_run_gets_no_timing_fixes(tmp_path):
    log = _aes_log(tmp_path, "5_2_route")
    log.write_text("".join(x for x in log.read_text().splitlines(True) if not x.startswith("Elapsed time:")))
    run = _load(tmp_path / "run")
    assert first_failure(run).cut is not None and incremental_repair(run) is not None
    assert propose_timing(run, first_failure(run)) == []


def test_logged_error_stops_timing_fixes_whatever_the_diagnosis(tmp_path):
    clean = _load(FIXTURES / "nangate45_aes_base")
    with open(_aes_log(tmp_path, "5_2_route"), "a") as f:
        f.write("[ERROR XYZ-0001] broken\n")
    assert propose_timing(_load(tmp_path / "run"), first_failure(clean)) == []
