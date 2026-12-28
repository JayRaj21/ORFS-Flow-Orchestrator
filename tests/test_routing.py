import json
import shutil

import pytest
from test_report import _page as _report_page
from test_verify import FIXTURES, _change, _judge, _load, _log_error, _set, _timing_run, logs  # noqa: F401

from flow_orchestrator.cli import main
from flow_orchestrator.ingest import run_dirs
from flow_orchestrator.verify import judge_timing

DRC = "detailedroute__route__drc_errors"
ANTENNA = "detailedroute__antenna__violating__nets"
BOTH = "detailed routing at 5_2_route left 3 routing DRC violation(s) and 2 net(s) with antenna violations"
LISTED = "  listed in {} in the reports directory"


@pytest.fixture
def ibex(tmp_path):
    shutil.copytree(FIXTURES / "nangate45_ibex_base" / "logs", tmp_path / "ibex" / "logs",
                    copy_function=shutil.copyfile)
    return run_dirs(tmp_path / "ibex", "nangate45", "ibex", "base")[0]


def _cli(logs, capsys, cmd="diagnose", *extra):
    code = main([cmd, "--flow-dir", str(logs.parents[3]), "--platform", "nangate45", "--design", "ibex", *extra])
    return code, capsys.readouterr().out.splitlines()


def _dirty(logs, drc=0, antenna=0):
    _set(logs, "5_2_route", DRC, drc)
    _set(logs, "5_2_route", ANTENNA, antenna)


def _cut(logs, stage):
    log = logs / f"{stage}.log"
    log.write_text("".join(x for x in log.read_text().splitlines(True) if not x.startswith("Elapsed time:")))


@pytest.mark.parametrize("drc,antenna,left,files", [
    (3, 0, "3 routing DRC violation(s)", "5_route_drc.rpt"),
    (0, 2, "2 net(s) with antenna violations", "drt_antennas.log"),
    (3, 2, "3 routing DRC violation(s) and 2 net(s) with antenna violations",
     "5_route_drc.rpt and drt_antennas.log"),
])
def test_routing_only(ibex, capsys, drc, antenna, left, files):
    _dirty(ibex, drc, antenna)
    code, out = _cli(ibex, capsys)
    assert code == 1
    assert out[1:] == [f"FIRST FAILURE: 5_2_route \u2014 detailed routing at 5_2_route left {left}", LISTED.format(files)]


@pytest.mark.parametrize("suffix", ["timing__setup__ws", "timing__hold__ws"])
def test_with_timing_failure(ibex, capsys, suffix):
    _dirty(ibex, 3, 2)
    _set(ibex, "6_report", suffix, -0.1)
    code, out = _cli(ibex, capsys)
    assert code == 1 and out[1].startswith("FIRST FAILURE: ") and "worst slack" in out[1]
    at = out.index(f"ALSO FAILS ROUTING: {BOTH}")
    assert out[at + 1] == LISTED.format("5_route_drc.rpt and drt_antennas.log")


def test_with_logged_error(ibex, capsys):
    _dirty(ibex, 3, 2)
    _log_error(ibex, "6_report", "XYZ-0001")
    code, out = _cli(ibex, capsys)
    assert code == 1 and out[1].startswith("FIRST FAILURE: 6_report ")
    assert not [x for x in out if "ROUTING" in x or "detailed routing" in x]


@pytest.mark.parametrize("counts,code", [((3, 1, 0), 0), ((0, 2), 1)])
def test_last_repeated_antenna_count_is_final(ibex, capsys, counts, code):
    repeated = "".join(f', "{ANTENNA}": {n}' for n in counts)
    (ibex / "5_2_route.json").write_text(f'{{"{DRC}": 0{repeated}}}')
    assert _cli(ibex, capsys)[0] == code


@pytest.mark.parametrize("stage,key", [("5_2_route", f"{DRC}__iter:0"),
                                       ("5_1_grt", "globalroute__antenna__violating__nets")])
def test_counts_that_are_not_final(ibex, capsys, stage, key):
    path = ibex / f"{stage}.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), key: 7}))
    assert _cli(ibex, capsys)[0] == 0


def test_cut_routing_stage_is_not_judged(ibex, capsys):
    _dirty(ibex, 3)
    _cut(ibex, "5_2_route")
    code, out = _cli(ibex, capsys)
    assert code == 3 and out[1].startswith("INCOMPLETE: 5_2_route")
    assert not [x for x in out if "FIRST FAILURE" in x]


def test_cut_after_routing_shows_both(ibex, capsys):
    _dirty(ibex, 3)
    _cut(ibex, "6_report")
    code, out = _cli(ibex, capsys)
    assert code == 1 and out[1].startswith("INCOMPLETE: 6_report")
    assert [x for x in out if x.startswith("FIRST FAILURE: 5_2_route ")]


@pytest.mark.parametrize("keys,missing", [((DRC,), "routing DRC"), ((ANTENNA,), "antenna"),
                                          ((DRC, ANTENNA), "routing DRC or antenna")])
def test_unmeasured(ibex, capsys, keys, missing):
    for key in keys:
        _set(ibex, "5_2_route", key, None)
    code, out = _cli(ibex, capsys)
    assert code == 3
    assert out[1] == f"NOT VERIFIED: no {missing} count was recorded after detailed routing"


@pytest.mark.parametrize("drc,code,text", [(3, 1, "FIRST FAILURE: 5_2_route "), (0, 0, "OK SO FAR: ")])
def test_stopped_after_routing(ibex, capsys, drc, code, text):
    _dirty(ibex, drc)
    _set(ibex, "5_1_grt", "timing__setup__ws", 0.1)
    for path in ibex.iterdir():
        if path.name.startswith(("5_3", "6_")):
            path.unlink()
    got, out = _cli(ibex, capsys)
    assert got == code and out[1].startswith(text)


def test_fix_has_nothing_for_routing(ibex, tmp_path, capsys):
    _dirty(ibex, 3)
    code, out = _cli(ibex, capsys, "fix", "--work-dir", str(tmp_path / "work"))
    assert code == 4
    assert out == ["nangate45/ibex/base: FIRST FAILURE 5_2_route", "NO KNOWN FIX APPLIES"]


def test_report_for_routing_only(ibex, tmp_path):
    _dirty(ibex, 3)
    page = _report_page(ibex.parents[3], tmp_path, d="ibex")
    assert "FAILURE FOUND" in page.chunks and "No known fix applies. See the detail below." in page.chunks
    assert "Not judged, but check" not in page.text and "flow-orch fix" not in page.text


@pytest.mark.parametrize("drc,antenna", [(3, 0), (0, 2)])
def test_judge_routing_only_still_fails(logs, drc, antenna):  # noqa: F811
    _set(logs, "6_report", "timing__setup__ws", 0.1)
    _dirty(logs, drc, antenna)
    v = _judge(logs)
    assert v.kind == "still_fails" and "detailed routing at 5_2_route left" in v.headline
    assert "setup timing" not in v.headline


@pytest.mark.parametrize("suffix", ["timing__setup__ws", "timing__hold__ws"])
def test_judge_timing_failure_notes_routing(logs, suffix):  # noqa: F811
    _set(logs, "6_report", "timing__setup__ws", 0.1)
    _set(logs, "6_report", suffix, -0.1)
    _dirty(logs, 3, 2)
    v = _judge(logs)
    assert v.kind == "still_fails" and f"the re-run also fails routing: {BOTH}" in v.notes


@pytest.mark.parametrize("edit,headline", [
    (lambda logs: _set(logs, "5_2_route", DRC, None), "not verified: no routing DRC count"),
    (lambda logs: _set(logs, "5_2_route", ANTENNA, None), "not verified: no antenna count"),
    (lambda logs: _cut(logs, "5_2_route"), "did not finish or did not succeed: 5_2_route"),
])
def test_judge_unmeasured_or_cut_is_never_fixed(logs, edit, headline):  # noqa: F811
    _set(logs, "6_report", "timing__setup__ws", 0.1)
    edit(logs)
    v = _judge(logs)
    assert v.kind == "inconclusive" and headline in v.headline


@pytest.mark.parametrize("before,after,kind", [(3, 3, "improved"), (5, 3, "improved"), (0, 3, "worse_elsewhere")])
def test_judge_timing_routing(tmp_path, before, after, kind):
    _timing_run(tmp_path, "original", drc=before)
    _timing_run(tmp_path, "rerun", ws=0.010, tns=0, drc=after)
    v = judge_timing(_load(tmp_path / "original"), _change(), _load(tmp_path / "rerun"), 0, False)
    assert v.kind == kind
    if kind == "improved":
        assert v.headline == ("IMPROVED, STILL FAILS: setup timing is met (WS -0.033 -> 0.010), but detailed "
                              "routing at 5_2_route left 3 routing DRC violation(s)")


def _put(logs, stage, **counts):
    path = logs / f"{stage}.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **counts}))


# fillcell.tcl sets no metrics stage and final_report.tcl sets finish__
@pytest.mark.parametrize("stage,prefix", [("5_3_fillcell", ""), ("6_report", "finish__")])
def test_counts_recorded_after_detailed_routing(ibex, capsys, stage, prefix):
    _put(ibex, stage, **{f"{prefix}route__drc_errors": 45, f"{prefix}antenna__violating__nets": 0})
    code, out = _cli(ibex, capsys)
    assert code == 1
    assert out[1] == f"FIRST FAILURE: {stage} \u2014 detailed routing at {stage} left 45 routing DRC violation(s)"
    assert not [x for x in out if "listed in" in x]


def test_only_files_of_detailed_routing_are_listed(ibex, capsys):
    _dirty(ibex, antenna=2)
    _put(ibex, "5_3_fillcell", route__drc_errors=45)
    assert _cli(ibex, capsys)[1][2:] == [LISTED.format("drt_antennas.log")]


@pytest.mark.parametrize("stage,key", [("4_1_cts", "route__drc_errors"), ("5_1_grt", "antenna__violating__nets"),
                                       ("5_3_fillcell", "globalroute__antenna__violating__nets"),
                                       ("5_3_fillcell", "route__drc_errors__iter:1")])
def test_counts_that_are_ignored(ibex, capsys, stage, key):
    _put(ibex, stage, **{key: 7})
    assert _cli(ibex, capsys)[0] == 0


def test_later_count_wins_per_metric(ibex, capsys):
    _dirty(ibex, 3, 2)
    _put(ibex, "5_3_fillcell", route__drc_errors=0)
    code, out = _cli(ibex, capsys)
    assert code == 1
    assert out[1].endswith("detailed routing at 5_2_route left 2 net(s) with antenna violations")
    assert out[2] == LISTED.format("drt_antennas.log")


def test_last_stage_with_a_count_wins(ibex, capsys):
    _dirty(ibex, 3)
    _put(ibex, "5_3_fillcell", route__drc_errors=0)
    _put(ibex, "6_report", finish__route__drc_errors=5)
    assert _cli(ibex, capsys)[1][1].endswith("detailed routing at 6_report left 5 routing DRC violation(s)")


@pytest.mark.parametrize("drc,antenna", [(1, 0), (0, 1)])
def test_one_violation_fails(ibex, capsys, drc, antenna):
    _dirty(ibex, drc, antenna)
    assert _cli(ibex, capsys)[0] == 1


def test_cut_routing_stage_is_not_judged_after_an_earlier_cut(ibex, capsys):
    _dirty(ibex, 3)
    _cut(ibex, "4_1_cts")
    _cut(ibex, "5_2_route")
    code, out = _cli(ibex, capsys)
    assert code == 3 and out[1].startswith("INCOMPLETE: 4_1_cts")
    assert not [x for x in out if "FIRST FAILURE" in x]


def test_stopped_after_routing_without_counts(ibex, capsys):
    for key in (DRC, ANTENNA):
        _set(ibex, "5_2_route", key, None)
    _set(ibex, "5_1_grt", "timing__setup__ws", 0.1)
    for path in ibex.iterdir():
        if path.name.startswith(("5_3", "6_")):
            path.unlink()
    code, out = _cli(ibex, capsys)
    assert code == 0 and out[1].startswith("OK SO FAR: ")


def test_unverified_reasons_are_joined(ibex, capsys):
    _set(ibex, "5_1_grt", "timing__setup__ws", 0.1)
    _set(ibex, "6_report", "timing__setup__ws", None)
    _set(ibex, "5_2_route", DRC, None)
    code, out = _cli(ibex, capsys)
    assert code == 3
    assert out[1] == ("NOT VERIFIED: no setup slack was measured at 6_report; "
                      "no routing DRC count was recorded after detailed routing")


def test_hold_line_comes_before_routing_line(ibex, capsys):
    _set(ibex, "6_report", "timing__setup__ws", -0.1)
    _set(ibex, "6_report", "timing__hold__ws", -0.1)
    _dirty(ibex, 3)
    out = _cli(ibex, capsys)[1]
    lines = [x.split(":")[0] for x in out if x.startswith("ALSO FAILS")]
    assert lines == ["ALSO FAILS HOLD", "ALSO FAILS ROUTING"]


def test_judge_counts_from_a_later_step(logs):  # noqa: F811
    _set(logs, "6_report", "timing__setup__ws", 0.1)
    _put(logs, "5_3_fillcell", route__drc_errors=45)
    v = _judge(logs)
    assert v.kind == "still_fails" and "detailed routing at 5_3_fillcell left 45" in v.headline


def test_judge_timing_compares_counts_from_a_later_step(tmp_path):
    _timing_run(tmp_path, "original")
    _timing_run(tmp_path, "rerun", ws=0.010, tns=0)
    _put(run_dirs(tmp_path / "rerun", "nangate45", "gcd", "base")[0], "5_3_fillcell", route__drc_errors=45)
    v = judge_timing(_load(tmp_path / "original"), _change(), _load(tmp_path / "rerun"), 0, False)
    assert v.kind == "worse_elsewhere" and "routed DRC 0 -> 45" in v.headline
    assert "routed DRC: 0 -> 45 WORSE" in v.notes


@pytest.mark.parametrize("ws,tns,start", [(-0.020, -0.20, "IMPROVED, STILL FAILS: setup WS"),
                                          (-0.032, -0.30, "NO CLEAR IMPROVEMENT")])
def test_judge_timing_still_negative_names_routing(tmp_path, ws, tns, start):
    _timing_run(tmp_path, "original", drc=3)
    _timing_run(tmp_path, "rerun", ws=ws, tns=tns, drc=3)
    v = judge_timing(_load(tmp_path / "original"), _change(), _load(tmp_path / "rerun"), 0, False)
    assert v.headline.startswith(start)
    assert v.headline.endswith(", and it also fails routing: detailed routing at 5_2_route left "
                               "3 routing DRC violation(s)")
