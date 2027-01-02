import json
import os
import shutil
import sys
from html import escape
from pathlib import Path

import pytest

from flow_orchestrator import runtable
from flow_orchestrator.cli import main
from flow_orchestrator.ingest import find_runs
from flow_orchestrator.report import MARKER
from test_fix_cli import _at_period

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


def header(out):
    return next(i for i, line in enumerate(out) if line.split()[:1] == ["run"])


def body(out):
    end = next(i for i, line in enumerate(out) if line.startswith(("Runs ", "OK runs", "KEY:")))
    return out[header(out):end]


def entries(out):
    """(label, line) of each run in the table."""
    headed = body(out)[0].startswith("  ")
    indent, folder, found = 2 if headed else 0, "", []
    for line in body(out):
        first = line.split()[0]
        if headed and not line.startswith(" "):
            folder = first if first.endswith("/") and first != "./" else ""
        elif len(line) - len(line.lstrip()) == indent and first != "run":
            found.append((folder + first, line))
    return found


def table(out):
    return [line for _, line in entries(out)]


def labels(out):
    return [label for label, _ in entries(out)]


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
    assert body(out)[0].split()[:2] == ["run", "clock"] and body(out)[1] == "fixclk3/  nangate45/ibex"
    assert [line for line in body(out) if not line.startswith(" ")] == [
        "fixclk3/  nangate45/ibex", "logs/  nangate45/ibex", "./  nangate45/aes", "./  nangate45/ibex"]
    assert out[-1].split("--flow-dir ")[1].startswith("DIR/FOLDER/RUN ")
    assert not any("/base" in line for line in out)


def test_dir_is_the_run_and_dirs_overlap(tmp_path, capsys):
    make_run(tmp_path / "clk3")
    assert labels(summary(capsys, tmp_path / "clk3")[1]) == ["."]
    out = summary(capsys, tmp_path, tmp_path / "clk3")[1]
    assert labels(out) == [str(tmp_path / "clk3")]
    assert out[1].startswith("nangate45/ibex, times in ")


def test_symlinks(tmp_path, capsys):
    root = tmp_path / "root"
    make_run(root / "a")
    (root / "loop").symlink_to(root)
    (root / "a" / "logs" / "nangate45" / "ibex" / "alias").symlink_to("base")
    code, out, err = summary(capsys, root)
    assert code == 0 and labels(out) == ["a"] and out[1].startswith("nangate45/ibex, ")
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
    cells = dict(zip(body(out)[0].split(), table(out)[0].split()))
    assert cells["run"] == "cut" and cells["setup"] == cells["hold"] == cells["area"] == "-"
    assert table(out)[0].endswith("; has older files")
    assert any(line.startswith("Runs with files left from an earlier run: 1") for line in out)


def test_long_status_wraps_under_its_column(tmp_path, capsys):
    make_run(tmp_path / "a", "nangate45_gcd_high_util")
    rows = [runtable.read(run, "a")[0] for run in find_runs(tmp_path)[0]]
    whole = runtable.lines(rows, 200)
    narrow = runtable.lines(rows, 60)
    column = body(narrow)[0].index("status")
    wrapped = body(narrow)[1:]
    assert len(wrapped) > 1 and all(len(line) <= 60 for line in wrapped)
    assert all(line[:column].isspace() and line[column] != " " for line in wrapped[1:])
    assert " ".join(line[column:] for line in wrapped) == body(whole)[1][column:]


@pytest.mark.parametrize("tty", [False, True])
def test_width_is_the_terminal_only_on_a_terminal(tmp_path, capsys, monkeypatch, tty):
    make_run(tmp_path / "a", "nangate45_gcd_high_util")
    monkeypatch.setenv("COLUMNS", "60")
    monkeypatch.setattr(sys.stdout, "isatty", lambda: tty)
    assert len(body(summary(capsys, tmp_path)[1])) == (3 if tty else 2)


def test_tag_other_than_base_is_shown(tmp_path, capsys):
    make_run(tmp_path / "a", tag="other")
    assert summary(capsys, tmp_path)[1][1].startswith("nangate45/ibex/other, ")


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


def test_failures_lists_only_the_rest(tmp_path, capsys):
    make_run(tmp_path / "ok" / "clk2")
    make_run(tmp_path / "cut", "nangate45_gcd_killed_place")
    make_run(tmp_path / "failed", "nangate45_gcd_util_75")
    whole = summary(capsys, tmp_path)
    code, out, err = summary(capsys, "--failures", tmp_path)
    assert (code, err) == (whole[0], whole[2])
    assert out[:2] == [whole[1][0], "OK and OK SO FAR runs not listed: 1"]
    del out[1]
    assert labels(out) == ["cut", "failed"]
    assert out[1].startswith("nangate45/gcd, ") and not any("ibex" in line for line in out)
    assert "area" not in body(out)[0].split()
    assert "OK runs whose merged layout was not checked: 1 (counting all runs)" in out
    assert out[-1].split("--flow-dir ")[1].startswith("DIR/RUN ")


def test_failures_with_nothing_hidden(tmp_path, capsys):
    make_run(tmp_path / "a", "nangate45_gcd_util_75")
    assert summary(capsys, "--failures", tmp_path) == summary(capsys, tmp_path)


def test_failures_with_nothing_to_list(tmp_path, capsys):
    make_run(tmp_path / "a")
    code, out, err = summary(capsys, "--failures", tmp_path)
    assert (code, err) == (0, "")
    assert out == ["1 run: 1 OK", "OK and OK SO FAR runs not listed: 1", "No runs left to list",
                   "OK runs whose merged layout was not checked: 1 (counting all runs)"]


def test_html_has_the_same_table(tmp_path, capsys):
    make_run(tmp_path / "runs" / "clk<1>" / "a")
    make_run(tmp_path / "runs" / "clk<1>" / "b", "nangate45_gcd_high_util")
    out = tmp_path / "s.html"
    code, text, _ = summary(capsys, tmp_path / "runs")
    html_code, printed, _ = summary(capsys, tmp_path / "runs", "--html", out)
    assert html_code == code == 1 and printed == [*text, f"REPORT: {out}"]
    page = out.read_text()
    assert page.startswith(MARKER) and "<script" not in page and "http://" not in page and "https://" not in page
    for line in (text[0], text[1], *text[-2:]):
        assert escape(line) in page
    for heading in (line for line in body(text)[1:] if not line.startswith(" ")):
        folder, design = heading.split("  ")
        assert page.count(f">{escape(folder)}</th>") == 1 and f"<td>{design}</td>" in page
    assert "<thead><tr><th>run</th><th>design</th>" in page and "position: sticky" in page
    assert "<td>a</td>" in page and "<td>OK</td>" in page and "clk<1>" not in page
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("several", [False, True])
def test_html_hides_paths_and_user(tmp_path, capsys, monkeypatch, several):
    home = tmp_path / "home" / "zelda"
    first, second = home / "secret" / "runs", home / "secret" / "more"
    make_run(first / "bad")
    make_run(second / "good", "nangate45_ibex_tight_clock")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(home)
    real = runtable.ingest

    def ingest(platform, design, tag, logs, reports):
        if "bad" in logs.parts:
            raise PermissionError(f"denied: {logs} and {home}/other/x.log")
        return real(platform, design, tag, logs, reports)

    monkeypatch.setattr(runtable, "ingest", ingest)
    out = tmp_path / "s.html"
    dirs = ["secret/runs", second] if several else [tmp_path / "home"]
    summary(capsys, *dirs, "--html", out)
    page = out.read_text()
    assert "zelda" not in page and str(tmp_path) not in page and "not read: PermissionError" in page
    assert "denied: " in page and "\u2026/x.log" in page
    if several:
        assert "secret" not in page and "DIR_1/" in page and "DIR_2/" in page
    else:
        assert ">\u2026/secret/runs/</th>" in page


def test_html_keeps_a_bare_dir_name(tmp_path, capsys, monkeypatch):
    make_run(tmp_path / "first" / "a")
    make_run(tmp_path / "second" / "b", "nangate45_ibex_tight_clock")
    monkeypatch.chdir(tmp_path)
    summary(capsys, "first", "second", "--html", "s.html")
    page = Path("s.html").read_text()
    assert ">first/</th>" in page and ">second/</th>" in page


@pytest.mark.parametrize("name, before, force", [("s.txt", None, False), ("s.html", f"{MARKER}\n", False),
                                                 ("s.html", "mine\n", True)])
def test_html_refused(tmp_path, capsys, name, before, force):
    make_run(tmp_path / "runs")
    out = tmp_path / name
    if before:
        out.write_text(before)
    code, printed, err = summary(capsys, tmp_path / "runs", "--html", out, *["--force"] * force)
    assert code == 2 and err.startswith("error: ") and not printed
    assert (out.read_text() if out.exists() else None) == before


def test_html_symlink_force_and_no_runs(tmp_path, capsys):
    make_run(tmp_path / "runs")
    target, link = tmp_path / "target.html", tmp_path / "s.html"
    target.write_text(f"{MARKER}\n")
    link.symlink_to(target)
    assert summary(capsys, tmp_path / "runs", "--html", link, "--force")[0] == 2
    assert target.read_text() == f"{MARKER}\n"
    assert summary(capsys, tmp_path / "runs", "--html", target, "--force")[0] == 0
    assert "<table>" in target.read_text()
    assert summary(capsys, tmp_path / "runs", "--force")[::2] == (2, "error: --force needs --html\n")
    (tmp_path / "empty").mkdir()
    assert summary(capsys, tmp_path / "empty", "--html", tmp_path / "none.html")[0] == 2
    assert not (tmp_path / "none.html").exists()


def test_failures_html_lists_the_same_runs(tmp_path, capsys):
    make_run(tmp_path / "hidden" / "fine")
    make_run(tmp_path / "shown" / "cut", "nangate45_gcd_killed_place")
    out = tmp_path / "s.html"
    code, text, _ = summary(capsys, "--failures", tmp_path)
    html_code, printed, _ = summary(capsys, "--failures", tmp_path, "--html", out)
    assert html_code == code and printed == [*text, f"REPORT: {out}"]
    page = out.read_text()
    assert "<td>cut</td>" in page and "<td>fine</td>" not in page and "hidden/" not in page and "ibex" not in page
    for line in (*text[:3], *text[-3:]):
        assert (escape(line) in page) != line.startswith("OK runs ")
    assert page.count("<tr><td>") == len(labels([text[0], *text[2:]])) == 1


def test_failures_html_with_nothing_to_list(tmp_path, capsys):
    make_run(tmp_path / "runs" / "a")
    out = tmp_path / "s.html"
    code, text, _ = summary(capsys, "--failures", tmp_path / "runs", "--html", out)
    page = out.read_text()
    assert code == 0 and "<table>" not in page and "<td>" not in page
    for line in text[:-1]:
        assert (escape(line) in page) != line.startswith("OK runs ")


def test_failures_html_hides_paths_and_user(tmp_path, capsys, monkeypatch):
    home = tmp_path / "home" / "zelda"
    make_run(home / "secret" / "runs" / "bad")
    make_run(home / "secret" / "more" / "good")
    monkeypatch.setenv("HOME", str(home))
    real = runtable.ingest

    def ingest(platform, design, tag, logs, reports):
        if "bad" in logs.parts:
            raise PermissionError(f"denied: {logs}")
        return real(platform, design, tag, logs, reports)

    monkeypatch.setattr(runtable, "ingest", ingest)
    out = tmp_path / "s.html"
    summary(capsys, "--failures", home / "secret" / "runs", home / "secret" / "more", "--html", out)
    page = out.read_text()
    assert "zelda" not in page and str(tmp_path) not in page and "secret" not in page
    assert "DIR_1/" in page and "DIR_2" not in page and "denied: " in page


def test_html_keeps_names_spelled_like_a_relative_dir(tmp_path, capsys, monkeypatch):
    make_run(tmp_path / "nangate45" / "gcd", "nangate45_gcd_util_75")
    make_run(tmp_path / "nangate45" / "gcd")
    monkeypatch.chdir(tmp_path)
    summary(capsys, "nangate45/gcd", "--html", "s.html")
    page = Path("s.html").read_text()
    assert "<td>nangate45/gcd</td>" in page and "<td>nangate45/ibex</td>" in page and "DIR" not in page.split("KEY:")[0]
    assert "<th>design</th>" in page and '<table class="designed">' in page


@pytest.mark.parametrize("part", ["tag", "design", "platform"])
def test_html_hides_a_user_named_run_folder(tmp_path, capsys, monkeypatch, part):
    monkeypatch.setenv("HOME", str(tmp_path / "home" / "zelda"))
    make_run(tmp_path / "runs", tag="zelda" if part == "tag" else "base",
             design="zelda" if part == "design" else None)
    if part == "platform":
        for top in (tmp_path / "runs").iterdir():
            (top / "nangate45").rename(top / "zelda")

    def ingest(*args):
        raise ValueError("bad")

    monkeypatch.setattr(runtable, "ingest", ingest)
    out = tmp_path / "s.html"
    summary(capsys, tmp_path / "runs", "--html", out)
    page = out.read_text()
    assert "zelda" not in page and "\u2026" in page and "not read: ValueError" in page


@pytest.mark.parametrize("odd", ["a\\b", "a\tb", "a\xa0b", "it's \\", "q'\"x"])
@pytest.mark.parametrize("inside_home", [False, True])
def test_html_hides_a_dir_that_an_error_escapes(tmp_path, capsys, monkeypatch, odd, inside_home):
    home = tmp_path / "home" / "zelda"
    monkeypatch.setenv("HOME", str(home))
    root = (home if inside_home else tmp_path) / "secret" / odd
    make_run(root / "a")

    def ingest(platform, design, tag, logs, reports):
        raise PermissionError(13, "Permission denied", str(logs))

    monkeypatch.setattr(runtable, "ingest", ingest)
    out = tmp_path / "s.html"
    summary(capsys, root, "--html", out)
    page = out.read_text()
    assert "secret" not in page and "zelda" not in page and "Permission denied: &#x27;DIR/a/logs" in page.replace(
        "&quot;", "&#x27;")


def test_html_says_the_scan_was_incomplete(tmp_path, capsys, monkeypatch):
    make_run(tmp_path / "runs" / "a")
    (tmp_path / "runs" / "closed").mkdir()
    out = tmp_path / "s.html"
    note = "Some directories could not be listed; runs may be missing"
    summary(capsys, tmp_path / "runs", "--html", out)
    assert note not in out.read_text()
    real = os.scandir

    def scandir(path="."):
        if Path(path).name == "closed":
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    assert summary(capsys, tmp_path / "runs", "--html", out, "--force")[0] == 3
    page = out.read_text()
    assert note in page and "closed" not in page


def causes(out, actions=False):
    start = out.index("Causes:") + 1
    lines = out[start:header(out)]
    if actions:
        return lines
    kept, hang = [], None
    for line in lines:
        indent = len(line) - len(line.lstrip())
        if line.lstrip().startswith("next: "):
            hang = indent + len("next: ")
        elif indent != hang:
            kept.append(line)
            hang = None
    return kept


def test_causes_count_each_run_once(capsys):
    out = summary(capsys, FIXTURES)[1]
    assert out[0] == "20 runs: 1 OK, 18 failed, 1 incomplete"
    counts = [(int(n), text) for n, text in
              (line.split(None, 1) for line in causes(out) if line[:3].strip().isdigit())]
    assert sum(n for n, _ in counts) == 19
    assert counts == sorted(counts, key=lambda entry: (-entry[0], entry[1]))
    assert counts[0] == (7, "setup timing")
    for text in ("hold timing", "routing DRC or antenna violations", "did not succeed",
                 "Global routing finished with congestion (overflow) (GRT-0116)"):
        assert (1, text) in counts
    assert summary(capsys, "--failures", FIXTURES)[1][:len(out[:header(out)]) + 1].count("Causes:") == 1
    assert causes(summary(capsys, "--failures", FIXTURES)[1]) == causes(out)


def test_causes_of_unread_and_unverified_runs(tmp_path, capsys, monkeypatch):
    make_run(tmp_path / "bad")
    logs = make_run(tmp_path / "unverified") / "logs" / "nangate45" / "ibex" / "base"
    for path in logs.glob("3_*"):
        path.unlink()
    make_run(tmp_path / "cut", "nangate45_gcd_killed_place")
    real = runtable.ingest

    def ingest(platform, design, tag, logs, reports):
        if "bad" in logs.parts:
            raise PermissionError("denied")
        return real(platform, design, tag, logs, reports)

    monkeypatch.setattr(runtable, "ingest", ingest)
    out = summary(capsys, tmp_path)[1]
    assert causes(out) == ["  1  did not succeed", "  1  not read", "  1  not verified"]


def test_no_causes_when_nothing_fails(tmp_path, capsys):
    make_run(tmp_path / "a")
    out = tmp_path / "s.html"
    text = summary(capsys, tmp_path, "--html", out)[1]
    assert "Causes:" not in text and "Causes:" not in out.read_text()


def test_causes_fit_the_width(tmp_path):
    make_run(tmp_path / "a", "nangate45_gcd_congestion")
    rows = [runtable.read(run, "a")[0] for run in find_runs(tmp_path)[0]]
    narrow = runtable.lines(rows, 40)
    wrapped = causes(narrow, actions=True)
    assert len(wrapped) > 1 and all(len(line) <= 40 for line in wrapped)


def test_cause_code_is_escaped(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home" / "zelda"))
    make_run(tmp_path / "runs")
    real = runtable.cause
    monkeypatch.setattr(runtable, "cause", lambda dx: real(dx) or f"error <b>\x1b {tmp_path}/home/zelda/x.log")
    out = tmp_path / "s.html"
    text = summary(capsys, tmp_path / "runs", "--html", out)[1]
    assert all(line.isprintable() for line in text)
    page = out.read_text()
    assert "<li>1  error &lt;b&gt;" in page and "zelda" not in page and "\x1b" not in page


def test_html_has_the_causes(tmp_path, capsys):
    out = tmp_path / "s.html"
    text = summary(capsys, FIXTURES, "--html", out)[1]
    page = out.read_text()
    assert page.index("Causes:") < page.index("<table")
    assert ('<li>7  setup timing<div class="note">next: (inferred) settings to try; they may not meet '
            'timing</div><ul><li>1  missed by 1% of the clock period or less'
            "<ul><li>1  try REMOVE_ABC_BUFFERS=0</li></ul></li>") in page
    assert ('<li>1  Global routing finished with congestion (overflow) (GRT-0116)<div class="note">'
            "next: Lower the routing layer adjustment</div></li>") in page
    assert page.count('<div class="note">next: ') == sum("next: " in line for line in causes(text, actions=True))
    assert page.count("<li>") == sum(line.split()[0].isdigit() for line in causes(text))


def test_html_cause_words_survive_a_home_named_like_one(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home" / "timing"))
    out = tmp_path / "s.html"
    summary(capsys, FIXTURES, "--html", out)
    assert "<li>7  setup timing<div" in out.read_text()


def test_each_cause_says_what_to_do_next(capsys):
    lines = causes(summary(capsys, FIXTURES)[1], actions=True)
    after = {line.split(None, 1)[1]: lines[i + 1].strip() for i, line in enumerate(lines[:-1])
             if not line.lstrip().startswith("next: ")}
    assert after["Global routing finished with congestion (overflow) (GRT-0116)"] == (
        "next: Lower the routing layer adjustment")
    assert after["A Tcl script stopped with an uncaught error (TCL-ERROR)"] == (
        "next: (inferred) Open any file and line the message names")
    assert after["hold timing"] == "next: run flow-orch diagnose on one to see where hold slack is negative"
    assert after["setup timing"] == (
        "next: (inferred) settings to try; they may not meet timing")
    assert all(len(line) <= runtable.WIDTH for line in lines)


def test_unknown_code_action_carries_no_log_text(tmp_path, capsys):
    logs = make_run(tmp_path / "a", "nangate45_gcd_congestion") / "logs" / "nangate45" / "gcd" / "base"
    for path in logs.glob("5_1_grt*log"):
        path.write_text(path.read_text().replace("GRT-0116", "ZZZ-0001"))
    assert causes(summary(capsys, tmp_path)[1], actions=True) == [
        "  1  error ZZZ-0001", "       next: run flow-orch diagnose on one to read the message"]


def set_setup(logs, ws, stages="*"):
    for path in logs.glob(f"{stages}.json"):
        data = json.loads(path.read_text())
        path.write_text(json.dumps({k: ws if k.endswith("timing__setup__ws") else v for k, v in data.items()}))


def add_sdc(flow_dir, name, clock):
    (flow_dir / "results" / "nangate45" / "ibex" / "base" / name).write_text(
        f"create_clock -name core_clock -period {clock} [get_ports {{clk_i}}]\n")


def missing_run(flow_dir, ws, sdc=True):
    """A run with a 1.2 ns clock whose setup worst slack is ws at every stage that measures it."""
    logs = make_run(flow_dir, "nangate45_ibex_tight_clock") / "logs" / "nangate45" / "ibex" / "base"
    set_setup(logs, ws)
    if not sdc:
        shutil.rmtree(flow_dir / "results")
    return logs


@pytest.mark.parametrize("ws,size", [
    (-0.012, "missed by 1% of the clock period or less"),
    (-0.012001, "by 1% to 10%"),
    (-0.12, "by 1% to 10%"),
    (-0.120001, "by more than 10%"),
])
def test_setup_miss_sizes(tmp_path, capsys, ws, size):
    missing_run(tmp_path / "a", ws)
    assert causes(summary(capsys, tmp_path)[1]) == [
        "  1  setup timing", f"       1  {size}", "          1  try ABC_AREA=1"]


def test_setup_miss_size_unknown_without_an_sdc(tmp_path, capsys):
    missing_run(tmp_path / "a", -0.5)
    missing_run(tmp_path / "b", -0.5, sdc=False)
    assert causes(summary(capsys, tmp_path)[1]) == [
        "  2  setup timing", "       1  by more than 10%", "          1  try ABC_AREA=1",
        "       1  size unknown", "          1  try ABC_AREA=1"]


def test_setup_miss_of_an_unfinished_run_is_at_its_last_measured_stage(tmp_path, capsys):
    logs = missing_run(tmp_path / "a", -0.5)
    set_setup(logs, -0.006, "4_*")
    add_sdc(tmp_path / "a", "4_cts.sdc", 1.2)
    for path in (*logs.glob("5_*"), *logs.glob("6_*")):
        path.unlink()
    assert causes(summary(capsys, tmp_path)[1]) == [
        "  1  setup timing", "       1  missed by 1% of the clock period or less",
        "          1  stopped before 6_report"]


def test_setup_miss_ignores_an_sdc_left_from_a_step_not_reached(tmp_path, capsys):
    logs = missing_run(tmp_path / "a", -0.06)
    add_sdc(tmp_path / "a", "4_cts.sdc", 12)
    for path in (*logs.glob("5_*"), *logs.glob("6_*")):
        path.unlink()
    assert causes(summary(capsys, tmp_path)[1]) == [
        "  1  setup timing", "       1  missed by 1% of the clock period or less",
        "          1  stopped before 6_report"]


def test_setup_miss_ignores_stages_after_a_cut(tmp_path, capsys):
    logs = missing_run(tmp_path / "a", -0.5)
    set_setup(logs, -0.006, "[1-3]_*")
    (logs / "4_1_cts.log").rename(logs / "4_1_cts.tmp.log")
    (logs / "4_1_cts.json").unlink()
    add_sdc(tmp_path / "a", "3_place.sdc", 1.2)
    for path in (*logs.iterdir(), *(tmp_path / "a" / "results").rglob("*.sdc")):
        os.utime(path, (1000, 1000))
    assert causes(summary(capsys, tmp_path)[1]) == [
        "  1  setup timing", "       1  missed by 1% of the clock period or less",
        "          1  did not finish"]


@pytest.mark.parametrize("step", ["6_1_merge", "6_report"])
def test_setup_run_cut_at_the_end_did_not_finish(tmp_path, capsys, step):
    make_run(tmp_path / "a", "nangate45_ibex_tight_clock")
    log = next((tmp_path / "a" / "logs").rglob(f"{step}.log"))
    log.rename(log.with_name(f"{step}.tmp.log"))
    assert causes(summary(capsys, tmp_path)[1])[-1] == "          1  did not finish"


def test_setup_large_miss_without_a_period_reached_says_no_change_of_period(tmp_path, capsys):
    make_run(tmp_path / "a", "sky130hd_gcd_base")
    shutil.rmtree(tmp_path / "a" / "reports")
    assert causes(summary(capsys, tmp_path)[1], actions=True) == [
        "  1  setup timing", "       1  by more than 10%", "          1  no known setting"]


def test_setup_settings_are_counted_largest_first(tmp_path, capsys):
    for name, fixture in (("a", "nangate45_ibex_tight_clock"), ("b", "sky130hd_gcd_base"),
                          ("c", "sky130hd_gcd_tight_clock")):
        make_run(tmp_path / name, fixture)
    out = tmp_path / "s.html"
    lines = causes(summary(capsys, tmp_path, "--html", out)[1], actions=True)
    assert lines == [
        "  3  setup timing",
        "       next: (inferred) settings to try; they may not meet timing",
        "       3  by more than 10%",
        "          2  no known setting",
        "          1  try ABC_AREA=1",
        "          next: (inferred) where no setting is known, change the design or period"]
    assert "<ul><li>2  no known setting</li><li>1  try ABC_AREA=1</li></ul>" in out.read_text()


def test_setup_without_any_setting_has_no_settings_note(tmp_path, capsys):
    make_run(tmp_path / "a", "sky130hd_gcd_base")
    assert not any("settings to try" in line for line in causes(summary(capsys, tmp_path)[1], actions=True))


def test_setup_settings_are_the_ones_diagnose_names(capsys):
    found, _, _ = find_runs(FIXTURES)
    rows = [(run, runtable.read(run, run.flow_dir.name)[0]) for run in found]
    named = [(run, row) for run, row in rows if row.timing_step and row.timing_step.startswith("try ")]
    assert named
    for run, row in named:
        main(["diagnose", "--flow-dir", str(run.flow_dir), "--platform", run.platform,
              "--design", run.design, "--tag", run.tag])
        assert f"WHAT TO DO: (inferred) {row.timing_step}" in capsys.readouterr().out


def test_slower_clock_run_of_a_fix_is_listed_with_its_period(tmp_path, capsys):
    _at_period(tmp_path / "work" / "slower_clock", 0.825, 0.001)
    main(["summary", str(tmp_path / "work")])
    line = next(x for x in capsys.readouterr().out.splitlines() if x.startswith("slower_clock"))
    assert "0.825" in line
