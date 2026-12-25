import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from flow_orchestrator.diagnosis import first_failure
from flow_orchestrator.fixes import propose
from flow_orchestrator.ingest import ingest, run_dirs
from flow_orchestrator.model import Measurement
from flow_orchestrator.verify import judge

FIXTURES = Path(__file__).parent / "fixtures"
P, D, T = "nangate45", "gcd", "base"


def _load(flow):
    return ingest(P, D, T, *run_dirs(flow, P, D, T))


ORIGINAL = _load(FIXTURES / "nangate45_gcd_high_util")
TARGET, CHANGE = propose(ORIGINAL, first_failure(ORIGINAL))


@pytest.fixture
def logs(tmp_path):
    shutil.copytree(FIXTURES / "nangate45_gcd_base", tmp_path / "run")
    logs = run_dirs(tmp_path / "run", P, D, T)[0]
    floorplan = logs / "2_1_floorplan.log"
    floorplan.write_text(floorplan.read_text().replace("utilization: 55.00%", "utilization: 45.00%"))
    return logs


def _set(logs, stage, suffix, value):
    path = logs / f"{stage}.json"
    data = json.loads(path.read_text())
    keys = [k for k in data if k.endswith(suffix)]
    assert keys
    for k in keys:
        if value is None:
            del data[k]
        else:
            data[k] = value
    path.write_text(json.dumps(data))


def _log_error(logs, stage, code):
    with open(logs / f"{stage}.log", "a") as f:
        f.write(f"[ERROR {code}] boom\n")


def _judge(logs, status=0, timed_out=False):
    return judge(ORIGINAL, TARGET, CHANGE, _load(logs.parents[3]), status, timed_out)


def test_rule_1_timeout(logs):
    v = _judge(logs, None, True)
    assert v.kind == "inconclusive" and "timed out" in v.headline


def test_rule_2_no_logs(logs):
    for p in logs.glob("*.log"):
        p.unlink()
    v = _judge(logs, 2)
    assert v.kind == "inconclusive" and "make.out" in v.headline


def test_rule_3_change_not_in_effect(logs):
    floorplan = logs / "2_1_floorplan.log"
    floorplan.write_text(floorplan.read_text().replace("utilization: 45.00%", "utilization: 55.00%"))
    _log_error(logs, "4_1_cts", "XYZ-0001")
    v = _judge(logs, 2)
    assert v.kind == "inconclusive" and "did not take effect" in v.headline
    assert v.notes == ("the re-run logged an error at 4_1_cts",)


def test_rule_4_not_same_design(logs):
    _set(logs, "2_1_floorplan", "design__instance__area", 1.0)
    v = _judge(logs)
    assert v.kind == "inconclusive" and "VAR=value" in v.headline


def test_rule_4_missing_metric_adds_note(logs):
    _set(logs, "2_1_floorplan", "design__instance__area", None)
    v = _judge(logs)
    assert v.kind == "still_fails" and "same-design check not possible" in v.notes


def test_rule_5_same_code(logs):
    _log_error(logs, "5_1_grt", TARGET.code)
    v = _judge(logs, 2)
    assert v.kind == "not_fixed" and TARGET.code in v.headline


def test_rule_6_different_error_not_past_stage(logs):
    _log_error(logs, "3_1_place_gp_skip_io", "XYZ-0001")
    v = _judge(logs, 2)
    assert v.kind == "not_fixed" and "different error" in v.headline


def test_rule_7_later_error(logs):
    _log_error(logs, "4_1_cts", "XYZ-0001")
    v = _judge(logs, 2)
    assert v.kind == "still_fails" and "XYZ-0001" in v.headline
    assert v.notes == ("the original run stopped at 3_1_place_gp_skip_io, "
                       "so it cannot show whether this was there before the change",)


def test_rule_8_status_without_error(logs):
    v = _judge(logs, 2)
    assert v.kind == "inconclusive" and "status 2" in v.headline


def test_rule_9_no_finish_slack(logs):
    for stage in ("6_1_fill", "6_report"):
        data = json.loads((logs / f"{stage}.json").read_text())
        (logs / f"{stage}.json").write_text(
            json.dumps({k: v for k, v in data.items() if not k.endswith("timing__setup__ws")}))
    v = _judge(logs)
    assert v.kind == "inconclusive" and "no setup slack" in v.headline


def test_rule_10_already_negative(logs, tmp_path):
    shutil.copytree(FIXTURES / "nangate45_gcd_high_util", tmp_path / "original")
    original_logs = run_dirs(tmp_path / "original", P, D, T)[0]
    _set(original_logs, "2_1_floorplan", "timing__setup__ws", -0.2)
    for path in logs.glob("*.json"):
        if "timing__setup__ws" in path.read_text():
            _set(logs, path.stem, "timing__setup__ws", -0.2)
    original = _load(tmp_path / "original")
    v = judge(original, TARGET, CHANGE, _load(logs.parents[3]), 0, False)
    assert v.kind == "still_fails" and "setup timing" in v.headline and "FIXED" not in v.headline
    assert v.notes == ("the original run already had negative setup slack at 2_1_floorplan (-0.200), "
                       "so this was there before the change",)


def test_rule_10_cannot_show(logs):
    v = _judge(logs)
    assert v.kind == "still_fails" and "setup timing" in v.headline and "FIXED" not in v.headline
    assert v.notes == ("the original run stopped at 3_1_place_gp_skip_io, "
                       "so it cannot show whether this was there before the change",)


def test_rule_11_fixed(logs):
    _set(logs, "6_report", "timing__setup__ws", 0.1)
    v = _judge(logs)
    assert v.kind == "fixed" and v.headline.startswith("FIXED") and v.notes == ()


def test_no_comparable_metric_is_never_fixed(logs):
    _set(logs, "6_report", "timing__setup__ws", 0.1)
    _set(logs, "2_1_floorplan", "design__instance__area", None)
    _set(logs, "2_1_floorplan", "timing__setup__ws", None)
    v = _judge(logs)
    assert v.kind == "inconclusive" and "same design" in v.headline
    assert v.notes == ("same-design check not possible",)


@pytest.mark.parametrize("suffix,factor", [("design__instance__area", 1.01), ("timing__setup__ws", 1.01)])
def test_small_metric_difference_is_not_same_design(logs, suffix, factor):
    value = ORIGINAL.metric("2_1_floorplan", suffix)
    _set(logs, "2_1_floorplan", suffix, value * factor)
    v = _judge(logs)
    assert v.kind == "inconclusive" and "VAR=value" in v.headline


def test_negative_status_without_error(logs):
    _set(logs, "6_report", "timing__setup__ws", 0.1)
    v = _judge(logs, -9)
    assert v.kind == "inconclusive" and "status -9" in v.headline


def test_missing_utilization_line(logs):
    floorplan = logs / "2_1_floorplan.log"
    floorplan.write_text(floorplan.read_text().replace("[INFO IFP-0107]", "[INFO XYZ-0000]"))
    v = _judge(logs)
    assert v.kind == "inconclusive" and "did not take effect" in v.headline


def test_every_utilization_line_must_match(logs):
    with open(logs / "2_4_floorplan_pdn.log", "a") as f:
        f.write("[INFO IFP-0107] Defining die area using utilization: 55.00% and aspect ratio: 1.\n")
    v = _judge(logs)
    assert v.kind == "inconclusive" and "did not take effect" in v.headline


def test_non_negative_original_slack_is_not_called_already_negative(logs, tmp_path):
    shutil.copytree(FIXTURES / "nangate45_gcd_high_util", tmp_path / "original")
    original_logs = run_dirs(tmp_path / "original", P, D, T)[0]
    (original_logs / "4_1_cts.json").write_text('{"cts__timing__setup__ws": 0.01}')
    v = judge(_load(tmp_path / "original"), TARGET, CHANGE, _load(logs.parents[3]), 0, False)
    assert v.kind == "still_fails" and "4_1_cts" in v.headline
    assert v.notes == ("the original run stopped at 3_1_place_gp_skip_io, "
                       "so it cannot show whether this was there before the change",)


def test_hold_only_still_fails(logs):
    _set(logs, "6_report", "timing__setup__ws", 0.1)
    _set(logs, "6_report", "timing__hold__ws", -0.1)
    v = _judge(logs)
    assert v.kind == "still_fails"
    assert v.headline == ("ORIGINAL FAILURE GONE, BUT THE RUN STILL FAILS: hold timing at 6_report: "
                          "hold worst slack is negative at the final measured stage 6_report (-0.100)")
    assert v.notes == ("the original run stopped at 3_1_place_gp_skip_io, "
                       "so it cannot show whether this was there before the change",)


def test_setup_and_hold_still_fails(logs):
    _set(logs, "6_report", "timing__hold__ws", -0.1)
    v = _judge(logs)
    assert v.kind == "still_fails" and ": setup timing at " in v.headline
    assert ("the re-run also fails hold: hold worst slack is negative at the final measured stage "
            "6_report (-0.100)") in v.notes


@pytest.mark.parametrize("suffix", ["timing__setup__ws", "timing__hold__ws"])
def test_fixed_needs_both_slacks_at_report(logs, suffix):
    _set(logs, "6_report", "timing__setup__ws", 0.1)
    assert _judge(logs).kind == "fixed"
    _set(logs, "6_report", suffix, None)
    assert _judge(logs).kind == "inconclusive"


def test_hold_already_negative_originally(logs):
    _set(logs, "6_report", "timing__setup__ws", 0.1)
    _set(logs, "6_report", "timing__hold__ws", -0.1)
    original = replace(ORIGINAL, measurements=[
        *ORIGINAL.measurements, Measurement("6_report", "finish__timing__hold__ws", -0.2)])
    v = judge(original, TARGET, CHANGE, _load(logs.parents[3]), 0, False)
    assert v.notes == ("the original run already had negative hold slack at 6_report (-0.200), "
                       "so this was there before the change",)


def _unconstrain(logs, *suffixes):
    for p in logs.glob("*.json"):
        data = json.loads(p.read_text())
        p.write_text(json.dumps({k: 1e39 if k.endswith(suffixes) else v for k, v in data.items()}))


def test_unconstrained_is_never_fixed(logs):
    _unconstrain(logs, "timing__setup__ws", "timing__hold__ws")
    v = _judge(logs)
    assert v.kind == "inconclusive"
    assert "e+39" not in " ".join((v.headline, *v.notes))


def test_unconstrained_at_report_only_is_never_fixed(logs):
    _set(logs, "6_report", "timing__setup__ws", 1e39)
    assert _judge(logs).kind == "inconclusive"


def test_no_hold_paths_can_be_fixed(logs):
    _set(logs, "6_report", "timing__setup__ws", 0.1)
    _unconstrain(logs, "timing__hold__ws")
    assert _judge(logs).kind == "fixed"


def test_hold_paths_lost_at_report_is_not_fixed(logs):
    _set(logs, "6_report", "timing__setup__ws", 0.1)
    _set(logs, "6_report", "timing__hold__ws", 1e39)
    assert _judge(logs).kind == "inconclusive"
