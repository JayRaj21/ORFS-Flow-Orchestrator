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
