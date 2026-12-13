import json

from flow_orchestrator.diagnosis import first_failure
from flow_orchestrator.ingest import ingest


def _mk(tmp_path, files):
    logs = tmp_path / "logs"
    logs.mkdir()
    for name, body in files.items():
        (logs / name).write_text(body if isinstance(body, str) else json.dumps(body))
    return ingest("p", "d", "t", logs, tmp_path / "reports")


GP = ("3_3_place_gp.json", "globalplace__timing__setup__ws")
DP = ("3_5_place_dp.json", "detailedplace__timing__setup__ws")
CTS = ("4_1_cts.json", "cts__timing__setup__ws")
GRT = ("5_1_grt.json", "globalroute__timing__setup__ws")


def _ws(*pairs):
    return {name: {key: v} for (name, key), v in pairs}


def test_early_negative_that_recovers_is_ignored(tmp_path):
    run = _mk(tmp_path, _ws((GP, -0.5), (DP, -0.1), (CTS, 0.2)))
    dx = first_failure(run)
    assert dx.first_failure is None
    assert "final measured stage 4_1_cts" in dx.reason


def test_persistent_negative_reports_onset(tmp_path):
    run = _mk(tmp_path, _ws((GP, -0.5), (DP, 0.1), (CTS, -0.2), (GRT, -0.3)))
    dx = first_failure(run)
    assert dx.first_failure == "4_1_cts"
    assert "4_1_cts" in dx.reason and "5_1_grt" in dx.reason


def test_last_stage_without_json_is_skipped(tmp_path):
    files = _ws((DP, 0.1), (CTS, -0.2))
    files["5_1_grt.log"] = ""
    dx = first_failure(_mk(tmp_path, files))
    assert dx.first_failure == "4_1_cts"
    assert "final measured stage 4_1_cts" in dx.reason


def test_last_stage_with_corrupt_json_is_skipped(tmp_path):
    files = _ws((DP, 0.1), (CTS, -0.2))
    files["5_1_grt.json"] = "{not json"
    dx = first_failure(_mk(tmp_path, files))
    assert dx.first_failure == "4_1_cts"
    assert "final measured stage 4_1_cts" in dx.reason


def test_error_wins_over_recovered_timing(tmp_path):
    files = _ws((GP, -0.5), (CTS, 0.2))
    files["5_2_route.log"] = "[ERROR DRT-0001] boom\n"
    assert first_failure(_mk(tmp_path, files)).first_failure == "5_2_route"


def test_error_wins_over_persistent_negative(tmp_path):
    files = _ws((CTS, -0.2))
    files["5_2_route.log"] = "[ERROR DRT-0001] boom\n"
    assert first_failure(_mk(tmp_path, files)).first_failure == "5_2_route"


def test_no_measurements_no_errors(tmp_path):
    dx = first_failure(_mk(tmp_path, {"4_1_cts.log": ""}))
    assert dx.first_failure is None
    assert "no setup slack measurements" in dx.reason



from flow_orchestrator import cli

_YOSYS = "/f/config.mk:1: ERROR: syntax error, unexpected TOK_ID\n"
_TCL = 'Error: 1_2_yosys.sdc, 1 invalid command name "export"\n'
_LOOKALIKES = (
    "Build succeeded: 0 errors, 12 warnings\n"
    "write_db /work/results/nangate45/gcd/base/3_1_error.odb\n"
    "Run 'make gui_3_1_error.odb' to load progress snapshot\n"
    'echo "x: ERROR: y"\n'
    "Error: gcd.sdc line 3, bad\n"
)


def test_yosys_crash_is_first_failure(tmp_path):
    dx = first_failure(_mk(tmp_path, {"1_1_yosys_canonicalize.log": _YOSYS}))
    assert dx.first_failure == "1_1_yosys_canonicalize"
    assert dx.reason == "1 error message(s) logged"
    assert {f.code for f in dx.evidence} == {"YOSYS-ERROR"}


def test_tcl_crash_is_first_failure(tmp_path):
    run = _mk(tmp_path, {
        "1_1_yosys_canonicalize.log": "clean\n", "1_2_yosys.log": "clean\n",
        "1_synth.log": "read_sdc x.sdc\n" + _TCL,
        "1_synth.json": {"floorplan__flow__errors__count": 0}})
    assert first_failure(run).first_failure == "1_synth"


def test_tcl_duplicate_is_not_double_counted(tmp_path):
    run = _mk(tmp_path, {
        "3_1_place_gp_skip_io.log": "[ERROR FLW-0024] Place density exceeds 1.0\n"
                                    "Error: global_place_skip_io.tcl, 15 FLW-0024\n",
        "4_1_cts.json": {"cts__timing__setup__ws": -0.5}})
    dx = first_failure(run)
    assert dx.reason == "1 error message(s) logged"
    assert [f.code for f in dx.evidence] == ["FLW-0024"]


def test_lookalike_lines_keep_run_clean(tmp_path):
    run = _mk(tmp_path, {"3_3_place_gp.log": _LOOKALIKES,
                         "4_1_cts.json": {"cts__timing__setup__ws": 0.3}})
    assert first_failure(run).first_failure is None


def _cli(tmp_path, body, capsys):
    d = tmp_path / "logs" / "p" / "d" / "t"
    d.mkdir(parents=True)
    (d / "1_1_yosys_canonicalize.log").write_text(body)
    rc = cli.main(["diagnose", "--flow-dir", str(tmp_path), "--platform", "p",
                   "--design", "d", "--tag", "t"])
    return rc, capsys.readouterr().out


def test_cli_exits_1_on_yosys_crash(tmp_path, capsys):
    rc, out = _cli(tmp_path, _YOSYS, capsys)
    assert rc == 1
    assert "FIRST FAILURE: 1_1_yosys_canonicalize" in out and "YOSYS-ERROR" in out


def test_cli_exits_0_on_lookalikes(tmp_path, capsys):
    rc, _ = _cli(tmp_path, _LOOKALIKES, capsys)
    assert rc == 0
