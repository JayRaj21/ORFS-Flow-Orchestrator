import json

import pytest
from fakedocker import fake_docker  # noqa: F401

from flow_orchestrator import fixes, period, verify
from flow_orchestrator.cli import main
from flow_orchestrator.fixes import TimingChange
from flow_orchestrator.ingest import ingest, run_dirs
from test_fix_cli import B, C, _aes, _at_period, _aes_design, _timing_argv, _two_tries
from test_report import Page, _report as _write_page
from test_timing import FIXTURES, _diagnose, _report

FMAX = "finish__timing__fmax__clock:"
HEAD = "CLOCK PERIOD REACHED by "
NOT_TRIED = "(inferred) not tried: "


def _fixture(name):
    fx = FIXTURES / name
    m = json.loads((fx / "MANIFEST.json").read_text())
    p, d, t = m["platform"], m["design"], m["tag"]
    return ingest(p, d, t, fx / "logs" / p / d / t, fx / "reports" / p / d / t)


@pytest.mark.parametrize("name,reached,scaled", [
    ("asap7_gcd_base", "391.247", None),
    ("nangate45_gcd_base", "0.493", "0.501"),
    ("nangate45_aes_base", "0.841", None),
    ("nangate45_ibex_tight_clock", "2.088", None),
    ("sky130hd_ibex_base", "10.053", "10.066"),
])
def test_fixtures(name, reached, scaled):
    run = _fixture(name)
    r = period.reached(run)
    assert f"{r.period:.3f}" == reached
    assert (None if r.scaled is None else f"{r.scaled:.3f}") == scaled
    assert len(period.lines(run)) == (2 if scaled is None else 3)


def test_block(capsys):
    assert period.lines(_fixture("nangate45_gcd_base"), "X -> 1") == [
        "CLOCK PERIOD REACHED by X -> 1: 0.493 for core_clock, 0.46 asked (setup only, from fmax at 6_report)",
        "  (inferred) This assumes the 0.09 I/O delay on the worst path stays fixed. "
        "If it grows with the period, that path needs about 0.501",
        "  (inferred) This describes the finished layout. A new run at that period can still miss. Half-cycle, "
        "multicycle and cross-clock paths, and other I/O delays that grow with the period, may need longer",
    ]
    _, out = _diagnose(FIXTURES / "nangate45_gcd_base", capsys)
    assert sum(x.startswith(HEAD) for x in out) == 1


@pytest.mark.parametrize("name", ["nangate45_ibex_base", "nangate45_gcd_drc", "nangate45_gcd_hold",
                                  "nangate45_gcd_high_util"])
def test_silent_fixtures(name, capsys, monkeypatch):
    assert period.lines(_fixture(name)) == []
    new = _diagnose(FIXTURES / name, capsys)
    monkeypatch.setattr(period, "lines", lambda run, who="this run": [])
    assert _diagnose(FIXTURES / name, capsys) == new


def _sdc(period, clock="clk"):
    return f"create_clock -name {clock} -period {period} [get_ports {{clk}}]\n"


def _matching(ws):
    """A path report whose worst slack is ws."""
    return _report(slack=f"{ws:.2f}").replace("1.40   data arrival time", f"{0.90 - ws:.2f}   data arrival time")


def _run(root, *, ws=-0.5, fmax=None, report=None, sdc=_sdc("1.0000"), sdc_name="6_final.sdc"):
    logs, reports = run_dirs(root, "p", "d", "t")
    logs.mkdir(parents=True)
    reports.mkdir(parents=True)
    if sdc is not None:
        results = root / "results" / "p" / "d" / "t"
        results.mkdir(parents=True)
        (results / sdc_name).write_text(sdc)
    metrics = {"finish__timing__setup__ws": ws}
    for clock, value in ({"clk": 1e9 / 1.5} if fmax is None else fmax).items():
        metrics[FMAX + clock] = value
    (logs / "6_report.json").write_text(json.dumps(metrics))
    (reports / "6_finish.rpt").write_text(report or _matching(ws))
    return ingest("p", "d", "t", logs, reports)


def _reingest(root):
    return ingest("p", "d", "t", *run_dirs(root, "p", "d", "t"))


def test_synthetic(tmp_path):
    r = period.reached(_run(tmp_path))
    assert (r.clock, r.asked, r.period, r.io_delay, r.scaled) == ("clk", 1.0, pytest.approx(1.5), 0, None)


HALF_CYCLE = """\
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


@pytest.mark.parametrize("change", [
    dict(fmax={"clk": 1e9 / 1.5, "other": 1e9}),
    dict(fmax={"other": 1e9 / 1.5}),
    dict(fmax={}),
    dict(fmax={"clk": 0}),
    dict(fmax={"clk": 1e9 / 2.0}, report=_report(rows=HALF_CYCLE)),
    dict(report=_report().replace("data arrival time", "data arrival time\n  unfamiliar", 1)
         .replace("                                  1.40   data arrival time",
                  "                          0.00    0.30   time given to startpoint\n"
                  "                                  1.40   data arrival time")),
])
def test_silent_synthetic(tmp_path, change):
    assert period.lines(_run(tmp_path, **change)) == []


def test_silent_when_cut_off(tmp_path):
    _run(tmp_path)
    (run_dirs(tmp_path, "p", "d", "t")[0] / "6_1_merge.tmp.log").write_text("")
    assert period.lines(_reingest(tmp_path)) == []


@pytest.mark.parametrize("sdc", [
    None,
    "",
    _sdc("1.0000") + "create_clock -name virtual -period 5.0000\n",
    _sdc("1.0000", clock="other"),
    _sdc("fast"),
    _sdc("inf"),
    "create_clock -name clk [get_ports {clk}]\n",
    _sdc("2.0000"),
])
def test_silent_sdc(tmp_path, sdc):
    assert period.lines(_run(tmp_path, sdc=sdc)) == []


def test_latest_sdc(tmp_path):
    _run(tmp_path, sdc=_sdc("9.0000"), sdc_name="2_floorplan.sdc")
    (tmp_path / "results" / "p" / "d" / "t" / "5_route.sdc").write_text(_sdc("1.0000"))
    assert period.reached(_reingest(tmp_path)).asked == 1.0


@pytest.mark.parametrize("ws", [-0.005, -0.004])
def test_never_below_asked(tmp_path, ws):
    assert period.lines(_run(tmp_path, ws=ws, fmax={"clk": 1e9 / 0.996})) == []


@pytest.mark.parametrize("asked,ws,head", [
    ("1.0000", -0.0004, None),
    ("0.4549", -0.0011, "0.456 for clk, 0.4549 asked"),
    ("3.7439", -0.0021, "3.746 for clk, 3.7439 asked"),
    ("0.4951", -0.0049, "0.500 for clk, 0.4951 asked"),
])
def test_asked_with_more_decimals(tmp_path, asked, ws, head):
    out = period.lines(_run(tmp_path, ws=ws, fmax={"clk": 1e9 / (float(asked) - ws)}, sdc=_sdc(asked)))
    if head is None:
        assert out == []
    else:
        assert out[0].startswith(f"{HEAD}this run: {head}")


@pytest.mark.parametrize("asked,io_delay,shown", [
    (1.0, 0.2, True),
    (1.0, 0.99, False),
    (0.2, 0.2, False),
])
def test_scaled_omitted_when_io_delay_is_too_coarse(asked, io_delay, shown):
    assert (period._scaled(asked, -0.5, io_delay) is not None) == shown


def _try(variable, kind, run):
    change = TimingChange(variable, "0", "", (), ("5_1_grt", "repair_cmd", None), (), ())
    if kind == "uncompared":
        return change, verify.Verdict("inconclusive", verify.MET_UNCOMPARED), run
    return change, verify.Verdict(kind, kind), run


@pytest.mark.parametrize("tries,who", [
    ([("A", "not_improved", {}), ("B", "improved", {})], "B -> 0"),
    ([("A", "not_improved", {}), ("B", "inconclusive", {"ws": 0.1, "fmax": {}})], "the original run"),
    ([("A", "not_improved", {}), ("B", "uncompared", {"ws": 0.1, "fmax": {}})], None),
    ([("A", "worse_elsewhere", {"ws": 0.1}), ("B", "improved", {})], None),
    ([("A", "fixed", {"ws": 0.1})], None),
    ([("A", "improved", {"ws": 0.0}), ("B", "not_improved", {})], None),
    ([("A", "improved", {"fmax": {}})], None),
])
def test_after_tries(tmp_path, tries, who):
    original = _run(tmp_path / "original")
    tried = [_try(variable, kind, _run(tmp_path / variable, **run)) for variable, kind, run in tries]
    out = period.after_tries(original, tried, len(tried))
    if who is None:
        assert out == []
    else:
        assert out[0].startswith(f"{HEAD}{who}: 1.500 for clk, 1.00 asked")


def _timed(flow, sources):
    """Give aes copies a clock and an fmax that agrees with their setup slack."""
    for root in (flow, *sources):
        sdc = root / "results" / "nangate45" / "aes" / "base" / "6_final.sdc"
        sdc.write_text(_sdc("0.8200"))
    for root in (flow, *sources):
        path = run_dirs(root, "nangate45", "aes", "base")[0] / "6_report.json"
        data = json.loads(path.read_text())
        data[f"{FMAX}clk"] = 1e9 / (0.82 - data["finish__timing__setup__ws"])
        path.write_text(json.dumps(data))


@pytest.mark.parametrize("max_tries,best,untried", [(2, C, None), (1, B, f"{C}=0")])
def test_fix_and_report_say_the_same(tmp_path, fake_docker, monkeypatch, capsys, max_tries, best, untried):
    monkeypatch.setattr(fixes, "_MAX_TRIES", max_tries)
    flow, work = _two_tries(tmp_path, monkeypatch, -0.019, -0.018), tmp_path / "work"
    _timed(flow, tuple((tmp_path / "sources").iterdir()))
    main(_timing_argv(work, flow, "--execute"))
    out = capsys.readouterr().out.splitlines()
    at = next(i for i, x in enumerate(out) if x.startswith(f"{HEAD}{best} -> 0: "))
    block = [x.strip() for x in out[at:-1]]
    assert block[2].startswith("SUGGESTED CLOCK PERIOD: (inferred) ")
    assert block[5:] == ([] if untried is None else [f"{NOT_TRIED}{untried}, which might meet the period you asked for"])
    assert out[-1].startswith(f"BEST: {best} -> 0: IMPROVED")
    page = tmp_path / "report.html"
    assert _write_page(flow, page, "--fix-dir", str(work), d="aes") == 0
    chunks = [x for x in Page(page.read_text()).chunks if x.strip()]
    start = chunks.index(block[0])
    assert chunks[start:start + len(block)] == block and chunks[start + len(block)] == out[-1]


def test_every_setting_overridden(tmp_path, fake_docker, capsys):
    flow = _aes(tmp_path / "original", abc_removed=True, ws=-0.019)
    _timed(flow, ())
    config = _aes_design(tmp_path)
    with open(config, "a") as f:
        f.write(f"override {B} = 1\noverride {C} = 1\n")
    assert main(_timing_argv(tmp_path / "work", flow, "--design-config", str(config))) == 2
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith(f"{HEAD}the original run: ")
    assert out[-1] == f"  {NOT_TRIED}{B}=0, {C}=0, which might meet the period you asked for"


SUGGESTED = "SUGGESTED CLOCK PERIOD: (inferred) "


@pytest.mark.parametrize("name,target", [
    ("sky130hd_ibex_base", 10.066),
    ("nangate45_ibex_tight_clock", 2.089),
    ("sky130hd_gcd_tight_clock", None),
])
def test_target(name, target):
    assert period.target(_fixture(name)) == target


def test_large_miss_line():
    run = _fixture("nangate45_ibex_tight_clock")
    assert period.suggestion(run, run)[3].startswith("  (inferred) The miss is ")
    small = _fixture("nangate45_gcd_base")
    assert period.suggestion(small, small)[3:] == ["  (inferred) A new run at that period can still miss slightly"]


@pytest.mark.parametrize("reached,shown", [(3.41515, "3.416"), (3.06, "3.060")])
def test_target_rounds_up(tmp_path, reached, shown):
    run = _run(tmp_path, ws=1.0 - reached, fmax={"clk": 1e9 / reached})
    assert f"{period.target(run):.3f}" == shown


@pytest.mark.parametrize("kinds,planned,suggested", [
    (["not_improved", "not_improved"], 2, True),
    (["not_improved", "inconclusive"], 2, False),
    (["not_improved"], 2, False),
])
def test_suggestion_after_tries(tmp_path, kinds, planned, suggested):
    original = _run(tmp_path / "original")
    tried = [_try(f"V{n}", kind, _run(tmp_path / f"V{n}")) for n, kind in enumerate(kinds)]
    out = period.after_tries(original, tried, planned)
    assert out[0].startswith(f"{HEAD}the original run: ")
    assert any(x.startswith(SUGGESTED) for x in out) == suggested


def test_suggestion_keeps_the_best_setting(tmp_path):
    original = _run(tmp_path / "original")
    out = period.after_tries(original, [_try("ABC_AREA", "improved", _run(tmp_path / "best"))], 1)
    assert f"{SUGGESTED}about 1.500 for clk, keeping ABC_AREA=0, if the design allows it" in out


@pytest.mark.parametrize("done,untried", [
    ([], "SKIP_INCREMENTAL_REPAIR=0, ABC_AREA=1"),
    (["SKIP_INCREMENTAL_REPAIR"], "ABC_AREA=1"),
    (["SKIP_INCREMENTAL_REPAIR", "ABC_AREA"], None),
])
def test_untried_settings_are_named(tmp_path, monkeypatch, done, untried):
    changes = [TimingChange(v, new, "", (), ("5_1_grt", "repair_cmd", None), (), ())
               for v, new in (("SKIP_INCREMENTAL_REPAIR", "0"), ("ABC_AREA", "1"))]
    monkeypatch.setattr(fixes, "applicable_timing", lambda run, dx: changes)
    original = _run(tmp_path / "original")
    tried = [(c, verify.Verdict("not_improved", "not_improved"), _run(tmp_path / c.variable))
             for c in changes if c.variable in done]
    out = period.after_tries(original, tried, len(tried))
    assert any(x.startswith(SUGGESTED) for x in out)
    named = [x.strip() for x in out if x.strip().startswith(NOT_TRIED)]
    assert named == ([] if untried is None else [f"{NOT_TRIED}{untried}, which might meet the period you asked for"])


def test_no_suggestion_when_stale(tmp_path):
    run = _run(tmp_path)
    run.stale = ("6_report",)
    assert period.target(run) is None and period.suggestion(run, run) == []


def test_suggestion_names_a_hold_failure(tmp_path):
    _run(tmp_path)
    path = run_dirs(tmp_path, "p", "d", "t")[0] / "6_report.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "finish__timing__hold__ws": -0.1}))
    run = _reingest(tmp_path)
    assert period.suggestion(run, run)[-1] == ("  (inferred) It also fails hold, "
                                               "which a longer period is not known to fix")


@pytest.mark.parametrize("copied,synth,place", [
    ("/sdc/c.sdc", None, "in /sdc/c.sdc  (1_2_yosys.log:1)"),
    ("/sdc/c.sdc", _sdc("1.0000"), "in /sdc/c.sdc  (1_2_yosys.log:1)"),
    (None, None, "in the design's SDC"),
    ("/sdc/c.sdc", _sdc("2.0000"), "in the design's SDC"),
    ("/OpenROAD-flow-scripts/c.sdc", None, "in /OpenROAD-flow-scripts/c.sdc  (1_2_yosys.log:1)"),
])
def test_suggestion_sdc_path(tmp_path, copied, synth, place):
    _run(tmp_path)
    if copied:
        log = run_dirs(tmp_path, "p", "d", "t")[0] / "1_2_yosys.log"
        log.write_text(f"exec cp {copied} /work/results/p/d/t/1_synth.sdc\nElapsed time: 0:01.00[h:]min:sec.\n")
    if synth:
        (tmp_path / "results" / "p" / "d" / "t" / "1_synth.sdc").write_text(synth)
    run = _reingest(tmp_path)
    out = period.suggestion(run, run)
    assert out[1] == f"  set it where create_clock gets its period, {place}; fix does not edit it"
    assert out[2].startswith("  That file is inside the image") == place.startswith("in /OpenROAD-flow-scripts/")


@pytest.mark.parametrize("second,third,expected", [(-0.005, None, C), (-0.021, -0.021, None)])
def test_suggested_agrees_with_the_printed_line(tmp_path, second, third, expected):
    original = _at_period(tmp_path / "original", 0.82, -0.021)
    first = _at_period(tmp_path / "first", 0.82, third or -0.015)
    last = _at_period(tmp_path / "last", 0.82, second)
    runs = [ingest("nangate45", "aes", "base", *run_dirs(r, "nangate45", "aes", "base"))
            for r in (original, first, last)]
    original, first, last = runs
    kind = "improved" if expected else "not_improved"
    tried = [(_change(B), verify.Verdict("not_improved", ""), first), (_change(C), verify.Verdict(kind, ""), last)]
    found = period.suggested(original, tried, 2)
    printed = next(x for x in period.after_tries(original, tried, 2) if x.startswith("SUGGESTED"))
    assert f"about {found.period} ns for {found.clock}" in printed
    assert (found.change and found.change.variable) == expected and found.baseline is last


@pytest.mark.parametrize("kind,ws,why", [
    ("inconclusive", -0.015, "not every try was judged"),
    ("fixed", 0.01, "a try already meets setup timing"),
])
def test_nothing_suggested(tmp_path, kind, ws, why):
    root = _at_period(tmp_path / "run", 0.82, ws)
    run = ingest("nangate45", "aes", "base", *run_dirs(root, "nangate45", "aes", "base"))
    tried = [(_change(B), verify.Verdict(kind, ""), run)]
    assert period.suggested(run, tried, 1) is None and period.unsuggested(tried, 1) == why
    assert not any(x.startswith("SUGGESTED") for x in period.after_tries(run, tried, 1))


def _change(variable):
    return TimingChange(variable, "0", "", (), ("5_1_grt", "repair_cmd", None), (), ())
