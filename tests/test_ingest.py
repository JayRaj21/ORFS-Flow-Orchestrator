import json
import shutil
from pathlib import Path

from flow_orchestrator.diagnosis import first_failure
from flow_orchestrator.ingest import ingest, run_dirs


def _mk(tmp_path, files):
    logs = tmp_path / "logs"
    logs.mkdir()
    for name, body in files.items():
        (logs / name).write_text(body if isinstance(body, str) else json.dumps(body))
    return ingest("p", "d", "t", logs, tmp_path / "reports")


def test_stages_sorted_in_flow_order(tmp_path):
    run = _mk(tmp_path, {"4_1_cts.log": "", "2_1_floorplan.log": "", "3_3_place_gp.log": "",
                         "3_1_place_gp_skip_io.log": "", "1_synth.log": ""})
    assert [s.id for s in run.stages] == [
        "1_synth", "2_1_floorplan", "3_1_place_gp_skip_io", "3_3_place_gp", "4_1_cts"]
    assert run.stages[2].phase == "place"


def test_first_error_wins_over_later_timing(tmp_path):
    run = _mk(tmp_path, {
        "3_1_place_gp_skip_io.log": "[ERROR FLW-0024] Place density exceeds 1.0\n",
        "4_1_cts.json": {"cts__timing__setup__ws": -0.5}})
    dx = first_failure(run)
    assert dx.first_failure == "3_1_place_gp_skip_io"
    assert dx.evidence[0].code == "FLW-0024"


def test_negative_slack_found_when_no_errors(tmp_path):
    run = _mk(tmp_path, {
        "3_5_place_dp.json": {"detailedplace__timing__setup__ws": 0.1},
        "4_1_cts.json": {"cts__timing__setup__ws": -0.2}})
    assert first_failure(run).first_failure == "4_1_cts"


def test_clean_run(tmp_path):
    run = _mk(tmp_path, {"4_1_cts.json": {"cts__timing__setup__ws": 0.3}})
    assert first_failure(run).first_failure is None


import pytest

YOSYS_LINES = (
    "3. Executing Verilog-2005 frontend: /flow/designs/nangate45/gcd/config.mk\n"
    "/flow/designs/nangate45/gcd/config.mk:1: ERROR: syntax error, unexpected TOK_ID\n"
    "Elapsed time: 0:00.06[h:]min:sec.\n"
)
TCL_SDC = (
    "read_sdc /work/results/nangate45/gcd/base/1_2_yosys.sdc\n"
    'Error: 1_2_yosys.sdc, 1 invalid command name "export"\n'
)


def test_yosys_error_with_location(tmp_path):
    run = _mk(tmp_path, {"1_1_yosys_canonicalize.log": YOSYS_LINES})
    (f,) = run.findings
    assert f.severity.name == "ERROR" and f.code == "YOSYS-ERROR" and f.line == 2
    assert "config.mk:1" in f.message and "syntax error, unexpected TOK_ID" in f.message


def test_yosys_bare_error(tmp_path):
    run = _mk(tmp_path, {"1_1_yosys_canonicalize.log": "ERROR: Module foo not found.\n"})
    (f,) = run.findings
    assert f.code == "YOSYS-ERROR" and f.message == "Module foo not found."


def test_tcl_error_line(tmp_path):
    run = _mk(tmp_path, {"1_synth.log": TCL_SDC})
    (f,) = run.findings
    assert f.code == "TCL-ERROR" and f.line == 2
    assert f.message == '1_2_yosys.sdc, 1 invalid command name "export"'


LOOKALIKES = [
    "Build succeeded: 0 errors, 12 warnings",
    "Build succeeded: 0 errors, 0 warnings",
    "write_sdc -no_timestamp /work/results/nangate45/gcd/base/3_1_error.sdc",
    "write_db /work/results/nangate45/gcd/base/3_1_error.odb",
    "Run 'make gui_3_1_error.odb' to load progress snapshot",
    'echo "x: ERROR: y"',
    "  ERROR: indented",
    "error: lowercase",
    "Warning: foo.tcl, 3 something",
    "Error: gcd.sdc line 3, bad",
]


@pytest.mark.parametrize("line", LOOKALIKES)
def test_lookalike_lines_are_not_findings(tmp_path, line):
    run = _mk(tmp_path, {"3_3_place_gp.log": line + "\n"})
    assert run.findings == []


@pytest.mark.parametrize("log, expected", [
    ("[ERROR FLW-0024] Place density exceeds 1.0\n"
     "write_db /work/results/nangate45/gcd/base/3_1_place_gp_skip_io.odb\n"
     "Error: global_place_skip_io.tcl, 15 FLW-0024\n", ["FLW-0024"]),
    ("[ERROR DPL-0038] Utilization greater than 100%, impossible to legalize\n"
     "write_db /work/results/nangate45/gcd/base/4_1_error.odb\n"
     "Error: cts.tcl, 83 Detailed placement failed in CTS: DPL-0038\n", ["DPL-0038"]),
])
def test_tcl_duplicate_of_bracketed_error_is_dropped(tmp_path, log, expected):
    run = _mk(tmp_path, {"3_1_place_gp_skip_io.log": log})
    assert [f.code for f in run.findings] == expected


def test_tcl_with_unmatched_id_is_kept(tmp_path):
    tcl = "Error: g.tcl, 5 failed: DPL-0038\n"
    run = _mk(tmp_path, {"3_3_place_gp.log": "[ERROR GPL-0301] x\n" + tcl})
    assert [f.code for f in run.findings] == ["GPL-0301", "TCL-ERROR"]
    (tmp_path / "w").mkdir()
    run = _mk(tmp_path / "w", {"3_3_place_gp.log": "[WARNING DPL-0038] w\n" + tcl})
    assert [f.code for f in run.findings] == ["DPL-0038", "TCL-ERROR"]
    assert [f.severity.name for f in run.findings] == ["WARNING", "ERROR"]


def test_tcl_without_id_is_kept(tmp_path):
    run = _mk(tmp_path, {"3_3_place_gp.log": "[ERROR GPL-0301] x\nError: g.tcl, 5 no id here\n"})
    assert len(run.findings) == 2


def test_dedupe_is_per_stage(tmp_path):
    run = _mk(tmp_path, {
        "3_1_place_gp_skip_io.log": "[ERROR FLW-0024] x\n",
        "3_3_place_gp.log": "Error: x.tcl, 1 FLW-0024\n"})
    assert [(f.stage, f.code) for f in run.findings] == [
        ("3_1_place_gp_skip_io", "FLW-0024"), ("3_3_place_gp", "TCL-ERROR")]


def test_timing_observations():
    logs, reports = run_dirs(Path(__file__).parent / "fixtures" / "nangate45_gcd_base", "nangate45", "gcd", "base")
    run = ingest("nangate45", "gcd", "base", logs, reports)
    values = {(o.stage, o.kind): o.values for o in run.observations}
    assert values["1_2_yosys", "clock_period"] == (0.46,)
    assert values["2_1_floorplan", "repair_cmd"][0].startswith("-setup_margin 0 ")
    assert values["1_2_yosys", "sdc_source"] == (
        "/OpenROAD-flow-scripts/flow//designs/nangate45/gcd/constraint.sdc",)


def test_synth_digests_and_version(tmp_path):
    shutil.copytree(Path(__file__).parent / "fixtures" / "nangate45_gcd_base" / "logs", tmp_path / "logs",
                    copy_function=shutil.copyfile)
    results = tmp_path / "results" / "nangate45" / "gcd" / "base"
    results.mkdir(parents=True)
    (results / "1_synth.sdc").write_text("create_clock\n")
    logs, reports = run_dirs(tmp_path, "nangate45", "gcd", "base")
    run = ingest("nangate45", "gcd", "base", logs, reports)
    assert list(run.synth) == ["1_synth.sdc"]
    assert {o.values for o in run.observations if o.kind == "openroad_version"} == {("26Q2-1671-g0a1b0872a0",)}


def test_abc_failure_in_the_ibex_fixture():
    fx = Path(__file__).parent / "fixtures" / "sky130hd_ibex_base"
    run = ingest("sky130hd", "ibex", "base", *run_dirs(fx, "sky130hd", "ibex", "base"))
    assert [(o.stage, o.values, o.line) for o in run.observations if o.kind == "abc_failed"] == [
        ("1_2_yosys", ("134",), 271)]


@pytest.mark.parametrize("line", [
    '  Warning: ABC: execution of command "yosys-abc" failed: return code 134.',
    'ERROR: ABC: execution of command "yosys-abc" failed: return code 134.',
    "Warning: Feature 'abc_new' is experimental.",
], ids=["indented", "fatal", "experimental"])
def test_other_lines_are_not_abc_failures(tmp_path, line):
    run = _mk(tmp_path, {"1_2_yosys.log": f"{line}\n"})
    assert not [o for o in run.observations if o.kind == "abc_failed"]


def test_abc_observations(tmp_path):
    run = _mk(tmp_path, {
        "1_2_yosys.log": "Using ABC speed script.\n14. Executing ABC pass (technology mapping using ABC).\n"
                         "14.1.1. Executing ABC pass (nested).\n20. Executing ABC_NEW pass.\n"})
    assert [(o.stage, o.kind, o.values) for o in run.observations] == [
        ("1_2_yosys", "abc_script", ("speed",)),
        ("1_2_yosys", "abc_pass_number", (14.0,))]
