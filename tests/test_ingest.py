import json

from flow_orchestrator.diagnosis import first_failure
from flow_orchestrator.ingest import ingest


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
