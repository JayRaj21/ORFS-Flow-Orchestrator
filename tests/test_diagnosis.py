import json
from dataclasses import replace
from pathlib import Path

import pytest

from flow_orchestrator import catalog, period
from flow_orchestrator.diagnosis import abc_failure_lines, first_failure, headline
from flow_orchestrator.ingest import ingest, run_dirs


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
    rc, _ = _cli(tmp_path, _LOOKALIKES + "Elapsed time: 0:00.10[h:]min:sec.\n", capsys)
    assert rc == 0


STAGES = ("2_1_floorplan", "3_3_place_gp", "3_4_place_resized", "3_5_place_dp", "4_1_cts", "5_1_grt", "6_report")
# (setup worst slack, fmax) per STAGES, values copied from sky130hd runs' metrics JSON; these are not fixtures
SKY = {
    "aes_base": ((-6.15425, 102519000.0), (-0.735296, 230665000.0), (-0.735296, 230665000.0),
                 (-0.724004, 231267000.0), (-0.0889284, 271081000.0), (-0.286215, 257320000.0),
                 (-0.169046, 265319000.0)),
    "ibex_base": ((-19.758, 33604500.0), (0.210099, 102250000.0), (0.210099, 102250000.0),
                  (0.194986, 101989000.0), (-0.0111662, 99888500.0), (-0.252665, 97535600.0),
                  (-0.0527844, 99474900.0)),
    "gcd_base": ((-1.15407, 443642000.0), (-1.49855, 384831000.0), (-1.49855, 384831000.0),
                 (-1.53442, 379591000.0), (-1.56676, 374986000.0), (-1.84525, 339529000.0),
                 (-1.79576, 345333000.0)),
    "ibex_tight_clock": ((-24.758, 33604500.0), (-4.531, 104921000.0), (-4.531, 104921000.0),
                         (-4.47341, 105559000.0), (-3.8756, 112668000.0), (-4.1096, 109774000.0),
                         (-3.92919, 111992000.0)),
}


def _series(tmp_path, series, logs=None):
    files = {}
    for stage, (ws, fmax) in zip(STAGES, series):
        files[f"{stage}.json"] = {"x__timing__setup__ws": ws}
        if fmax is not None:
            files[f"{stage}.json"]["x__timing__fmax"] = fmax
    files.update(logs or {})
    return _mk(tmp_path, files)


@pytest.mark.parametrize("name,stage,onset", [
    ("aes_base", "5_1_grt", "2_1_floorplan"),
    ("ibex_base", "5_1_grt", "4_1_cts"),
    ("gcd_base", "2_1_floorplan", "2_1_floorplan"),
    ("ibex_tight_clock", "2_1_floorplan", "2_1_floorplan"),
])
def test_sky130hd_series(tmp_path, name, stage, onset):
    dx = first_failure(_series(tmp_path, SKY[name]))
    assert (dx.first_failure, dx.onset) == (stage, onset)
    if stage != onset:
        assert f"already negative from {onset}" in dx.reason


def test_rule_does_not_depend_on_slack_unit(tmp_path):
    series = [(ws * 1000, fmax) for ws, fmax in SKY["aes_base"]]
    assert first_failure(_series(tmp_path, series)).first_failure == "5_1_grt"


@pytest.mark.parametrize("series", [
    ((-0.1, 100.0), (-0.199, 90.0), (-0.199, 90.0)),
    ((-0.1, 100.0), (-0.3, 99.5), (-0.3, 99.5)),
    ((-0.1, 100.0), (-0.3, None), (-0.3, 90.0)),
    ((-0.1, None), (-0.3, 90.0), (-0.3, 90.0)),
    ((-0.1, 100.0), (-0.3, 0.0), (-0.3, 90.0)),
    ((-0.1, 100.0), (-0.3, 90.0), (-0.05, 100.0)),
], ids=["ratio-under-2", "period-under-1-percent", "no-fmax", "no-previous-fmax", "zero-fmax", "recovers"])
def test_onset_is_kept(tmp_path, series):
    dx = first_failure(_series(tmp_path, series))
    assert dx.first_failure == dx.onset == "2_1_floorplan"


def test_larger_drop_wins(tmp_path):
    dx = first_failure(_series(tmp_path, ((-0.1, 100.0), (-0.2, 90.0), (-0.5, 80.0))))
    assert dx.first_failure == "3_4_place_resized"
    assert dx.reason.endswith("to 3_4_place_resized (-0.500), the final measured stage; "
                              "it was already negative from 2_1_floorplan (-0.100)")


@pytest.mark.parametrize("series,stage", [
    (((-0.1, 100.0), (-0.3, 90.0), (-0.3, 90.0), (-0.05, 100.0)), "2_1_floorplan"),
    (((-0.1, 100.0), (-0.3, 90.0), (-0.05, 100.0), (-0.2, 91.0)), "3_5_place_dp"),
    (((-0.1, 100.0), (-1.0, 80.0), (-0.2, 95.0), (-0.4, 85.0)), "3_3_place_gp"),
    (((-1.0, 100.0), (-4.0, 80.0), (-2.0, 90.0), (-5.0, 70.0)), "3_3_place_gp"),
    (((-0.25, 100.0), (-0.5, 90.0)), "3_3_place_gp"),
    (((-0.1, 100.0), (-0.3, 98.5)), "3_3_place_gp"),
    (((-0.25, 100.0), (-0.5, 90.0), (-0.25, 100.0)), "2_1_floorplan"),
], ids=["recovers-two-stages-later", "earlier-step-recovered", "larger-drop-first", "tie-takes-earliest",
        "exactly-doubled", "period-between-1-and-2-percent", "back-to-pre-step-value"])
def test_step_selection(tmp_path, series, stage):
    assert first_failure(_series(tmp_path, series)).first_failure == stage


_RSZ = "[WARNING RSZ-0062] Unable to repair all setup violations.\n"


@pytest.mark.parametrize("logged,where", [
    ((), "3_3_place_gp or 2_1_floorplan"),
    (("2_1_floorplan",), "3_3_place_gp"),
    (("3_3_place_gp",), None),
], ids=["neither", "onset-only", "reported-stage"])
def test_cli_no_known_message_line(tmp_path, capsys, logged, where):
    d = tmp_path / "logs" / "p" / "d" / "t"
    d.mkdir(parents=True)
    for stage, ws, fmax in (("2_1_floorplan", -0.1, 100.0), ("3_3_place_gp", -0.5, 80.0)):
        (d / f"{stage}.json").write_text(json.dumps({"x__timing__setup__ws": ws, "x__timing__fmax": fmax}))
    for stage in logged:
        (d / f"{stage}.log").write_text(_RSZ)
    cli.main(["diagnose", "--verbose", "--flow-dir", str(tmp_path), "--platform", "p", "--design", "d",
              "--tag", "t"])
    lines = [line for line in capsys.readouterr().out.splitlines() if "no known timing-related" in line]
    assert lines == ([] if where is None else [f"  no known timing-related message was logged at {where}"])


def test_error_wins_over_material_worsening(tmp_path):
    run = _series(tmp_path, SKY["aes_base"], {"3_3_place_gp.log": "[ERROR DRT-0001] boom\n"})
    dx = first_failure(run)
    assert dx.first_failure == "3_3_place_gp"
    assert dx.onset is None


def test_notice_only_onset_says_no_known_message(tmp_path, capsys):
    d = tmp_path / "logs" / "p" / "d" / "t"
    d.mkdir(parents=True)
    (d / "2_1_floorplan.log").write_text("[WARNING ORD-0012] hier\n")
    (d / "2_1_floorplan.json").write_text(json.dumps({"floorplan__timing__setup__ws": -0.5}))
    rc = cli.main(["diagnose", "--verbose", "--flow-dir", str(tmp_path), "--platform", "p", "--design", "d",
                   "--tag", "t"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "  no known timing-related message was logged at 2_1_floorplan" in out.splitlines()
    assert "[WARNING" not in out


FIXTURES = Path(__file__).parent / "fixtures"


def test_fixture_without_timing_message_says_so(capsys):
    cli.main(["diagnose", "--verbose", "--flow-dir", str(FIXTURES / "nangate45_aes_base"),
              "--platform", "nangate45", "--design", "aes"])
    assert "  no known timing-related message was logged at 5_1_grt" in capsys.readouterr().out.splitlines()


@pytest.mark.parametrize("fx", sorted(p.parent for p in FIXTURES.glob("*/MANIFEST.json")), ids=lambda p: p.name)
def test_timing_evidence_is_timing_only(fx):
    m = json.loads((fx / "MANIFEST.json").read_text())
    p, d, t = m["platform"], m["design"], m["tag"]
    dx = first_failure(ingest(p, d, t, fx / "logs" / p / d / t, fx / "reports" / p / d / t))
    if dx.onset is not None:
        assert all(catalog.lookup(f.code, f.severity).category == "timing" for f in dx.evidence)


def _default(flow, capsys, design="gcd", platform="nangate45"):
    cli.main(["diagnose", "--flow-dir", str(flow), "--platform", platform, "--design", design])
    return capsys.readouterr().out.splitlines()


@pytest.mark.parametrize("name, platform, design", [
    ("asap7_gcd_base", "asap7", "gcd"), ("nangate45_aes_base", "nangate45", "aes"),
    ("nangate45_gcd_base", "nangate45", "gcd"), ("nangate45_ibex_tight_clock", "nangate45", "ibex"),
])
def test_setup_miss_answer_is_short(capsys, name, platform, design):
    assert len(_default(FIXTURES / name, capsys, design, platform)) <= 15


@pytest.mark.parametrize("name, platform, design, unit", [
    ("asap7_gcd_base", "asap7", "gcd", "ps"), ("nangate45_gcd_base", "nangate45", "gcd", "ns"),
])
def test_time_unit(name, platform, design, unit):
    flow = FIXTURES / name
    assert period.time_unit(ingest(platform, design, "base", *run_dirs(flow, platform, design, "base"))) == unit


@pytest.mark.parametrize("asked, ws, unit", [
    (0.31, -389.69, "ps"), (310.0, -80.0, "ps"), (310.0, 0.0, None),
], ids=["period-written-1000x-off", "consistent", "slack-does-not-fit"])
def test_time_unit_needs_period_less_slack_to_fit_fmax(tmp_path, asked, ws, unit):
    run = _mk(tmp_path, {"6_report.json": {"finish__timing__setup__ws": ws, "finish__timing__fmax": 1e12 / 390}})
    assert period.time_unit(replace(run, clock=("clk", asked))) == unit


def test_time_unit_without_a_period(tmp_path):
    run = _mk(tmp_path, {"6_report.json": {"finish__timing__fmax": 1e9}})
    assert period.time_unit(run) is None


def test_unknown_id_says_so_once(tmp_path, capsys):
    rc, out = _cli(tmp_path, "[ERROR ZZZ-0001] boom\n[ERROR ZZZ-0001] again\n", capsys)
    assert rc == 1
    assert out.count("      not in the catalog: no advice for this error\n") == 1


def test_moved_stage_headline(tmp_path):
    run = _series(tmp_path, ((-0.1, 100.0), (-0.5, 80.0)))
    assert headline(run, first_failure(run)) == [
        "2_1_floorplan — setup worst slack is negative from there (-0.100) to 3_3_place_gp (-0.500), "
        "the last stage measured",
        "  got much worse at 3_3_place_gp: -0.100 -> -0.500"]


def _abc(number, module, code=134, step=None):
    return (f"{number}. Mapping module '{module}'.\n{step or number}.4. Executing ABC9.\n"
            f'Warning: ABC: execution of command ""yosys-abc" -s 2>&1" failed: return code {code}.\n')


_NOT_JUDGED = "  not judged: the log does not say whether this changed the netlist"
_SIGABRT = "  (inferred) 134 is 128 + 6: ABC was stopped by SIGABRT"
_SEEN = ["  seen once elsewhere (sky130hd ibex): code 134 came from ABC's self-check,",
         "    after the result was written; this run was not checked"]


def test_one_abc_failure(tmp_path):
    run = _mk(tmp_path, {"1_2_yosys.log": _abc("16.11", "ibex_core")})
    assert abc_failure_lines(run) == [
        "NOTE: ABC failed in 1_2_yosys with return code 134, and Yosys only warned  (1_2_yosys.log:3)",
        "  while mapping: ibex_core", _SIGABRT, *_SEEN, _NOT_JUDGED]


def test_many_abc_failures(tmp_path):
    run = _mk(tmp_path, {"1_2_yosys.log": "".join(_abc(f"16.{i}", f"m{i}") for i in range(9))})
    assert abc_failure_lines(run) == [
        "NOTE: ABC failed 9 times in 1_2_yosys with return code 134, and Yosys only warned"
        "  (first at 1_2_yosys.log:3)",
        "  while mapping: m0, m1, m2 and 6 more", _SIGABRT, *_SEEN, _NOT_JUDGED]


def test_abc_failures_with_different_codes(tmp_path):
    run = _mk(tmp_path, {"1_2_yosys.log": _abc("1.1", "a", 139) + _abc("1.2", "a", 134) + _abc("1.3", "b", 139)})
    assert abc_failure_lines(run) == [
        "NOTE: ABC failed 3 times in 1_2_yosys with return codes 139, 134, and Yosys only warned"
        "  (first at 1_2_yosys.log:3)",
        "  while mapping: a, b", "  (inferred) 139 is 128 + 11: ABC was stopped by SIGSEGV", _SIGABRT, *_SEEN,
        _NOT_JUDGED]


def test_abc_failure_without_a_signal_or_a_matching_module(tmp_path):
    run = _mk(tmp_path, {"1_2_yosys.log": _abc("16.11", "ibex_core", code=1, step="16.12")})
    assert abc_failure_lines(run) == [
        "NOTE: ABC failed in 1_2_yosys with return code 1, and Yosys only warned  (1_2_yosys.log:3)", _NOT_JUDGED]


def test_abc_134_outside_abc9_has_no_earlier_finding(tmp_path):
    warning = 'Warning: ABC: execution of command ""yosys-abc" -s 2>&1" failed: return code 134.\n'
    run = _mk(tmp_path, {"1_2_yosys.log": warning})
    assert abc_failure_lines(run) == [
        "NOTE: ABC failed in 1_2_yosys with return code 134, and Yosys only warned  (1_2_yosys.log:1)",
        _SIGABRT, _NOT_JUDGED]


def test_no_abc_failure(tmp_path):
    assert abc_failure_lines(_mk(tmp_path, {"1_2_yosys.log": ""})) == []
