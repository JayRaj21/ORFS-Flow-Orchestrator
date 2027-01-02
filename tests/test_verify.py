import json
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from flow_orchestrator.diagnosis import first_failure
from flow_orchestrator.fixes import TimingChange, area_script, incremental_repair, keep_abc_buffers, propose
from flow_orchestrator.ingest import ingest, run_dirs
from flow_orchestrator.model import Measurement, Observation
from flow_orchestrator.sdcperiod import CONTAINER_PATH
from flow_orchestrator.verify import Control, judge, judge_control, judge_slower_clock, judge_timing, same_error_again

FIXTURES = Path(__file__).parent / "fixtures"
P, D, T = "nangate45", "gcd", "base"


def _load(flow):
    return ingest(P, D, T, *run_dirs(flow, P, D, T))


ORIGINAL = _load(FIXTURES / "nangate45_gcd_high_util")
TARGET, CHANGE = propose(ORIGINAL, first_failure(ORIGINAL))


@pytest.fixture
def logs(tmp_path):
    shutil.copytree(FIXTURES / "nangate45_gcd_base", tmp_path / "run", copy_function=shutil.copyfile)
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
    shutil.copytree(FIXTURES / "nangate45_gcd_high_util", tmp_path / "original", copy_function=shutil.copyfile)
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
    shutil.copytree(FIXTURES / "nangate45_gcd_high_util", tmp_path / "original", copy_function=shutil.copyfile)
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
    assert v.headline == ("ORIGINAL ERROR GONE; A DIFFERENT FAILURE REMAINS: hold timing at 6_report: "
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


@pytest.mark.parametrize("odb,kind", [(True, "inconclusive"), (False, "fixed")])
def test_merge_without_layout_is_not_fixed(logs, odb, kind):
    _set(logs, "6_report", "timing__setup__ws", 0.1)
    if odb:
        results = logs.parents[3] / "results" / P / D / T
        (results / "6_final.odb").write_text("x")
    v = _judge(logs)
    assert v.kind == kind
    if odb:
        assert v.headline.startswith("INCONCLUSIVE: the re-run is not verified: 6_1_merge has a log")


@pytest.mark.parametrize("run,who", [("rerun", "re-run"), ("control", "control run")])
def test_judge_timing_merge_without_layout(tmp_path, run, who):
    original = _area_runs(tmp_path)
    (_results(tmp_path / run) / "6_final.odb").write_text("x")
    v = _judge_area(tmp_path, original)
    assert v.kind == "inconclusive"
    assert v.headline.startswith(f"INCONCLUSIVE: the {who} is not verified: 6_1_merge has a log")
    if run == "control":
        assert judge_control(original, _control(tmp_path)) == v


def test_judge_timing_kept_netlist_merge_without_layout(tmp_path):
    original = _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun", ws=0.010, tns=0)
    (tmp_path / "rerun" / "results" / P / D / T / "6_final.odb").write_text("x")
    v = judge_timing(original, _change(), _load(tmp_path / "rerun"), 0, False)
    assert v.kind == "inconclusive" and "the re-run is not verified: 6_1_merge has a log" in v.headline


def _synth(root, sdc="create_clock -period 1\n", netlist="module gcd; endmodule\n"):
    results = root / "results" / P / D / T
    results.mkdir(parents=True, exist_ok=True)
    (results / "1_synth.sdc").write_text(sdc)
    (results / "1_2_yosys.v").write_text(netlist)
    (results / "6_final.sdc").write_text(sdc)


def _timing_run(tmp_path, name, ws=None, tns=None, hold=None, drc=None, antenna=None, area=None):
    root = tmp_path / name
    shutil.copytree(FIXTURES / "nangate45_gcd_base" / "logs", root / "logs", copy_function=shutil.copyfile)
    _synth(root)
    logs = run_dirs(root, P, D, T)[0]
    for suffix, value in (("timing__setup__ws", ws), ("timing__setup__tns", tns), ("timing__hold__ws", hold),
                          ("design__instance__area", area)):
        if value is not None:
            _set(logs, "6_report", suffix, value)
    for suffix, value in (("route__drc_errors", drc), ("antenna__violating__nets", antenna)):
        if value is not None:
            _set(logs, "5_2_route", suffix, value)
    return _load(root)


def _change(same_obs=("clock_period",), same_metrics=(("2_1_floorplan", "design__io"),), effect="5_1_grt"):
    return TimingChange("SKIP_INCREMENTAL_REPAIR", "0", "", (), (effect, "repair_cmd", None), same_obs, same_metrics)


def _judge_timing(tmp_path, **rerun):
    original = _timing_run(tmp_path, "original")
    return judge_timing(original, _change(), _timing_run(tmp_path, "rerun", **rerun), 0, False)


@pytest.mark.parametrize("rerun,kind,headline", [
    (dict(ws=0.010, tns=0), "fixed", "FIXED: setup timing is met (WS -0.033 -> 0.010)"),
    (dict(ws=0.010, tns=0, drc=3), "worse_elsewhere", "TIMING MET, BUT WORSE ELSEWHERE: routed DRC 0 -> 3"),
    (dict(ws=0.010, tns=0, antenna=2), "worse_elsewhere", "antenna nets 0 -> 2"),
    (dict(ws=0.010, tns=0, hold=-0.1), "worse_elsewhere", "SETUP BETTER, BUT WORSE ELSEWHERE: hold WS"),
    (dict(ws=-0.020, tns=-0.20, drc=1), "worse_elsewhere", "SETUP BETTER, BUT WORSE ELSEWHERE: routed DRC"),
    (dict(ws=-0.020, tns=-0.20, antenna=1), "worse_elsewhere", "SETUP BETTER, BUT WORSE ELSEWHERE: antenna"),
    (dict(ws=-0.020, tns=-0.20, area=5000), "improved", "IMPROVED, STILL FAILS"),
    (dict(ws=-0.020, tns=-0.20), "improved", "39.7% of the miss"),
    (dict(ws=-0.032, tns=-0.30), "not_improved", "NO CLEAR IMPROVEMENT"),
    (dict(ws=-0.020, tns=-0.35), "not_improved", "NO CLEAR IMPROVEMENT"),
])
def test_judge_timing(tmp_path, rerun, kind, headline):
    v = _judge_timing(tmp_path, **rerun)
    assert v.kind == kind and headline in v.headline
    assert [n.split(":")[0] for n in v.notes] == ["setup WS", "setup TNS", "hold WS", "area", "routed DRC",
                                                  "antenna nets"]
    for note, name in zip(v.notes[2:], ("hold", "area", "drc", "antenna")):
        assert note.endswith("WORSE") == (name in rerun)


@pytest.mark.parametrize("new,kind", [(-0.2, "worse_elsewhere"), (-0.1, "improved"), (-0.05, "improved")])
def test_judge_timing_hold_already_negative(tmp_path, new, kind):
    original = _timing_run(tmp_path, "original", hold=-0.1)
    rerun = _timing_run(tmp_path, "rerun", ws=-0.020, tns=-0.20, hold=new)
    v = judge_timing(original, _change(), rerun, 0, False)
    assert v.kind == kind and v.notes[2].endswith("WORSE") == (new < -0.1)


@pytest.mark.parametrize("side", ["original", "rerun"])
@pytest.mark.parametrize("suffix,label", [("route__drc_errors", "routed DRC"),
                                          ("antenna__violating__nets", "antenna nets")])
def test_judge_timing_unmeasured_routing(tmp_path, side, suffix, label):
    _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun", ws=0.010, tns=0)
    _set(run_dirs(tmp_path / side, P, D, T)[0], "5_2_route", suffix, None)
    v = judge_timing(_load(tmp_path / "original"), _change(), _load(tmp_path / "rerun"), 0, False)
    assert v.kind == "inconclusive" and v.notes[0].startswith(f"{label} was not measured at 5_2_route in ")


def test_judge_timing_small_gain_on_a_large_miss(tmp_path):
    original = _timing_run(tmp_path, "original", ws=-1.810, tns=-166.4)
    rerun = _timing_run(tmp_path, "rerun", ws=-1.786, tns=-176.9)
    change = _change(same_metrics=(), effect="2_1_floorplan")
    assert judge_timing(original, change, rerun, 0, False).kind == "not_improved"


@pytest.mark.parametrize("edit,headline", [
    (("2_1_floorplan", "design__io", 55), "not the same design"),
    (("2_1_floorplan", "design__io", None), "not the same design"),
    (("6_report", "timing__setup__ws", None), "not verified"),
])
def test_judge_timing_inconclusive(tmp_path, edit, headline):
    original = _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun")
    _set(run_dirs(tmp_path / "rerun", P, D, T)[0], *edit)
    v = judge_timing(original, _change(same_obs=()), _load(tmp_path / "rerun"), 0, False)
    assert v.kind == "inconclusive" and headline in v.headline


def test_judge_timing_hold_never_measured(tmp_path):
    original = _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun", ws=0.010, tns=0)
    for path in run_dirs(tmp_path / "rerun", P, D, T)[0].glob("*.json"):
        data = json.loads(path.read_text())
        path.write_text(json.dumps({k: v for k, v in data.items() if "timing__hold__ws" not in k}))
    v = judge_timing(original, _change(), _load(tmp_path / "rerun"), 0, False)
    assert v.kind == "inconclusive" and "setup and hold slack were not both measured" in v.headline


def test_judge_timing_unfinished_step(tmp_path):
    original = _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun", ws=0.010, tns=0)
    log = run_dirs(tmp_path / "rerun", P, D, T)[0] / "5_2_route.log"
    log.write_text("".join(x for x in log.read_text().splitlines(True) if not x.startswith("Elapsed time:")))
    v = judge_timing(original, _change(), _load(tmp_path / "rerun"), 0, False)
    assert v.kind == "inconclusive" and "did not finish" in v.headline


def test_judge_timing_nothing_compared(tmp_path):
    original = _timing_run(tmp_path, "original")
    v = judge_timing(original, _change(same_obs=(), same_metrics=()), original, 0, False)
    assert v.kind == "inconclusive" and "nothing shows" in v.headline


@pytest.mark.parametrize("files", [dict(sdc="create_clock -period 2\n"), dict(netlist="module other; endmodule\n")])
def test_judge_timing_other_constraints_or_netlist(tmp_path, files):
    original = _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun", ws=0.010, tns=0)
    _synth(tmp_path / "rerun", **files)
    v = judge_timing(original, _change(), _load(tmp_path / "rerun"), 0, False)
    assert v.kind == "inconclusive" and "not the same design or constraints" in v.headline
    assert "VAR=value" not in v.headline and v.synth_differs
    assert ("1_2_yosys.v" if "netlist" in files else "1_synth.sdc") in v.headline


@pytest.mark.parametrize("side", ["original", "rerun"])
@pytest.mark.parametrize("name", ["1_synth.sdc", "1_2_yosys.v"])
def test_judge_timing_missing_synth_file(tmp_path, side, name):
    _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun", ws=0.010, tns=0)
    (tmp_path / side / "results" / P / D / T / name).unlink()
    v = judge_timing(_load(tmp_path / "original"), _change(), _load(tmp_path / "rerun"), 0, False)
    assert v.kind == "inconclusive" and "cannot be compared" in v.headline
    assert v.notes[0].startswith(f"{name} is missing")


def _results(root):
    return root / "results" / P / D / T


@pytest.mark.parametrize("edits,name", [
    ({"6_final.sdc": "set_clock_uncertainty 0.1\n"}, "6_final.sdc"),
    ({"6_final.sdc": None, "4_cts.sdc": "set_clock_uncertainty 0.1\n"}, "4_cts.sdc"),
])
def test_judge_timing_constraints_added_after_synthesis(tmp_path, edits, name):
    original = _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun", ws=0.010, tns=0)
    for root in ("original", "rerun"):
        (_results(tmp_path / root) / "4_cts.sdc").write_text("create_clock -period 1\n")
    for file, text in edits.items():
        path = _results(tmp_path / "rerun") / file
        path.unlink() if text is None else path.write_text(text)
    if edits["6_final.sdc"] is None:
        (_results(tmp_path / "original") / "4_cts.sdc").write_text("create_clock -period 1\n")
    original = _load(tmp_path / "original")
    v = judge_timing(original, _change(), _load(tmp_path / "rerun"), 0, False)
    assert v.kind == "inconclusive" and not v.synth_differs
    assert v.notes == (f"{name} differs between the original run and the re-run",)


@pytest.mark.parametrize("side", ["original", "rerun"])
def test_judge_timing_missing_final_sdc(tmp_path, side):
    _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun", ws=0.010, tns=0)
    (_results(tmp_path / side) / "6_final.sdc").unlink()
    v = judge_timing(_load(tmp_path / "original"), _change(), _load(tmp_path / "rerun"), 0, False)
    assert v.kind == "inconclusive" and "cannot be compared" in v.headline
    assert v.notes[0].startswith("6_final.sdc is missing")


def test_judge_timing_error_before_any_later_sdc(tmp_path):
    original = _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun")
    _log_error(run_dirs(tmp_path / "rerun", P, D, T)[0], "5_2_route", "XYZ-0001")
    (_results(tmp_path / "rerun") / "6_final.sdc").unlink()
    v = judge_timing(original, _change(), _load(tmp_path / "rerun"), 2, False)
    assert v.kind == "not_fixed"


def _netlist(source, cell="NAND2_X1"):
    return (f'(* src = "{source}:1.1-9.10" *)\nmodule gcd;\n  (* src = "{source}:2.3" *)\n'
            f'  wire a;\n  {cell} u (.A(a));\nendmodule\n')


@pytest.mark.parametrize("netlist,kind", [
    (_netlist("/other/place/gcd.v"), "fixed"),
    (_netlist("/a/gcd.v", cell="NOR2_X1"), "inconclusive"),
    (_netlist("/a/gcd.v").replace("  wire a;", '  (* keep = "1" *)\n  wire a;'), "inconclusive"),
])
def test_judge_timing_ignores_only_source_paths(tmp_path, netlist, kind):
    _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun", ws=0.010, tns=0)
    _synth(tmp_path / "original", netlist=_netlist("/a/gcd.v"))
    _synth(tmp_path / "rerun", netlist=netlist)
    v = judge_timing(_load(tmp_path / "original"), _change(), _load(tmp_path / "rerun"), 0, False)
    assert v.kind == kind and v.synth_differs == (kind == "inconclusive")


def _edit_logs(root, old, new):
    for log in run_dirs(root, P, D, T)[0].glob("*.log"):
        log.write_text(log.read_text().replace(old, new))


@pytest.mark.parametrize("new,kind", [("OpenROAD 27Q1-1-gabc", "inconclusive"), ("Something 1", "fixed")])
def test_judge_timing_openroad_version(tmp_path, new, kind):
    original = _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun", ws=0.010, tns=0)
    _edit_logs(tmp_path / "rerun", "OpenROAD 26Q2-1671-g0a1b0872a0", new)
    v = judge_timing(original, _change(), _load(tmp_path / "rerun"), 0, False)
    assert v.kind == kind and ("OpenROAD versions" in v.headline) == (kind == "inconclusive")


def _abc_runs(tmp_path):
    for name in ("original", "rerun"):
        _timing_run(tmp_path, name)
        with open(run_dirs(tmp_path / name, P, D, T)[0] / "2_1_floorplan.log", "a") as f:
            f.write("[INFO IFP-0107] Defining die area using utilization: 40.00% and aspect ratio: 1.\n"
                    "[INFO IFP-0102] Core area: 100.0 um^2\n")
    log = run_dirs(tmp_path / "original", P, D, T)[0] / "2_1_floorplan.log"
    kept = [x for x in log.read_text().splitlines() if not x.startswith("repair_timing")]
    log.write_text("\n".join([*kept, "[INFO RSZ-0026] Removed 5 buffers.", ""]))
    return _load(tmp_path / "original")


@pytest.mark.parametrize("old,new", [
    ("utilization: 40.00%", "utilization: 30.00%"),
    ("Core area: 100.0", "Core area: 200.0"),
    ("[INFO IFP-0102] Core area: 100.0 um^2", ""),
    ('"floorplan__design__io": 54', '"floorplan__design__io": 55'),
])
def test_abc_change_compares_the_floorplan(tmp_path, old, new):
    original = _abc_runs(tmp_path)
    change = keep_abc_buffers(original)
    _edit_logs(tmp_path / "rerun", old, new)
    for path in run_dirs(tmp_path / "rerun", P, D, T)[0].glob("2_1_floorplan.json"):
        path.write_text(path.read_text().replace(old, new))
    v = judge_timing(original, change, _load(tmp_path / "rerun"), 0, False)
    assert v.kind == "inconclusive" and "not the same design" in v.headline


@pytest.mark.parametrize("stage,suffix", [("4_1_cts", "timing__setup__ws"), ("3_3_place_gp", "timing__setup__tns"),
                                          ("3_5_place_dp", "design__instance__area")])
def test_repair_change_compares_every_earlier_stage(tmp_path, stage, suffix):
    _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun")
    log = run_dirs(tmp_path / "original", P, D, T)[0] / "5_1_grt.log"
    log.write_text("".join(x for x in log.read_text().splitlines(True) if not x.startswith("repair_timing")))
    original = _load(tmp_path / "original")
    change = incremental_repair(original)
    _set(run_dirs(tmp_path / "rerun", P, D, T)[0], stage, suffix, 1234)
    v = judge_timing(original, change, _load(tmp_path / "rerun"), 0, False)
    assert v.kind == "inconclusive" and any(f"{suffix} at {stage}" in n for n in v.notes)


@pytest.mark.parametrize("side", ["original", "rerun"])
def test_judge_timing_line_logged_in_only_one_run(tmp_path, side):
    _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun", ws=0.010, tns=0)
    _edit_logs(tmp_path / side, "[INFO IFP-0102]", "")
    change = _change(same_obs=("IFP-0102",))
    v = judge_timing(_load(tmp_path / "original"), change, _load(tmp_path / "rerun"), 0, False)
    assert v.kind == "inconclusive" and "not logged" in v.notes[0]


def test_repair_change_compares_the_core_area(tmp_path):
    _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun")
    log = run_dirs(tmp_path / "original", P, D, T)[0] / "5_1_grt.log"
    log.write_text("".join(x for x in log.read_text().splitlines(True) if not x.startswith("repair_timing")))
    original = _load(tmp_path / "original")
    _edit_logs(tmp_path / "rerun", "1161.888", "2000.000")
    v = judge_timing(original, incremental_repair(original), _load(tmp_path / "rerun"), 0, False)
    assert v.kind == "inconclusive" and v.notes[0].startswith("IFP-0102 was ")


@pytest.mark.parametrize("effect,status,timed_out,headline", [
    ("5_1_grt", 0, True, "timed out"),
    ("3_3_place_gp", 0, False, "did not take effect"),
    ("5_1_grt", 2, False, "status 2"),
])
def test_judge_timing_run_problems(tmp_path, effect, status, timed_out, headline):
    original = _timing_run(tmp_path, "original")
    v = judge_timing(original, _change(effect=effect), original, status, timed_out)
    assert v.kind == "inconclusive" and headline in v.headline


def test_judge_timing_logged_error(tmp_path):
    original = _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun")
    _log_error(run_dirs(tmp_path / "rerun", P, D, T)[0], "5_2_route", "XYZ-0001")
    v = judge_timing(original, _change(), _load(tmp_path / "rerun"), 2, False)
    assert v.headline == "NOT FIXED: the re-run stopped with [ERROR XYZ-0001] at 5_2_route"


AREA_NETLIST = "module gcd; wire area; endmodule\n"


def _area_runs(tmp_path):
    for name in ("original", "control"):
        _timing_run(tmp_path, name)
        _edit_logs(tmp_path / name, "Using ABC area script.", "Using ABC speed script.")
    _timing_run(tmp_path, "rerun", ws=0.010, tns=0)
    _synth(tmp_path / "rerun", netlist=AREA_NETLIST)
    return _load(tmp_path / "original")


def _control(tmp_path, status=0, timed_out=False):
    return Control(_load(tmp_path / "control"), status, timed_out)


def _judge_area(tmp_path, original, control=None):
    return judge_timing(original, area_script(original), _load(tmp_path / "rerun"), 0, False,
                        control or _control(tmp_path))


def _control_logs(tmp_path):
    return run_dirs(tmp_path / "control", P, D, T)[0]


def test_identical_control_reproduces(tmp_path):
    original = _area_runs(tmp_path)
    assert judge_control(original, _control(tmp_path)) is None
    v = _judge_area(tmp_path, original)
    assert v.kind == "fixed" and not v.synth_differs
    assert v.notes[-1] == "a control run without the change reproduced the original"


def _assert_not_reproduced(verdict, *differs):
    assert verdict.kind == "inconclusive" and verdict.synth_differs
    assert verdict.headline == ("INCONCLUSIVE: the control run, made without the change, did not reproduce the "
                                "original run")
    assert [n.split(" ")[0] for n in verdict.notes[:-2]] == list(differs)
    assert verdict.notes[-2].startswith("the cause is a missing setting")
    assert verdict.notes[-1].startswith("earlier verdicts in this fix run")


@pytest.mark.parametrize("name", ["1_synth.sdc", "1_2_yosys.v", "6_final.sdc"])
def test_control_file_differs(tmp_path, name):
    original = _area_runs(tmp_path)
    (_results(tmp_path / "control") / name).write_text("other\n")
    _assert_not_reproduced(judge_control(original, _control(tmp_path)), name)
    _assert_not_reproduced(_judge_area(tmp_path, original), name)


@pytest.mark.parametrize("stage,suffix,value", [
    ("2_1_floorplan", "design__io", 55),
    ("3_3_place_gp", "timing__setup__tns", -1234),
    ("3_5_place_dp", "design__instance__area", 1234),
    ("6_report", "timing__setup__ws", 1.5),
    ("6_report", "timing__hold__ws", 1.5),
    ("4_1_cts", "timing__hold__ws", None),
    ("5_2_route", "route__drc_errors", 3),
    ("5_2_route", "antenna__violating__nets", 2),
])
def test_control_metric_differs(tmp_path, stage, suffix, value):
    original = _area_runs(tmp_path)
    _set(_control_logs(tmp_path), stage, suffix, value)
    label = {"route__drc_errors": "routed", "antenna__violating__nets": "antenna"}.get(suffix, suffix)
    _assert_not_reproduced(judge_control(original, _control(tmp_path)), label)


def test_control_differences_are_listed_earliest_stage_first(tmp_path):
    original = _area_runs(tmp_path)
    _set(_control_logs(tmp_path), "6_report", "timing__setup__ws", 1.5)
    _set(_control_logs(tmp_path), "3_3_place_gp", "timing__setup__ws", 1.5)
    notes = judge_control(original, _control(tmp_path)).notes
    assert " at 3_3_place_gp " in notes[0] and " at 6_report " in notes[1]


def test_control_runtime_keys_are_ignored(tmp_path):
    original = _area_runs(tmp_path)
    for path in _control_logs(tmp_path).glob("*.json"):
        path.write_text(json.dumps({**json.loads(path.read_text()), "flow__runtime_s": 1234}))
    assert judge_control(original, _control(tmp_path)) is None


@pytest.mark.parametrize("status,timed_out,headline", [
    (None, True, "the control run timed out"),
    (2, False, "make exited with status 2"),
])
def test_control_run_problems(tmp_path, status, timed_out, headline):
    original = _area_runs(tmp_path)
    v = _judge_area(tmp_path, original, _control(tmp_path, status, timed_out))
    assert v.kind == "inconclusive" and headline in v.headline and not v.synth_differs


@pytest.mark.parametrize("problem,headline", [
    ("error", "stopped with [ERROR XYZ-0001] at 5_2_route"),
    ("version", "different OpenROAD version"),
    ("missing", "cannot be compared"),
    ("cut", "did not finish or did not succeed: 5_2_route"),
])
def test_control_cannot_be_used(tmp_path, problem, headline):
    original = _area_runs(tmp_path)
    logs = _control_logs(tmp_path)
    if problem == "error":
        _log_error(logs, "5_2_route", "XYZ-0001")
    elif problem == "version":
        _edit_logs(tmp_path / "control", "OpenROAD 26Q2-1671-g0a1b0872a0", "OpenROAD 27Q1-1-gabc")
    elif problem == "missing":
        (_results(tmp_path / "control") / "1_2_yosys.v").unlink()
    else:
        (logs / "5_2_route.log").rename(logs / "5_2_route.tmp.log")
    v = judge_control(original, _control(tmp_path))
    assert v.kind == "inconclusive" and headline in v.headline and not v.synth_differs


def test_area_script_without_a_control(tmp_path):
    original = _area_runs(tmp_path)
    v = judge_timing(original, area_script(original), _load(tmp_path / "rerun"), 0, False)
    assert v.headline == "INCONCLUSIVE: no control run shows that the original can be reproduced"


@pytest.mark.parametrize("name", ["1_synth.sdc", "6_final.sdc"])
def test_area_script_changes_the_constraints(tmp_path, name):
    original = _area_runs(tmp_path)
    (_results(tmp_path / "rerun") / name).write_text("set_dont_touch u1\n")
    v = _judge_area(tmp_path, original)
    assert v.kind == "inconclusive" and not v.synth_differs
    assert v.headline == f"INCONCLUSIVE: the change also changed the constraints: {name}"
    assert v.notes[0] == "this change can rename cells, so an SDC that names cells differs too"


def test_area_script_needs_no_matching_floorplan(tmp_path):
    original = _area_runs(tmp_path)
    _set(run_dirs(tmp_path / "rerun", P, D, T)[0], "2_1_floorplan", "design__io", 55)
    assert _judge_area(tmp_path, original).kind == "fixed"


def test_area_script_did_not_take_effect(tmp_path):
    original = _area_runs(tmp_path)
    _edit_logs(tmp_path / "rerun", "Using ABC area script.", "Using ABC speed script.")
    assert "did not take effect" in _judge_area(tmp_path, original).headline


@pytest.mark.parametrize("where,sha,headline", [
    ("rerun", "f" * 20, "differs between the control run and the re-run"),
    ("rerun", "", "was not logged in both"),
    ("control", "", "was not logged in both"),
])
def test_area_script_needs_the_control_rtlil(tmp_path, where, sha, headline):
    original = _area_runs(tmp_path)
    log = run_dirs(tmp_path / where, P, D, T)[0] / "1_1_yosys_canonicalize.log"
    log.write_text(log.read_text().replace("05de5393fdca7cdb27b0", sha))
    v = _judge_area(tmp_path, original)
    assert v.kind == "inconclusive" and headline in v.headline and "1_1_yosys_canonicalize" in v.headline


def test_area_script_rtlil_is_not_compared_with_the_original(tmp_path):
    original = _area_runs(tmp_path)
    for name in ("control", "rerun"):
        log = run_dirs(tmp_path / name, P, D, T)[0] / "1_1_yosys_canonicalize.log"
        log.write_text(log.read_text().replace("05de5393fdca7cdb27b0", "f" * 20))
    assert _judge_area(tmp_path, original).kind == "fixed"


CONGESTED = _load(FIXTURES / "nangate45_gcd_congestion")
CONGESTED_TARGET, LOWERED = propose(CONGESTED, first_failure(CONGESTED))


def _sourced(logs, path="/work/fastroute_0.2.tcl"):
    with open(logs / "2_1_floorplan.log", "a") as f:
        f.write(f"source {path}\n")


def _judge_lowered(logs, status=0, timed_out=False):
    return judge(CONGESTED, CONGESTED_TARGET, LOWERED, _load(logs.parents[3]), status, timed_out)


@pytest.fixture
def lowered(tmp_path):
    shutil.copytree(FIXTURES / "nangate45_gcd_congestion", tmp_path / "run", copy_function=shutil.copyfile)
    logs = run_dirs(tmp_path / "run", P, D, T)[0]
    floorplan = logs / "2_1_floorplan.log"
    floorplan.write_text(floorplan.read_text().replace("source /sdc/fastroute.tcl\n", ""))
    return logs


def _routed(logs):
    shutil.copyfile(run_dirs(FIXTURES / "nangate45_gcd_base", P, D, T)[0] / "5_1_grt.log", logs / "5_1_grt.log")


@pytest.mark.parametrize("path", [None, "/sdc/fastroute.tcl", "/work/fastroute_0.1.tcl"])
def test_script_not_in_effect(lowered, path):
    if path:
        _sourced(lowered, path)
    assert "did not take effect" in _judge_lowered(lowered, 2).headline


def test_script_different_utilization(lowered):
    _sourced(lowered)
    floorplan = lowered / "2_1_floorplan.log"
    text = floorplan.read_text()
    assert "utilization: " in text
    floorplan.write_text(text.replace("utilization: ", "utilization: 1"))
    v = _judge_lowered(lowered, 2)
    assert "not the same design" in v.headline and v.notes[0].startswith("IFP-0107 was ")


def test_script_same_error_again(lowered):
    _sourced(lowered)
    v = _judge_lowered(lowered, 2)
    assert v.kind == "not_fixed" and "GRT-0116 is still logged" in v.headline


def test_script_timeout_after_global_routing(lowered):
    _sourced(lowered)
    _routed(lowered)
    v = _judge_lowered(lowered, None, True)
    assert v.headline == ("INCONCLUSIVE: the re-run timed out, but global routing finished without GRT-0116; "
                          "the rest is unknown")


def test_script_timeout_before_global_routing_ends(lowered):
    _sourced(lowered)
    (lowered / "5_1_grt.log").rename(lowered / "5_1_grt.tmp.log")
    (lowered / "5_1_grt.tmp.log").write_text("")
    assert _judge_lowered(lowered, None, True).headline == "INCONCLUSIVE: the re-run timed out"


def _overflowed(logs):
    _routed(logs)
    with open(logs / "5_1_grt.log", "a") as f:
        f.write("[WARNING GRT-0115] Global routing finished with overflow.\n")


@pytest.mark.parametrize("status", [0, 2])
def test_script_allowed_overflow_is_not_fixed(lowered, status):
    _sourced(lowered)
    _overflowed(lowered)
    v = _judge_lowered(lowered, status)
    assert v.headline == ("NOT FIXED: the congestion was not cleared: global routing finished with overflow "
                          "(GRT-0115 at 5_1_grt)")
    assert same_error_again(CONGESTED_TARGET, v, _load(lowered.parents[3]))


def test_script_timeout_with_allowed_overflow(lowered):
    _sourced(lowered)
    _overflowed(lowered)
    assert _judge_lowered(lowered, None, True).headline == (
        "INCONCLUSIVE: the re-run timed out; global routing finished with overflow (GRT-0115 at 5_1_grt), so the "
        "congestion was not cleared")


def _slower_run(root, period="1.100", ws=0.001, sdc=None, final=None, version="v1", sha="a" * 20, slower=True,
                logged=None, hold=None, drc=None, missing=None):
    _timing_run(root.parent, root.name, ws=ws, tns=0, hold=hold, drc=drc)
    logs = run_dirs(root, "nangate45", "gcd", "base")[0]
    (root / "results" / "nangate45" / "gcd" / "base" / "1_synth.sdc").write_text(
        f"create_clock -name clk -period {sdc or period} [get_ports clk]\n")
    (root / "results" / "nangate45" / "gcd" / "base" / "6_final.sdc").write_text(
        f"create_clock -name clk -period {final or period} [get_ports clk]\n")
    if missing:
        (root / "results" / "nangate45" / "gcd" / "base" / missing).unlink()
    path = CONTAINER_PATH if slower else "/x/constraint.sdc"
    run = ingest("nangate45", "gcd", "base", *run_dirs(root, "nangate45", "gcd", "base"))
    run.observations = [o for o in run.observations
                        if o.kind not in ("sdc_source", "openroad_version", "rtlil_sha1", "clock_period")]
    log = logs / "1_2_yosys.log"
    for stage, kind, value in (("1_2_yosys", "sdc_source", path), ("1_2_yosys", "openroad_version", version),
                               *([("1_2_yosys", "rtlil_sha1", sha)] if sha else []),
                               ("1_2_yosys", "clock_period", float(logged or period))):
        run.observations.append(Observation(stage, kind, (value,), log, 1, ""))
    return run


def _judge_slower(tmp_path, status=0, timed_out=False, change=None, **rerun):
    original = _slower_run(tmp_path / "original", "1.000", -0.1, slower=False)
    return judge_slower_clock(original, original, change, "clk", 1.0, "1.100", "ns",
                              _slower_run(tmp_path / "rerun", **rerun), status, timed_out)


@pytest.mark.parametrize("ws,kind,headline", [
    (0.001, "slower_met", "MEETS A SLOWER CLOCK, NOT THE ONE ASKED: setup timing is met at 1.100 ns, 1 asked "
                          "(WS 0.001)"),
    (-0.033, "slower_missed", "STILL MISSES SETUP AT A SLOWER CLOCK: WS -0.033 at 1.100 ns, 1 asked"),
])
def test_slower_clock_verdict(tmp_path, ws, kind, headline):
    verdict = _judge_slower(tmp_path, ws=ws)
    assert (verdict.kind, verdict.headline) == (kind, headline)
    assert verdict.notes[0] == "clock period: 1 -> 1.100" and verdict.notes[-1] == "I/O delays are not set"


@pytest.mark.parametrize("kwargs,headline", [
    (dict(timed_out=True), "the slower-clock run timed out"),
    (dict(slower=False), "the run did not log that it read the copy of the SDC"),
    (dict(version="v2"), "the runs used different OpenROAD versions"),
    (dict(sha="b" * 20), "the RTLIL sha1"),
    (dict(sdc="1.000"), "1_synth.sdc does not show clk at the new period"),
    (dict(final="1.000"), "6_final.sdc does not show clk at the new period"),
    (dict(status=1), "make exited with status 1"),
    (dict(sha=""), "was not logged in both runs"),
    (dict(change=_change(effect="9_none")), "did not take effect"),
    (dict(missing="1_synth.sdc"), "1_synth.sdc is missing"),
    (dict(missing="6_final.sdc"), "no SDC written after synthesis"),
    (dict(logged="1.000"), "the run did not log the new clock period"),
])
def test_slower_clock_inconclusive(tmp_path, kwargs, headline):
    verdict = _judge_slower(tmp_path, **kwargs)
    assert verdict.kind == "inconclusive" and headline in verdict.headline


@pytest.mark.parametrize("kwargs,headline", [
    (dict(hold=-0.2), "SETUP MET AT A SLOWER CLOCK, BUT STILL FAILS: hold: "),
    (dict(drc=3), "SETUP MET AT A SLOWER CLOCK, BUT STILL FAILS: "),
])
def test_slower_clock_met_but_still_fails(tmp_path, kwargs, headline):
    verdict = _judge_slower(tmp_path, **kwargs)
    assert verdict.kind == "slower_fails" and verdict.headline.startswith(headline)


def test_slower_clock_stopped_by_an_error(tmp_path):
    original = _slower_run(tmp_path / "original", "1.000", -0.1, slower=False)
    rerun = _slower_run(tmp_path / "rerun")
    _log_error(run_dirs(tmp_path / "rerun", "nangate45", "gcd", "base")[0], "5_2_route", "DRT-0001")
    errors = ingest("nangate45", "gcd", "base", rerun.logs_dir, rerun.reports_dir).findings
    rerun.findings = errors
    verdict = judge_slower_clock(original, original, None, "clk", 1.0, "1.100", "ns", rerun, 2, False)
    assert verdict.kind == "slower_fails"
    assert verdict.headline.startswith("NOT SHOWN TO MEET A SLOWER CLOCK: the run stopped with [ERROR DRT-0001]")
