"""The stage-by-stage report (`flow-orch stages`)."""
import json
from pathlib import Path

import pytest

from flow_orchestrator import cli, trend
from flow_orchestrator.ingest import ingest

FIXTURES = Path(__file__).parent / "fixtures"
CASES = sorted(p.parent for p in FIXTURES.glob("*/MANIFEST.json"))


def _rows(tmp_path, stages, threshold=trend.DEFAULT_THRESHOLD, logs=None):
    for name, metrics in stages.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(
            {f"x__timing__{k}": v for k, v in metrics.items()}))
    for name, body in (logs or {}).items():
        (tmp_path / f"{name}.log").write_text(body)
    return trend.stage_rows(ingest("p", "d", "t", tmp_path, tmp_path), threshold)


def _flags(rows):
    return [r.flags for r in rows]


@pytest.mark.parametrize("kind", ["setup", "hold"])
def test_slack_turning_negative_is_flagged_once(tmp_path, kind):
    rows = _rows(tmp_path, {n: {f"{kind}__ws": v} for n, v in
                            (("2_1_a", 0.1), ("3_1_b", -0.1), ("4_1_c", -0.1), ("5_1_d", 0.1))})
    assert _flags(rows) == [(), (f"{kind} turned negative",), (), ()]


def test_negative_first_measurement(tmp_path):
    rows = _rows(tmp_path, {"2_1_a": {"setup__ws": -1}})
    assert _flags(rows) == [("setup negative at first measurement",)]


@pytest.mark.parametrize("tns, threshold, flags", [
    (-106, 5, ("setup TNS 6% worse",)),
    (-104, 5, ()),
    (-106, 10, ()),
    (-50, 5, ()),
])
def test_tns_threshold(tmp_path, tns, threshold, flags):
    rows = _rows(tmp_path, {"2_1_a": {"setup__tns": -100}, "3_1_b": {"setup__tns": tns}}, threshold)
    assert rows[1].flags == flags


def test_min_period_growth(tmp_path):
    rows = _rows(tmp_path, {"2_1_a": {"fmax": 1.0e9, "setup__ws": 1}, "2_2_gap": {"setup__ws": 1},
                            "3_1_b": {"fmax": 0.9e9, "setup__ws": 1}})
    assert rows[-1].flags == ("min period up 11.1%",)


def test_missing_values_compare_with_the_last_stage_that_had_them(tmp_path):
    rows = _rows(tmp_path, {"2_1_a": {"setup__ws": 1}, "3_1_b": {"hold__ws": 1},
                            "4_1_c": {"setup__ws": -1}})
    assert rows[-1].flags == ("setup turned negative",)


def test_failed_stage_without_metrics_is_listed(tmp_path):
    rows = _rows(tmp_path, {"2_1_a": {"setup__ws": 1}},
                 logs={"3_1_b": "[ERROR DPL-0038] no room\n", "3_2_c": "fine\n"})
    assert [r.stage for r in rows] == ["2_1_a", "3_1_b"]
    assert rows[1].flags == ("1 error(s) logged",)


def test_stage_with_only_an_abc_failure_is_listed(tmp_path):
    rows = _rows(tmp_path, {"2_1_a": {"setup__ws": 1}},
                 logs={"1_2_yosys": 'Warning: ABC: execution of command "x" failed: return code 134.\n'})
    assert [r.stage for r in rows] == ["1_2_yosys", "2_1_a"]
    assert rows[0].flags == ("ABC failed 1 time(s)",)


def test_empty_table():
    assert trend.table_lines([]) == ["no stage measured anything or logged an error"]


def _run(fx, capsys, *extra):
    m = json.loads((fx / "MANIFEST.json").read_text())
    rc = cli.main(["stages", "--flow-dir", str(fx), "--platform", m["platform"],
                   "--design", m["design"], "--tag", m["tag"], *extra])
    return rc, capsys.readouterr().out


@pytest.mark.parametrize("fx", CASES, ids=lambda p: p.name)
def test_every_fixture_reports(fx, capsys):
    rc, out = _run(fx, capsys)
    assert rc == 0
    assert len(out.splitlines()) >= 2


def test_aes_shows_the_hold_violation_after_global_route(capsys):
    _, out = _run(FIXTURES / "nangate45_aes_base", capsys)
    line = next(ln for ln in out.splitlines() if ln.startswith("5_1_grt"))
    assert "setup turned negative; hold turned negative" in line


def test_no_logs_exits_2(tmp_path, capsys):
    assert cli.main(["stages", "--flow-dir", str(tmp_path), "--platform", "p", "--design", "d"]) == 2


def _raw(tmp_path, stages, threshold=trend.DEFAULT_THRESHOLD):
    for name, metrics in stages.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(metrics))
    return trend.stage_rows(ingest("p", "d", "t", tmp_path, tmp_path), threshold)


def test_clock_skew_growth(tmp_path):
    rows = _raw(tmp_path, {n: {"x__clock__skew__setup": v} for n, v in
                           (("4_1_a", 1.0), ("5_1_b", 1.2), ("6_c", 1.21))})
    assert _flags(rows) == [(), ("clock skew up 20%",), ()]


@pytest.mark.parametrize("skew, threshold, flags", [
    (1.08, 10, ()),
    (1.03, 2, ("clock skew up 3%",)),
])
def test_clock_skew_threshold(tmp_path, skew, threshold, flags):
    rows = _raw(tmp_path, {"4_1_a": {"x__clock__skew__setup": 1.0},
                           "5_1_b": {"x__clock__skew__setup": skew}}, threshold)
    assert rows[1].flags == flags


@pytest.mark.parametrize("prev, skew, flags", [
    (0, 0.5, ("clock skew appeared",)),
    (0, -0.5, ("clock skew appeared",)),
    (0, 0, ()),
    (-1.0, -1.5, ("clock skew up 50%",)),
    (-1.0, 1.5, ("clock skew up 50%",)),
    (-1.5, -1.0, ()),
    (1.0, -3.0, ("clock skew up 200%",)),
])
def test_clock_skew_sign_and_zero(tmp_path, prev, skew, flags):
    rows = _raw(tmp_path, {"4_1_a": {"x__clock__skew__setup": prev},
                           "5_1_b": {"x__clock__skew__setup": skew}})
    assert _flags(rows) == [(), flags]


def test_clock_skew_baseline_survives_a_stage_without_skew(tmp_path):
    rows = _raw(tmp_path, {"5_1_grt": {"x__clock__skew__setup": 1.0},
                           "5_2_route": {"x__route__drc_errors": 0},
                           "6_report": {"x__clock__skew__setup": 1.2}})
    assert _flags(rows) == [(), (), ("clock skew up 20%",)]


@pytest.mark.parametrize("metric", ["route__drc_errors", "antenna__violating__nets"])
def test_stage_with_only_one_count_is_listed(tmp_path, metric):
    rows = _raw(tmp_path, {"5_2_route": {f"x__{metric}": 0}})
    assert [r.stage for r in rows] == ["5_2_route"]


@pytest.mark.parametrize("drc, antenna", [(3, 8), (123456, 234567)])
def test_count_columns_in_the_table(tmp_path, drc, antenna):
    rows = _raw(tmp_path, {"5_2_route": {"x__route__drc_errors": drc,
                                         "x__antenna__violating__nets": antenna}})
    head, line = trend.table_lines(rows)
    assert head.split()[-5:] == ["skew", "DRC", "antenna", "got", "worse"]
    assert line.split()[6:8] == [str(drc), str(antenna)]
    assert rows[0].flags == (f"{drc} routing DRC violation(s)",
                             f"{antenna} net(s) with antenna violations")


def test_drc_and_antenna_counts(tmp_path):
    rows = _raw(tmp_path, {
        "5_2_route": {"detailedroute__route__drc_errors": 7,
                      "detailedroute__route__drc_errors__iter:0": 900,
                      "detailedroute__antenna__violating__nets": 2}})
    assert (rows[0].drc, rows[0].antenna) == (7, 2)
    assert rows[0].flags == ("7 routing DRC violation(s)", "2 net(s) with antenna violations")


def test_zero_counts_are_shown_but_not_flagged(capsys):
    _, out = _run(FIXTURES / "nangate45_aes_base", capsys)
    line = next(ln for ln in out.splitlines() if ln.startswith("5_2_route"))
    assert line.split() == ["5_2_route", "-", "-", "-", "-", "-", "0", "0"]
