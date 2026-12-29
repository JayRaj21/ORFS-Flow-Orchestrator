import os
import shutil
from pathlib import Path

import pytest

from flow_orchestrator import runtable
from flow_orchestrator.cli import main
from flow_orchestrator.ingest import find_runs

FIXTURES = Path(__file__).parent / "fixtures"


def make_run(flow_dir, fixture="nangate45_ibex_base", tag="base", design=None):
    source = next((FIXTURES / fixture / "logs").glob("*/*/base"))
    platform, name = source.parts[-3], source.parts[-2]
    for top in ("logs", "reports", "results"):
        path = FIXTURES / fixture / top / platform / name / "base"
        if path.is_dir():
            shutil.copytree(path, flow_dir / top / platform / (design or name) / tag)
    return flow_dir


def summary(capsys, *dirs):
    code = main(["summary", *map(str, dirs)])
    out, err = capsys.readouterr()
    return code, out.splitlines(), err


def table(out):
    header = next(i for i, line in enumerate(out) if line.startswith("run "))
    end = next(i for i, line in enumerate(out) if i > header and line.startswith(("Runs ", "OK runs", "KEY:")))
    return out[header + 1:end]


def labels(out):
    return [line.split()[0] for line in table(out)]


def test_agrees_with_diagnose(capsys):
    found, problems, listed = find_runs(FIXTURES)
    assert listed and not problems
    assert sorted(f.flow_dir.name for f in found) == sorted(p.name for p in FIXTURES.iterdir() if p.is_dir())
    for run in found:
        row, why = runtable.read(run, run.flow_dir.name)
        assert why is None
        code = main(["diagnose", "--flow-dir", str(run.flow_dir), "--platform", run.platform,
                     "--design", run.design, "--tag", run.tag])
        assert row.exit_code == code, run.flow_dir.name
    capsys.readouterr()


def test_discovery(tmp_path, capsys):
    make_run(tmp_path / "fixclk3" / "control")
    make_run(tmp_path / "fixclk3" / "try1")
    make_run(tmp_path / "two")
    make_run(tmp_path / "two", "nangate45_aes_base")
    make_run(tmp_path / "logs" / "swept")
    (tmp_path / "empty" / "logs" / "p" / "d" / "base").mkdir(parents=True)
    code, out, err = summary(capsys, tmp_path)
    assert (code, err) == (1, "")
    assert labels(out) == ["fixclk3/control", "fixclk3/try1", "logs/swept", "two", "two"]
    assert "design" in out[2] and "nangate45/aes/base" in out[6]


def test_dir_is_the_run_and_dirs_overlap(tmp_path, capsys):
    make_run(tmp_path / "clk3")
    assert labels(summary(capsys, tmp_path / "clk3")[1]) == ["."]
    out = summary(capsys, tmp_path, tmp_path / "clk3")[1]
    assert labels(out) == [str(tmp_path / "clk3")]
    assert out[1].startswith("nangate45/ibex/base, times in ")


def test_symlinks(tmp_path, capsys):
    root = tmp_path / "root"
    make_run(root / "a")
    (root / "loop").symlink_to(root)
    (root / "a" / "logs" / "nangate45" / "ibex" / "alias").symlink_to("base")
    code, out, err = summary(capsys, root)
    assert code == 0 and labels(out) == ["a"] and "nangate45/ibex/base" in out[1]
    assert "symlinked directories" in err and err.rstrip().endswith(": 1")
    real = make_run(tmp_path / "elsewhere", tag="real") / "logs" / "nangate45" / "ibex" / "real"
    linked = tmp_path / "linked" / "logs" / "nangate45" / "ibex"
    linked.mkdir(parents=True)
    (linked / "base").symlink_to(real)
    assert labels(summary(capsys, tmp_path / "linked")[1]) == ["."]


def test_one_unreadable_run(tmp_path, capsys, monkeypatch):
    make_run(tmp_path / "bad")
    make_run(tmp_path / "good", "nangate45_ibex_tight_clock")
    before = summary(capsys, tmp_path)[1]
    real = runtable.ingest

    def ingest(platform, design, tag, logs, reports):
        if "bad" in logs.parts:
            raise PermissionError("denied")
        return real(platform, design, tag, logs, reports)

    monkeypatch.setattr(runtable, "ingest", ingest)
    code, out, err = summary(capsys, tmp_path)
    assert code == 1 and "warning: bad nangate45/ibex/base: denied" in err
    assert out[0] == "2 runs: 1 failed, 1 not read"
    assert table(out)[0].endswith("not read: PermissionError")
    assert table(out)[1].split() == table(before)[1].split()
    shutil.rmtree(tmp_path / "good")
    assert summary(capsys, tmp_path)[0] == 3


def test_left_over_report(tmp_path, capsys):
    make_run(tmp_path / "whole")
    logs = make_run(tmp_path / "cut") / "logs" / "nangate45" / "ibex" / "base"
    for path in logs.iterdir():
        if path.name.startswith("6_"):
            os.utime(path, (1000, 1000))
        else:
            os.utime(path, (2000, 2000))
    code, out, _ = summary(capsys, tmp_path)
    cells = dict(zip(out[2].split(), table(out)[0].split()))
    assert cells["run"] == "cut" and cells["setup"] == cells["hold"] == cells["area"] == "-"
    assert table(out)[0].endswith("; has older files")
    assert any(line.startswith("Runs with files left from an earlier run: 1") for line in out)


@pytest.mark.parametrize("name", [b"a\nb", b"a\x1bb", b"a\xffb"])
def test_names_are_escaped(tmp_path, capsys, name):
    make_run(tmp_path / os.fsdecode(name))
    code, out, _ = summary(capsys, tmp_path)
    assert code == 0 and len(table(out)) == 1
    assert all(line.isprintable() for line in out)


def test_exit_codes_and_natural_order(tmp_path, capsys):
    make_run(tmp_path / "ok" / "clk10")
    make_run(tmp_path / "ok" / "clk2")
    code, out, _ = summary(capsys, tmp_path / "ok")
    assert code == 0 and labels(out) == ["clk2", "clk10"] and out[0] == "2 runs: 2 OK"
    make_run(tmp_path / "cut", "nangate45_gcd_killed_place")
    assert summary(capsys, tmp_path / "cut")[0] == 3
    make_run(tmp_path / "failed", "nangate45_gcd_util_75")
    assert summary(capsys, tmp_path)[0] == 1
    (tmp_path / "none").mkdir()
    code, out, err = summary(capsys, tmp_path / "none")
    assert (code, out) == (2, []) and "no runs found" in err
    code, out, err = summary(capsys, tmp_path, tmp_path / "missing")
    assert (code, out) == (2, []) and "no such directory" in err


@pytest.fixture
def chmod():
    if os.geteuid() == 0:
        pytest.skip("root ignores permissions")
    changed = []

    def change(path, mode):
        changed.append((path, path.stat().st_mode))
        path.chmod(mode)

    yield change
    for path, mode in reversed(changed):
        path.chmod(mode)


def raising(monkeypatch, method, below):
    """Path methods raise PermissionError before Python 3.14."""
    real = getattr(Path, method)

    def stat_call(path):
        if below == path or below in path.parents:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(Path, method, stat_call)


@pytest.mark.parametrize("kind", ["loop", "into_closed"])
def test_bad_entry_keeps_its_siblings(tmp_path, capsys, chmod, kind):
    root = tmp_path / "root"
    designs = make_run(root, "nangate45_gcd_util_75") / "logs" / "nangate45" / "gcd"
    if kind == "loop":
        (designs / "bad").symlink_to("bad")
    else:
        (tmp_path / "closed" / "tag").mkdir(parents=True)
        (designs / "bad").symlink_to(tmp_path / "closed" / "tag")
        chmod(tmp_path / "closed", 0)
    code, out, err = summary(capsys, root)
    assert code == 1 and labels(out) == ["."]
    assert str(designs / "bad") in err


@pytest.mark.parametrize("closed, found", [("a", False), ("a/logs/nangate45", False),
                                           ("a/logs/nangate45/ibex/base", True)])
def test_unlistable_directory_is_not_ok(tmp_path, capsys, chmod, closed, found):
    make_run(tmp_path / "a")
    make_run(tmp_path / "b")
    chmod(tmp_path / closed, 0)
    code, out, err = summary(capsys, tmp_path)
    assert code == 3 and labels(out) == (["a", "b"] if found else ["b"])
    assert ("could not be listed" in err) is not found


def test_nothing_listable(tmp_path, capsys, chmod):
    make_run(tmp_path / "a")
    chmod(tmp_path / "a", 0)
    code, out, err = summary(capsys, tmp_path)
    assert (code, out) == (3, []) and "no runs found" in err and "could not be listed" in err


def test_listable_but_not_enterable(tmp_path, capsys, chmod, monkeypatch):
    make_run(tmp_path / "a")
    make_run(tmp_path / "b")
    design = tmp_path / "a" / "logs" / "nangate45" / "ibex"
    chmod(design, 0o444)
    raising(monkeypatch, "is_symlink", design / "base")
    code, out, _ = summary(capsys, tmp_path)
    assert code == 3 and labels(out) == ["a", "b"]
    assert table(out)[0].endswith("not read: PermissionError")


def test_dir_below_a_closed_parent(tmp_path, capsys, chmod, monkeypatch):
    make_run(tmp_path / "closed" / "a")
    chmod(tmp_path / "closed", 0)
    raising(monkeypatch, "is_dir", tmp_path / "closed")
    code, out, err = summary(capsys, tmp_path / "closed" / "a")
    assert (code, out) == (2, []) and "no such directory" in err
