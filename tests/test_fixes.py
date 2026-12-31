import shutil
from pathlib import Path

import pytest

from flow_orchestrator.diagnosis import first_failure
from flow_orchestrator.fixes import (TIMING_FIXES, area_script, incremental_repair, keep_abc_buffers, propose,
                                     propose_timing)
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


@pytest.mark.parametrize("old,filled,new,higher", [
    ("95.00", 102, "45", "70"),
    ("90.00", 92, "45", "65"),
    ("95.00", 124, "35", "65"),
    ("40.00", 55, "35", None),
])
def test_higher_utilization(tmp_path, old, filled, new, higher):
    _, change = _propose(_synthetic(tmp_path, UTIL.format(old) + AREA.format(filled)))
    assert change.new == new
    if higher is None:
        assert change.higher is None
        return
    assert (change.higher.variable, change.higher.old, change.higher.new) == (change.variable, change.old, higher)
    assert change.higher.observed == change.observed and change.higher.same_design == change.same_design
    assert change.higher.check_kind == change.check_kind and f"gives {higher}," in change.higher.why


@pytest.mark.parametrize("old,filled,new,higher,between", [
    ("95.00", 102, "45", "70", "55"),
    ("90.00", 92, "45", "65", "55"),
    ("95.00", 124, "35", "65", "50"),
    ("55.00", 60, "45", "50", None),
])
def test_between_utilization(tmp_path, old, filled, new, higher, between):
    _, change = _propose(_synthetic(tmp_path, UTIL.format(old) + AREA.format(filled)))
    assert (change.new, change.higher.new) == (new, higher) and change.between is None
    third = change.higher.between
    if between is None:
        assert third is None
        return
    assert (third.variable, third.old, third.new) == (change.variable, change.old, between)
    assert third.observed == change.observed and third.same_design == change.same_design
    assert third.check_kind == change.check_kind and f"gives {between}," in third.why
    assert third.between is None and third.higher is None


def test_last_utilization_line_counts(tmp_path):
    _, change = _propose(_synthetic(tmp_path, UTIL.format("50.00") + UTIL.format("95.00") + AREA.format(124)))
    assert (change.old, change.new) == ("95", "35")


def test_lines_after_failing_stage_do_not_count(tmp_path):
    run = _synthetic(tmp_path, "", ERROR + UTIL.format("95.00") + AREA.format(124))
    assert _propose(run) is None


DPL_ERROR = "[ERROR DPL-0036] Detailed placement failed inside DPL.\n"
DPL_UTIL = "[INFO DPL-0006] Core area: 92079.56 um^2, Instances area: 87914.32 um^2, Utilization: {}%\n"
SIZED = UTIL.format("90.00") + "Design area 84546 um^2 92% utilization.\n"
RESIZED = "Design area 87914 um^2 95% utilization.\n"


def _dpl(tmp_path, place, resized=RESIZED):
    (tmp_path / "2_1_floorplan.log").write_text(SIZED)
    (tmp_path / "3_4_place_resized.log").write_text(resized)
    (tmp_path / "3_5_place_dp.log").write_text(place)
    return ingest("sky130hd", "picorv32", "base", tmp_path, tmp_path / "reports")


def test_dpl_0036_on_a_full_core(tmp_path):
    finding, change = _propose(_dpl(tmp_path, DPL_UTIL.format("95.5") + DPL_ERROR))
    assert finding.code == "DPL-0036"
    assert (change.variable, change.old, change.new) == ("CORE_UTILIZATION", "90", "45")
    assert [(o.source.name, o.kind) for o in change.observed] == [
        ("2_1_floorplan.log", "IFP-0107"), ("3_4_place_resized.log", "design_area"), ("3_5_place_dp.log", "DPL-0006")]
    assert "aiming for about 50% at 3_4_place_resized." in change.why


@pytest.mark.parametrize("utilization,proposed", [("90.0", True), ("89.9", False)])
def test_dpl_0036_threshold(tmp_path, utilization, proposed):
    assert (_propose(_dpl(tmp_path, DPL_UTIL.format(utilization) + DPL_ERROR)) is not None) == proposed


@pytest.mark.parametrize("place,resized", [
    (DPL_ERROR, RESIZED),
    (DPL_ERROR + DPL_UTIL.format("95.5"), RESIZED),
    (DPL_ERROR, RESIZED + DPL_UTIL.format("95.5")),
    (DPL_UTIL.format("95.0") + DPL_UTIL.format("60.0") + DPL_ERROR, RESIZED),
], ids=["no DPL-0006", "after the error", "earlier stage only", "last one is low"])
def test_dpl_0036_without_a_full_core(tmp_path, place, resized):
    assert _propose(_dpl(tmp_path, place, resized)) is None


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
    assert list(TIMING_FIXES) == ["SKIP_INCREMENTAL_REPAIR", "REMOVE_ABC_BUFFERS", "ABC_AREA"]


def test_incremental_repair_is_proposed():
    changes = _timing(FIXTURES / "nangate45_aes_base")
    assert [(c.variable, c.new) for c in changes] == [("SKIP_INCREMENTAL_REPAIR", "0")]


@pytest.mark.parametrize("name", ["nangate45_gcd_base", "nangate45_gcd_hold", "nangate45_gcd_util_75"])
def test_no_timing_fix(name):
    assert _timing(FIXTURES / name) == []


def _aes_log(tmp_path, stage):
    shutil.copytree(FIXTURES / "nangate45_aes_base", tmp_path / "run", copy_function=shutil.copyfile)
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


@pytest.mark.parametrize("name", ["asap7_gcd_base", "nangate45_ibex_tight_clock"])
def test_area_script_is_proposed(name):
    [change] = _timing(FIXTURES / name)
    assert (change.variable, change.new, change.keeps_netlist) == ("ABC_AREA", "1", False)
    assert change.effect == ("1_2_yosys", "abc_script", "area")
    assert [(o.source.name, o.kind) for o in change.observed] == [
        ("1_2_yosys.log", "abc_script"), ("1_2_yosys.log", "abc_pass_number")]
    assert change.same_obs == () and change.same_metrics == ()


def _ibex_copy(tmp_path, stage, old, new):
    shutil.copytree(FIXTURES / "nangate45_ibex_tight_clock", tmp_path / "run", copy_function=shutil.copyfile)
    log = next(tmp_path.glob(f"run/logs/*/*/*/{stage}.log"))
    assert old in log.read_text()
    log.write_text(log.read_text().replace(old, new))
    return _load(tmp_path / "run")


@pytest.mark.parametrize("stage,old,new", [
    ("1_2_yosys", "Using ABC speed script.", "Using ABC area script."),
    ("1_2_yosys", "Executing ABC pass", "Executing ABC_NEW pass"),
], ids=["area script", "no ABC pass"])
def test_area_script_does_not_apply(tmp_path, stage, old, new):
    assert area_script(_ibex_copy(tmp_path, stage, old, new)) is None


def test_only_the_first_two_candidates_are_tried(tmp_path):
    log = _aes_log(tmp_path, "1_2_yosys")
    with open(log, "a") as f:
        f.write("14. Executing ABC pass (technology mapping using ABC).\n")
    floorplan = log.with_name("2_1_floorplan.log")
    kept = [x for x in floorplan.read_text().splitlines() if not x.startswith("repair_timing")]
    floorplan.write_text("\n".join([*kept, "[INFO RSZ-0026] Removed 5 buffers.", ""]))
    run = _load(tmp_path / "run")
    assert all(fix(run) is not None for fix in TIMING_FIXES.values())
    assert [c.variable for c in propose_timing(run, first_failure(run))] == [
        "SKIP_INCREMENTAL_REPAIR", "REMOVE_ABC_BUFFERS"]


def _congested(tmp_path, percent="40", sources=("/x/fastroute.tcl",), warned=True):
    (tmp_path / "2_1_floorplan.log").write_text("".join(f"source {s}\n" for s in sources))
    warning = f"[WARNING GRT-0704] Try reduce the layer adjustment from {percent}% to 5%\n" if warned else ""
    (tmp_path / "5_1_grt.log").write_text(warning + "[ERROR GRT-0116] Global routing finished with congestion.\n")
    return ingest("sky130hd", "aes", "base", tmp_path, tmp_path / "reports")


@pytest.mark.parametrize("percent,values", [
    ("40", ["0.2", "0.1"]), ("25", ["0.2", "0.1"]), ("20", ["0.1"]), ("15", ["0.1"]), ("10", []),
])
def test_lower_adjustment(tmp_path, percent, values):
    proposal = _propose(_congested(tmp_path, percent))
    steps, step = [], proposal and proposal[1]
    while step:
        steps.append(step)
        step = step.then
    assert [s.new for s in steps] == values
    assert all((s.variable, s.old, s.script, s.rerun_script)
               == ("FASTROUTE_TCL", f"{int(percent) / 100:g}", "/x/fastroute.tcl", f"/work/fastroute_{s.new}.tcl")
               for s in steps)


@pytest.mark.parametrize("sources,warned", [
    (("/x/fastroute.tcl",), False),
    ((), True),
    (("/x/fastroute.tcl", "/y/fastroute.tcl"), True),
    (("fastroute.tcl",), True),
    (("/x/setRC.tcl",), True),
], ids=["no GRT-0704", "no script line", "two script lines", "relative path", "another script"])
def test_lower_adjustment_does_not_apply(tmp_path, sources, warned):
    assert _propose(_congested(tmp_path, sources=sources, warned=warned)) is None
