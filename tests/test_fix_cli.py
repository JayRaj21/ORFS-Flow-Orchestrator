import hashlib
import html
import json
import os
import shutil
from pathlib import Path

import pytest
from fakedocker import fake_docker  # noqa: F401

from flow_orchestrator import designfiles, ingest, period, sdcperiod
from flow_orchestrator.cli import main
from flow_orchestrator.ingest import run_dirs
from flow_orchestrator.runner import docker

FIXTURES = Path(__file__).parent / "fixtures"
HIGH = FIXTURES / "nangate45_gcd_high_util"
P, D = "nangate45", "gcd"


def _argv(work, *extra, flow=HIGH):
    return ["fix", "--flow-dir", str(flow), "--platform", P, "--design", D, "--work-dir", str(work), *extra]


def _snapshot(root):
    return {p.relative_to(root): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()}


U = "CORE_UTILIZATION"


def _prepared(tmp_path, slack=None, util=45, name="prepared"):
    run = tmp_path / name
    shutil.copytree(FIXTURES / "nangate45_gcd_base" / "logs", run / "logs", copy_function=shutil.copyfile)
    logs = run_dirs(run, P, D, "base")[0]
    floorplan = logs / "2_1_floorplan.log"
    floorplan.write_text(floorplan.read_text().replace("utilization: 55.00%", f"utilization: {util}.00%"))
    if slack is not None:
        path = logs / "6_report.json"
        data = json.loads(path.read_text())
        data.update({k: slack for k in data if k.endswith("timing__setup__ws")})
        path.write_text(json.dumps(data))
    return run


def _util_tries(tmp_path, monkeypatch, first=0.1, second=0.1, third=0.1):
    """A source directory for each try, at 45, 70 and 55."""
    for n, util, slack in ((1, 45, first), (2, 70, second), (3, 55, third)):
        _prepared(tmp_path, slack, util, f"sources/try{n}_{U}")
    monkeypatch.setenv("FAKE_SRC", str(tmp_path / "sources"))


def test_dry_run(tmp_path, fake_docker, capsys):
    work = tmp_path / "work"
    assert main(_argv(work)) == 0
    out = capsys.readouterr().out
    assert "nangate45/gcd/base: FIRST FAILURE 3_1_place_gp_skip_io [ERROR FLW-0024]" in out
    assert "PROPOSED CHANGE: CORE_UTILIZATION 95 -> 45" in out
    assert "observed 2_1_floorplan.log:15:" in out and "(inferred)" in out
    assert "not known from its logs" in out
    assert f"COMMAND: mkdir -p {work.resolve()}/try1_{U} && docker run --rm --name flow-orch-" in out
    assert "CORE_UTILIZATION=45" in out
    then = out.split("THEN, only if that is FIXED: CORE_UTILIZATION 95 -> 70\n")[1]
    assert then.startswith("  (inferred) ") and f"COMMAND: mkdir -p {work.resolve()}/try2_{U} && " in then
    assert "CORE_UTILIZATION=70" in then
    last = then.split("THEN, only if 70 is judged and is not FIXED: CORE_UTILIZATION 95 -> 55\n")[1]
    assert last.startswith("  (inferred) ") and f"COMMAND: mkdir -p {work.resolve()}/try3_{U} && " in last
    assert "CORE_UTILIZATION=55" in last
    assert "Up to 3 runs, one after another, at most 1800 seconds each\n" in last
    assert out.endswith("DRY RUN: nothing was run; add --execute to run it\n")
    assert not work.exists()
    assert not (fake_docker / "calls").exists()


@pytest.mark.parametrize("slack,code,verdict", [
    (None, 1, "VERDICT: ORIGINAL ERROR GONE; A DIFFERENT FAILURE REMAINS: setup timing"),
    (0.1, 0, "VERDICT: FIXED"),
])
def test_execute(tmp_path, fake_docker, monkeypatch, capsys, slack, code, verdict):
    monkeypatch.setenv("FAKE_SRC", str(_prepared(tmp_path, slack)))
    before = _snapshot(HIGH)
    work = tmp_path / "work"
    assert main(_argv(work, "--execute")) == code
    out = capsys.readouterr().out
    assert "IMAGE: sha256:fake" in out and f"WORK DIR: {work.resolve()}" in out
    assert "MAKE: status 0," in out and verdict in out and "DRY RUN" not in out
    assert (work / f"try1_{U}" / "make.out").is_file() and (work / f"try1_{U}" / "run.status").is_file()
    assert _snapshot(HIGH) == before


ONLY_45 = f"BEST: {U} -> 45: the only one tried that is FIXED"


def test_both_utilizations_fixed(tmp_path, fake_docker, monkeypatch, capsys):
    _util_tries(tmp_path, monkeypatch, 0.5, 0.1)
    floorplan = run_dirs(tmp_path / "sources" / f"try2_{U}", P, D, "base")[0] / "2_1_floorplan.log"
    floorplan.write_text(floorplan.read_text().replace("1161.888 um^2", "800 um^2"))
    assert main(_argv(tmp_path / "work", "--execute")) == 0
    out = capsys.readouterr().out
    assert len(_runs(fake_docker)) == 2 and out.count("VERDICT: FIXED") == 2
    best = next(x for x in out.splitlines() if x.startswith("BEST: "))
    assert best.startswith(f"BEST: {U} -> 70: the highest tried that is FIXED (core area 1162 -> 800 um^2, "
                           f"setup WS 0.500 -> 0.100, hold WS ")


def _timed(tmp_path, n, util, period, setup, hold=None, per_second=1e9, clocks=()):
    """Give a try an SDC and final slacks, with an fmax that fixes the time unit."""
    source = tmp_path / "sources" / f"try{n}_{U}"
    results = source / "results" / P / D / "base"
    results.mkdir(parents=True)
    (results / "6_final.sdc").write_text("".join(
        f"create_clock -name clk{i} -period {p} [get_ports {{clk{i}}}]\n" for i, p in enumerate((period, *clocks))))
    logs = run_dirs(source, P, D, "base")[0]
    for path in (logs / "4_1_cts.json", logs / "5_1_grt.json"):  # the fixture misses by more than the limit there
        data = json.loads(path.read_text())
        path.write_text(json.dumps({k: 0.001 if k.endswith("timing__setup__ws") else v for k, v in data.items()}))
    path = logs / "6_report.json"
    data = json.loads(path.read_text())
    data.update({"finish__timing__setup__ws": setup, "finish__timing__fmax": per_second / (period - setup)})
    if hold is not None:
        data["finish__timing__hold__ws"] = hold
    path.write_text(json.dumps(data))


def _near(out):
    return [x for x in out.splitlines() if x.startswith("NEAR MISS: ")]


def _miss(util, what, amount, percent):
    return (f"NEAR MISS: {U} {util} missed {what} by {amount} ({percent} of the clock period); "
            f"no errors, DRC or antenna failures")


@pytest.mark.parametrize("period,setup,hold,per_second,expected", [
    (2.2, -0.004, None, 1e9, _miss(70, "setup", "0.004 ns", "0.2%")),
    (300, -0.9, None, 1e12, _miss(70, "setup", "0.900 ps", "0.3%")),
    (2.2, -0.022, None, 1e9, _miss(70, "setup", "0.022 ns", "1.0%")),
    (2.2, -0.0221, None, 1e9, None),
    (2.2, 0.1, -0.004, 1e9, _miss(70, "hold", "0.004 ns", "0.2%")),
    (2.2, -0.004, -0.01, 1e9, _miss(70, "hold", "0.010 ns", "0.5%")),
], ids=["ns", "ps", "at the limit", "past the limit", "hold", "worst of both"])
def test_near_miss(tmp_path, fake_docker, monkeypatch, capsys, period, setup, hold, per_second, expected):
    _util_tries(tmp_path, monkeypatch, second=0.1)
    _timed(tmp_path, 2, 70, period, setup, hold, per_second)
    assert main(_argv(tmp_path / "work", "--execute")) == 0
    lines = capsys.readouterr().out.splitlines()
    best = next(i for i, x in enumerate(lines) if x.startswith("BEST: "))
    assert lines[best].startswith(f"BEST: {U} -> 55: ")
    assert _near("\n".join(lines)) == ([expected] if expected else [])
    if expected:
        assert lines[best + 1] == expected


@pytest.mark.parametrize("how", ["error", "drc", "antenna", "no sdc", "faster clock", "no hold", "no best"])
def test_no_near_miss(tmp_path, fake_docker, monkeypatch, capsys, how):
    _util_tries(tmp_path, monkeypatch, first=-1.0 if how == "no best" else 0.1, second=0.1, third=-1.0)
    _timed(tmp_path, 2, 70, 2.2, -0.004, clocks=(0.3,) if how == "faster clock" else ())
    source = tmp_path / "sources" / f"try2_{U}"
    logs = run_dirs(source, P, D, "base")[0]
    if how == "error":
        with open(logs / "6_report.log", "a") as f:
            f.write("[ERROR GUI-0001] failed\n")
    if how in ("drc", "antenna"):
        path = logs / "5_2_route.json"
        data = json.loads(path.read_text())
        key = "detailedroute__route__drc_errors" if how == "drc" else "detailedroute__antenna__violating__nets"
        path.write_text(json.dumps({**data, key: 1}))
    if how == "no sdc":
        shutil.rmtree(source / "results")
    if how == "no hold":
        for path in logs.glob("*.json"):
            data = json.loads(path.read_text())
            path.write_text(json.dumps({k: v for k, v in data.items() if not k.endswith("timing__hold__ws")}))
    main(_argv(tmp_path / "work", "--execute"))
    out = capsys.readouterr().out
    assert not _near(out) and ("BEST: " in out) == (how != "no best")


def test_near_miss_ignores_earlier_stages(tmp_path, fake_docker, monkeypatch, capsys):
    _util_tries(tmp_path, monkeypatch, second=0.1)
    _timed(tmp_path, 2, 70, 2.2, -0.004)
    path = run_dirs(tmp_path / "sources" / f"try2_{U}", P, D, "base")[0] / "4_1_cts.json"
    data = json.loads(path.read_text())
    path.write_text(json.dumps({**data, "cts__timing__setup__ws": -2.0}))
    main(_argv(tmp_path / "work", "--execute"))
    assert _near(capsys.readouterr().out) == [_miss(70, "setup", "0.004 ns", "0.2%")]


def test_near_miss_without_hold_paths(tmp_path, fake_docker, monkeypatch, capsys):
    _util_tries(tmp_path, monkeypatch, second=0.1)
    _timed(tmp_path, 2, 70, 2.2, -0.004)
    for path in run_dirs(tmp_path / "sources" / f"try2_{U}", P, D, "base")[0].glob("*.json"):
        data = json.loads(path.read_text())
        path.write_text(json.dumps({k: 1e39 if k.endswith("timing__hold__ws") else v for k, v in data.items()}))
    main(_argv(tmp_path / "work", "--execute"))
    assert _near(capsys.readouterr().out) == [_miss(70, "setup", "0.004 ns", "0.2%")]


_CLOCK = "create_clock -name a -period 2 [get_ports a]\n"
_GENERATED = "create_generated_clock -name g -source [get_ports a] "


@pytest.mark.parametrize("sdc,period", [
    (_CLOCK, 2),
    (_CLOCK + _GENERATED + "-divide_by 2 [get_pins r/Q]\n", 2),
    (_CLOCK + "# create_clock -period 1; create_clock -period 1\nif {1} {\n  set x 1\n}\n", 2),
    (_CLOCK + _GENERATED + "-multiply_by 2 [get_pins r/Q]\n", None),
    (_CLOCK + _GENERATED + "-mult 2 [get_pins r/Q]\n", None),
    (_CLOCK + _GENERATED + "-edges {1 2 3} [get_pins r/Q]\n", None),
    (_CLOCK + _GENERATED + "-divide_by 1 -edge_shift {0 0 0} [get_pins r/Q]\n", None),
    (_CLOCK + "create_clock -name b -period 3; create_clock -name c -period 1\n", None),
    (_CLOCK + "set x 1; create_clock -name b -period 1\n", None),
    (_CLOCK + "if {1} {create_clock -name b -period 1}\n", None),
    (_CLOCK + "if {0} {\n  create_clock -name b -period 1\n}\n", None),
    (_CLOCK + "if {1} {" + _GENERATED + "-divide_by 2 [get_pins r/Q]}\n", None),
])
def test_shortest_period(tmp_path, sdc, period):
    path = tmp_path / "6_final.sdc"
    path.write_text(sdc)
    assert ingest.shortest_period(ingest._read_sdc(path)) == period


@pytest.mark.parametrize("short,period", [(0, 2), (1, None)])
def test_shortest_period_of_cut_sdc(tmp_path, monkeypatch, short, period):
    path = tmp_path / "6_final.sdc"
    path.write_text(_CLOCK)
    monkeypatch.setattr(ingest, "_REPORT_LIMIT", len(_CLOCK) - short)
    assert ingest.shortest_period(ingest._read_sdc(path)) == period


@pytest.mark.parametrize("how", ["inconclusive", "timeout", "cannot start"])
def test_second_utilization_not_judged(tmp_path, fake_docker, monkeypatch, capsys, how):
    _util_tries(tmp_path, monkeypatch)
    extra = []
    if how == "inconclusive":
        shutil.rmtree(tmp_path / "sources" / f"try2_{U}" / "logs")
        (tmp_path / "sources" / f"try2_{U}" / "empty").write_text("")
    if how == "timeout":
        monkeypatch.setenv("FAKE_HANG", f"try2_{U}")
        extra = ["--timeout", "1"]
    if how == "cannot start":
        real = docker.run_container

        def refuse_second(work_dir, *args):
            if work_dir.name.startswith("try2"):
                raise OSError("no")
            return real(work_dir, *args)

        monkeypatch.setattr(docker, "run_container", refuse_second)
    assert main(_argv(tmp_path / "work", "--execute", *extra)) == 0
    assert ONLY_45 in capsys.readouterr().out.splitlines()
    assert not (tmp_path / "work" / f"try3_{U}").exists()


def _same_error_at_70(tmp_path):
    logs = run_dirs(tmp_path / "sources" / f"try2_{U}", P, D, "base")[0]
    with open(logs / "3_1_place_gp_skip_io.log", "a") as f:
        f.write("[ERROR FLW-0024] Place density exceeds 1.0\n")


@pytest.mark.parametrize("how,verdict", [("still fails", "VERDICT: ORIGINAL ERROR GONE"),
                                         ("same error", "VERDICT: NOT FIXED")])
def test_third_utilization_fixed(tmp_path, fake_docker, monkeypatch, capsys, how, verdict):
    _util_tries(tmp_path, monkeypatch, second=-1.0 if how == "still fails" else 0.1)
    if how == "same error":
        _same_error_at_70(tmp_path)
    assert main(_argv(tmp_path / "work", "--execute")) == 0
    out = capsys.readouterr().out
    assert len(_runs(fake_docker)) == 3 and verdict in out
    assert (tmp_path / "work" / f"try3_{U}" / "make.out").is_file()
    assert next(x for x in out.splitlines() if x.startswith("BEST: ")).startswith(
        f"BEST: {U} -> 55: the highest tried that is FIXED (")


@pytest.mark.parametrize("how", ["fails", "inconclusive", "timeout", "cannot start"])
def test_third_utilization_not_fixed(tmp_path, fake_docker, monkeypatch, capsys, how):
    _util_tries(tmp_path, monkeypatch, second=-1.0, third=-1.0 if how == "fails" else 0.1)
    extra = []
    if how == "inconclusive":
        shutil.rmtree(tmp_path / "sources" / f"try3_{U}" / "logs")
        (tmp_path / "sources" / f"try3_{U}" / "empty").write_text("")
    if how == "timeout":
        monkeypatch.setenv("FAKE_HANG", f"try3_{U}")
        extra = ["--timeout", "1"]
    if how == "cannot start":
        real = docker.run_container

        def refuse_third(work_dir, *args):
            if work_dir.name.startswith("try3"):
                raise OSError("no")
            return real(work_dir, *args)

        monkeypatch.setattr(docker, "run_container", refuse_third)
    assert main(_argv(tmp_path / "work", "--execute", *extra)) == 0
    assert ONLY_45 in capsys.readouterr().out.splitlines()


def test_design_config_checks_every_utilization(tmp_path, fake_docker, monkeypatch, capsys):
    design = _user_design(tmp_path)
    real, checked = designfiles.check, []

    def spy(user, platform, design_name, make_vars, variable):
        checked.append(make_vars[variable])
        return real(user, platform, design_name, make_vars, variable)

    monkeypatch.setattr(designfiles, "check", spy)
    assert main(_argv(tmp_path / "work", "--design-config", str(design / "config.mk"))) == 0
    assert checked == ["45", "70", "55"]


def test_first_utilization_not_fixed(tmp_path, fake_docker, monkeypatch, capsys):
    _util_tries(tmp_path, monkeypatch, first=-1.0)
    assert main(_argv(tmp_path / "work", "--execute")) == 1
    out = capsys.readouterr().out
    assert len(_runs(fake_docker)) == 1 and "BEST" not in out


def test_execute_not_fixed(tmp_path, fake_docker, monkeypatch, capsys):
    run = _prepared(tmp_path)
    with open(run_dirs(run, P, D, "base")[0] / "3_1_place_gp_skip_io.log", "a") as f:
        f.write("[ERROR FLW-0024] Place density exceeds 1.0\n")
    monkeypatch.setenv("FAKE_SRC", str(run))
    monkeypatch.setenv("FAKE_STATUS", "2")
    assert main(_argv(tmp_path / "work", "--execute")) == 1
    assert "VERDICT: NOT FIXED" in capsys.readouterr().out


def test_execute_without_logs_is_inconclusive(tmp_path, fake_docker, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_STATUS", "125")
    assert main(_argv(tmp_path / "work", "--execute")) == 3
    assert "make.out" in capsys.readouterr().out


def test_execute_timeout(tmp_path, fake_docker, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_MODE", "hang")
    assert main(_argv(tmp_path / "work", "--execute", "--timeout", "1")) == 3
    out = capsys.readouterr().out
    assert "MAKE: timed out" in out and "VERDICT: INCONCLUSIVE" in out


def test_execute_interrupted(tmp_path, fake_docker, monkeypatch, capsys):
    def interrupt(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(docker, "run_container", interrupt)
    assert main(_argv(tmp_path / "work", "--execute")) == 130
    assert "VERDICT" not in capsys.readouterr().out


def test_tag_and_user_vars_reach_make(tmp_path, capsys):
    flow = tmp_path / "flow"
    shutil.copytree(HIGH / "logs" / P / D / "base", flow / "logs" / P / D / "v2", copy_function=shutil.copyfile)
    assert main(_argv(tmp_path / "work", "--tag", "v2", "FOO=a b", flow=flow)) == 0
    out = capsys.readouterr().out
    assert "FLOW_VARIANT=v2" in out and "FOO=a b" in out


def test_clean_original(tmp_path, capsys):
    logs = run_dirs(tmp_path / "flow", P, D, "base")[0]
    logs.mkdir(parents=True)
    (logs / "6_report.json").write_text('{"finish__timing__setup__ws": 0.5}')
    (logs / "6_1_merge.log").write_text("Elapsed time: 0:01.00[h:]min:sec.\n")
    assert main(_argv(tmp_path / "work", "--execute", flow=tmp_path / "flow")) == 0
    assert "OK:" in capsys.readouterr().out
    assert not (tmp_path / "work").exists()


def test_no_known_fix(tmp_path, capsys):
    assert main(_argv(tmp_path / "work", flow=FIXTURES / "nangate45_gcd_util_75")) == 4
    out = capsys.readouterr().out
    assert "[ERROR DPL-0038]" in out and "NO KNOWN FIX APPLIES" in out


def test_cut_off_original(tmp_path, capsys):
    logs = run_dirs(tmp_path / "flow", P, D, "base")[0]
    logs.mkdir(parents=True)
    (logs / "3_3_place_gp.tmp.log").write_text("")
    assert main(_argv(tmp_path / "work", flow=tmp_path / "flow")) == 4
    out = capsys.readouterr().out
    assert out.startswith("nangate45/gcd/base: INCOMPLETE: 3_3_place_gp did not finish: ")
    assert out.endswith("NO KNOWN FIX APPLIES\n")


def test_unverified_original(tmp_path, capsys):
    logs = run_dirs(tmp_path / "flow", P, D, "base")[0]
    logs.mkdir(parents=True)
    (logs / "6_report.json").write_text("{}")
    assert main(_argv(tmp_path / "work", flow=tmp_path / "flow")) == 4
    assert capsys.readouterr().out == ("nangate45/gcd/base: NOT VERIFIED: no setup slack was measured at 6_report\n"
                                       "NO KNOWN FIX APPLIES\n")


def test_no_fix_from_evidence_after_a_cut_off(tmp_path, capsys):
    logs = run_dirs(tmp_path / "flow", P, D, "base")[0]
    shutil.copytree(HIGH / "logs" / P / D / "base", logs, copy_function=shutil.copyfile)
    (logs / "2_2_floorplan_macro.log").rename(logs / "2_2_floorplan_macro.tmp.log")
    assert main(_argv(tmp_path / "work", flow=tmp_path / "flow")) == 4
    out = capsys.readouterr().out
    assert out.startswith("nangate45/gcd/base: INCOMPLETE: 2_2_floorplan_macro ")
    assert "PROPOSED CHANGE" not in out and out.endswith("NO KNOWN FIX APPLIES\n")


@pytest.mark.parametrize("extra", [
    ["FLOW_VARIANT=x"], ["CORE_UTILIZATION=30"], ["WORK_HOME=/x"], ["novalue"],
    ["MAKEFLAGS=-n"], ["MFLAGS=-n"], ["MAKEFILES=/x"], ["SHELL=/bin/true"], ["--image=-x"],
    ["GNUMAKEFLAGS=-n"], ["MAKE=/bin/true"],
    ["--design", "../gcd"], ["--tag", "a b"], ["--tag", "absent"],
])
def test_bad_arguments(tmp_path, fake_docker, extra):
    assert main(_argv(tmp_path / "work", *extra)) == 2
    assert not (fake_docker / "calls").exists()


@pytest.mark.parametrize("timeout", ["0", "-1", "1.5"])
def test_bad_timeout(tmp_path, timeout):
    with pytest.raises(SystemExit) as e:
        main(_argv(tmp_path / "work", "--timeout", timeout))
    assert e.value.code == 2


def test_unsafe_work_dir(fake_docker):
    before = _snapshot(HIGH)
    assert main(_argv(HIGH / "logs" / "new", "--execute")) == 2
    assert not (HIGH / "logs" / "new").exists() and _snapshot(HIGH) == before


def test_dry_run_quotes_work_dir(tmp_path, capsys):
    work = tmp_path / "a b"
    assert main(_argv(work)) == 0
    assert f"COMMAND: mkdir -p '{work.resolve()}/try1_{U}' && docker run" in capsys.readouterr().out


def test_nonzero_status_with_complete_logs_is_inconclusive(tmp_path, fake_docker, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_SRC", str(_prepared(tmp_path, 0.1)))
    monkeypatch.setenv("FAKE_STATUS", "2")
    assert main(_argv(tmp_path / "work", "--execute")) == 3
    assert "make exited with status 2" in capsys.readouterr().out


@pytest.mark.parametrize("link", [
    f"logs/{P}/{D}/base", f"reports/{P}/{D}", f"results/{P}", "objects", f"results/{P}/{D}/base",
])
def test_work_dir_inside_symlink_target(tmp_path, fake_docker, capsys, link):
    flow, target = tmp_path / "flow", tmp_path / "elsewhere"
    shutil.copytree(HIGH / "logs", flow / "logs", copy_function=shutil.copyfile)
    if (flow / link).exists():
        (flow / link).rename(target)
    else:
        target.mkdir()
        (flow / link).parent.mkdir(parents=True, exist_ok=True)
    (flow / link).symlink_to(target)
    assert main(_argv(target / "new", "--execute", flow=flow)) == 2
    assert "overlaps the original run" in capsys.readouterr().err
    assert not (target / "new").exists()


def test_image_missing(tmp_path, fake_docker, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "noimage")
    assert main(_argv(tmp_path / "work", "--execute")) == 2
    assert not (tmp_path / "work").exists()
    assert not any(c.startswith("run") for c in (fake_docker / "calls").read_text().splitlines())


def test_docker_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert main(_argv(tmp_path / "work", "--execute")) == 2


def _user_design(tmp_path):
    design = tmp_path / "design"
    design.mkdir()
    (design / "gcd.v").write_text("")
    (design / "constraint.sdc").write_text("")
    (design / "config.mk").write_text(f"DESIGN_NAME = {D}\nPLATFORM = {P}\n"
                                      "VERILOG_FILES = $(DESIGN_DIR)/gcd.v\n"
                                      "SDC_FILE = $(DESIGN_DIR)/constraint.sdc\n"
                                      "PDN_TCL = $(PLATFORM_DIR)/pdn.tcl\n")
    return design.resolve()


def test_design_config_dry_run(tmp_path, fake_docker, capsys):
    design = _user_design(tmp_path)
    work = tmp_path / "work"
    assert main(_argv(work, "--design-config", str(design / "config.mk"))) == 0
    out = capsys.readouterr().out
    assert f"DESIGN CONFIG: {design / 'config.mk'}" in out
    assert f"MOUNTED READ-ONLY: {design} -> /OpenROAD-flow-scripts/flow/designs" in out
    assert f"MOUNTED READ-ONLY: {design} -> {design}" in out
    assert "FILES: 2 checked, 1 not checked (PDN_TCL)" in out and "FLOW_VARIANT=base" in out
    assert not work.exists() and not (fake_docker / "calls").exists()


def test_design_config_execute(tmp_path, fake_docker, monkeypatch, capsys):
    design = _user_design(tmp_path)
    monkeypatch.setenv("FAKE_SRC", str(_prepared(tmp_path, 0.1)))
    before = _snapshot(design)
    assert main(_argv(tmp_path / "work", "--execute", "--design-config", str(design / "config.mk"))) == 0
    assert "VERDICT: FIXED" in capsys.readouterr().out
    assert _snapshot(design) == before


def test_design_config_missing_file(tmp_path, fake_docker, capsys):
    design = _user_design(tmp_path)
    (design / "constraint.sdc").unlink()
    assert main(_argv(tmp_path / "work", "--execute", "--design-config", str(design / "config.mk"))) == 2
    assert f"SDC_FILE (config.mk:4): $(DESIGN_DIR)/constraint.sdc -> {design}/constraint.sdc: not found" \
        in capsys.readouterr().err
    assert not (fake_docker / "calls").exists() and not (tmp_path / "work").exists()


def test_design_config_work_dir_inside_design(tmp_path, fake_docker, capsys):
    design = _user_design(tmp_path)
    assert main(_argv(design / "work", "--design-config", str(design / "config.mk"))) == 2
    assert "overlaps design directory" in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--design-home", "--make-dir", "--mount-dir"])
def test_design_flags_need_config(tmp_path, fake_docker, capsys, flag):
    assert main(_argv(tmp_path / "work", flag, str(tmp_path))) == 2
    assert "need --design-config" in capsys.readouterr().err


def test_design_home_variable_refused(tmp_path, fake_docker, capsys):
    design = _user_design(tmp_path)
    assert main(_argv(tmp_path / "work", "--design-config", str(design / "config.mk"), "DESIGN_HOME=/x")) == 2
    assert "use --design-home" in capsys.readouterr().err


def test_design_config_override_of_change(tmp_path, fake_docker, capsys):
    design = _user_design(tmp_path)
    with open(design / "config.mk", "a") as f:
        f.write("override CORE_UTILIZATION = 90\n")
    assert main(_argv(tmp_path / "work", "--design-config", str(design / "config.mk"))) == 2
    assert "would not take effect" in capsys.readouterr().err


def test_design_config_check_crash(tmp_path, fake_docker, monkeypatch, capsys):
    design = _user_design(tmp_path)

    def crash(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(designfiles, "check", crash)
    assert main(_argv(tmp_path / "work", "--design-config", str(design / "config.mk"))) == 2
    assert "could not check the makefiles: RuntimeError: boom" in capsys.readouterr().err


AES = FIXTURES / "nangate45_aes_base"
B, C = "SKIP_INCREMENTAL_REPAIR", "REMOVE_ABC_BUFFERS"


def _aes(root, repair_at_grt=False, abc_removed=False, ws=None, drc=None):
    results = root / "results" / P / "aes" / "base"
    results.mkdir(parents=True)
    (results / "1_synth.sdc").write_text("create_clock\n")
    (results / "1_2_yosys.v").write_text("module aes; endmodule\n")
    (results / "6_final.sdc").write_text("create_clock\n")
    shutil.copytree(AES / "logs", root / "logs", copy_function=shutil.copyfile)
    shutil.copytree(AES / "reports", root / "reports", copy_function=shutil.copyfile)
    logs = run_dirs(root, P, "aes", "base")[0]
    if repair_at_grt:
        with open(logs / "5_1_grt.log", "a") as f:
            f.write("repair_timing -setup_margin 0 -verbose\n")
    if abc_removed:
        floorplan = logs / "2_1_floorplan.log"
        kept = [x for x in floorplan.read_text().splitlines() if not x.startswith("repair_timing")]
        floorplan.write_text("\n".join([*kept, "[INFO RSZ-0026] Removed 5 buffers.", ""]))
    if ws is not None:
        path = logs / "6_report.json"
        data = json.loads(path.read_text())
        data.update({k: ws for k in data if k.endswith("timing__setup__ws")})
        data.update({k: 0 for k in data if k.endswith("timing__setup__tns")})
        path.write_text(json.dumps(data))
    if drc is not None:
        path = logs / "5_2_route.json"
        data = json.loads(path.read_text())
        data["detailedroute__route__drc_errors"] = drc
        path.write_text(json.dumps(data))
    return root


def _two_tries(tmp_path, monkeypatch, first_ws, second_ws):
    original = _aes(tmp_path / "original", abc_removed=True)
    sources = tmp_path / "sources"
    _aes(sources / f"try1_{B}", repair_at_grt=True, abc_removed=True, ws=first_ws)
    _aes(sources / f"try2_{C}", ws=second_ws)
    monkeypatch.setenv("FAKE_SRC", str(sources))
    return original


def _timing_argv(work, flow, *extra):
    return ["fix", "--flow-dir", str(flow), "--platform", P, "--design", "aes", "--work-dir", str(work), *extra]


def _runs(state):
    return [c for c in (state / "calls").read_text().splitlines() if c.startswith("run")]


def test_timing_dry_run(tmp_path, fake_docker, capsys):
    work = tmp_path / "work"
    assert main(_timing_argv(work, AES)) == 0
    out = capsys.readouterr().out
    assert out.startswith("nangate45/aes/base: FIRST FAILURE 5_1_grt: ")
    assert f"TRY 1 of 1: {B} -> 0\n  (inferred) " in out and f"{B}=0" in out
    assert "The clock period and I/O delays are not changed." in out
    assert f"COMMAND: mkdir -p {work.resolve()}/try1_{B} && docker run" in out
    assert "Up to 1 run, one after another, at most 1800 seconds each" in out
    assert out.endswith("DRY RUN: nothing was run; add --execute to run it\n")
    assert not work.exists() and not (fake_docker / "calls").exists()


def test_timing_two_tries_in_order(tmp_path, fake_docker, monkeypatch, capsys):
    original = _two_tries(tmp_path, monkeypatch, -0.015, -0.005)
    before = _snapshot(original)
    work = tmp_path / "work"
    assert main(_timing_argv(work, original, "--execute")) == 1
    out = capsys.readouterr().out
    assert out.index(f"TRY 1 of 2: {B} -> 0") < out.index(f"TRY 2 of 2: {C} -> 0")
    assert "observed 2_1_floorplan.log:" in out and out.count("VERDICT: IMPROVED, STILL FAILS") == 2
    assert out.splitlines()[-1].startswith(f"BEST: {C} -> 0: IMPROVED")
    assert len(_runs(fake_docker)) == 2 and len(set(_runs(fake_docker))) == 2
    assert (work / f"try1_{B}" / "make.out").is_file() and (work / f"try2_{C}" / "make.out").is_file()
    assert _snapshot(original) == before


def test_timing_stops_after_fixed(tmp_path, fake_docker, monkeypatch, capsys):
    original = _two_tries(tmp_path, monkeypatch, 0.01, 0.01)
    assert main(_timing_argv(tmp_path / "work", original, "--execute")) == 0
    out = capsys.readouterr().out
    assert f"BEST: {B} -> 0: FIXED" in out and len(_runs(fake_docker)) == 1
    assert not (tmp_path / "work" / f"try2_{C}").exists()


def test_timing_first_times_out(tmp_path, fake_docker, monkeypatch, capsys):
    original = _two_tries(tmp_path, monkeypatch, 0.01, 0.01)
    monkeypatch.setenv("FAKE_HANG", f"try1_{B}")
    assert main(_timing_argv(tmp_path / "work", original, "--execute", "--timeout", "1")) == 0
    out = capsys.readouterr().out
    assert "VERDICT: INCONCLUSIVE: the re-run timed out" in out and f"BEST: {C} -> 0: FIXED" in out


def test_timing_both_inconclusive(tmp_path, fake_docker, monkeypatch, capsys):
    original = _two_tries(tmp_path, monkeypatch, 0.01, 0.01)
    monkeypatch.setenv("FAKE_STATUS", "2")
    assert main(_timing_argv(tmp_path / "work", original, "--execute")) == 3
    assert capsys.readouterr().out.endswith("BEST: none of the changes clearly helped\n")


def test_timing_interrupted(tmp_path, fake_docker, monkeypatch, capsys):
    original = _two_tries(tmp_path, monkeypatch, 0.01, 0.01)
    calls = []

    def interrupt(*args):
        calls.append(args)
        raise KeyboardInterrupt

    monkeypatch.setattr(docker, "run_container", interrupt)
    assert main(_timing_argv(tmp_path / "work", original, "--execute")) == 130
    assert len(calls) == 1 and "BEST" not in capsys.readouterr().out


def _aes_design(tmp_path):
    design = _user_design(tmp_path)
    config = design / "config.mk"
    config.write_text(config.read_text().replace(f"DESIGN_NAME = {D}", "DESIGN_NAME = aes"))
    return config


def test_timing_design_config(tmp_path, fake_docker, monkeypatch, capsys):
    original = _two_tries(tmp_path, monkeypatch, -0.015, 0.01)
    config = _aes_design(tmp_path)
    assert main(_timing_argv(tmp_path / "work", original, "--execute", "--design-config", str(config))) == 0
    out = capsys.readouterr().out
    assert out.count("DESIGN CONFIG: ") == 1 and f"BEST: {C} -> 0: FIXED" in out


@pytest.mark.parametrize("blocked,kept", [(B, C), (C, B)])
def test_timing_design_config_override_skips_one_change(tmp_path, fake_docker, monkeypatch, capsys, blocked, kept):
    original = _aes(tmp_path / "original", abc_removed=True)
    _aes(tmp_path / "source", repair_at_grt=kept == B, abc_removed=kept == B, ws=0.01)
    monkeypatch.setenv("FAKE_SRC", str(tmp_path / "source"))
    config = _aes_design(tmp_path)
    with open(config, "a") as f:
        f.write(f"override {blocked} = 1\n")
    assert main(_timing_argv(tmp_path / "work", original, "--execute", "--design-config", str(config))) == 0
    out = capsys.readouterr().out
    assert f"NOTE: skipping {blocked} -> 0: " in out and "would not take effect" in out
    assert f"TRY 1 of 1: {kept} -> 0" in out and len(_runs(fake_docker)) == 1
    assert (tmp_path / "work" / f"try1_{kept}" / "make.out").is_file()


def test_timing_design_config_override_of_every_change(tmp_path, fake_docker, capsys):
    original = _aes(tmp_path / "original", abc_removed=True)
    config = _aes_design(tmp_path)
    with open(config, "a") as f:
        f.write(f"override {B} = 1\noverride {C} = 1\n")
    assert main(_timing_argv(tmp_path / "work", original, "--execute", "--design-config", str(config))) == 2
    assert capsys.readouterr().err.count("would not take effect") == 2
    assert not (fake_docker / "calls").exists() and not (tmp_path / "work").exists()


def test_timing_variables_passed_by_user_are_kept(tmp_path, capsys):
    original = _aes(tmp_path / "original", abc_removed=True)
    assert main(_timing_argv(tmp_path / "work", original, f"{B}=1", f"{C}=1")) == 0
    commands = [x for x in capsys.readouterr().out.splitlines() if x.startswith("COMMAND: ")]
    assert f"{B}=0" in commands[0] and f"{C}=1" in commands[0] and f"{B}=1" not in commands[0]
    assert f"{C}=0" in commands[1] and f"{B}=1" in commands[1] and f"{C}=1" not in commands[1]


@pytest.mark.parametrize("name,runs", [("1_synth.sdc", 1), ("1_2_yosys.v", 1), ("6_final.sdc", 2)])
def test_timing_stops_when_synthesis_differs(tmp_path, fake_docker, monkeypatch, capsys, name, runs):
    original = _two_tries(tmp_path, monkeypatch, 0.01, 0.01)
    (original / "results" / P / "aes" / "base" / name).write_text("other\n")
    assert main(_timing_argv(tmp_path / "work", original, "--execute")) == 3
    out = capsys.readouterr().out
    assert len(_runs(fake_docker)) == runs and f"{name} differs" in out
    assert ("so it is not run" in out) == (runs == 1)
    assert ("VAR=value\n  " in out) == (name == "6_final.sdc")


def test_timing_without_a_candidate(tmp_path, capsys):
    assert main(_argv(tmp_path / "work", flow=FIXTURES / "nangate45_gcd_base")) == 4
    first, *reached, last = capsys.readouterr().out.splitlines()
    assert (first, last) == ("nangate45/gcd/base: FIRST FAILURE 4_1_cts", "NO KNOWN FIX APPLIES")
    assert reached[0] == ("CLOCK PERIOD REACHED by this run: 0.493 for core_clock, 0.46 asked "
                          "(setup only, from fmax at 6_report)")
    assert len(reached) == 7 and "needs about 0.501" in reached[1]
    assert reached[3].startswith("SUGGESTED CLOCK PERIOD: (inferred) about 0.502 ns for core_clock, ")
    assert reached[4].endswith("constraint.sdc  (1_2_yosys.log:196); fix does not edit it")
    assert reached[5].startswith("  That file is inside the image: ")
    assert reached[6] == "  (inferred) A new run at that period can still miss slightly"


def test_timing_without_synth_results(tmp_path, fake_docker, capsys):
    flow = tmp_path / "flow"
    for part in ("logs", "reports"):
        shutil.copytree(AES / part, flow / part, copy_function=shutil.copyfile)
    note = "NOTE: the original run has no readable 1_synth.sdc or 1_2_yosys.v or 6_final.sdc in "
    assert main(_timing_argv(tmp_path / "work", flow)) == 0
    out = capsys.readouterr().out
    assert note in out and "TRY 1 of 1" in out
    assert main(_timing_argv(tmp_path / "work", flow, "--execute")) == 4
    assert note in capsys.readouterr().out
    assert not (fake_docker / "calls").exists() and not (tmp_path / "work").exists()


@pytest.mark.parametrize("first_ws,status", [(-0.015, 1), (0.01, 0)])
def test_timing_second_run_cannot_start(tmp_path, fake_docker, monkeypatch, capsys, first_ws, status):
    original = _two_tries(tmp_path, monkeypatch, first_ws, 0.01)
    real = docker.run_container

    def second_fails(work_dir, *args):
        if work_dir.name.startswith("try2"):
            raise OSError("no space")
        return real(work_dir, *args)

    monkeypatch.setattr(docker, "run_container", second_fails)
    assert main(_timing_argv(tmp_path / "work", original, "--execute")) == status
    captured = capsys.readouterr()
    assert f"BEST: {B} -> 0: " in captured.out
    assert ("no space" in captured.err) == (status == 1)


def test_timing_first_run_cannot_start(tmp_path, fake_docker, monkeypatch, capsys):
    original = _two_tries(tmp_path, monkeypatch, 0.01, 0.01)

    def fails(*args):
        raise OSError("no space")

    monkeypatch.setattr(docker, "run_container", fails)
    assert main(_timing_argv(tmp_path / "work", original, "--execute")) == 2
    assert "BEST" not in capsys.readouterr().out


@pytest.mark.parametrize("ws,headline", [(0.01, "TIMING MET, BUT WORSE ELSEWHERE"),
                                         (-0.005, "SETUP BETTER, BUT WORSE ELSEWHERE")])
def test_timing_best_names_drawbacks(tmp_path, fake_docker, monkeypatch, capsys, ws, headline):
    original = _aes(tmp_path / "original")
    _aes(tmp_path / "source", repair_at_grt=True, ws=ws, drc=3)
    monkeypatch.setenv("FAKE_SRC", str(tmp_path / "source"))
    assert main(_timing_argv(tmp_path / "work", original, "--execute")) == 1
    last = capsys.readouterr().out.splitlines()[-1]
    assert last.startswith(f"BEST: no change without a drawback; {B} -> 0: {headline}: routed DRC 0 -> 3")


A = "ABC_AREA"


def _gcd(root, speed=False, abc_removed=False, netlist="module gcd; endmodule\n", ws=None):
    results = root / "results" / P / D / "base"
    results.mkdir(parents=True)
    (results / "1_synth.sdc").write_text("create_clock\n")
    (results / "1_2_yosys.v").write_text(netlist)
    (results / "6_final.sdc").write_text("create_clock\n")
    shutil.copytree(FIXTURES / "nangate45_gcd_base" / "logs", root / "logs", copy_function=shutil.copyfile)
    logs = run_dirs(root, P, D, "base")[0]
    if speed:
        log = logs / "1_2_yosys.log"
        log.write_text(log.read_text().replace("Using ABC area script.", "Using ABC speed script."))
    if abc_removed:
        floorplan = logs / "2_1_floorplan.log"
        kept = [x for x in floorplan.read_text().splitlines() if not x.startswith("repair_timing")]
        floorplan.write_text("\n".join([*kept, "[INFO RSZ-0026] Removed 5 buffers.", ""]))
    if ws is not None:
        path = logs / "6_report.json"
        data = json.loads(path.read_text())
        data.update({k: ws for k in data if k.endswith("timing__setup__ws")})
        data.update({k: 0 for k in data if k.endswith("timing__setup__tns")})
        path.write_text(json.dumps(data))
    return root


def _abc_tries(tmp_path, monkeypatch):
    original = _gcd(tmp_path / "original", speed=True, abc_removed=True)
    sources = tmp_path / "sources"
    _gcd(sources / "control", speed=True, abc_removed=True)
    _gcd(sources / f"try1_{C}", speed=True, ws=-0.020)
    _gcd(sources / f"try2_{A}", netlist="module gcd; wire a; endmodule\n", ws=0.01)
    monkeypatch.setenv("FAKE_SRC", str(sources))
    return original


def test_area_script_dry_run(tmp_path, capsys):
    argv = ["fix", "--flow-dir", str(FIXTURES / "nangate45_ibex_tight_clock"), "--platform", P, "--design", "ibex",
            "--work-dir", str(tmp_path / "work")]
    assert main(argv) == 0
    out = capsys.readouterr().out
    assert f"TRY 1 of 1: {A} -> 1\n  observed 1_2_yosys.log:" in out and f"{A}=1" in out


def _work_dirs(out):
    return [Path(x.removeprefix("WORK DIR: ")).name for x in out.splitlines() if x.startswith("WORK DIR: ")]


def test_area_script_runs_after_a_control(tmp_path, fake_docker, monkeypatch, capsys):
    original = _abc_tries(tmp_path, monkeypatch)
    assert main(_argv(tmp_path / "work", "--execute", flow=original)) == 0
    out = capsys.readouterr().out
    assert out.index(f"TRY 1 of 2: {C} -> 0") < out.index("CONTROL for TRY 2: ") < out.index(f"TRY 2 of 2: {A} -> 1")
    assert "Up to 3 runs (1 of them a control run), one after another, at most 1800 seconds each" in out
    assert _work_dirs(out) == [f"try1_{C}", "control", f"try2_{A}"] and len(_runs(fake_docker)) == 3
    assert "  a control run without the change reproduced the original" in out
    assert out.splitlines()[-1].startswith(f"BEST: {A} -> 1: FIXED")


def test_no_control_after_fixed(tmp_path, fake_docker, monkeypatch, capsys):
    original = _abc_tries(tmp_path, monkeypatch)
    shutil.rmtree(tmp_path / "sources" / f"try1_{C}")
    _gcd(tmp_path / "sources" / f"try1_{C}", speed=True, ws=0.01)
    assert main(_argv(tmp_path / "work", "--execute", flow=original)) == 0
    assert _work_dirs(capsys.readouterr().out) == [f"try1_{C}"]


def test_no_control_for_strict_changes(tmp_path, fake_docker, monkeypatch, capsys):
    original = _two_tries(tmp_path, monkeypatch, -0.015, -0.005)
    main(_timing_argv(tmp_path / "work", original, "--execute"))
    out = capsys.readouterr().out
    assert "CONTROL" not in out and "control run" not in out and "Up to 2 runs, one after another" in out


def _fail_control(tmp_path, monkeypatch, how):
    if how == "mismatch":
        (tmp_path / "sources" / "control" / "results" / P / D / "base" / "1_2_yosys.v").write_text("other\n")
        return []
    if how == "timeout":
        monkeypatch.setenv("FAKE_HANG", "control")
        return ["--timeout", "1"]
    real = docker.run_container
    error = KeyboardInterrupt if how == "interrupt" else OSError("no space")

    def fail_control(work_dir, *args):
        if work_dir.name == "control":
            raise error
        return real(work_dir, *args)

    monkeypatch.setattr(docker, "run_container", fail_control)
    return []


NO_BEST = "no BEST: the control run did not reproduce the original"


@pytest.mark.parametrize("how,headline", [("mismatch", "did not reproduce the original run"),
                                          ("timeout", "the control run timed out")])
def test_failed_control_stops_the_change(tmp_path, fake_docker, monkeypatch, capsys, how, headline):
    original = _abc_tries(tmp_path, monkeypatch)
    extra = _fail_control(tmp_path, monkeypatch, how)
    assert main(_argv(tmp_path / "work", "--execute", *extra, flow=original)) == 1
    out = capsys.readouterr().out
    assert _work_dirs(out) == [f"try1_{C}", "control"] and headline in out
    assert out.splitlines()[-1] == NO_BEST and not [x for x in out.splitlines() if x.startswith("BEST")]


def test_failed_control_alone_is_inconclusive(tmp_path, fake_docker, monkeypatch, capsys):
    original = _gcd(tmp_path / "original", speed=True)
    _gcd(tmp_path / "source", speed=True, netlist="module other; endmodule\n")
    monkeypatch.setenv("FAKE_SRC", str(tmp_path / "source"))
    assert main(_argv(tmp_path / "work", "--execute", flow=original)) == 3
    out = capsys.readouterr().out
    assert _work_dirs(out) == ["control"] and out.splitlines()[-1] == NO_BEST


def test_control_interrupted(tmp_path, fake_docker, monkeypatch, capsys):
    original = _abc_tries(tmp_path, monkeypatch)
    _fail_control(tmp_path, monkeypatch, "interrupt")
    assert main(_argv(tmp_path / "work", "--execute", flow=original)) == 130
    assert "BEST" not in capsys.readouterr().out


def test_control_cannot_start(tmp_path, fake_docker, monkeypatch, capsys):
    original = _abc_tries(tmp_path, monkeypatch)
    _fail_control(tmp_path, monkeypatch, "start")
    assert main(_argv(tmp_path / "work", "--execute", flow=original)) == 1
    captured = capsys.readouterr()
    assert "no space" in captured.err and captured.out.splitlines()[-1].startswith("BEST: ")
    assert not (tmp_path / "work" / f"try2_{A}").exists()


def test_mismatch_in_first_try_stops_area_script(tmp_path, fake_docker, monkeypatch, capsys):
    original = _abc_tries(tmp_path, monkeypatch)
    (tmp_path / "sources" / f"try1_{C}" / "results" / P / D / "base" / "1_synth.sdc").write_text("other\n")
    assert main(_argv(tmp_path / "work", "--execute", flow=original)) == 3
    out = capsys.readouterr().out
    assert len(_runs(fake_docker)) == 1
    assert "NOTE: the next change could not be compared either, so it is not run" in out


def test_override_skips_only_area_script(tmp_path, capsys):
    original = _gcd(tmp_path / "original", speed=True, abc_removed=True)
    config = _user_design(tmp_path) / "config.mk"
    with open(config, "a") as f:
        f.write(f"override {A} = 0\n")
    assert main(_argv(tmp_path / "work", "--design-config", str(config), flow=original)) == 0
    out = capsys.readouterr().out
    assert f"NOTE: skipping {A} -> 1: " in out and f"TRY 1 of 1: {C} -> 0" in out


def test_user_area_setting_is_kept_in_the_other_try(tmp_path, capsys):
    original = _gcd(tmp_path / "original", speed=True, abc_removed=True)
    assert main(_argv(tmp_path / "work", f"{A}=0", flow=original)) == 0
    commands = [x for x in capsys.readouterr().out.splitlines() if x.startswith("COMMAND: ")]
    assert f"{A}=0" in commands[0] and f"{A}=0" in commands[1] and f"{A}=1" not in commands[1]
    assert f"{A}=1" in commands[2] and f"{A}=0" not in commands[2]


def _edit_during(monkeypatch, run_name, edit):
    real = docker.run_container

    def edit_after(work_dir, *args):
        outcome = real(work_dir, *args)
        if work_dir.name == run_name:
            edit()
        return outcome

    monkeypatch.setattr(docker, "run_container", edit_after)


def _unreadable(design):
    os.mkfifo(design / "pipe")


@pytest.mark.parametrize("edit,named", [
    (lambda d: (d / "gcd.v").write_text("module other; endmodule\n"), "changed while fix was running: {}/gcd.v"),
    (lambda d: (d / "new.vh").write_text(""), "changed while fix was running: {}/new.vh"),
    (lambda d: (d / "constraint.sdc").unlink(), "changed while fix was running: {}/constraint.sdc"),
    (lambda d: (d / "link").symlink_to("/etc"), "changed while fix was running: {}/link"),
    (_unreadable, "could not be read to check that they stayed unchanged: {}/pipe"),
], ids=["edited", "added", "removed", "symlink", "unreadable"])
def test_design_files_changed_during_fix(tmp_path, fake_docker, monkeypatch, capsys, edit, named):
    original, design = _abc_tries(tmp_path, monkeypatch), _user_design(tmp_path)
    _edit_during(monkeypatch, "control", lambda: edit(design))
    work = tmp_path / "work"
    assert main(_argv(work, "--execute", "--design-config", str(design / "config.mk"), flow=original)) == 1
    out = capsys.readouterr().out
    assert f"VERDICT: INCONCLUSIVE: design files {named.format(design)}" in out
    assert "FIXED:" not in out and out.splitlines()[-1] == "no BEST: the design files were not shown to stay unchanged"
    runs = json.loads((work / "fix_result.json").read_text())["runs"]
    assert [r.get("inputs_changed") for r in runs] == [None, None, True]
    page = tmp_path / "page.html"
    assert main(["report", "--flow-dir", str(original), "--platform", P, "--design", D, "--fix-dir", str(work),
                 "-o", str(page)]) == 0
    text = page.read_text()
    assert "INCONCLUSIVE: design files changed while fix was running, or could not be checked" in text
    assert "no BEST: the design files were not shown to stay unchanged" in text
    assert "VERDICT: FIXED" not in text and "Nothing further to try" not in text


def test_unchanged_design_files_keep_the_verdict(tmp_path, fake_docker, monkeypatch, capsys):
    original, design = _abc_tries(tmp_path, monkeypatch), _user_design(tmp_path)
    assert main(_argv(tmp_path / "work", "--execute", "--design-config", str(design / "config.mk"),
                      flow=original)) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith(f"BEST: {A} -> 1: FIXED")
    assert "inputs_changed" not in (tmp_path / "work" / "fix_result.json").read_text()


CONGESTED = FIXTURES / "nangate45_gcd_congestion"
SCRIPT = CONGESTED / "fastroute.tcl"
F = "FASTROUTE_TCL"


def _sourcing(root, path, fixture=CONGESTED, ws=None):
    shutil.copytree(fixture / "logs", root / "logs", copy_function=shutil.copyfile)
    logs = run_dirs(root, P, D, "base")[0]
    floorplan = logs / "2_1_floorplan.log"
    kept = [x for x in floorplan.read_text().splitlines() if not x.endswith("fastroute.tcl")]
    floorplan.write_text("\n".join([*kept, f"source {path}", ""]))
    if ws is not None:
        report = logs / "6_report.json"
        data = json.loads(report.read_text())
        data.update({k: ws for k in data if k.endswith("timing__setup__ws")})
        report.write_text(json.dumps(data))
    return root


def _script_tries(tmp_path, monkeypatch, first=None, second=None):
    """first and second are setup slacks of a routed re-run; None: it hits GRT-0116 again."""
    sources = tmp_path / "sources"
    for n, (value, ws) in enumerate((("0.2", first), ("0.1", second)), 1):
        _sourcing(sources / f"try{n}_{F}", f"/work/fastroute_{value}.tcl",
                  CONGESTED if ws is None else FIXTURES / "nangate45_gcd_base", ws)
    monkeypatch.setenv("FAKE_SRC", str(sources))
    monkeypatch.setenv("FAKE_SCRIPT", str(SCRIPT))


def test_script_dry_run(tmp_path, fake_docker, capsys):
    work = tmp_path / "work"
    assert main(_argv(work, flow=CONGESTED)) == 0
    out = capsys.readouterr().out
    assert "FIRST FAILURE 5_1_grt [ERROR GRT-0116]\nSCRIPT: /sdc/fastroute.tcl\n" in out
    assert "observed 2_1_floorplan.log:" in out and "observed 5_1_grt.log:263:" in out
    assert f"TRY 1 of 2: routing adjustment in {F} 0.95 -> 0.2\n" in out
    assert f"TRY 2 of 2: routing adjustment in {F} 0.95 -> 0.1, only if TRY 1 still overflows\n" in out
    assert f"{F}=/work/fastroute_0.2.tcl" in out and f"{work.resolve()}/try2_{F}" in out
    assert "made only with --execute" in out and "has not been checked yet" in out
    assert "--timeout is 7200" in out
    assert out.endswith("DRY RUN: nothing was run; add --execute to run it\n")
    assert not work.exists() and not (fake_docker / "calls").exists()


@pytest.mark.parametrize("timeout", ["1800", "60"])
def test_script_dry_run_explicit_timeout(tmp_path, fake_docker, capsys, timeout):
    assert main(_argv(tmp_path / "work", "--timeout", timeout, flow=CONGESTED)) == 0
    assert f"--timeout is {timeout}\n" in capsys.readouterr().out


@pytest.mark.parametrize("flow,extra,expected", [(CONGESTED, [], 7200), (CONGESTED, ["--timeout", "1800"], 1800),
                                                 (HIGH, [], 1800)],
                         ids=["routing default", "routing explicit", "other fix"])
def test_timeout_of_each_run(tmp_path, fake_docker, monkeypatch, flow, extra, expected):
    _script_tries(tmp_path, monkeypatch, first=0.1)
    seen = []
    run_container = docker.run_container

    def spy(work_dir, cmd, name, timeout):
        seen.append(timeout)
        return run_container(work_dir, cmd, name, timeout)

    monkeypatch.setattr(docker, "run_container", spy)
    main(_argv(tmp_path / "work", "--execute", *extra, flow=flow))
    assert seen == [expected]


def test_help_names_both_timeouts(capsys):
    with pytest.raises(SystemExit):
        main(["fix", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "default: 1800; 7200 for the GRT-0116 routing adjustment" in out


def test_script_second_try_after_same_error(tmp_path, fake_docker, monkeypatch, capsys):
    _script_tries(tmp_path, monkeypatch, second=0.1)
    before = _snapshot(CONGESTED)
    work = tmp_path / "work"
    assert main(_argv(work, "--execute", flow=CONGESTED)) == 0
    out = capsys.readouterr().out
    assert out.index("VERDICT: NOT FIXED: GRT-0116 is still logged") < out.index("VERDICT: FIXED: GRT-0116 is gone")
    assert (work / f"try1_{F}" / "fastroute_0.2.tcl").read_text() == SCRIPT.read_text().replace(" 0.95\n", " 0.2\n")
    assert (work / f"try2_{F}" / "fastroute_0.1.tcl").read_text() == SCRIPT.read_text().replace(" 0.95\n", " 0.1\n")
    assert len(_runs(fake_docker)) == 3
    assert _snapshot(CONGESTED) == before


def test_script_second_try_after_allowed_overflow(tmp_path, fake_docker, monkeypatch, capsys):
    _script_tries(tmp_path, monkeypatch, first=0.1, second=0.1)
    with open(run_dirs(tmp_path / "sources" / f"try1_{F}", P, D, "base")[0] / "5_1_grt.log", "a") as f:
        f.write("[WARNING GRT-0115] Global routing finished with overflow.\n")
    assert main(_argv(tmp_path / "work", "--execute", flow=CONGESTED)) == 0
    out = capsys.readouterr().out
    assert out.index("VERDICT: NOT FIXED: the congestion was not cleared") < out.index("VERDICT: FIXED: ")
    assert out.count("VERDICT: FIXED") == 1


def test_script_no_second_try_after_another_verdict(tmp_path, fake_docker, monkeypatch, capsys):
    _script_tries(tmp_path, monkeypatch, first=-0.5)
    work = tmp_path / "work"
    assert main(_argv(work, "--execute", flow=CONGESTED)) == 1
    assert "A DIFFERENT FAILURE REMAINS: setup timing" in capsys.readouterr().out
    assert not (work / f"try2_{F}").exists()


def test_script_no_second_try_after_timeout(tmp_path, fake_docker, monkeypatch, capsys):
    _script_tries(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_HANG", f"try1_{F}")
    work = tmp_path / "work"
    assert main(_argv(work, "--execute", "--timeout", "1", flow=CONGESTED)) == 3
    assert "VERDICT: INCONCLUSIVE: the re-run timed out" in capsys.readouterr().out
    assert not (work / f"try2_{F}").exists()


@pytest.mark.parametrize("content,message", [
    (None, "could not read /sdc/fastroute.tcl"),
    (b"set_global_routing_layer_adjustment metal2 [exec id]\n", "contains '['"),
    (b"set_global_routing_layer_adjustment metal2 0.5\n", "not the one the run used"),
    (b"#" * 70000, "is larger than"),
    (b"\xff\n", "is not UTF-8 text"),
], ids=["unreadable", "command substitution", "other value", "too large", "not text"])
def test_script_refused(tmp_path, fake_docker, monkeypatch, capsys, content, message):
    if content is not None:
        (tmp_path / "script.tcl").write_bytes(content)
        monkeypatch.setenv("FAKE_SCRIPT", str(tmp_path / "script.tcl"))
    work = tmp_path / "work"
    assert main(_argv(work, "--execute", flow=CONGESTED)) == 4
    assert message in capsys.readouterr().err
    assert not work.exists()


def test_script_variable_cannot_be_passed(tmp_path, capsys):
    assert main(_argv(tmp_path / "work", f"{F}=/x.tcl", flow=CONGESTED)) == 2
    assert "do not pass it" in capsys.readouterr().err


def _page(tmp_path, flow, work, design=D):
    page = tmp_path / "page.html"
    assert main(["report", "--flow-dir", str(flow), "--platform", P, "--design", design, "--fix-dir", str(work),
                 "-o", str(page)]) == 0
    return html.unescape(page.read_text())


def _record_of(work):
    data = json.loads((work / "fix_result.json").read_text())
    return data["planned"], data["finished"], [r["dir"] for r in data["runs"]]


@pytest.mark.parametrize("value", ["0", "-1", "1.5", "x"])
def test_bad_max_tries(tmp_path, capsys, value):
    with pytest.raises(SystemExit) as e:
        main(_argv(tmp_path / "work", "--max-tries", value))
    assert e.value.code == 2
    assert f"must be a positive whole number: {value!r}" in capsys.readouterr().err


@pytest.mark.parametrize("limit,left_out", [(1, f"{U}=70, {U}=55"), (2, f"{U}=55"), (3, None), (9, None)])
def test_max_tries_utilization_dry_run(tmp_path, fake_docker, capsys, limit, left_out):
    assert main(_argv(tmp_path / "work", "--max-tries", str(limit))) == 0
    out = capsys.readouterr().out
    assert out.count("COMMAND: ") == min(limit, 3)
    notes = [x for x in out.splitlines() if x.startswith("NOTE: --max-tries")]
    assert notes == ([f"NOTE: --max-tries {limit} leaves out {left_out}"] if left_out else [])
    assert not (fake_docker / "calls").exists()


def test_max_tries_checks_only_what_runs(tmp_path, fake_docker, monkeypatch):
    design = _user_design(tmp_path)
    real, checked = designfiles.check, []

    def spy(user, platform, design_name, make_vars, variable):
        checked.append(make_vars[variable])
        return real(user, platform, design_name, make_vars, variable)

    monkeypatch.setattr(designfiles, "check", spy)
    assert main(_argv(tmp_path / "work", "--max-tries", "1", "--design-config", str(design / "config.mk"))) == 0
    assert checked == ["45"]


@pytest.mark.parametrize("limit,second,best,untried", [
    (1, 0.1, ONLY_45, 70),
    (2, -1.0, ONLY_45, 55),
    (2, 0.1, f"BEST: {U} -> 70: the highest tried that is FIXED", None),
], ids=["one", "second fails", "second fixed"])
def test_max_tries_utilization(tmp_path, fake_docker, monkeypatch, capsys, limit, second, best, untried):
    _util_tries(tmp_path, monkeypatch, second=second)
    work = tmp_path / "work"
    assert main(_argv(work, "--execute", "--max-tries", str(limit))) == 0
    out = capsys.readouterr().out
    assert len(_runs(fake_docker)) == limit
    assert next(x for x in out.splitlines() if x.startswith("BEST: ")).startswith(best)
    assert _record_of(work) == (limit, True, [f"try{n}_{U}" for n in range(1, limit + 1)])
    text = _page(tmp_path, HIGH, work)
    assert best in text and "did not finish: " not in text
    assert (f"{U}={untried} was not judged" in text) == bool(untried)
    assert ("Nothing further to try" in text) == (untried is None)


def test_max_tries_timing(tmp_path, fake_docker, monkeypatch, capsys):
    original = _two_tries(tmp_path, monkeypatch, -0.015, 0.01)
    work = tmp_path / "work"
    assert main(_timing_argv(work, original, "--execute", "--max-tries", "1")) == 1
    out = capsys.readouterr().out
    assert f"TRY 1 of 1: {B} -> 0" in out and f"NOTE: --max-tries 1 leaves out {C}=0\n" in out
    assert "TRY 2" not in out and len(_runs(fake_docker)) == 1
    assert out.splitlines()[-1].startswith(f"BEST: {B} -> 0: IMPROVED")
    assert _record_of(work) == (1, True, [f"try1_{B}"])
    text = _page(tmp_path, original, work, "aes")
    assert f"Try {C} -> 0." in text and f"BEST: {B} -> 0: IMPROVED" in text
    assert "Nothing further to try" not in text


@pytest.mark.parametrize("limit,dirs", [(1, [f"try1_{C}"]), (2, [f"try1_{C}", "control", f"try2_{A}"])])
def test_max_tries_does_not_count_the_control(tmp_path, fake_docker, monkeypatch, capsys, limit, dirs):
    original = _abc_tries(tmp_path, monkeypatch)
    main(_argv(tmp_path / "work", "--execute", "--max-tries", str(limit), flow=original))
    out = capsys.readouterr().out
    assert _work_dirs(out) == dirs and ("CONTROL" in out) == (limit == 2)


def test_max_tries_one_keeps_the_control_of_the_only_try(tmp_path, fake_docker, monkeypatch, capsys):
    original = _gcd(tmp_path / "original", speed=True)
    _gcd(tmp_path / "sources" / "control", speed=True)
    _gcd(tmp_path / "sources" / f"try1_{A}", netlist="module gcd; wire a; endmodule\n", ws=0.01)
    monkeypatch.setenv("FAKE_SRC", str(tmp_path / "sources"))
    assert main(_argv(tmp_path / "work", "--execute", "--max-tries", "1", flow=original)) == 0
    assert _work_dirs(capsys.readouterr().out) == ["control", f"try1_{A}"]


def test_max_tries_script(tmp_path, fake_docker, monkeypatch, capsys):
    _script_tries(tmp_path, monkeypatch, second=0.1)
    work = tmp_path / "work"
    assert main(_argv(work, "--execute", "--max-tries", "1", flow=CONGESTED)) == 1
    out = capsys.readouterr().out
    assert f"TRY 1 of 1: routing adjustment in {F} 0.95 -> 0.2\n" in out and "TRY 2" not in out
    assert f"NOTE: --max-tries 1 leaves out adjustment 0.1 in a copy of the routing script, passed as {F}\n" in out
    assert _record_of(work) == (1, True, [f"try1_{F}"]) and not (work / f"try2_{F}").exists()
    text = _page(tmp_path, CONGESTED, work)
    assert f"Try routing adjustment in {F} 0.95 -> 0.1." in text and "Nothing further to try" not in text


def test_no_near_miss_when_final_hold_is_lost(tmp_path, fake_docker, monkeypatch, capsys):
    _util_tries(tmp_path, monkeypatch, second=0.1)
    _timed(tmp_path, 2, 70, 2.2, -0.004, 0.1)
    path = run_dirs(tmp_path / "sources" / f"try2_{U}", P, D, "base")[0] / "6_report.json"
    data = json.loads(path.read_text())
    path.write_text(json.dumps({k: 1e39 if k.endswith("timing__hold__ws") else v for k, v in data.items()}))
    main(_argv(tmp_path / "work", "--execute"))
    assert not _near(capsys.readouterr().out)


AES_SDC = """set clk_period 0.82
create_clock -name clk -period $clk_period [get_ports clk]
set_input_delay [expr $clk_period * 0.2] -clock clk [all_inputs -no_clocks]
"""
SDC_PATH = "/OpenROAD-flow-scripts/flow//designs/nangate45/aes/constraint.sdc"


def _at_period(root, period, ws, sdc_path=None, **flags):
    """An aes run whose clock, fmax and SDCs agree; sdc_path is set for a run made from the copy."""
    _aes(root, **flags)
    logs = run_dirs(root, P, "aes", "base")[0]
    report = logs / "6_report.json"
    data = json.loads(report.read_text())
    data.update({k: ws for k in data if k.endswith("timing__setup__ws")})
    data.update({k: 0 for k in data if k.endswith("timing__setup__tns")})
    data.update({k: 1e9 / (period - ws) for k in data if "timing__fmax" in k})
    report.write_text(json.dumps(data))
    finish = run_dirs(root, P, "aes", "base")[1] / "6_finish.rpt"
    finish.write_text(finish.read_text().replace("-0.02   slack", f"{ws:.2f}   slack"))
    sdc = (f"create_clock -name clk -period {period:.4f} [get_ports {{clk}}]\n"
           f"set_input_delay {period * 0.2:.4f} -clock clk [get_ports {{a}}]\n")
    for name in ("1_synth.sdc", "6_final.sdc"):
        (root / "results" / P / "aes" / "base" / name).write_text(sdc)
    if sdc_path:
        for log in logs.glob("*.log"):
            text = log.read_text().replace("clock period to 0.82", f"clock period to {period}")
            log.write_text(text.replace(SDC_PATH, sdc_path))
    return root


def _slower(tmp_path, monkeypatch, ws=0.001, second=-0.005, sdc=AES_SDC):
    original = _at_period(tmp_path / "original", 0.82, -0.021, abc_removed=True)
    sources = tmp_path / "sources"
    _at_period(sources / f"try1_{B}", 0.82, -0.015, repair_at_grt=True, abc_removed=True)
    _at_period(sources / f"try2_{C}", 0.82, second)
    period_run = period.target(ingest.ingest(P, "aes", "base", *run_dirs(sources / f"try2_{C}", P, "aes", "base")))
    new = f"{period_run:.3f}" if period_run else "0.900"
    _at_period(sources / "slower_clock", float(new), ws, sdc_path=sdcperiod.CONTAINER_PATH)
    script = tmp_path / "constraint.sdc"
    script.write_text(sdc)
    monkeypatch.setenv("FAKE_SCRIPT", str(script))
    monkeypatch.setenv("FAKE_SRC", str(sources))
    return original, new


def _confirm(tmp_path, original, *extra):
    return main(_timing_argv(tmp_path / "work", original, "--execute", "--confirm-period", *extra))


def test_without_the_flag_no_slower_clock_is_run(tmp_path, fake_docker, monkeypatch, capsys):
    original, _ = _slower(tmp_path, monkeypatch)
    assert main(_timing_argv(tmp_path / "work", original, "--execute")) == 1
    out = capsys.readouterr().out
    assert "SUGGESTED CLOCK PERIOD" in out and "SLOWER CLOCK" not in out
    assert "The clock period and I/O delays are not changed." in out
    assert len(_runs(fake_docker)) == 2 and not (tmp_path / "work" / "slower_clock").exists()
    assert "slower_clock" not in (tmp_path / "work" / "fix_result.json").read_text()


def test_slower_clock_dry_run(tmp_path, fake_docker, capsys):
    work = tmp_path / "work"
    assert main(_timing_argv(work, AES, "--confirm-period")) == 0
    out = capsys.readouterr().out
    assert "The tries do not change the clock period and I/O delays." in out
    assert f"SLOWER CLOCK, only if every try is judged" in out and f"in {work.resolve()}/slower_clock" in out
    assert "Up to 2 runs, one after another" in out
    assert not work.exists() and not (fake_docker / "calls").exists()


def test_slower_clock_met(tmp_path, fake_docker, monkeypatch, capsys):
    original, new = _slower(tmp_path, monkeypatch)
    before = _snapshot(original)
    work = tmp_path / "work"
    assert _confirm(tmp_path, original) == 1
    out = capsys.readouterr().out
    assert f"SLOWER CLOCK: {new} ns for clk, 0.82 asked, keeping {C}=0\n  SDC copied from {SDC_PATH}\n" in out
    assert (f"VERDICT: MEETS A SLOWER CLOCK, NOT THE ONE ASKED: setup timing is met at {new} ns, "
            f"0.82 asked (WS 0.001)") in out
    assert f"  clock period: 0.82 -> {new}\n" in out and "  I/O delays changed with the period\n" in out
    assert "FIXED" not in out and out.index("BEST: ") < out.index("SLOWER CLOCK: ")
    command = out.split("COMMAND: ")[-1].splitlines()[0]
    assert f"suggested_period.sdc:{sdcperiod.CONTAINER_PATH}:ro" in command and f"{C}=0" in command
    assert (work / "suggested_period.sdc").read_text() == AES_SDC.replace("0.82", new)
    assert _snapshot(original) == before
    assert len(_runs(fake_docker)) == 4  # two tries, reading the SDC and the slower clock
    entry = json.loads((work / "fix_result.json").read_text())["slower_clock"]
    assert (entry["period"], entry["variable"], entry["value"]) == (new, C, "0")


def test_slower_clock_missed(tmp_path, fake_docker, monkeypatch, capsys):
    original, new = _slower(tmp_path, monkeypatch, ws=-0.033)
    assert _confirm(tmp_path, original) == 1
    out = capsys.readouterr().out
    assert f"VERDICT: STILL MISSES SETUP AT A SLOWER CLOCK: WS -0.033 at {new} ns, 0.82 asked" in out
    assert "FIXED" not in out


def test_slower_clock_timed_out(tmp_path, fake_docker, monkeypatch, capsys):
    original, _ = _slower(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_HANG", "slower_clock")
    assert _confirm(tmp_path, original, "--timeout", "2") == 1
    assert "VERDICT: INCONCLUSIVE: the slower-clock run timed out" in capsys.readouterr().out


@pytest.mark.parametrize("error,code", [(KeyboardInterrupt, 130), (OSError("no space"), 1)])
def test_slower_clock_run_stopped(tmp_path, fake_docker, monkeypatch, capsys, error, code):
    original, _ = _slower(tmp_path, monkeypatch)
    real = docker.run_container

    def stop(work_dir, *args):
        if work_dir.name == "slower_clock":
            raise error
        return real(work_dir, *args)

    monkeypatch.setattr(docker, "run_container", stop)
    assert _confirm(tmp_path, original) == code
    assert "BEST: " in capsys.readouterr().out
    data = json.loads((tmp_path / "work" / "fix_result.json").read_text())
    assert len(data["runs"]) == 2 and "slower_clock" not in data


@pytest.mark.parametrize("kwargs,reason,calls", [
    (dict(sdc="source other.sdc\n"), "the SDC has 0 create_clock commands, not one", 3),
    (dict(second=0.01), "a try already meets setup timing", 2),
])
def test_slower_clock_not_run(tmp_path, fake_docker, monkeypatch, capsys, kwargs, reason, calls):
    original, _ = _slower(tmp_path, monkeypatch, **kwargs)
    _confirm(tmp_path, original)
    out = capsys.readouterr().out
    assert out.count("SLOWER CLOCK not run: ") == 1 and f"SLOWER CLOCK not run: {reason}\n" in out
    assert len(_runs(fake_docker)) == calls
    assert not (tmp_path / "work" / "slower_clock").exists()


def test_slower_clock_with_an_overridden_sdc_file(tmp_path, fake_docker, monkeypatch, capsys):
    original, _ = _slower(tmp_path, monkeypatch)
    config = _aes_design(tmp_path)
    with open(config, "a") as f:
        f.write("override SDC_FILE = $(DESIGN_DIR)/constraint.sdc\n")
    assert _confirm(tmp_path, original, "--design-config", str(config)) == 1
    out = capsys.readouterr().out
    assert out.count("SLOWER CLOCK not run: ") == 1 and "SLOWER CLOCK, only if" not in out
    assert "Up to 2 runs" in out and len(_runs(fake_docker)) == 2


def test_slower_clock_prints_the_warnings_of_the_sdc_copy(tmp_path, fake_docker, capsys):
    config = _aes_design(tmp_path)
    with open(config, "a") as f:
        f.write("ifndef FOO\noverride SDC_FILE = $(DESIGN_DIR)/constraint.sdc\nendif\n")
    assert main(_timing_argv(tmp_path / "work", AES, "--confirm-period", "--design-config", str(config))) == 0
    warnings = [line for line in capsys.readouterr().out.splitlines() if line.startswith("WARNING: ")]
    assert any("override SDC_FILE may replace the value" in line for line in warnings)
    assert len(warnings) == len(set(warnings))


def test_slower_clock_with_design_files_changed_before_it(tmp_path, fake_docker, monkeypatch, capsys):
    original, _ = _slower(tmp_path, monkeypatch)
    config = _aes_design(tmp_path)
    _edit_during(monkeypatch, f"try2_{C}", lambda: (config.parent / "gcd.v").write_text("changed\n"))
    assert _confirm(tmp_path, original, "--design-config", str(config)) == 1
    out = capsys.readouterr().out
    assert f"SLOWER CLOCK not run: design files changed while fix was running: {config.parent}/gcd.v\n" in out
    assert len(_runs(fake_docker)) == 2
    assert not (tmp_path / "work" / "slower_clock").exists()


def test_slower_clock_replaces_the_user_sdc_file(tmp_path, fake_docker, monkeypatch, capsys):
    original, _ = _slower(tmp_path, monkeypatch)
    _confirm(tmp_path, original, "SDC_FILE=/mine.sdc")
    command = capsys.readouterr().out.split("COMMAND: ")[-1].splitlines()[0]
    assert f"SDC_FILE={sdcperiod.CONTAINER_PATH}" in command and "/mine.sdc" not in command


def test_slower_clock_is_not_counted_by_max_tries(tmp_path, fake_docker, monkeypatch, capsys):
    original, _ = _slower(tmp_path, monkeypatch)
    _confirm(tmp_path, original, "--max-tries", "1")
    out = capsys.readouterr().out
    assert "Up to 2 runs" in out and _work_dirs(out) == [f"try1_{B}", "slower_clock"]


def test_slower_clock_with_changed_design_files(tmp_path, fake_docker, monkeypatch, capsys):
    original, _ = _slower(tmp_path, monkeypatch)
    config = _aes_design(tmp_path)
    _edit_during(monkeypatch, "slower_clock", lambda: (config.parent / "gcd.v").write_text("changed\n"))
    assert _confirm(tmp_path, original, "--design-config", str(config)) == 1
    out = capsys.readouterr().out
    assert "VERDICT: INCONCLUSIVE: design files changed while fix was running" in out
    assert out.count("VERDICT: IMPROVED") == 2 and f"BEST: {C} -> 0: IMPROVED" in out
    assert json.loads((tmp_path / "work" / "fix_result.json").read_text())["slower_clock"]["inputs_changed"]


def test_confirm_period_note_without_a_timing_try(tmp_path, capsys):
    assert main(_argv(tmp_path / "work", "--confirm-period")) == 0
    assert "NOTE: --confirm-period needs a setup timing try, so no slower clock is run" in capsys.readouterr().out
