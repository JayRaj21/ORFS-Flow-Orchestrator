"""The stage-by-stage timing report (`flow-orch stages`)."""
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


def test_empty_table():
    assert trend.table_lines([]) == ["no stage measured timing or logged an error"]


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
    assert line.endswith("setup turned negative; hold turned negative")


def test_no_logs_exits_2(tmp_path, capsys):
    assert cli.main(["stages", "--flow-dir", str(tmp_path), "--platform", "p", "--design", "d"]) == 2
