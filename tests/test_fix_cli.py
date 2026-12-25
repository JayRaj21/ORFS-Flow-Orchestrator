import hashlib
import json
import shutil
from pathlib import Path

import pytest
from fakedocker import fake_docker  # noqa: F401

from flow_orchestrator import designfiles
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


def _prepared(tmp_path, slack=None):
    run = tmp_path / "prepared"
    shutil.copytree(FIXTURES / "nangate45_gcd_base" / "logs", run / "logs")
    logs = run_dirs(run, P, D, "base")[0]
    floorplan = logs / "2_1_floorplan.log"
    floorplan.write_text(floorplan.read_text().replace("utilization: 55.00%", "utilization: 45.00%"))
    if slack is not None:
        path = logs / "6_report.json"
        data = json.loads(path.read_text())
        data.update({k: slack for k in data if k.endswith("timing__setup__ws")})
        path.write_text(json.dumps(data))
    return run


def test_dry_run(tmp_path, fake_docker, capsys):
    work = tmp_path / "work"
    assert main(_argv(work)) == 0
    out = capsys.readouterr().out
    assert "nangate45/gcd/base: FIRST FAILURE 3_1_place_gp_skip_io [ERROR FLW-0024]" in out
    assert "PROPOSED CHANGE: CORE_UTILIZATION 95 -> 45" in out
    assert "observed 2_1_floorplan.log:15:" in out and "(inferred)" in out
    assert "not known from its logs" in out
    assert f"COMMAND: mkdir -p {work.resolve()} && docker run --rm --name flow-orch-" in out
    assert "CORE_UTILIZATION=45" in out
    assert out.endswith("DRY RUN: nothing was run; add --execute to run it\n")
    assert not work.exists()
    assert not (fake_docker / "calls").exists()


@pytest.mark.parametrize("slack,code,verdict", [
    (None, 1, "VERDICT: ORIGINAL FAILURE GONE, BUT THE RUN STILL FAILS: setup timing"),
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
    assert (work / "make.out").is_file() and (work / "run.status").is_file()
    assert _snapshot(HIGH) == before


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
    shutil.copytree(HIGH / "logs" / P / D / "base", flow / "logs" / P / D / "v2")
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
    shutil.copytree(HIGH / "logs" / P / D / "base", logs)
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
    assert f"COMMAND: mkdir -p '{work.resolve()}' && docker run" in capsys.readouterr().out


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
    shutil.copytree(HIGH / "logs", flow / "logs")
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
    shutil.copytree(AES / "logs", root / "logs")
    shutil.copytree(AES / "reports", root / "reports")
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
    assert capsys.readouterr().out == ("nangate45/gcd/base: FIRST FAILURE 4_1_cts\nNO KNOWN FIX APPLIES\n")


def test_timing_without_synth_results(tmp_path, fake_docker, capsys):
    note = "NOTE: the original run has no readable 1_synth.sdc or 1_2_yosys.v or 6_final.sdc in "
    assert main(_timing_argv(tmp_path / "work", AES)) == 0
    out = capsys.readouterr().out
    assert note in out and "TRY 1 of 1" in out
    assert main(_timing_argv(tmp_path / "work", AES, "--execute")) == 4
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
