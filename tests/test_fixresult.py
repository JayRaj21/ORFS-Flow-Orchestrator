import json
import re
import shutil

import pytest
from fakedocker import fake_docker  # noqa: F401

from flow_orchestrator import fixresult
from flow_orchestrator.cli import main
from flow_orchestrator.ingest import run_dirs
from flow_orchestrator.runner import docker
from test_fix_cli import (A, B, C, CONGESTED, F, HIGH, ONLY_45, U, _abc_tries, _argv, _prepared, _script_tries,
                          _slower, _timed, _timing_argv, _two_tries, _util_tries)
from test_report import Page, _report

SHOWN = ("VERDICT: ", "BEST: ", "NEAR MISS: ")


def _fix(capsys, argv):
    code = main(argv)
    return code, capsys.readouterr().out


def _page(tmp_path, flow, work, **ident):
    out = tmp_path / "report.html"
    assert _report(flow, out, "--fix-dir", str(work), "--force", **ident) == 0
    return Page(out.read_text())


def _page_without_fix(tmp_path, flow):
    out = tmp_path / "report.html"
    assert _report(flow, out) == 0
    return Page(out.read_text())


def _results(lines):
    return [x for x in lines if x.startswith(SHOWN)]


def _error_fix(tmp_path, monkeypatch, capsys, slack=0.1, *extra):
    flow, work = tmp_path / "flow", tmp_path / "work"
    shutil.copytree(HIGH / "logs", flow / "logs", copy_function=shutil.copyfile)
    monkeypatch.setenv("FAKE_SRC", str(_prepared(tmp_path, slack)))
    _, out = _fix(capsys, _argv(work, "--execute", *extra, flow=flow))
    return flow, work, out


def _timing_fix(tmp_path, monkeypatch, capsys):
    flow, work = _two_tries(tmp_path, monkeypatch, -0.015, -0.005), tmp_path / "work"
    _, out = _fix(capsys, _timing_argv(work, flow, "--execute"))
    return flow, work, out


@pytest.mark.parametrize("slack", [None, 0.1])
def test_error_fix(tmp_path, fake_docker, monkeypatch, capsys, slack):
    flow, work, out = _error_fix(tmp_path, monkeypatch, capsys, slack)
    data = json.loads((work / "fix_result.json").read_text())
    runs = [(U, "45", f"try1_{U}"), *([(U, "70", f"try2_{U}")] if slack else [])]
    assert [(r["variable"], r["value"], r["dir"]) for r in data["runs"]] == runs
    page = _page(tmp_path, flow, work)
    assert _results(page.chunks) == _results(out.splitlines()) and len(_results(page.chunks)) == (3 if slack else 1)
    assert "judged again from the re-run logs" in page.text.lower()
    if slack is None:
        assert "Keep CORE_UTILIZATION=45: it removed the original error" in page.text
    else:
        assert ("keep CORE_UTILIZATION=45. CORE_UTILIZATION=70 was not judged; it would give a smaller core if it "
                "builds.") in page.text
    assert "--work-dir NEW_DIR" not in page.text and "did not finish" not in page.text
    assert "FAILURE FOUND" in page.chunks


def test_two_try_timing_fix(tmp_path, fake_docker, monkeypatch, capsys):
    flow, work, out = _timing_fix(tmp_path, monkeypatch, capsys)
    page = _page(tmp_path, flow, work, d="aes")
    assert _results(page.chunks) == _results(out.splitlines()) and len(_results(page.chunks)) == 3
    assert json.loads((work / "fix_result.json").read_text())["finished"] is True


def test_area_script_fix(tmp_path, fake_docker, monkeypatch, capsys):
    flow, work = _abc_tries(tmp_path, monkeypatch), tmp_path / "work"
    _, out = _fix(capsys, _argv(work, "--execute", flow=flow))
    page = _page(tmp_path, flow, work)
    assert _results(page.chunks) == _results(out.splitlines())
    assert f"{A} -> 1" in page.chunks and f"keep {A}=1. Nothing further to try." in page.text


def _area_fix(tmp_path, monkeypatch, capsys, *extra, control_netlist=None):
    flow, work = _abc_tries(tmp_path, monkeypatch), tmp_path / "work"
    if control_netlist:
        (tmp_path / "sources" / "control" / "results" / "nangate45" / "gcd" / "base" / "1_2_yosys.v").write_text(
            control_netlist)
    _, out = _fix(capsys, _argv(work, "--execute", *extra, flow=flow))
    return flow, work, out


def _edit_result(work, edit):
    path = work / "fix_result.json"
    data = json.loads(path.read_text())
    data["runs"] = edit(data["runs"])
    path.write_text(json.dumps(data))


def test_area_script_without_a_saved_control(tmp_path, fake_docker, monkeypatch, capsys):
    flow, work, _ = _area_fix(tmp_path, monkeypatch, capsys)
    _edit_result(work, lambda runs: [r for r in runs if r["dir"] != "control"])
    page = _page(tmp_path, flow, work)
    assert "VERDICT: INCONCLUSIVE: no control run shows that the original can be reproduced" in page.chunks
    assert "Nothing further to try" not in page.text


@pytest.mark.parametrize("remove", [False, True])
def test_control_changed_or_gone(tmp_path, fake_docker, monkeypatch, capsys, remove):
    flow, work, _ = _area_fix(tmp_path, monkeypatch, capsys)
    if remove:
        shutil.rmtree(work / "control")
    else:
        (run_dirs(work / "control", "nangate45", "gcd", "base")[0] / "6_report.json").write_text("{}")
    page = _page(tmp_path, flow, work)
    assert f"{A} -> 1: not shown: the control run files changed or are gone" in page.chunks
    assert [x.split(":")[0] for x in _results(page.chunks)] == ["VERDICT"]
    assert "Nothing further to try" not in page.text


@pytest.mark.parametrize("how,advice", [("mismatch", "the flow does not repeat exactly"),
                                        ("timeout", "Run fix again with a longer --timeout.")])
def test_failed_control(tmp_path, fake_docker, monkeypatch, capsys, how, advice):
    extra = []
    if how == "timeout":
        monkeypatch.setenv("FAKE_HANG", "control")
        extra = ["--timeout", "1"]
    flow, work, out = _area_fix(tmp_path, monkeypatch, capsys, *extra,
                                control_netlist="other\n" if how == "mismatch" else None)
    page = _page(tmp_path, flow, work)
    assert _results(page.chunks) == _results(out.splitlines())
    assert "no BEST: the control run did not reproduce the original" in page.chunks
    line = next(x for x in page.chunks if x.startswith(f"{A} -> 1 was not run: INCONCLUSIVE: the control run"))
    assert advice in line and "--work-dir NEW_DIR" in page.text


def test_interrupted_after_a_good_control(tmp_path, fake_docker, monkeypatch, capsys):
    real = docker.run_container

    def interrupt_second(work_dir, *args):
        if work_dir.name.startswith("try2"):
            raise KeyboardInterrupt
        return real(work_dir, *args)

    monkeypatch.setattr(docker, "run_container", interrupt_second)
    flow, work, _ = _area_fix(tmp_path, monkeypatch, capsys)
    page = _page(tmp_path, flow, work)
    assert f"{A} -> 1" not in page.chunks and f"Try {A} -> 1." in page.text
    assert "The fix run did not finish: 1 of 2 planned tries recorded, so there is no BEST." in page.chunks


@pytest.mark.parametrize("variable,value", [(C, "0"), (A, "2")], ids=["strict", "not proposed"])
def test_control_for_another_change(tmp_path, fake_docker, monkeypatch, capsys, variable, value):
    flow, work, _ = _area_fix(tmp_path, monkeypatch, capsys)
    _edit_result(work, lambda runs: [{**r, "variable": variable, "value": value} if r["dir"] == "control" else r
                                     for r in runs])
    page = _page(tmp_path, flow, work)
    assert f"{variable} -> {value}: not shown: this change is no longer proposed for the original run" in page.chunks
    assert not [x for x in page.chunks if x.startswith(("BEST", f"VERDICT: FIXED"))]


def test_timeout(tmp_path, fake_docker, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_MODE", "hang")
    work = tmp_path / "work"
    _fix(capsys, _argv(work, "--execute", "--timeout", "1"))
    page = _page(tmp_path, HIGH, work)
    assert "VERDICT: INCONCLUSIVE: the re-run timed out" in page.chunks
    assert "run fix again with a longer --timeout" in page.text and "already tried" not in page.text
    assert any(x.startswith("flow-orch fix ") and x.endswith("--work-dir NEW_DIR --timeout SECONDS")
               for x in page.chunks)


def test_interrupted_second_try(tmp_path, fake_docker, monkeypatch, capsys):
    real = docker.run_container

    def interrupt_second(work_dir, *args):
        if work_dir.name.startswith("try2"):
            raise KeyboardInterrupt
        return real(work_dir, *args)

    monkeypatch.setattr(docker, "run_container", interrupt_second)
    flow, work, out = _timing_fix(tmp_path, monkeypatch, capsys)
    page = _page(tmp_path, flow, work, d="aes")
    assert _results(page.chunks)[0] == _results(out.splitlines())[0]
    assert f"{B} -> 0" in page.chunks and f"{C} -> 0" not in page.chunks
    assert not [x for x in out.splitlines() + page.chunks if x.startswith("BEST")]
    assert "The fix run did not finish: 1 of 2 planned tries recorded, so there is no BEST." in page.chunks
    assert f"Try {C} -> 0." in page.text


def _not_shown(tmp_path, capsys, flow, work, reason, **ident):
    capsys.readouterr()
    page = _page(tmp_path, flow, work, **ident)
    assert f"Fix results not shown: {reason}" in page.chunks and not _results(page.chunks)
    assert f"Fix results not shown: {reason}" in capsys.readouterr().err


def test_worse_elsewhere(tmp_path, fake_docker, monkeypatch, capsys):
    flow, work = _two_tries(tmp_path, monkeypatch, 0.01, 0.01), tmp_path / "work"
    for name in (f"try1_{B}", f"try2_{C}"):
        path = run_dirs(tmp_path / "sources" / name, "nangate45", "aes", "base")[0] / "5_2_route.json"
        data = json.loads(path.read_text())
        data["detailedroute__route__drc_errors"] = 7
        path.write_text(json.dumps(data))
    _fix(capsys, _timing_argv(work, flow, "--execute"))
    page = _page(tmp_path, flow, work, d="aes")
    assert f"{B} -> 0 was tried and is not one to keep as it is. TIMING MET, BUT WORSE ELSEWHERE: " in page.text
    assert "keep REMOVE" not in page.text and "keep SKIP" not in page.text


def test_area_growth_is_visible(tmp_path, fake_docker, monkeypatch, capsys):
    flow, work = _two_tries(tmp_path, monkeypatch, 0.01, 0.01), tmp_path / "work"
    path = run_dirs(tmp_path / "sources" / f"try1_{B}", "nangate45", "aes", "base")[0] / "6_report.json"
    data = json.loads(path.read_text())
    data.update({k: v * 2 for k, v in data.items() if k.endswith("design__instance__area")})
    path.write_text(json.dumps(data))
    _fix(capsys, _timing_argv(work, flow, "--execute"))
    _page(tmp_path, flow, work, d="aes")
    summaries = re.findall("<summary>(.*?)</summary>", (tmp_path / "report.html").read_text())
    assert any(x.startswith("Notes; area: ") and x.endswith(" WORSE") for x in summaries)


def test_synth_differs(tmp_path, fake_docker, monkeypatch, capsys):
    flow, work = _two_tries(tmp_path, monkeypatch, 0.01, 0.01), tmp_path / "work"
    (tmp_path / "sources" / f"try1_{B}" / "results" / "nangate45" / "aes" / "base" / "1_synth.sdc").write_text("x\n")
    _fix(capsys, _timing_argv(work, flow, "--execute"))
    page = _page(tmp_path, flow, work, d="aes")
    assert "Pass the missing VAR=value or --design-config and run fix again" in page.text
    assert f"Try {C}" not in page.text and "--work-dir NEW_DIR" in page.text


def test_other_inconclusive(tmp_path, fake_docker, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_STATUS", "2")
    flow, work, _ = _error_fix(tmp_path, monkeypatch, capsys)
    page = _page(tmp_path, flow, work)
    assert "CORE_UTILIZATION 95 -> 45 was not evaluated: INCONCLUSIVE: make exited with status 2" in page.text
    assert "already tried" not in page.text


def test_original_changed(tmp_path, fake_docker, monkeypatch, capsys):
    flow, work, _ = _error_fix(tmp_path, monkeypatch, capsys)
    with open(run_dirs(flow, "nangate45", "gcd", "base")[0] / "2_1_floorplan.log", "a") as f:
        f.write("more\n")
    _not_shown(tmp_path, capsys, flow, work, "the original run's files changed since the fix run")


def test_other_tag(tmp_path, fake_docker, monkeypatch, capsys):
    flow, work, _ = _error_fix(tmp_path, monkeypatch, capsys)
    logs = run_dirs(flow, "nangate45", "gcd", "base")[0]
    shutil.copytree(logs, logs.with_name("v2"), copy_function=shutil.copyfile)
    _not_shown(tmp_path, capsys, flow, work, "they are for nangate45/gcd/base, not this run", t="v2")


@pytest.mark.parametrize("remove", [False, True])
def test_rerun_changed_or_gone(tmp_path, fake_docker, monkeypatch, capsys, remove):
    flow, work, _ = _timing_fix(tmp_path, monkeypatch, capsys)
    second = work / f"try2_{C}"
    if remove:
        shutil.rmtree(second)
    else:
        (run_dirs(second, "nangate45", "aes", "base")[0] / "6_report.json").write_text("{}")
    page = _page(tmp_path, flow, work, d="aes")
    assert f"{C} -> 0: not shown: the re-run files changed or are gone" in page.chunks
    assert [x.split(":")[0] for x in _results(page.chunks)] == ["VERDICT"]


def test_change_no_longer_proposed(tmp_path, fake_docker, monkeypatch, capsys):
    flow, work, _ = _error_fix(tmp_path, monkeypatch, capsys)
    result = work / "fix_result.json"
    data = json.loads(result.read_text())
    data["runs"] = [{**data["runs"][0], "value": "40"}]
    result.write_text(json.dumps(data))
    page = _page(tmp_path, flow, work)
    assert "CORE_UTILIZATION -> 40: not shown: this change is no longer proposed for the original run" in page.chunks
    assert not _results(page.chunks)


def _with_run(**changes):
    run = {"variable": "A", "value": "1", "dir": ".", "status": 0, "timed_out": False, "rerun": "0" * 64}
    return json.dumps({"format": 1, "platform": "nangate45", "design": "gcd", "tag": "base", "original": "",
                       "planned": 1, "finished": True, "runs": [{**run, **changes}]})


@pytest.mark.parametrize("content", [
    None, "{", "[]", "[" * 60000, " " * 70000, '{"format": 2}', _with_run(dir="../x"), _with_run(dir="try1_B"), _with_run(dir="try4_A"),
    _with_run(variable="../x", dir="try1_../x"), _with_run(status="0"), _with_run(rerun="x"),
])
def test_unusable_fix_dir(tmp_path, capsys, content):
    if content is not None:
        (tmp_path / "fix_result.json").write_text(content)
    out = tmp_path / "report.html"
    assert _report(HIGH, out, "--fix-dir", str(tmp_path)) == 2
    assert "error: " in capsys.readouterr().err and not out.exists()


def test_planted_symlink_is_replaced(tmp_path, fake_docker, monkeypatch, capsys):
    victim = tmp_path / "victim"
    victim.write_text("keep")
    real = docker.run_container

    def plant(work_dir, *args):
        outcome = real(work_dir, *args)
        link = work_dir.parent / "fix_result.json"
        link.unlink(missing_ok=True)
        link.symlink_to(victim)
        return outcome

    monkeypatch.setattr(docker, "run_container", plant)
    _, work, _ = _error_fix(tmp_path, monkeypatch, capsys)
    assert victim.read_text() == "keep" and not (work / "fix_result.json").is_symlink()


def test_write_failure_only_warns(tmp_path, fake_docker, monkeypatch, capsys):
    def fails(*args):
        raise OSError("disk full")

    monkeypatch.setattr(fixresult, "save", fails)
    monkeypatch.setenv("FAKE_SRC", str(_prepared(tmp_path, 0.1)))
    assert main(_argv(tmp_path / "work", "--execute")) == 0
    captured = capsys.readouterr()
    assert "VERDICT: FIXED" in captured.out and "fix_result" not in captured.out
    assert set(captured.err.splitlines()) == {"warning: could not write fix_result.json: disk full"}


def _util_fix(tmp_path, monkeypatch, capsys, first=0.1, second=0.1, third=0.1):
    _util_tries(tmp_path, monkeypatch, first, second, third)
    flow, work = tmp_path / "flow", tmp_path / "work"
    shutil.copytree(HIGH / "logs", flow / "logs", copy_function=shutil.copyfile)
    code, out = _fix(capsys, _argv(work, "--execute", flow=flow))
    return flow, work, code, out


@pytest.mark.parametrize("first,second,advice", [
    (0.1, 0.1, f"keep {U}=70. Nothing further to try."),
    (0.5, 0.1, f"keep {U}=70. Nothing further to try."),
], ids=["both fixed", "better slack at 45"])
def test_utilization_report(tmp_path, fake_docker, monkeypatch, capsys, first, second, advice):
    flow, work, _, out = _util_fix(tmp_path, monkeypatch, capsys, first, second)
    page = _page(tmp_path, flow, work)
    assert _results(page.chunks) == _results(out.splitlines()) and len(_results(page.chunks)) == 3
    assert _results(page.chunks)[-1].startswith(f"BEST: {U} -> 70: ")
    assert advice in page.text


def test_near_miss_report(tmp_path, fake_docker, monkeypatch, capsys):
    _util_tries(tmp_path, monkeypatch, second=0.1)
    _timed(tmp_path, 2, 70, 2.2, -0.004)
    flow, work = tmp_path / "flow", tmp_path / "work"
    shutil.copytree(HIGH / "logs", flow / "logs", copy_function=shutil.copyfile)
    code, out = _fix(capsys, _argv(work, "--execute", flow=flow))
    page = _page(tmp_path, flow, work)
    assert code == 0 and _results(page.chunks) == _results(out.splitlines())
    assert _results(page.chunks)[-2].startswith(f"BEST: {U} -> 55: ")
    assert _results(page.chunks)[-1].startswith(f"NEAR MISS: {U} 70 missed setup by 0.004 ns ")
    assert "NEAR MISS" not in (work / "fix_result.json").read_text()


def test_near_miss_of_duplicated_entry(tmp_path, fake_docker, monkeypatch, capsys):
    _util_tries(tmp_path, monkeypatch, second=0.1)
    _timed(tmp_path, 2, 70, 2.2, -0.004)
    flow, work = tmp_path / "flow", tmp_path / "work"
    shutil.copytree(HIGH / "logs", flow / "logs", copy_function=shutil.copyfile)
    _fix(capsys, _argv(work, "--execute", flow=flow))
    path = work / "fix_result.json"
    data = json.loads(path.read_text())
    data["runs"] += [e for e in data["runs"] if e["value"] == "70"]
    path.write_text(json.dumps(data))
    page = _page(tmp_path, flow, work)
    assert len([x for x in _results(page.chunks) if x.startswith("NEAR MISS: ")]) == 1


@pytest.mark.parametrize("third,best,advice", [
    (0.1, 55, f"keep {U}=55. Nothing further to try."),
    (-1.0, 45, f"keep {U}=45. Nothing further to try."),
], ids=["third fixed", "third fails"])
def test_third_utilization_report(tmp_path, fake_docker, monkeypatch, capsys, third, best, advice):
    flow, work, code, out = _util_fix(tmp_path, monkeypatch, capsys, second=-1.0, third=third)
    data = json.loads((work / "fix_result.json").read_text())
    assert [(r["value"], r["dir"]) for r in data["runs"]] == [
        ("45", f"try1_{U}"), ("70", f"try2_{U}"), ("55", f"try3_{U}")]
    assert (data["format"], data["planned"], data["finished"]) == (1, 3, True)
    page = _page(tmp_path, flow, work)
    assert code == 0 and _results(page.chunks) == _results(out.splitlines()) and len(_results(page.chunks)) == 4
    assert _results(page.chunks)[-1].startswith(f"BEST: {U} -> {best}: ")
    assert advice in page.text and "did not finish" not in page.text


@pytest.mark.parametrize("how", ["timeout", "cannot start", "interrupted", "not recorded"])
def test_third_utilization_not_judged(tmp_path, fake_docker, monkeypatch, capsys, how):
    real = docker.run_container

    def stop_third(work_dir, *args):
        if work_dir.name.startswith("try3"):
            raise KeyboardInterrupt if how == "interrupted" else OSError("no")
        return real(work_dir, *args)

    _util_tries(tmp_path, monkeypatch, second=-1.0)
    flow, work = tmp_path / "flow", tmp_path / "work"
    shutil.copytree(HIGH / "logs", flow / "logs", copy_function=shutil.copyfile)
    extra = []
    if how == "timeout":
        monkeypatch.setenv("FAKE_HANG", f"try3_{U}")
        extra = ["--timeout", "1"]
    else:
        monkeypatch.setattr(docker, "run_container", stop_third)
    code, _ = _fix(capsys, _argv(work, "--execute", *extra, flow=flow))
    if how == "not recorded":
        record = json.loads((work / "fix_result.json").read_text())
        record["planned"] = 2
        (work / "fix_result.json").write_text(json.dumps(record))
    page = _page(tmp_path, flow, work)
    assert code == (130 if how == "interrupted" else 0)
    assert f"keep {U}=45. {U}=55 was not judged; it would give a smaller core if it builds." in page.text
    if how == "interrupted":
        assert "The fix run did not finish: 2 of 3 planned tries recorded, so there is no BEST." in page.chunks
        assert not [x for x in page.chunks if x.startswith("BEST")]
    else:
        assert ONLY_45 in page.chunks and "did not finish" not in page.text


def test_interrupted_second_utilization(tmp_path, fake_docker, monkeypatch, capsys):
    real = docker.run_container

    def interrupt_second(work_dir, *args):
        if work_dir.name.startswith("try2"):
            raise KeyboardInterrupt
        return real(work_dir, *args)

    monkeypatch.setattr(docker, "run_container", interrupt_second)
    flow, work, code, out = _util_fix(tmp_path, monkeypatch, capsys)
    assert code == 130 and "VERDICT: FIXED" in out and "BEST" not in out
    page = _page(tmp_path, flow, work)
    assert "The fix run did not finish: 1 of 3 planned tries recorded, so there is no BEST." in page.chunks
    assert f"{U}=70 was not judged" in page.text


def test_second_utilization_not_started(tmp_path, fake_docker, monkeypatch, capsys):
    real = docker.run_container

    def refuse_second(work_dir, *args):
        if work_dir.name.startswith("try2"):
            raise OSError("no")
        return real(work_dir, *args)

    monkeypatch.setattr(docker, "run_container", refuse_second)
    flow, work, code, out = _util_fix(tmp_path, monkeypatch, capsys)
    page = _page(tmp_path, flow, work)
    assert code == 0 and _results(page.chunks) == _results(out.splitlines())
    assert ONLY_45 in page.chunks


def test_single_run_record_still_loads(tmp_path, fake_docker, monkeypatch, capsys):
    flow, work, _, _ = _util_fix(tmp_path, monkeypatch, capsys)
    shutil.copytree(work / f"try1_{U}", work, dirs_exist_ok=True, copy_function=shutil.copyfile)
    record = json.loads((work / "fix_result.json").read_text())
    record.update(planned=1, runs=[{**record["runs"][0], "dir": "."}])
    (work / "fix_result.json").write_text(json.dumps(record))
    page = _page(tmp_path, flow, work)
    assert [x.split(":")[0] for x in _results(page.chunks)] == ["VERDICT"]
    assert f"{U}=70 was not judged" in page.text


def test_untried_utilization_names_the_second_value(tmp_path):
    page = _page_without_fix(tmp_path, HIGH)
    assert any(x.startswith(f"Try {U} 95 -> 45. (inferred) ") and x.endswith("If that is FIXED, fix also tries 70.")
               for x in page.chunks)


def test_dry_run_writes_nothing(tmp_path, capsys):
    assert main(_argv(tmp_path / "work")) == 0
    assert not (tmp_path / "work").exists()


def _edit_json(run, design, name, values):
    path = run_dirs(run, "nangate45", design, "base")[0] / name
    path.write_text(json.dumps({**json.loads(path.read_text()), **values}))


DIRTY = {"detailedroute__route__drc_errors": 3, "detailedroute__antenna__violating__nets": 2}
DIRTY_TEXT = "detailed routing at 5_2_route left 3 routing DRC violation(s) and 2 net(s) with antenna violations."
KEPT = "Keep CORE_UTILIZATION=45: it removed the original error, but the run still fails: "


@pytest.mark.parametrize("slack,advice,end", [
    (0.1, KEPT + "detailed routing at ", DIRTY_TEXT),
    (-1.0, KEPT + "setup timing at ", f"It also fails routing: {DIRTY_TEXT}"),
])
def test_kept_change_states_rerun_counts(tmp_path, fake_docker, monkeypatch, capsys, slack, advice, end):
    flow, work = tmp_path / "flow", tmp_path / "work"
    shutil.copytree(HIGH / "logs", flow / "logs", copy_function=shutil.copyfile)
    prepared = _prepared(tmp_path, slack)
    _edit_json(prepared, "gcd", "5_2_route.json", DIRTY)
    monkeypatch.setenv("FAKE_SRC", str(prepared))
    _fix(capsys, _argv(work, "--execute", flow=flow))
    page = _page(tmp_path, flow, work)
    line = next(x for x in page.chunks if x.startswith(advice))
    assert line.endswith(end) and line.count("detailed routing at") == 1
    assert "Nothing further to try" not in page.text and "Not judged, but check" not in page.text


def test_still_fails_advice(tmp_path, fake_docker, monkeypatch, capsys):
    flow, work, _ = _error_fix(tmp_path, monkeypatch, capsys, -1.0)
    page = _page(tmp_path, flow, work)
    assert any(x.startswith("Keep CORE_UTILIZATION=45: it removed the original error, but the run still fails: "
                            "setup timing at ") for x in page.chunks)
    assert not [x for x in page.chunks if x.startswith("FLW-0024: ")]
    assert "already tried" not in page.text and "--work-dir NEW_DIR" not in page.text


def _assert_rerun_advice(page):
    line = next(x for x in page.chunks if "probably a missing VAR=value. " in x and " was not evaluated: " in x)
    assert line.endswith("Pass the missing VAR=value or --design-config and run fix again.")
    assert any(x.startswith("flow-orch fix ") and x.endswith("--work-dir NEW_DIR") for x in page.chunks)


def test_utilization_mismatch(tmp_path, fake_docker, monkeypatch, capsys):
    flow, work = tmp_path / "flow", tmp_path / "work"
    shutil.copytree(HIGH / "logs", flow / "logs", copy_function=shutil.copyfile)
    prepared = _prepared(tmp_path, 0.1)
    _edit_json(prepared, "gcd", "2_1_floorplan.json", {"floorplan__design__instance__area": 1})
    monkeypatch.setenv("FAKE_SRC", str(prepared))
    _fix(capsys, _argv(work, "--execute", flow=flow))
    _assert_rerun_advice(_page(tmp_path, flow, work))


def test_timing_mismatch(tmp_path, fake_docker, monkeypatch, capsys):
    flow, work = _two_tries(tmp_path, monkeypatch, -0.015, -0.005), tmp_path / "work"
    _edit_json(tmp_path / "sources" / f"try2_{C}", "aes", "2_1_floorplan.json", {"floorplan__design__io": 1})
    _fix(capsys, _timing_argv(work, flow, "--execute"))
    _assert_rerun_advice(_page(tmp_path, flow, work, d="aes"))


@pytest.mark.parametrize("first,second,shows_second", [
    (-0.5, None, False),
    (None, 0.1, True),
    (None, None, True),
], ids=["still fails", "fixed on the second", "not fixed twice"])
def test_script_fix(tmp_path, fake_docker, monkeypatch, capsys, first, second, shows_second):
    _script_tries(tmp_path, monkeypatch, first, second)
    flow, work = tmp_path / "flow", tmp_path / "work"
    shutil.copytree(CONGESTED / "logs", flow / "logs", copy_function=shutil.copyfile)
    _, out = _fix(capsys, _argv(work, "--execute", flow=flow))
    page = _page(tmp_path, flow, work)
    assert _results(page.chunks) == _results(out.splitlines()) != []
    assert f"routing adjustment in {F} -> 0.2" in page.chunks
    assert (f"routing adjustment in {F} -> 0.1" in page.chunks) == shows_second
    assert f"{F}=0" not in page.text


def test_script_allowed_overflow_on_reload(tmp_path, fake_docker, monkeypatch, capsys):
    _script_tries(tmp_path, monkeypatch, first=0.1)
    monkeypatch.setenv("FAKE_HANG", f"try2_{F}")
    with open(run_dirs(tmp_path / "sources" / f"try1_{F}", "nangate45", "gcd", "base")[0] / "5_1_grt.log", "a") as f:
        f.write("[WARNING GRT-0115] Global routing finished with overflow.\n")
    flow, work = tmp_path / "flow", tmp_path / "work"
    shutil.copytree(CONGESTED / "logs", flow / "logs", copy_function=shutil.copyfile)
    _fix(capsys, _argv(work, "--execute", "--timeout", "1", flow=flow))
    record = json.loads((work / "fix_result.json").read_text())
    record["runs"] = record["runs"][:1]
    (work / "fix_result.json").write_text(json.dumps(record))
    page = _page(tmp_path, flow, work)
    assert any(c.startswith("VERDICT: NOT FIXED: the congestion was not cleared") for c in page.chunks)
    assert f"Try routing adjustment in {F} 0.95 -> 0.1. (inferred)" in page.text


def test_script_untried_step_follows_the_same_error(tmp_path, fake_docker, monkeypatch, capsys):
    _script_tries(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_HANG", f"try2_{F}")
    flow, work = tmp_path / "flow", tmp_path / "work"
    shutil.copytree(CONGESTED / "logs", flow / "logs", copy_function=shutil.copyfile)
    _fix(capsys, _argv(work, "--execute", "--timeout", "1", flow=flow))
    record = json.loads((work / "fix_result.json").read_text())
    record["runs"] = record["runs"][:1]
    (work / "fix_result.json").write_text(json.dumps(record))
    page = _page(tmp_path, flow, work)
    assert f"Try routing adjustment in {F} 0.95 -> 0.1. (inferred)" in page.text


def _edit_record(work, edit):
    path = work / "fix_result.json"
    data = json.loads(path.read_text())
    edit(data)
    path.write_text(json.dumps(data))


def _slower_fix(tmp_path, monkeypatch, capsys, **kwargs):
    original, new = _slower(tmp_path, monkeypatch, **kwargs)
    work = tmp_path / "work"
    lines = _fix(capsys, _timing_argv(work, original, "--execute", "--confirm-period"))[1]
    return original, work, new, lines


@pytest.mark.parametrize("ws,advice", [
    (0.001, "Setup timing is met at {} ns, slower than the 0.82 asked, keeping REMOVE_ABC_BUFFERS=0. Use it only if "
            "the design allows a slower clock."),
    (-0.033, "The suggested {} ns was run and still misses setup."),
])
def test_slower_clock_report(tmp_path, fake_docker, monkeypatch, capsys, ws, advice):
    original, work, new, lines = _slower_fix(tmp_path, monkeypatch, capsys, ws=ws)
    page = _page(tmp_path, original, work, d="aes")
    shown = _results(lines.splitlines())
    for line in shown:
        assert line in page.chunks
    assert advice.format(new) in page.text and f"SLOWER CLOCK: {new} ns for clk" in page.text
    assert "Nothing further to try" not in page.text and "on a re-run: keep" not in page.text


@pytest.mark.parametrize("edit,reason", [
    (lambda d: d["slower_clock"].update(period="9.000"), "no longer suggest the period and setting"),
    (lambda d: d["slower_clock"].update(rerun="0" * 64), "the slower-clock run files changed or are gone"),
])
def test_slower_clock_record_not_shown(tmp_path, fake_docker, monkeypatch, capsys, edit, reason):
    original, work, _, _ = _slower_fix(tmp_path, monkeypatch, capsys)
    _edit_record(work, edit)
    page = _page(tmp_path, original, work, d="aes")
    assert reason in page.text and "SLOWER CLOCK, NOT" not in page.text and "Setup timing is met at" not in page.text


def test_slower_clock_record_malformed(tmp_path, fake_docker, monkeypatch, capsys):
    original, work, _, _ = _slower_fix(tmp_path, monkeypatch, capsys)
    _edit_record(work, lambda d: d["slower_clock"].update(period=1))
    assert main(["report", "--flow-dir", str(original), "--platform", "nangate45", "--design", "aes",
                 "--fix-dir", str(work), "-o", str(tmp_path / "other.html")]) == 2
    assert "not a fix result this version can read" in capsys.readouterr().err
