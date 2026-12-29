import json
from dataclasses import replace
from pathlib import Path

import pytest

from flow_orchestrator import cli, ingest as ingest_mod, timing
from flow_orchestrator.diagnosis import first_failure
from flow_orchestrator.ingest import ingest, run_dirs

FIXTURES = Path(__file__).parent / "fixtures"
CASES = sorted(p.parent for p in FIXTURES.glob("*/MANIFEST.json")
               if not p.parent.name.endswith((".tmp", ".old")))
WORST = "WORST SETUP PATH AT"
START = "FAILS FROM THE START"
WITH_PATH = {"nangate45_gcd_base", "nangate45_aes_base", "asap7_gcd_base", "nangate45_ibex_tight_clock",
             "sky130hd_gcd_base", "sky130hd_gcd_tight_clock", "sky130hd_ibex_base"}
FROM_START = {"asap7_gcd_base", "nangate45_ibex_tight_clock", "sky130hd_gcd_base", "sky130hd_gcd_tight_clock"}

ASAP7 = """\
FAILS FROM THE START: setup slack is negative at all 7 stages that measured it
  setup WS: -131.470 at 2_1_floorplan, -81.247 at 6_report (best: -70.364 at 4_1_cts)
  setup TNS: -2010.490 at 2_1_floorplan, -1402.570 at 6_report
  violating endpoints: 18 at 3_4_place_resized, 24 at 6_report
WORST SETUP PATH AT 6_report (6_finish.rpt:83): register to register, misses by 81.25, 26% of the 310.00 between its clock edges
  from dpath.a_reg.out[7]$_DFFE_PP_ (rising edge-triggered flip-flop clocked by core_clock)
  to dpath.a_reg.out[11]$_DFFE_PP_ (rising edge-triggered flip-flop clocked by core_clock)
  arrival 432.71 = clock to startpoint 39.27 + clock-to-output 42.22 + 351.22 through 17 cells and their wires
  required 351.47 = clock edge 310.00 + clock network 36.07 + clock reconvergence pessimism 2.86 + library setup time 2.54
  largest cell delays: _629_ (HAxp5_ASAP7_75t_R) 32.78, fanout 2; _640_ (HAxp5_ASAP7_75t_R) 30.86, fanout 2; _379_ (OA211x2_ASAP7_75t_R) 25.98, fanout 3
  2 of the 17 cells have "buf" in their type name; together 43.15
WORST SETUP PATH AT 2_1_floorplan (2_floorplan_final.rpt:62): register to register, misses by 131.47, 42% of the 310.00 between its clock edges
  from dpath.b_reg.out[8]$_DFFE_PP_ (rising edge-triggered flip-flop clocked by core_clock)
  to dpath.a_reg.out[11]$_DFFE_PP_ (rising edge-triggered flip-flop clocked by core_clock)
  arrival 432.49 = clock to startpoint 0.00 + clock-to-output 40.83 + 391.66 through 16 cells and their wires
  required 301.03 = clock edge 310.00 + clock network 0.00 - library setup time 8.97
  largest cell delays: _628_ (HAxp5_ASAP7_75t_R) 69.05, fanout 7; _640_ (HAxp5_ASAP7_75t_R) 53.11, fanout 5; _371_ (OR2x2_ASAP7_75t_R) 30.17, fanout 4
  1 of the 16 cells have "buf" in their type name; together 21.80
""".splitlines()

HOLD = """\
HOLD FAILS FROM THE START: hold slack is negative at all 7 stages that measured it
  hold WS: -0.191 at 2_1_floorplan, -0.186 at 6_report (best: -0.184 at 5_1_grt)
WORST HOLD PATH AT 6_report (6_finish.rpt:36): register to register, data arrives 0.19 too early
  from dpath.b_reg.out[8]$_DFFE_PP_ (rising edge-triggered flip-flop clocked by core_clock)
  to dpath.b_reg.out[8]$_DFFE_PP_ (rising edge-triggered flip-flop clocked by core_clock)
  arrival 0.19 = clock to startpoint 0.07 + clock-to-output 0.09 + 0.03 through 2 cells and their wires
  required 0.38 = clock edge 0.00 + clock network 0.07 + clock uncertainty 0.30 (these rounded terms add up to 0.37)
  clock skew 0.00 = clock to endpoint 0.07 - clock to startpoint 0.07
  largest cell delays: _807_ (INV_X1) 0.02, fanout 1; _808_ (OAI21_X2) 0.01, fanout 1
  (inferred) Without the 0.30 clock uncertainty this path would meet hold by 0.11
""".splitlines()

KEY_LINES = {
    "nangate45_gcd_base": [
        "register to output, misses by 0.03, 7% of the 0.46 between its clock edges",
        "through 10 cells and their wires",
        "- output external delay 0.09 (20% of 0.46)",
        '  2 of the 10 cells have "buf" in their type name; together 0.05',
        "  worst register-to-register path: slack 0.01",
        "  (inferred) Without the 0.09 I/O delay this path would meet timing by 0.06",
    ],
    "nangate45_aes_base": [
        "register to register, misses by 0.02, 2% of the 0.82 between its clock edges",
        "through 13 cells and their wires",
    ],
    "nangate45_ibex_tight_clock": [
        "register to register, misses by 0.89, 74% of the 1.20 between its clock edges",
        "  violating endpoints: 1885 at 3_4_place_resized, 1886 at 6_report",
        "  worst slack in other path groups: asynchronous 0.55, gated clock 0.26",
    ],
}


def _diagnose(fx, capsys):
    m = json.loads((fx / "MANIFEST.json").read_text())
    rc = cli.main(["diagnose", "--verbose", "--flow-dir", str(fx), "--platform", m["platform"],
                   "--design", m["design"], "--tag", m["tag"]])
    return rc, capsys.readouterr().out.splitlines()


def _ingested(fx):
    m = json.loads((fx / "MANIFEST.json").read_text())
    p, d, t = m["platform"], m["design"], m["tag"]
    return ingest(p, d, t, fx / "logs" / p / d / t, fx / "reports" / p / d / t)


def _explained(fx):
    run = _ingested(fx)
    return timing.explain_lines(run, first_failure(run))


def test_golden_block():
    assert _explained(FIXTURES / "asap7_gcd_base") == ASAP7


def test_golden_hold_block():
    assert _explained(FIXTURES / "nangate45_gcd_hold") == HOLD


@pytest.mark.parametrize("fx", [p for p in CASES if p.name != "nangate45_gcd_hold"], ids=lambda p: p.name)
def test_no_other_fixture_has_hold_lines(fx):
    assert not any("HOLD" in x for x in _explained(fx))


@pytest.mark.parametrize("fx", CASES, ids=lambda p: p.name)
def test_every_fixture_min_path_has_detail(fx):
    paths = [p for p in _ingested(fx).paths if p.stage == "6_report" and p.section == "min"]
    assert [(p.source.name, p.line) for p in paths if p.detail is None] == []


@pytest.mark.parametrize("name", sorted(KEY_LINES))
def test_key_lines(name):
    out = "\n".join(_explained(FIXTURES / name))
    for text in KEY_LINES[name]:
        assert text in out


@pytest.mark.parametrize("fx", CASES, ids=lambda p: p.name)
def test_only_adds_lines_to_timing_failures(fx, capsys, monkeypatch):
    added = _explained(fx)
    assert any(x.startswith(WORST) for x in added) == (fx.name in WITH_PATH)
    assert any(x.startswith(START) for x in added) == (fx.name in FROM_START)
    rc, new = _diagnose(fx, capsys)
    monkeypatch.setattr(timing, "explain_lines", lambda run, dx: [])
    old_rc, old = _diagnose(fx, capsys)
    assert rc == old_rc
    assert not any(x.startswith((WORST, START)) for x in old)
    at = next((i for i, (a, b) in enumerate(zip(new, old)) if a != b), len(old))
    assert new == old[:at] + added + old[at:]


def _report(startpoint="Startpoint: a (rising edge-triggered flip-flop clocked by clk)",
            endpoint="Endpoint: b (rising edge-triggered flip-flop clocked by clk)",
            group="clk", rows=None, slack="-0.50", title="max"):
    rows = rows or """\
                  0.00    0.00    0.00   clock clk (rise edge)
                          0.00    0.00   clock network delay (ideal)
                  0.00    0.00    0.00 ^ a/CLK (dff)
     1    0.00    0.05    0.30    0.30 ^ a/Q (dff)
                                         n1 (net)
                  0.05    0.00    0.30 ^ u1/A (buf_1)
     2    0.00    0.05    1.10    1.40 ^ u1/X (buf_1)
                                         n2 (net)
                  0.05    0.00    1.40 ^ b/D (dff)
                                  1.40   data arrival time

                  0.00    1.00    1.00   clock clk (rise edge)
                          0.00    1.00   clock network delay (ideal)
                          0.00    1.00   clock reconvergence pessimism
                                  1.00 ^ b/CLK (dff)
                         -0.10    0.90   library setup time
                                  0.90   data required time
"""
    return f"""\
==========================================================================
finish report_checks -path_delay {title}
--------------------------------------------------------------------------
{startpoint}
{endpoint}
Path Group: {group}
Path Type: max

Fanout     Cap    Slew   Delay    Time   Description
-----------------------------------------------------------------------------
{rows}-----------------------------------------------------------------------------
                                  0.90   data required time
                                 -1.40   data arrival time
-----------------------------------------------------------------------------
                                 {slack}   slack (VIOLATED)

"""


def _run(tmp_path, report, ws=-0.5):
    logs, reports = tmp_path / "logs", tmp_path / "reports"
    logs.mkdir()
    reports.mkdir()
    (logs / "6_report.json").write_text(json.dumps({"finish__timing__setup__ws": ws}))
    if report is not None:
        (reports / "6_finish.rpt").write_text(report)
    return ingest("p", "d", "t", logs, reports)


def _lines(run):
    return timing.explain_lines(run, first_failure(run))


def test_synthetic_path(tmp_path):
    assert _lines(_run(tmp_path, _report())) == [
        "WORST SETUP PATH AT 6_report (6_finish.rpt:4): register to register, misses by 0.50, "
        "50% of the 1.00 between its clock edges",
        "  from a (rising edge-triggered flip-flop clocked by clk)",
        "  to b (rising edge-triggered flip-flop clocked by clk)",
        "  arrival 1.40 = clock to startpoint 0.00 + clock-to-output 0.30 + 1.10 through 1 cells and their wires",
        "  required 0.90 = clock edge 1.00 + clock network 0.00 - library setup time 0.10",
        "  largest cell delays: u1 (buf_1) 1.10, fanout 2",
        '  1 of the 1 cells have "buf" in their type name; together 1.10',
    ]


def test_missing_report(tmp_path):
    assert _lines(_run(tmp_path, None)) == []


@pytest.mark.parametrize("marker", ["data arrival time", "slack (VIOLATED)"])
def test_truncated_block_is_dropped(tmp_path, marker):
    text = _report()
    assert _lines(_run(tmp_path, text[:text.index(marker)])) == []


@pytest.mark.parametrize("row", [
    "                          0.00    0.30   time given to startpoint\n",
    "                          0.0     0.30   clock uncertainty\n",
])
def test_unfamiliar_row_leaves_only_the_header(tmp_path, row):
    text = _report().replace("                                  1.40   data arrival time",
                             row + "                                  1.40   data arrival time")
    assert _lines(_run(tmp_path, text)) == [
        "WORST SETUP PATH AT 6_report (6_finish.rpt:4): register to register, misses by 0.50",
        "  from a (rising edge-triggered flip-flop clocked by clk)",
        "  to b (rising edge-triggered flip-flop clocked by clk)",
    ]


def test_slack_not_matching_metric(tmp_path):
    assert _lines(_run(tmp_path, _report(), ws=-0.6)) == []


def test_wrapped_headers(tmp_path):
    text = _report(startpoint="Startpoint: a\n            (rising edge-triggered flip-flop clocked by clk)",
                   endpoint="Endpoint: b\n          (rising edge-triggered flip-flop clocked by clk)")
    [path] = _run(tmp_path, text).paths
    assert (path.startpoint, path.endpoint) == ("a", "b")
    assert path.start_desc == path.end_desc == "rising edge-triggered flip-flop clocked by clk"
    assert path.detail is not None


INPUT_ROWS = """\
                          0.00    0.00   clock clk (rise edge)
                          0.00    0.00   clock network delay (propagated)
                          0.20    0.20 ^ input external delay
     1    0.00    0.00    0.00    0.20 ^ din (in)
                                         din (net)
                  0.00    0.00    0.20 ^ u1/A (and2)
     1    0.00    0.05    1.20    1.40 ^ u1/X (and2)
                                         n2 (net)
                  0.05    0.00    1.40 ^ b/D (dff)
                                  1.40   data arrival time

                          1.00    1.00   clock clk (rise edge)
                          0.00    1.00   clock network delay (propagated)
                          0.00    1.00   clock reconvergence pessimism
                                  1.00 ^ b/CLK (dff)
                         -0.10    0.90   library setup time
                                  0.90   data required time
"""


def test_input_to_register(tmp_path):
    out = _lines(_run(tmp_path, _report(startpoint="Startpoint: din (input port clocked by clk)", rows=INPUT_ROWS)))
    assert "input to register" in out[0]
    assert out[3] == ("  arrival 1.40 = clock to startpoint 0.00 + input external delay 0.20 (20% of 1.00)"
                      " + clock-to-output 0.00 + 1.20 through 1 cells and their wires")
    assert out[-1] == ("  (inferred) The I/O delay alone does not explain the miss: without the 0.20 "
                       "this path would still miss by 0.30")


def test_half_cycle(tmp_path):
    rows = """\
                  0.00    0.50    0.50   clock clk (fall edge)
                          0.00    0.50   clock network delay (ideal)
                  0.00    0.00    0.50 v a/CLK (dff)
     1    0.00    0.05    0.90    1.40 v a/Q (dff)
                                  1.40   data arrival time

                  0.00    1.00    1.00   clock clk (rise edge)
                          0.00    1.00   clock network delay (ideal)
                         -0.10    0.90   library setup time
                                  0.90   data required time
"""
    out = _lines(_run(tmp_path, _report(rows=rows)))
    assert out[0].endswith("misses by 0.50, 100% of the 0.50 between its clock edges")
    assert out[3] == ("  arrival 1.40 = clock edge 0.50 + clock to startpoint 0.00 + clock-to-output 0.90"
                      " + 0.00 through 0 cells and their wires")
    assert not any("largest" in x or '"buf"' in x for x in out)


def test_several_groups_and_reg_to_reg(tmp_path):
    text = (_report(group="other", slack="-0.20") + _report() + _report(group="other", slack="-0.30")
            + _report(endpoint="Endpoint: y (output port clocked by clk)", title="max reg to reg", slack="-0.10")
            + _report(title="min", slack="-9.00") + _report(title="max -unconstrained", slack="-9.00"))
    out = _lines(_run(tmp_path, text))
    assert out[-1] == "  worst slack in other path groups: other -0.30"
    assert not any("register-to-register" in x for x in out)


def test_report_over_limit(tmp_path, monkeypatch):
    text = _report()
    monkeypatch.setattr(ingest_mod, "_REPORT_LIMIT", len(text) // 2)
    assert _lines(_run(tmp_path, text)) == []


def _default_rows():
    text = _report()
    return text.split("-" * 77 + "\n")[1]


DIN = "Startpoint: din (input port clocked by clk)"


# OpenSTA output for set_input_delay -reference_pin on sky130hd gcd.
REF_ROWS = """\
                          0.00    0.00   clock core_clock (rise edge)
                          0.00    0.00   clock source latency
     1    0.00    0.00    0.00    0.00 ^ clk (in)
                  0.00    0.00    0.00 ^ clkbuf_0_clk/A (sky130_fd_sc_hd__clkbuf_8)
     4    0.02    0.05    0.11    0.11 ^ clkbuf_0_clk/X (sky130_fd_sc_hd__clkbuf_8)
                  0.05    0.00    0.11 ^ ref/CLK (sky130_fd_sc_hd__dfxtp_4)
                          0.30    0.41 v input external delay
     1    0.00    0.00    0.00    0.41 v din (in)
                  0.00    0.00    0.41 v u1/A (sky130_fd_sc_hd__mux2_4)
     1    0.00    0.05    0.77    1.18 v u1/X (sky130_fd_sc_hd__mux2_4)
                  0.05    0.00    1.18 v b/D (sky130_fd_sc_hd__edfxtp_1)
                                  1.18   data arrival time

                          1.10    1.10   clock core_clock (rise edge)
                          0.00    1.10   clock source latency
                                  1.34 ^ b/CLK (sky130_fd_sc_hd__edfxtp_1)
                          0.00    1.34   clock reconvergence pessimism
                         -0.24    1.10   library setup time
                                  1.10   data required time
"""


def test_reference_pin_clock_tree_is_launch_clock(tmp_path):
    out = _lines(_run(tmp_path, _report(rows=REF_ROWS, slack="-0.08", startpoint=DIN), ws=-0.08))
    assert out[3] == ("  arrival 1.18 = clock to startpoint 0.11 + input external delay 0.30 (27% of 1.10)"
                      " + clock-to-output 0.00 + 0.77 through 1 cells and their wires")


@pytest.mark.parametrize("kind", ["ideal", "propagated"])
def test_input_path_clock_delay(tmp_path, kind):
    rows = INPUT_ROWS.replace("0.00    0.00   clock network delay (propagated)",
                              f"0.15    0.15   clock network delay ({kind})").replace(
        "0.20    0.20 ^ input external delay", "0.20    0.35 ^ input external delay").replace(
        "0.00    0.20 ^ din (in)", "0.00    0.35 ^ din (in)")
    out = _lines(_run(tmp_path, _report(rows=rows, startpoint=DIN)))
    assert "clock to startpoint 0.15 + input external delay 0.20" in out[3]


def test_input_port_own_delay(tmp_path):
    rows = INPUT_ROWS.replace("0.00    0.20 ^ din (in)", "0.06    0.26 ^ din (in)")
    out = _lines(_run(tmp_path, _report(rows=rows, startpoint=DIN)))
    assert out[3] == ("  arrival 1.40 = clock to startpoint 0.00 + input external delay 0.20 (20% of 1.00)"
                      " + input port delay 0.06 + clock-to-output 0.00 + 1.14 through 1 cells and their wires")


def test_required_minus_arrival_must_match_slack(tmp_path):
    rows = _default_rows().replace("0.90   data required time", "0.95   data required time")
    assert len(_lines(_run(tmp_path, _report(rows=rows)))) == 3


def test_slack_just_outside_metric_tolerance(tmp_path):
    assert _lines(_run(tmp_path, _report(), ws=-0.52)) == []


def test_min_path_type_is_not_a_setup_path(tmp_path):
    assert _lines(_run(tmp_path, _report().replace("Path Type: max", "Path Type: min"))) == []


def test_port_rows_are_not_cells(tmp_path):
    rows = _default_rows().replace(
        "                                  1.40   data arrival time",
        "     1    0.00    0.00    0.00    1.40 ^ p (in)\n"
        "     1    0.00    0.00    0.00    1.40 ^ y (out)\n"
        "                                  1.40   data arrival time")
    assert "through 1 cells" in _lines(_run(tmp_path, _report(rows=rows)))[3]


def test_several_clock_to_output_rows_are_summed(tmp_path):
    rows = _default_rows().replace(
        "0.30    0.30 ^ a/Q (dff)\n",
        "0.30    0.30 ^ a/Q (dff)\n     1    0.00    0.05    0.20    0.50 ^ a/QN (dff)\n")
    assert "clock-to-output 0.50 + 0.90 through 1 cells" in _lines(_run(tmp_path, _report(rows=rows)))[3]


def test_startpoint_without_output_row_has_no_detail(tmp_path):
    rows = _default_rows().replace("     1    0.00    0.05    0.30    0.30 ^ a/Q (dff)\n", "")
    assert len(_lines(_run(tmp_path, _report(rows=rows)))) == 3


def test_latch_is_a_register(tmp_path):
    latch = "Startpoint: a (positive level-sensitive latch clocked by clk)"
    assert "register to register" in _lines(_run(tmp_path, _report(startpoint=latch)))[0]


def test_clock_uncertainty(tmp_path):
    rows = _default_rows().replace("0.00    1.00   clock reconvergence pessimism",
                                   "-0.05    0.95   clock uncertainty")
    assert _lines(_run(tmp_path, _report(rows=rows)))[4] == (
        "  required 0.90 = clock edge 1.00 + clock network 0.00 - clock uncertainty 0.05"
        " - library setup time 0.10")


@pytest.mark.parametrize("delay, inferred", [("0.49", False), ("0.51", False), ("0.48", True), ("0.52", True)])
def test_io_margin(tmp_path, delay, inferred):
    rows = INPUT_ROWS.replace("0.20    0.20 ^ input external delay", f"{delay}    {delay} ^ input external delay")
    out = _lines(_run(tmp_path, _report(rows=rows, startpoint=DIN)))
    assert any("(inferred)" in x for x in out) == inferred


def test_no_time_between_edges_gives_no_share(tmp_path):
    rows = INPUT_ROWS.replace("1.00    1.00   clock clk (rise edge)", "0.00    0.00   clock clk (rise edge)")
    out = _lines(_run(tmp_path, _report(rows=rows, startpoint=DIN)))
    assert "input external delay 0.20 + clock-to-output" in out[3]


def test_adjustment_before_capture_edge_drops_detail(tmp_path):
    rows = _default_rows().replace(
        "                  0.00    1.00    1.00   clock clk (rise edge)",
        "                          0.00    0.00   clock reconvergence pessimism\n"
        "                  0.00    1.00    1.00   clock clk (rise edge)")
    assert len(_lines(_run(tmp_path, _report(rows=rows)))) == 3


@pytest.mark.parametrize("old, new", [
    ("     2    0.00", f"{'9' * 400}    0.00"),
    ("^ u1/X", "^" + " " * 200_000 + "u1/X"),
])
def test_malformed_row_drops_detail(tmp_path, old, new):
    assert len(_lines(_run(tmp_path, _report().replace(old, new)))) == 3


def test_long_space_runs_in_logs(tmp_path):
    gap = " " * 200_000
    (tmp_path / "1_synth.log").write_text(f"Error: a.tcl, 1 x{gap}y  \nERROR: x{gap}y  \n")
    run = ingest("p", "d", "t", tmp_path, tmp_path)
    assert [f.message for f in run.findings] == [f"a.tcl, 1 x{gap}y", f"x{gap}y"]


def _staged(tmp_path, **stages):
    for stem, metrics in stages.items():
        prefix = {"floorplan": "2_1_floorplan", "cts": "4_1_cts", "finish": "6_report"}[stem]
        (tmp_path / f"{prefix}.json").write_text(
            json.dumps({f"{stem}__timing__{k}": v for k, v in metrics.items()}))
    return _lines(ingest("p", "d", "t", tmp_path, tmp_path))


COUNT = "drv__setup_violation_count"


@pytest.mark.parametrize("first, final, tns", [
    ({"setup__tns": -4}, {"setup__tns": -2, COUNT: 4}, True),
    ({}, {"setup__tns": -2, COUNT: 4}, False),
    ({"setup__tns": -4}, {COUNT: 4}, False),
    ({"setup__tns": -4, COUNT: 4}, {"setup__tns": -2}, True),
])
def test_missing_metrics(tmp_path, first, final, tns):
    out = _staged(tmp_path, floorplan={"setup__ws": -1, **first}, finish={"setup__ws": -1, **final})
    assert any(x.startswith("  setup TNS:") for x in out) == tns


HOLD_ROWS = """\
                  0.00    0.00    0.00   clock clk (rise edge)
                          0.00    0.00   clock network delay (ideal)
                  0.00    0.00    0.00 ^ a/CLK (dff)
     1    0.00    0.05    0.10    0.10 ^ a/Q (dff)
                                         n1 (net)
                  0.05    0.00    0.10 ^ u1/A (buf_1)
     2    0.00    0.05    0.10    0.20 ^ u1/X (buf_1)
                                         n2 (net)
                  0.05    0.00    0.20 ^ b/D (dff)
                                  0.20   data arrival time

                  0.00    0.00    0.00   clock clk (rise edge)
                          0.00    0.00   clock network delay (ideal)
                          0.60    0.60   clock uncertainty
                          0.00    0.60   clock reconvergence pessimism
                                  0.60 ^ b/CLK (dff)
                          0.10    0.70   library hold time
                                  0.70   data required time
"""

WORST_HOLD = "WORST HOLD PATH AT"


def _min_report(rows=HOLD_ROWS, slack="-0.50", title="min", **kwargs):
    return _report(rows=rows, slack=slack, title=title, **kwargs).replace("Path Type: max", "Path Type: min")


def _hold_run(tmp_path, report, ws=-0.5, setup=1.0):
    logs, reports = tmp_path / "logs", tmp_path / "reports"
    logs.mkdir()
    reports.mkdir()
    (logs / "6_report.json").write_text(
        json.dumps({"finish__timing__setup__ws": setup, "finish__timing__hold__ws": ws}))
    if report is not None:
        (reports / "6_finish.rpt").write_text(report)
    return ingest("p", "d", "t", logs, reports)


def test_synthetic_hold_path(tmp_path):
    assert _lines(_hold_run(tmp_path, _min_report())) == [
        "WORST HOLD PATH AT 6_report (6_finish.rpt:4): register to register, data arrives 0.50 too early",
        "  from a (rising edge-triggered flip-flop clocked by clk)",
        "  to b (rising edge-triggered flip-flop clocked by clk)",
        "  arrival 0.20 = clock to startpoint 0.00 + clock-to-output 0.10 + 0.10 through 1 cells and their wires",
        "  required 0.70 = clock edge 0.00 + clock network 0.00 + clock uncertainty 0.60 + library hold time 0.10",
        "  clock skew 0.00 = clock to endpoint 0.00 - clock to startpoint 0.00",
        "  largest cell delays: u1 (buf_1) 0.10, fanout 2",
        '  1 of the 1 cells have "buf" in their type name; together 0.10',
        "  (inferred) Without the 0.60 clock uncertainty this path would meet hold by 0.10",
    ]


@pytest.mark.parametrize("arrival, slack, note", [
    ("0.09", "-0.61", " (these rounded terms add up to 0.10)"),
    ("0.10", "-0.60", ""),
    ("0.11", "-0.59", " (these rounded terms add up to 0.10)"),
])
def test_hold_arrival_with_no_cells_between(tmp_path, arrival, slack, note):
    start = HOLD_ROWS.index("                  0.05    0.00    0.10 ^ u1/A")
    end = HOLD_ROWS.index("                  0.05    0.00    0.20 ^ b/D (dff)")
    rows = (HOLD_ROWS[:start] + HOLD_ROWS[end:]).replace(
        "0.00    0.20 ^ b/D", f"0.00    {arrival} ^ b/D").replace(
        "0.20   data arrival time", f"{arrival}   data arrival time")
    out = _lines(_hold_run(tmp_path, _min_report(rows, slack=slack), ws=float(slack)))
    assert out[3] == f"  arrival {arrival} = clock to startpoint 0.00 + clock-to-output 0.10{note}"


def test_hold_arrival_never_has_a_negative_cell_term(tmp_path):
    rows = HOLD_ROWS.replace("0.20   data arrival time", "0.09   data arrival time").replace(
        "0.00    0.20 ^ b/D", "0.00    0.09 ^ b/D")
    out = _lines(_hold_run(tmp_path, _min_report(rows, slack="-0.61"), ws=-0.61))
    assert out[3] == ("  arrival 0.09 = clock to startpoint 0.00 + clock-to-output 0.10"
                      " (these rounded terms add up to 0.10)")


def test_uncertainty_does_not_explain_the_miss(tmp_path):
    rows = HOLD_ROWS.replace("0.60    0.60   clock uncertainty", "0.30    0.30   clock uncertainty").replace(
        "0.10    0.70   library hold time", "0.40    0.70   library hold time")
    assert _lines(_hold_run(tmp_path, _min_report(rows)))[-1] == (
        "  (inferred) The clock uncertainty alone does not explain the miss: without the 0.30 "
        "this path would still miss hold by 0.20")


@pytest.mark.parametrize("uncertainty", ["0.49", "0.50", "0.51"])
def test_uncertainty_margin(tmp_path, uncertainty):
    rows = HOLD_ROWS.replace("0.60    0.60   clock uncertainty",
                             f"{uncertainty}    {uncertainty}   clock uncertainty").replace(
        "0.10    0.70   library hold time", f"{0.70 - float(uncertainty):.2f}    0.70   library hold time")
    out = _lines(_hold_run(tmp_path, _min_report(rows)))
    assert out and not any("(inferred)" in x for x in out)


def test_hold_skew_and_negative_pessimism(tmp_path):
    rows = HOLD_ROWS.replace("0.00    0.00   clock network delay (ideal)\n                          0.60",
                             "0.25    0.25   clock network delay (ideal)\n                          0.60").replace(
        "0.00    0.60   clock reconvergence pessimism", "-0.25    0.60   clock reconvergence pessimism")
    out = _lines(_hold_run(tmp_path, _min_report(rows)))
    assert out[4] == ("  required 0.70 = clock edge 0.00 + clock network 0.25 + clock uncertainty 0.60"
                      " - clock reconvergence pessimism 0.25 + library hold time 0.10")
    assert out[5] == "  clock skew 0.25 = clock to endpoint 0.25 - clock to startpoint 0.00"


def test_hold_input_port_start_has_no_skew(tmp_path):
    rows = HOLD_ROWS.replace("0.00 ^ a/CLK (dff)", "0.00 ^ din (in)").replace("a/Q (dff)", "u0/X (buf_1)")
    out = _lines(_hold_run(tmp_path, _min_report(rows, startpoint=DIN)))
    assert "input to register" in out[0]
    assert out[3].startswith("  arrival 0.20 =")
    assert not any("skew" in x for x in out)


def test_hold_required_terms_too_far_apart(tmp_path):
    rows = HOLD_ROWS.replace("0.10    0.70   library hold time", "0.20    0.70   library hold time")
    out = _lines(_hold_run(tmp_path, _min_report(rows)))
    assert out[3].startswith("  arrival")
    assert not any(x.startswith("  required") for x in out)


def test_hold_slack_rounding_to_zero(tmp_path):
    rows = HOLD_ROWS.replace("0.60    0.60   clock uncertainty", "0.10    0.10   clock uncertainty").replace(
        "0.70   data required time", "0.20   data required time")
    out = _lines(_hold_run(tmp_path, _min_report(rows, slack="-0.00"), ws=-0.001))
    assert out[0].endswith("data arrives less than 0.01 too early")


def test_hold_other_path_group_and_reg_to_reg(tmp_path):
    text = (_min_report(group="other", slack="-0.30") + _min_report()
            + _min_report(endpoint="Endpoint: y (output port clocked by clk)", title="min reg to reg", slack="-0.10")
            + _report(group="third", slack="-9.00"))
    out = _lines(_hold_run(tmp_path, text))
    assert "  worst slack in other path groups: other -0.30" in out
    assert not any("register-to-register" in x or "third" in x for x in out)


def test_hold_missing_report(tmp_path):
    assert _lines(_hold_run(tmp_path, None)) == []


@pytest.mark.parametrize("marker", ["data arrival time", "slack (VIOLATED)"])
def test_truncated_min_block_is_dropped(tmp_path, marker):
    text = _min_report()
    assert _lines(_hold_run(tmp_path, text[:text.index(marker)])) == []


@pytest.mark.parametrize("old, new", [
    ("library hold time", "library mystery time"),
    ("     2    0.00", f"{'9' * 5000}    0.00"),
])
def test_bad_min_row_leaves_only_the_header(tmp_path, old, new):
    out = _lines(_hold_run(tmp_path, _min_report().replace(old, new)))
    assert len(out) == 3 and out[0].startswith(WORST_HOLD)


@pytest.mark.parametrize("report, ws", [
    (_report(title="min", rows=HOLD_ROWS), -0.5),
    (_min_report(), -0.6),
])
def test_hold_path_not_shown(tmp_path, report, ws):
    assert _lines(_hold_run(tmp_path, report, ws=ws)) == []


def test_setup_lines_come_before_hold_lines(tmp_path):
    out = _lines(_hold_run(tmp_path, _report() + _min_report(), setup=-0.5))
    at = next(i for i, x in enumerate(out) if x.startswith(WORST_HOLD))
    assert out[0].startswith(WORST)
    assert not any("HOLD" in x for x in out[:at])


@pytest.mark.parametrize("floorplan, finish, shown", [
    (-1, -1, True), (0, -1, False), (None, -1, False), (float("nan"), -1, False), (-1, float("nan"), False),
])
def test_hold_start_lines(tmp_path, floorplan, finish, shown):
    stages = {"finish": {"hold__ws": finish}}
    if floorplan is not None:
        stages["floorplan"] = {"hold__ws": floorplan}
    assert any(x.startswith("HOLD FAILS FROM THE START") for x in _staged(tmp_path, **stages)) == shown


@pytest.mark.parametrize("slack, miss", [
    (-0.05, "misses by 0.05 (under 1% of the 10.00 between its clock edges)"),
    (-0.001, "misses by less than 0.01 (under 1% of the 10.00 between its clock edges)"),
    (-0.5, "misses by 0.50 (5% of the 10.00 between its clock edges)"),
])
def test_brief_miss_shows_amount_and_percent(tmp_path, slack, miss):
    run = ingest("nangate45", "gcd", "base", *run_dirs(FIXTURES / "nangate45_gcd_base", "nangate45", "gcd", "base"))
    path = timing.worst_path(run, "6_report")
    detail = replace(path.detail, launch_edge=0.0, capture_edge=10.0)
    run = replace(run, paths=[replace(path, slack=slack, detail=detail)],
                  measurements=[replace(m, value=slack) if m.name.endswith("timing__setup__ws") else m
                                for m in run.measurements])
    assert timing.brief_lines(run, first_failure(run))[0].endswith(miss)
