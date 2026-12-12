import importlib.util
import json
import re
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "make_fixture", Path(__file__).parent.parent / "scripts" / "make_fixture.py")
mf = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(mf)

P, D, T = "nangate45", "gcd", "base"


def _workdir(tmp_path):
    wd = tmp_path / "work"
    logs = wd / "logs" / P / D / T
    logs.mkdir(parents=True)
    (logs / "1_2_yosys.log").write_text("ok\n")
    (logs / "4_1_cts.json").write_text('{"a": 1}')
    (logs / "4_1_cts.tmp.log").write_text("tmp")
    rep = wd / "reports" / P / D / T
    (rep / "sub").mkdir(parents=True)
    (rep / "synth_stat.txt").write_text("stat")
    (rep / "sub" / "x.rpt").write_text("rpt")
    (rep / "final.webp").write_bytes(b"img")
    (rep / "a.odb").write_bytes(b"odb")
    (wd / "results" / P / D / T).mkdir(parents=True)
    (wd / "results" / P / D / T / "1_synth.odb").write_bytes(b"odb")
    (wd / "objects" / P / D / T).mkdir(parents=True)
    (wd / "objects" / P / D / T / "o.txt").write_text("o")
    (wd / "make.out").write_text("out")
    (wd / "run.status").write_text("exit=0 seconds=12\n")
    return wd


def test_package_file_sets(tmp_path):
    wd = _workdir(tmp_path)
    got = mf.package(wd, P, D, T, tmp_path / "fx", 2048)
    base = f"{P}/{D}/{T}"
    assert got == sorted([
        f"logs/{base}/1_2_yosys.log", f"logs/{base}/4_1_cts.json",
        f"reports/{base}/synth_stat.txt", f"reports/{base}/sub/x.rpt"])
    assert not (tmp_path / "fx.tmp").exists()


def test_second_design_rejected(tmp_path):
    wd = _workdir(tmp_path)
    (wd / "logs" / P / "jpeg" / T).mkdir(parents=True)
    with pytest.raises(mf.FixtureError):
        mf.package(wd, P, D, T, tmp_path / "fx", 2048)


def test_other_run_reference_rejected(tmp_path):
    wd = _workdir(tmp_path)
    (wd / "logs" / P / D / T / "1_2_yosys.log").write_text("/work/results/asap7/jpeg/base/x\n")
    with pytest.raises(mf.FixtureError):
        mf.package(wd, P, D, T, tmp_path / "fx", 2048)


def test_host_path_rejected(tmp_path):
    wd = _workdir(tmp_path)
    (wd / "logs" / P / D / T / "1_2_yosys.log").write_text(f"at {wd.resolve()}/x\n")
    with pytest.raises(mf.FixtureError):
        mf.package(wd, P, D, T, tmp_path / "fx", 2048)
    assert not (tmp_path / "fx").exists()


def test_budget_rejected(tmp_path):
    wd = _workdir(tmp_path)
    (wd / "logs" / P / D / T / "big.log").write_text("x" * 2048)
    with pytest.raises(mf.FixtureError, match="big.log"):
        mf.package(wd, P, D, T, tmp_path / "fx", 1)


def test_manifest_keys(tmp_path, monkeypatch):
    wd = _workdir(tmp_path)
    monkeypatch.setattr(mf, "image_id", lambda image: None)
    rc = mf.main(["--platform", P, "--design", D, "--scenario", "base",
                  "--from-workdir", str(wd), "--fixtures-dir", str(tmp_path / "fxs")])
    assert rc == 0
    m = json.loads((tmp_path / "fxs" / f"{P}_{D}_base" / "MANIFEST.json").read_text())
    assert set(m) == {"schema", "platform", "design", "tag", "scenario", "mode", "orfs_image",
                      "orfs_image_id", "make_vars", "make_exit_status", "wall_clock_seconds",
                      "total_bytes", "file_count"}
    assert m["make_exit_status"] == 0 and m["wall_clock_seconds"] == 12
    assert m["mode"] == "from-workdir" and m["file_count"] == 4


def test_incomplete_workdir_refused(tmp_path):
    wd = _workdir(tmp_path)
    (wd / "run.status").unlink()
    argv = ["--platform", P, "--design", D, "--scenario", "s",
            "--from-workdir", str(wd), "--fixtures-dir", str(tmp_path / "fxs")]
    assert mf.main(argv) == 2


def test_docker_command(tmp_path):
    vars_ = mf.parse_make_vars(["CORE_UTILIZATION=80", "FLOW_VARIANT=v 1"])
    cmd = mf.docker_command(tmp_path, P, D, vars_, "img:1", 1000, 1001)
    assert f"{tmp_path}:/work" in cmd
    assert cmd[cmd.index("-u") + 1] == "1000:1001"
    assert cmd[-3:-1] == ["bash", "-c"]
    assert cmd[-1].endswith("CORE_UTILIZATION=80 'FLOW_VARIANT=v 1'")
    assert mf.tag_of(vars_) == "v 1"


@pytest.mark.parametrize("bad", ["DESIGN_CONFIG=x", "WORK_HOME=/x", "lower=1", "NOEQUALS"])
def test_parse_make_vars_rejects(bad):
    with pytest.raises(ValueError):
        mf.parse_make_vars([bad])


def test_parse_make_vars_order():
    assert list(mf.parse_make_vars(["B=1", "A=2"])) == ["B", "A"]


def test_run_status_roundtrip(tmp_path):
    assert mf.read_run_status(tmp_path) == (None, None)
    (tmp_path / "run.status").write_text("exit=2 seconds=7\n")
    assert mf.read_run_status(tmp_path) == (2, 7)


def test_run_status_negative_exit(tmp_path):
    (tmp_path / "run.status").write_text("exit=-9 seconds=3\n")
    assert mf.read_run_status(tmp_path) == (-9, 3)


def test_symlinked_report_file_rejected(tmp_path):
    wd = _workdir(tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("secret")
    (wd / "reports" / P / D / T / "leak.txt").symlink_to(secret)
    with pytest.raises(mf.FixtureError, match="leak.txt"):
        mf.package(wd, P, D, T, tmp_path / "fx", 2048)
    assert not (tmp_path / "fx").exists()


def test_symlinked_log_rejected(tmp_path):
    wd = _workdir(tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("secret")
    (wd / "logs" / P / D / T / "9_x.log").symlink_to(secret)
    with pytest.raises(mf.FixtureError, match="9_x.log"):
        mf.package(wd, P, D, T, tmp_path / "fx", 2048)


def test_symlinked_report_dir_rejected(tmp_path):
    wd = _workdir(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.rpt").write_text("x")
    (wd / "reports" / P / D / T / "linkdir").symlink_to(outside, target_is_directory=True)
    with pytest.raises(mf.FixtureError, match="linkdir"):
        mf.package(wd, P, D, T, tmp_path / "fx", 2048)


def _argv(wd, tmp_path, *extra):
    return ["--platform", P, "--design", D, "--scenario", "base", "--from-workdir", str(wd),
            "--fixtures-dir", str(tmp_path / "fxs"), *extra]


def test_force_preserves_expected_json(tmp_path, capsys):
    wd = _workdir(tmp_path)
    assert mf.main(_argv(wd, tmp_path)) == 0
    fx = tmp_path / "fxs" / f"{P}_{D}_base"
    (fx / "expected.json").write_text('{"first_failure": null}')
    assert mf.main(_argv(wd, tmp_path, "--force")) == 0
    assert (fx / "expected.json").read_text() == '{"first_failure": null}'
    assert (fx / "MANIFEST.json").is_file()
    assert "preserved" in capsys.readouterr().out


def test_container_paths_not_host_leaks(tmp_path, monkeypatch):
    wd = _workdir(tmp_path)
    monkeypatch.setattr(mf.Path, "home", classmethod(lambda cls: cls("/")))
    (wd / "logs" / P / D / T / "1_2_yosys.log").write_text(
        "/work/logs/nangate45/gcd/base/x /OpenROAD-flow-scripts/flow\n")
    mf.package(wd, P, D, T, tmp_path / "fx", 2048)
    monkeypatch.setattr(mf.Path, "home", classmethod(lambda cls: cls("/work")))
    mf.package(wd, P, D, T, tmp_path / "fx2", 2048)


@pytest.mark.parametrize("text", ["at /home/bob/ORFS/x", "at /Users/amy/ORFS/x"])
def test_generic_home_path_rejected(tmp_path, text):
    wd = _workdir(tmp_path)
    (wd / "reports" / P / D / T / "synth_stat.txt").write_text(text)
    with pytest.raises(mf.FixtureError, match="host path"):
        mf.package(wd, P, D, T, tmp_path / "fx", 2048)


def test_from_workdir_manifest_image_null_and_no_inspect(tmp_path, monkeypatch):
    wd = _workdir(tmp_path)

    def boom(image):
        raise AssertionError("docker image inspect called")

    monkeypatch.setattr(mf, "image_id", boom)
    assert mf.main(_argv(wd, tmp_path)) == 0
    m = json.loads((tmp_path / "fxs" / f"{P}_{D}_base" / "MANIFEST.json").read_text())
    assert m["orfs_image"] is None and m["orfs_image_id"] is None
    assert mf.main(_argv(wd, tmp_path, "--force", "--image-id", "sha256:abc")) == 0
    m = json.loads((tmp_path / "fxs" / f"{P}_{D}_base" / "MANIFEST.json").read_text())
    assert m["orfs_image_id"] == "sha256:abc"


def test_manifest_written_before_rename(tmp_path):
    wd = _workdir(tmp_path)
    mf.package(wd, P, D, T, tmp_path / "fx", 2048, manifest={"schema": 1})
    m = json.loads((tmp_path / "fx" / "MANIFEST.json").read_text())
    assert m["file_count"] == 4 and m["schema"] == 1


def _outside(tmp_path):
    out = tmp_path / "outside"
    out.mkdir()
    (out / "secret.log").write_text("secret")
    return out


def _swap_for_link(path, target):
    import shutil
    shutil.rmtree(path)
    path.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("where", ["logs", "logs/P", "logs/P/D", "logs/P/D/T",
                                   "reports", "reports/P", "reports/P/D", "reports/P/D/T"])
def test_symlinked_ancestor_dirs_rejected(tmp_path, where):
    wd = _workdir(tmp_path)
    link = wd / where.replace("P", P).replace("D", D).replace("T", T)
    out = _outside(tmp_path)
    if where.startswith("logs"):
        (out / "secret.log").write_text("secret")
        import shutil
        shutil.copytree(link, out / "copy")
        target = out / "copy"
    else:
        target = out
    _swap_for_link(link, target)
    with pytest.raises(mf.FixtureError, match="symlink"):
        mf.package(wd, P, D, T, tmp_path / "fx", 2048)
    assert not (tmp_path / "fx").exists() and not (tmp_path / "fx.tmp").exists()


@pytest.mark.parametrize("text", [
    '{"HOME": "/home/bob"}', "HOME=/home/bob\n", "cwd /home/bob", "path /Users/amy",
    "/home/bob\tx", r'{"p": "\/home\/bob\/x"}'])
def test_bare_home_path_rejected(tmp_path, text):
    wd = _workdir(tmp_path)
    (wd / "reports" / P / D / T / "synth_stat.txt").write_text(text)
    with pytest.raises(mf.FixtureError, match="host path"):
        mf.package(wd, P, D, T, tmp_path / "fx", 2048)


def test_dry_run_from_workdir_writes_nothing(tmp_path, capsys):
    wd = _workdir(tmp_path)
    assert mf.main(_argv(wd, tmp_path)) == 0
    fx = tmp_path / "fxs" / f"{P}_{D}_base"
    (fx / "expected.json").write_text("{}")
    before = sorted(p.name for p in fx.rglob("*"))
    capsys.readouterr()
    assert mf.main(_argv(wd, tmp_path, "--force", "--dry-run")) == 0
    out = capsys.readouterr().out
    assert f"{P}_{D}_base" in out and "1_2_yosys.log" in out and "x.rpt" in out
    assert sorted(p.name for p in fx.rglob("*")) == before
    assert (fx / "expected.json").read_text() == "{}"
    assert not (tmp_path / "fxs" / f"{P}_{D}_base.tmp").exists()


def test_force_rename_failure_keeps_old_fixture(tmp_path, monkeypatch):
    wd = _workdir(tmp_path)
    dest = tmp_path / "fx"
    mf.package(wd, P, D, T, dest, 2048)
    (dest / "expected.json").write_text('{"first_failure": null}')
    real = mf.Path.rename
    calls = []

    def flaky(self, target):
        if self.name == "fx.tmp" and not calls:
            calls.append(1)
            raise OSError("boom")
        return real(self, target)

    monkeypatch.setattr(mf.Path, "rename", flaky)
    with pytest.raises(OSError, match="boom"):
        mf.package(wd, P, D, T, dest, 2048)
    assert (dest / "expected.json").read_text() == '{"first_failure": null}'
    assert not (tmp_path / "fx.tmp").exists() and not (tmp_path / "fx.old").exists()


@pytest.mark.parametrize("text", ["exit=0 seconds=12abc", "exit=1 seconds=3.7",
                                  "garbage exit=0 seconds=1 more", "exit=0 seconds=1 exit=0 seconds=2"])
def test_run_status_strict(tmp_path, text):
    (tmp_path / "run.status").write_text(text + "\n")
    with pytest.raises(mf.FixtureError):
        mf.read_run_status(tmp_path)


def test_run_status_non_utf8(tmp_path):
    (tmp_path / "run.status").write_bytes(b"exit=0 seconds=1\xff\n")
    with pytest.raises(mf.FixtureError):
        mf.read_run_status(tmp_path)


def test_run_status_crlf_and_spaces(tmp_path):
    (tmp_path / "run.status").write_bytes(b"  exit=-9   seconds=3 \r\n")
    assert mf.read_run_status(tmp_path) == (-9, 3)


def test_stale_tmp_dir_removed_and_symlink_refused(tmp_path):
    wd = _workdir(tmp_path)
    stale = tmp_path / "fx.tmp"
    stale.mkdir()
    (stale / "junk").write_text("x")
    mf.package(wd, P, D, T, tmp_path / "fx", 2048)
    assert not stale.exists()
    out = _outside(tmp_path)
    stale.symlink_to(out, target_is_directory=True)
    with pytest.raises(mf.FixtureError, match="symlink"):
        mf.package(wd, P, D, T, tmp_path / "fx", 2048)
    assert (out / "secret.log").is_file()


def test_missing_docker_exits_2(tmp_path, monkeypatch, capsys):
    def nodocker(workdir, cmd):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(mf, "run_flow", nodocker)
    rc = mf.main(["--platform", P, "--design", D, "--scenario", "s",
                  "--work-root", str(tmp_path / "w"), "--fixtures-dir", str(tmp_path / "fxs")])
    assert rc == 2
    assert "error:" in capsys.readouterr().err


def test_make_vars_host_path_refused(tmp_path, monkeypatch):
    wd = _workdir(tmp_path)
    monkeypatch.setattr(mf, "run_flow", lambda *a: pytest.fail("flow must not run"))
    assert mf.main(_argv(wd, tmp_path, "FOO=/home/bob/x")) == 2
    assert mf.main(_argv(wd, tmp_path, f"FOO={wd.resolve()}/x")) == 2
    assert mf.main(["--platform", P, "--design", D, "--scenario", "s",
                    "--work-root", str(tmp_path / "w"), "--fixtures-dir", str(tmp_path / "fxs"),
                    "FOO=/home/bob"]) == 2
    assert mf.main(_argv(wd, tmp_path, "FOO=/OpenROAD-flow-scripts/x")) == 0


def test_short_home_must_be_path_delimited(tmp_path, monkeypatch):
    wd = _workdir(tmp_path)
    monkeypatch.setattr(mf.Path, "home", classmethod(lambda cls: cls("/root")))
    rpt = wd / "reports" / P / D / T / "synth_stat.txt"
    rpt.write_text("clk/root_buf\n")
    mf.package(wd, P, D, T, tmp_path / "fx", 2048)
    rpt.write_text("cwd /root/x\n")
    with pytest.raises(mf.FixtureError, match="host path"):
        mf.package(wd, P, D, T, tmp_path / "fx2", 2048)
