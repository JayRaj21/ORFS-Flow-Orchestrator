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
