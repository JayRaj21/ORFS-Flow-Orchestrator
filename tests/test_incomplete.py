"""Runs that were cut off, stopped early, or fail hold."""

import json
import os
import shutil
from pathlib import Path

import pytest

from flow_orchestrator import cli
from flow_orchestrator.diagnosis import first_failure
from flow_orchestrator.ingest import ingest

FIXTURES = Path(__file__).parent / "fixtures"
GOLDEN = Path(__file__).parent / "golden_diagnose"
GOLDEN_VERBOSE = Path(__file__).parent / "golden_diagnose_verbose"


@pytest.fixture
def logs(tmp_path):
    d = tmp_path / "logs" / "nangate45" / "ibex" / "base"
    shutil.copytree(FIXTURES / "nangate45_ibex_base" / "logs" / "nangate45" / "ibex" / "base", d,
                    copy_function=shutil.copyfile)
    return d


def _diagnose(logs, capsys):
    rc = cli.main(["diagnose", "--flow-dir", str(logs.parents[3]), "--platform", "nangate45",
                   "--design", "ibex", "--tag", "base"])
    return rc, capsys.readouterr().out.splitlines()


def _dx(logs):
    return first_failure(ingest("nangate45", "ibex", "base", logs, logs.parent / "reports"))


def _strip(logs, stage, *prefixes):
    path = logs / f"{stage}.log"
    path.write_text("".join(x for x in path.read_text().splitlines(True) if not x.startswith(prefixes)))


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


def test_tmp_log_only(logs, capsys):
    (logs / "5_2_route.log").rename(logs / "5_2_route.tmp.log")
    for name in ("5_2_route.json", "5_3_fillcell", "6_1_fill", "6_1_merge", "6_report"):
        for p in logs.glob(f"{name}*"):
            p.unlink()
    _set(logs, "5_1_grt", "timing__setup__ws", 0.1)
    rc, out = _diagnose(logs, capsys)
    assert rc == 3
    assert out[1:] == [
        "INCOMPLETE: 5_2_route did not finish: only 5_2_route.tmp.log exists, "
        "which ORFS renames when the step ends",
        "  (inferred) The step is still running, or it was killed (for example a timeout or out of memory)"]


def test_tmp_log_beside_old_logs(logs, capsys):
    shutil.copy(logs / "5_2_route.log", logs / "5_2_route.tmp.log")
    rc, out = _diagnose(logs, capsys)
    assert rc == 3
    assert out[1].startswith("INCOMPLETE: 5_2_route did not finish: 5_2_route.tmp.log exists, ")
    assert out[-1] == "  (inferred) Later logs exist and may be from an earlier run"
    run = ingest("nangate45", "ibex", "base", logs, logs)
    stage = next(s for s in run.stages if s.id == "5_2_route")
    assert stage.log.name == "5_2_route.tmp.log" and stage.metrics_json is None


def test_no_footer(logs, capsys):
    _strip(logs, "5_2_route", "Elapsed time:", "Log ")
    rc, out = _diagnose(logs, capsys)
    assert rc == 3
    assert out[1] == ('INCOMPLETE: 5_2_route did not finish: 5_2_route.log has no "Elapsed time" line, '
                      "which ORFS writes when the step ends")
    assert not any(x.startswith("OK") for x in out)


def test_no_table(logs, capsys):
    _strip(logs, "5_2_route", "Log ")
    rc, out = _diagnose(logs, capsys)
    assert rc == 3
    assert out[1] == ("INCOMPLETE: 5_2_route did not succeed: 5_2_route.log has no result table, "
                      "which ORFS adds after a successful step")
    assert out[2].startswith("  (inferred) The step was killed, interrupted")


def test_earliest_tmp_wins_over_earlier_cut_off(logs):
    _strip(logs, "2_1_floorplan", "Log ")
    (logs / "5_2_route.log").rename(logs / "5_2_route.tmp.log")
    assert _dx(logs).cut.stage == "5_2_route"


def test_merge_without_footer(logs):
    _strip(logs, "6_1_merge", "Elapsed time:")
    assert (_dx(logs).cut.stage, _dx(logs).cut.kind) == ("6_1_merge", "no_footer")


def test_lec_check_is_not_judged(logs):
    (logs / "4_rsz_lec_check.log").write_text("")
    assert _dx(logs).cut is None


def test_no_table_anywhere_claims_nothing(logs, capsys):
    for p in logs.glob("*.log"):
        _strip(logs, p.stem, "Log ")
    rc, out = _diagnose(logs, capsys)
    assert rc == 0 and out[1].startswith("OK: ")


def test_stopped_early(logs, capsys):
    for p in logs.iterdir():
        if p.name > "3_6":
            p.unlink()
    rc, out = _diagnose(logs, capsys)
    assert rc == 0
    assert out[1].startswith("OK SO FAR: no errors; setup worst slack at the final measured stage 3_5_place_dp")
    assert out[2] == ("  the logs reach only the place phase and there is no 6_report log: "
                      "the flow was stopped there or interrupted between steps")


def _stop_after_place(logs, suffix):
    for p in logs.iterdir():
        if p.name > "3_6":
            p.unlink()
    _set(logs, "3_5_place_dp", suffix, -0.5)


def test_setup_miss_in_a_stopped_flow(logs, capsys):
    _stop_after_place(logs, "timing__setup__ws")
    rc, out = _diagnose(logs, capsys)
    assert rc == 1
    assert out[1].endswith("(-0.500) at 3_5_place_dp, the last stage measured")
    assert "WHAT TO DO: this run did not reach 6_report, so no change is proposed" in out
    assert not any("no known setting" in x for x in out)


def test_no_final_setup_slack_at_6_report(logs, capsys):
    _set(logs, "6_report", "timing__setup__ws", None)
    _set(logs, "6_report", "timing__hold__ws", -0.1)
    rc, out = _diagnose(logs, capsys)
    assert rc == 1
    assert "WHAT TO DO: no setup slack was measured at 6_report, so no change is proposed" in out


def test_empty_log_dir(logs, capsys):
    for p in logs.iterdir():
        p.unlink()
    assert _diagnose(logs, capsys)[0] == 2


def test_hold_from_cts(logs, capsys):
    for stage, value in (("4_1_cts", -0.12), ("5_1_grt", -0.1), ("5_2_route", -0.1), ("5_3_fillcell", -0.1),
                         ("6_1_fill", -0.1), ("6_report", -0.095)):
        if "timing__hold__ws" in (logs / f"{stage}.json").read_text():
            _set(logs, stage, "timing__hold__ws", value)
    _set(logs, "6_report", "timing__hold__tns", -3.1)
    _set(logs, "6_report", "timing__drv__hold_violation_count", 41)
    rc, out = _diagnose(logs, capsys)
    assert rc == 1
    assert out[1:] == [
        "FIRST FAILURE: 4_1_cts — hold worst slack is negative from there (-0.120) to 6_report (-0.095)",
        "  hold at 6_report: TNS -3.100, 41 violating endpoints",
        "WHAT TO DO: no known setting fixes this",
        "KEY: slack = time to spare, negative is a miss; TNS = sum of negative slacks; endpoint = where a path",
        "  ends; times in ns."]


def test_hold_dip_that_recovers(logs):
    _set(logs, "5_1_grt", "timing__hold__ws", -0.2)
    dx = _dx(logs)
    assert dx.first_failure is None and dx.hold is None


def test_hold_before_cts_is_not_blamed(logs):
    _set(logs, "3_5_place_dp", "timing__hold__ws", -0.2)
    assert _dx(logs).hold is None
    _set(logs, "6_report", "timing__hold__ws", -0.1)
    _set(logs, "5_1_grt", "timing__hold__ws", -0.1)
    _set(logs, "4_1_cts", "timing__hold__ws", -0.1)
    assert _dx(logs).first_failure == "4_1_cts"


def test_make_place_never_fails_hold(logs, capsys):
    for p in logs.iterdir():
        if p.name > "3_6":
            p.unlink()
    _set(logs, "3_5_place_dp", "timing__hold__ws", -0.5)
    rc, out = _diagnose(logs, capsys)
    assert rc == 0 and out[1].startswith("OK SO FAR:")


@pytest.mark.parametrize("value,text", [(-0.0, None), (-1e-7, "(-1e-07)")])
def test_hold_near_zero(logs, value, text):
    _set(logs, "6_report", "timing__hold__ws", value)
    hold = _dx(logs).hold
    assert hold is None if text is None else hold.endswith(f"6_report {text}")


def test_hold_without_setup_metrics(logs):
    for p in logs.glob("*.json"):
        data = json.loads(p.read_text())
        p.write_text(json.dumps({k: v for k, v in data.items() if not k.endswith("timing__setup__ws")}))
    _set(logs, "6_report", "timing__hold__ws", -0.1)
    dx = _dx(logs)
    assert dx.first_failure == "6_report" and dx.onset is None
    assert dx.reason == "hold worst slack is negative at the final measured stage 6_report (-0.100)"


def test_setup_and_hold(logs, capsys):
    _set(logs, "6_report", "timing__setup__ws", -0.5)
    _set(logs, "6_report", "timing__hold__ws", -0.1)
    rc, out = _diagnose(logs, capsys)
    assert rc == 1
    assert out[1].startswith("FIRST FAILURE: 4_1_cts — setup worst slack")
    assert out[2] == "ALSO FAILS HOLD: hold worst slack is negative at the final measured stage 6_report (-0.100)"
    assert out[3].startswith("  hold at 6_report: TNS ")


def test_error_wins_over_hold_and_cut_off(logs, capsys):
    _set(logs, "6_report", "timing__hold__ws", -0.1)
    (logs / "6_report.log").write_text("[ERROR XYZ-0001] boom\n")
    dx = _dx(logs)
    assert dx.hold is None and dx.cut is None
    rc, out = _diagnose(logs, capsys)
    assert rc == 1 and not any("HOLD" in x or "hold" in x or "INCOMPLETE" in x for x in out)


def test_failure_and_cut_off(logs, capsys):
    _set(logs, "6_report", "timing__hold__ws", -0.1)
    _strip(logs, "5_2_route", "Log ")
    rc, out = _diagnose(logs, capsys)
    assert rc == 1
    assert out[1].startswith("INCOMPLETE: 5_2_route") and out[4].startswith("FIRST FAILURE: 6_report")


def _drop(logs, pattern):
    for p in logs.glob(pattern):
        p.unlink()


def _make_log(logs, stage, footer=True, table=True):
    text = ("Elapsed time: 0:01.00[h:]min:sec.\n" if footer else "") + \
        ("Log                  Elapsed/s Peak Memory/MB\n" if table else "")
    (logs / f"{stage}.log").write_text(text)


@pytest.mark.parametrize("line", [
    "[ERROR] LEF Cell 'X' has no matching GDS/OAS cell. Cell will be empty.",
    "[ERROR] Found orphan cell 'Y'",
])
def test_error_without_id(logs, capsys, line):
    with open(logs / "6_1_merge.log", "a") as f:
        f.write(f"  {line}\n{line}\n")
    errors = _dx(logs).evidence
    assert [(f.code, f.message) for f in errors] == [("SCRIPT-ERROR", line.removeprefix("[ERROR] "))]
    rc, out = _diagnose(logs, capsys)
    assert rc == 1 and out[1].startswith("FIRST FAILURE: 6_1_merge")


def test_synth_without_table_from_before_synth_sh_had_it(logs):
    for stage in ("1_1_yosys_canonicalize", "1_2_yosys"):
        _strip(logs, stage, "Log ")
    assert _dx(logs).cut is None


@pytest.mark.parametrize("stage", ["1_1_yosys_canonicalize", "1_2_yosys"])
def test_synth_without_table_beside_one_with_it(logs, stage):
    _strip(logs, stage, "Log ")
    assert _dx(logs).cut.stage == stage


@pytest.mark.parametrize("stage", ["1_2_yosys_metrics", "6_1_merge", "6_merge_x", "6_drc", "6_lvs", "6_cdl",
                                   "6_write_net_rc", "6_write_segment_rc"])
def test_steps_that_never_get_a_table(logs, stage):
    _make_log(logs, stage, table=False)
    assert _dx(logs).cut is None


def test_only_log_without_footer(logs):
    _drop(logs, "*")
    _make_log(logs, "2_1_floorplan", footer=False, table=False)
    assert _dx(logs).cut.stage == "2_1_floorplan"


def test_no_footer_anywhere_claims_nothing(logs):
    _drop(logs, "*")
    for stage in ("2_1_floorplan", "2_2_floorplan_macro"):
        _make_log(logs, stage, footer=False, table=False)
    assert _dx(logs).cut is None


def test_footer_without_table_shows_footers_are_written(logs):
    _drop(logs, "*")
    _make_log(logs, "2_1_floorplan", table=False)
    _make_log(logs, "2_2_floorplan_macro", footer=False, table=False)
    assert _dx(logs).cut.stage == "2_2_floorplan_macro"


def test_same_phase_log_is_not_stale(logs, capsys):
    _strip(logs, "6_report", "Log ")
    assert not _dx(logs).cut.stale_later
    assert not any("Later logs" in x for x in _diagnose(logs, capsys)[1])


@pytest.mark.parametrize("stage", ["6_1_merge", "6_report"])
def test_report_without_merge(logs, capsys, stage):
    _drop(logs, "6_1_merge*")
    rc, out = _diagnose(logs, capsys)
    assert rc == 0 and out[1].startswith("OK SO FAR: ")
    assert out[2].startswith("  there is no 6_1_merge log: ")


@pytest.mark.parametrize("damage", [
    lambda p: p.unlink(),
    lambda p: p.write_text('{"finish__timing__'),
    lambda p: p.write_bytes(b"\xff\xfe{}"),
    lambda p: p.write_text("[]"),
    lambda p: p.write_text('{"a": 1' + "0" * 400 + "}"),
    lambda p: p.write_text('{"a": 1' + "0" * 5000 + "}"),
], ids=["missing", "truncated", "not_utf8", "not_object", "huge_int", "huger_int"])
def test_unusable_final_metrics(logs, capsys, damage):
    for p in logs.glob("*.json"):
        if "timing__setup__ws" in p.read_text():
            _set(logs, p.stem, "timing__setup__ws", 0.1)
    damage(logs / "6_report.json")
    rc, out = _diagnose(logs, capsys)
    assert rc == 3
    assert out[1:] == ["NOT VERIFIED: no setup slack was measured at 6_report; "
                       "no hold slack was measured at 6_report, although earlier stages measured it"]


def test_no_hold_at_report(logs, capsys):
    _set(logs, "6_report", "timing__hold__ws", None)
    rc, out = _diagnose(logs, capsys)
    assert rc == 3
    assert out[1] == ("NOT VERIFIED: no hold slack was measured at 6_report, "
                      "although earlier stages measured it")


def test_slack_measured_nowhere(logs, capsys):
    for p in logs.glob("*.json"):
        data = json.loads(p.read_text())
        p.write_text(json.dumps({k: v for k, v in data.items() if "__ws" not in k}))
    rc, out = _diagnose(logs, capsys)
    assert rc == 3 and out[1] == "NOT VERIFIED: no setup slack was measured at 6_report"


def test_failure_wins_over_unmeasured(logs, capsys):
    _set(logs, "6_report", "timing__setup__ws", -0.5)
    _set(logs, "6_report", "timing__hold__ws", None)
    rc, out = _diagnose(logs, capsys)
    assert rc == 1 and not any("NOT VERIFIED" in x for x in out)


@pytest.mark.parametrize("pattern,phase", [("5_*", "route"), ("4_*", "cts")])
def test_missing_phase(logs, capsys, pattern, phase):
    _drop(logs, pattern)
    rc, out = _diagnose(logs, capsys)
    assert rc == 3
    assert out[1] == f"NOT VERIFIED: there are no logs for the {phase} phase, although earlier and later phases have logs"


@pytest.mark.parametrize("cut,error", [
    ("3_3_place_gp", "3_5_place_dp"),
    ("1_2_yosys", "1_synth"),
    ("6_1_fill", "6_report"),
])
@pytest.mark.parametrize("tmp", [False, True])
def test_cut_off_before_an_old_error(logs, capsys, cut, error, tmp):
    (logs / f"{error}.log").write_text("[ERROR XYZ-0001] boom\n")
    if tmp:
        (logs / f"{cut}.log").rename(logs / f"{cut}.tmp.log")
    else:
        _strip(logs, cut, "Log ")
    rc, out = _diagnose(logs, capsys)
    assert rc == 1
    assert out[1].startswith(f"INCOMPLETE: {cut} ")
    assert out[3] == "  (inferred) Later logs exist and may be from an earlier run"
    assert out[4].startswith(f"FIRST FAILURE: {error} ")


def test_cut_off_after_the_error_is_not_reported(logs):
    (logs / "3_3_place_gp.log").write_text("[ERROR XYZ-0001] boom\n")
    _strip(logs, "5_2_route", "Log ")
    assert _dx(logs).cut is None


def _unconstrain(logs, *suffixes):
    for p in logs.glob("*.json"):
        data = json.loads(p.read_text())
        p.write_text(json.dumps({k: 1e39 if k.endswith(suffixes) else v for k, v in data.items()}))


def _stages(logs, capsys):
    cli.main(["stages", "--flow-dir", str(logs.parents[3]), "--platform", "nangate45",
              "--design", "ibex", "--tag", "base"])
    return capsys.readouterr().out


def test_unconstrained(logs, capsys):
    _unconstrain(logs, "timing__setup__ws", "timing__hold__ws")
    rc, out = _diagnose(logs, capsys)
    assert rc == 3
    assert out[1:] == ["NOT VERIFIED: there are no constrained timing paths, "
                       "so no setup slack was measured at 6_report"]
    assert "e+39" not in _stages(logs, capsys)


def test_no_hold_paths_is_ok(logs, capsys):
    _set(logs, "6_report", "timing__setup__ws", 0.1)
    _unconstrain(logs, "timing__hold__ws")
    rc, out = _diagnose(logs, capsys)
    assert rc == 0 and out[1].startswith("OK: ")
    assert not any("e+39" in x or "0000000000" in x for x in out)
    assert "e+39" not in _stages(logs, capsys)


def test_abc_failure_is_noted_on_an_ok_run(logs, capsys):
    path = logs / "1_2_yosys.log"
    warning = 'Warning: ABC: execution of command "yosys-abc" failed: return code 134.\n'
    text = path.read_text()
    assert "Elapsed time:" in text
    path.write_text(text.replace("Elapsed time:", f"{warning}Elapsed time:"))
    rc, out = _diagnose(logs, capsys)
    assert rc == 0 and out[1].startswith("OK: ")
    assert any(x.startswith("NOTE: ABC failed in 1_2_yosys with return code 134") for x in out)


@pytest.mark.parametrize("folder, extra", [(GOLDEN, ()), (GOLDEN_VERBOSE, ("--verbose",))],
                         ids=["default", "verbose"])
@pytest.mark.parametrize("name", sorted(p.stem for p in GOLDEN.glob("*.txt")))
def test_diagnose_output_unchanged(name, folder, extra, capsys, monkeypatch):
    # the printed fix command repeats --flow-dir, so it is given relative to the repository
    monkeypatch.chdir(FIXTURES.parent.parent)
    fx = Path("tests") / "fixtures" / name
    m = json.loads((fx / "MANIFEST.json").read_text())
    rc = cli.main(["diagnose", *extra, "--flow-dir", str(fx), "--platform", m["platform"],
                   "--design", m["design"], "--tag", m["tag"]])
    assert capsys.readouterr().out + f"exit={rc}\n" == (folder / f"{name}.txt").read_text()


_UNWRITTEN = "NOT VERIFIED: 6_1_merge has a log, but the results hold no complete merged layout from this run"
_UNCHECKED = "  merged layout not checked: the results have no final layout or database"


def _results(logs, *names, data=b"x", age=0):
    results = logs.parents[3] / "results" / "nangate45" / "ibex" / "base"
    results.mkdir(parents=True, exist_ok=True)
    since = (logs / "6_1_merge.log").stat().st_mtime - age
    for name in names:
        (results / name).write_bytes(data)
        os.utime(results / name, (since, since))
    return results


@pytest.mark.parametrize("names,data,age", [
    (("6_final.odb",), b"x", 0),
    (("6_final.def",), b"x", 0),
    (("6_final.gds", "6_final.odb"), b"", 0),
    (("6_final.gds",), b"x", 100),
], ids=["odb_only", "def_only", "empty_gds", "old_gds"])
def test_merge_without_layout(logs, capsys, names, data, age):
    _results(logs, *names, data=data, age=age)
    rc, out = _diagnose(logs, capsys)
    assert rc == 3 and out[1:] == [_UNWRITTEN]


@pytest.mark.parametrize("name", ["6_final.gds", "6_final.oas"])
def test_merge_with_layout(logs, capsys, name):
    _results(logs, "6_final.odb", name)
    rc, out = _diagnose(logs, capsys)
    assert rc == 0 and out[1].startswith("OK: ") and _UNCHECKED not in out


@pytest.mark.parametrize("names", [(), ("6_final.sdc",)])
def test_layout_not_checked(logs, capsys, names):
    _results(logs, *names)
    rc, out = _diagnose(logs, capsys)
    assert rc == 0 and out[1].startswith("OK: ") and out[2] == _UNCHECKED


def test_failure_wins_over_missing_layout(logs, capsys):
    _set(logs, "6_report", "timing__setup__ws", -0.5)
    _results(logs, "6_final.odb")
    rc, out = _diagnose(logs, capsys)
    assert rc == 1 and not any("NOT VERIFIED" in x for x in out)


@pytest.mark.parametrize("name", ["6_final.odb", "6_final.def"])
def test_layout_older_than_the_final_database(logs, capsys, name):
    _results(logs, "6_final.gds")
    _results(logs, name, age=-10)
    rc, out = _diagnose(logs, capsys)
    assert rc == 3 and out[1:] == [_UNWRITTEN]


@pytest.mark.parametrize("results", [(), ("6_final.gds", "6_final.odb")], ids=["logs_only", "old_results"])
def test_merge_log_left_from_an_earlier_run(logs, capsys, results):
    _results(logs, *results)
    later = (logs / "6_1_merge.log").stat().st_mtime + 3600
    for p in logs.iterdir():
        if not p.name.startswith("6_1_merge"):
            os.utime(p, (later, later))
    rc, out = _diagnose(logs, capsys)
    assert rc == 3 and out[1:] == [_UNWRITTEN]


@pytest.mark.parametrize("suffix", ["gds", "oas"])
@pytest.mark.parametrize("data,code", [(b"par", 3), (b"whole", 0)])
def test_partly_copied_layout(logs, capsys, suffix, data, code):
    _results(logs, f"6_1_merged.{suffix}", data=b"whole")
    _results(logs, f"6_final.{suffix}", data=data)
    assert _diagnose(logs, capsys)[0] == code
