import errno
import json
import os
import re
import shlex
import shutil
from html.parser import HTMLParser

import pytest

from flow_orchestrator import cli, trend
from flow_orchestrator.cli import main
from flow_orchestrator.ingest import ingest, run_dirs
from flow_orchestrator.redact import redactor
from test_fix_cli import _snapshot
from test_fixtures import CASES, FIXTURES, _ident

MARKER = "<!doctype html><!-- flow-orch report -->"
TAGS = {"html", "head", "meta", "title", "style", "body", "h1", "h2", "p", "ul", "li", "div", "details", "summary",
        "table", "tr", "th", "td"}
ATTRS = {"lang", "charset", "http-equiv", "content", "class"}
FOOTER = "Elapsed time: 0:01.00[h:]min:sec.\n"


class Page(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.tags, self.attrs, self.chunks, self.rows = set(), set(), [], []
        self._cell = False
        self.feed(text)
        self.text = "\n".join(self.chunks)

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        self.attrs.update(name for name, _ in attrs)
        if tag == "tr":
            self.rows.append([])
        if tag in ("td", "th"):
            self.rows[-1].append("")
            self._cell = True

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self._cell = False

    def handle_data(self, data):
        self.chunks.append(data)
        if self._cell:
            self.rows[-1][-1] += data


def _args(cmd, flow, p="nangate45", d="gcd", t="base"):
    return [cmd, "--flow-dir", str(flow), "--platform", p, "--design", d, "--tag", t]


def _report(flow, out, *extra, **ident):
    return main([*_args("report", flow, **ident), "-o", str(out), *extra])


def _page(flow, tmp_path, **ident):
    out = tmp_path / "out.html"
    assert _report(flow, out, "--force", **ident) == 0
    return Page(out.read_text())


def _flow(tmp_path, files):
    flow = tmp_path / "flow"
    logs = run_dirs(flow, "nangate45", "gcd", "base")[0]
    logs.mkdir(parents=True)
    for name, content in files.items():
        (logs / name).write_text(content if isinstance(content, str) else json.dumps(content))
    return flow


def _finish(setup, hold=0.1):
    return {"finish__timing__setup__ws": setup, "finish__timing__hold__ws": hold}


def _shown(line):
    line = "".join(c if c.isprintable() else "\ufffd" for c in line.strip())
    if len(line) > 400:
        return f"{line[:200]}... ({len(line) - 400} characters) ...{line[-200:]}"
    return line


@pytest.mark.parametrize("fx", CASES, ids=lambda p: p.name)
def test_everything_diagnose_and_stages_print_is_on_the_page(fx, tmp_path, capsys):
    p, d, t = _ident(fx)
    page = _page(fx, tmp_path, p=p, d=d, t=t)
    capsys.readouterr()
    redact = redactor([("FLOW_DIR", fx)])
    for extra in ((), ("--verbose",)):
        main([*_args("diagnose", fx, p, d, t), *extra])
        # the page's own "What to do" says this with the full command
        out = capsys.readouterr().out.replace("Full detail: --verbose", "")
        lines = [x for x in out.splitlines() if not x.startswith("WHAT TO DO:")]
        for line in lines:
            assert _shown(redact(line)) in page.text
        assert page.text.count("(inferred)") >= sum(x.count("(inferred)") for x in lines)
    logs, reports = run_dirs(fx, p, d, t)
    headers, cells = trend.table_cells(trend.stage_rows(ingest(p, d, t, logs, reports)))
    rows = {row[0]: row for row in page.rows}
    assert rows["stage"] == list(headers)
    for row in cells:
        assert rows[row[0]][:-1] == list(row[:-1])
        assert rows[row[0]][-1].endswith(row[-1])


CUT = {"3_3_place_gp.tmp.log": ""}


@pytest.mark.parametrize("files,status,action", [
    (CUT, "INCOMPLETE", "If 3_3_place_gp is still running, wait for it."),
    ({**CUT, "4_1_cts.log": "[ERROR DPL-0038] no room\n"}, "INCOMPLETE, FAILURE FOUND", "DPL-0038: "),
    ({"6_report.json": {}}, "NOT VERIFIED", "Complete what is missing"),
    ({"6_report.json": _finish(0.5)}, "OK SO FAR", "Finish the flow"),
    ({"6_report.json": _finish(0.5), "6_1_merge.log": FOOTER}, "OK", "Nothing to fix among the things judged."),
    ({"6_report.json": _finish(-1.0, -0.5)}, "FAILURE FOUND", "No known fix applies."),
])
def test_status_and_action(tmp_path, capsys, files, status, action):
    page = _page(_flow(tmp_path, files), tmp_path)
    assert status in page.chunks
    assert action in page.text
    assert capsys.readouterr().out.startswith("nangate45/gcd/base: ")


def test_cut_off_stage_without_metrics_has_a_row(tmp_path):
    page = _page(_flow(tmp_path, CUT), tmp_path)
    assert ["3_3_place_gp", *["-"] * 7, "INCOMPLETE"] in page.rows


def test_setup_and_hold_failure(tmp_path):
    page = _page(_flow(tmp_path, {"6_report.json": _finish(-1.0, -0.5)}), tmp_path)
    assert "ALSO FAILS HOLD: " in page.text


def test_hold_only_failure(tmp_path):
    page = _page(FIXTURES / "nangate45_gcd_hold", tmp_path)
    assert "FAILURE FOUND" in page.chunks and "hold worst slack is negative" in page.text
    assert "WORST HOLD PATH AT" in page.text
    assert "ALSO FAILS HOLD" not in page.text and "Try " not in page.text


def test_unconstrained(tmp_path):
    page = _page(_flow(tmp_path, {"6_report.json": _finish(1e39, 1e39)}), tmp_path)
    assert "NOT VERIFIED" in page.chunks
    assert "1e+39" not in page.text and "1e39" not in page.text


@pytest.mark.parametrize("error", [False, True])
def test_counts_are_listed_but_not_judged(tmp_path, error):
    files = {"5_2_route.json": {"detailedroute__route__drc_errors": 3}, "6_report.json": _finish(0.5),
             "6_1_merge.log": FOOTER}
    if error:
        files["6_report.log"] = "[ERROR XYZ-0001] boom\n" + FOOTER
    page = _page(_flow(tmp_path, files), tmp_path)
    assert "FAILURE FOUND" in page.chunks
    assert ("Not judged, but check: 3 routing DRC violation(s) at 5_2_route." in page.text) == error


def test_proposed_changes(tmp_path):
    page = _page(FIXTURES / "nangate45_gcd_high_util", tmp_path)
    assert "Try CORE_UTILIZATION 95 -> 45. (inferred) " in page.text
    assert "flow-orch fix --flow-dir " in page.text and "--work-dir NEW_DIR" in page.text
    assert "pass any non-default ones as VAR=value." in page.text
    assert "--execute will refuse" not in page.text
    page = _page(FIXTURES / "nangate45_aes_base", tmp_path, d="aes")
    assert "Try SKIP_INCREMENTAL_REPAIR -> 0. (inferred) " in page.text
    assert "--execute will refuse" in page.text and "1_2_yosys.v" in page.text


@pytest.mark.parametrize("utilization,proposed", [("95.5", True), ("60.0", False)])
def test_dpl_0036(tmp_path, utilization, proposed):
    flow = _flow(tmp_path, {
        "2_1_floorplan.log": "[INFO IFP-0107] Defining die area using utilization: 90.00% and aspect ratio: 1.\n" + FOOTER,
        "3_4_place_resized.log": "Design area 87914 um^2 95% utilization.\n" + FOOTER,
        "3_5_place_dp.log": "[INFO DPL-0006] Core area: 92079.56 um^2, Instances area: 87914.32 um^2, "
                            f"Utilization: {utilization}%\n[ERROR DPL-0036] Detailed placement failed inside DPL.\n",
    })
    page = _page(flow, tmp_path)
    assert ("Try CORE_UTILIZATION 90 -> 45." in page.text) == proposed
    assert ("Try " in page.text) == proposed
    assert "Detailed placement could not find a legal position for some cells." in page.text


def test_no_logs(tmp_path, capsys):
    out = tmp_path / "out.html"
    assert _report(tmp_path / "flow", out) == 2
    assert "no logs at " in capsys.readouterr().err and not out.exists()


def test_many_errors(tmp_path):
    flow = _flow(tmp_path, {"3_1_place_gp_skip_io.log": "[ERROR FLW-0024] Place density exceeds 1.0\n" * 100000})
    page = _page(flow, tmp_path)
    assert "5 of 100000 messages shown" in page.text
    assert page.text.count("[ERROR FLW-0024]") == 10  # shown openly, and again in the full detail
    assert (tmp_path / "out.html").stat().st_size < 100_000


def test_long_line_keeps_head_and_tail(tmp_path):
    message = f"HEAD {'x' * 5000} TAIL"
    page = _page(_flow(tmp_path, {"4_1_cts.log": f"[ERROR AAA-0001] {message}\n"}), tmp_path)
    assert re.search(r"HEAD x+\.\.\. \(\d+ characters\) \.\.\.x+ TAIL", page.text) and "x" * 201 not in page.text


def test_suggested_command_is_not_cut(tmp_path):
    flow, design, tag = tmp_path / "flow", "d" * 200, "t" * 200
    shutil.copytree(FIXTURES / "nangate45_gcd_high_util" / "logs" / "nangate45" / "gcd" / "base",
                    run_dirs(flow, "nangate45", design, tag)[0], copy_function=shutil.copyfile)
    page = _page(flow, tmp_path, d=design, t=tag)
    assert shlex.join(["flow-orch", "fix", "--flow-dir", "FLOW_DIR", "--platform", "nangate45", "--design", design,
                       "--tag", tag, "--work-dir", "NEW_DIR"]) in page.chunks


def test_no_command_when_fix_would_refuse(tmp_path):
    flow = tmp_path / "flow"
    shutil.copytree(FIXTURES / "nangate45_gcd_high_util" / "logs" / "nangate45" / "gcd",
                    flow / "logs" / "nangate45" / "my.gcd", copy_function=shutil.copyfile)
    page = _page(flow, tmp_path, d="my.gcd")
    assert "Try CORE_UTILIZATION 95 -> 45." in page.text and "--work-dir NEW_DIR" not in page.text
    assert "fix refuses this run: --design must match [A-Za-z0-9_-]+: 'my.gcd'" in page.text


@pytest.mark.parametrize("force", [False, True])
def test_output_created_while_reading_is_kept(tmp_path, monkeypatch, capsys, force):
    out = tmp_path / "out.html"
    real = cli.ingest

    def create(*args):
        out.write_text("<p>mine</p>")
        return real(*args)

    monkeypatch.setattr(cli, "ingest", create)
    assert _report(FIXTURES / "nangate45_gcd_base", out, *(["--force"] if force else [])) == 2
    assert "error: " in capsys.readouterr().err
    assert out.read_text() == "<p>mine</p>" and not list(tmp_path.glob("*.tmp"))


def _no_hard_links(monkeypatch):
    def refuse(*args):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "link", refuse)


def test_no_hard_links(tmp_path, monkeypatch, capsys):
    _no_hard_links(monkeypatch)
    out = tmp_path / "out.html"
    assert _report(FIXTURES / "nangate45_gcd_base", out) == 0
    assert out.read_text().startswith(MARKER) and not list(tmp_path.glob("*.tmp"))


def test_no_hard_links_output_created_while_reading_is_kept(tmp_path, monkeypatch, capsys):
    _no_hard_links(monkeypatch)
    out = tmp_path / "out.html"
    real = cli.ingest

    def create(*args):
        out.write_text("<p>mine</p>")
        return real(*args)

    monkeypatch.setattr(cli, "ingest", create)
    assert _report(FIXTURES / "nangate45_gcd_base", out) == 2
    assert "is not replaced" in capsys.readouterr().err and out.read_text() == "<p>mine</p>"


def test_no_hard_links_partial_file_is_removed(tmp_path, monkeypatch, capsys):
    _no_hard_links(monkeypatch)

    def fail(src, dst):
        dst.write(src.read(10))
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(shutil, "copyfileobj", fail)
    assert _report(FIXTURES / "nangate45_gcd_base", tmp_path / "out.html") == 2
    assert "No space left" in capsys.readouterr().err and not list(tmp_path.iterdir())


def test_hostile_text_creates_no_markup(tmp_path):
    message = "<script>alert(1)</script> <img src=x onerror=a> \"'</div> \x1b[31mred \u202eevil"
    flow = _flow(tmp_path, {"4_1_cts.log": f"[ERROR AAA-0001] {message}\n", "5_<img src=x>.log": FOOTER})
    page = _page(flow, tmp_path)
    assert page.tags <= TAGS and page.attrs <= ATTRS
    assert "<script>alert(1)</script>" in page.text
    assert "\x1b" not in page.text and "\u202e" not in page.text and "\ufffd[31mred" in page.text


def test_page_header(tmp_path):
    _page(FIXTURES / "nangate45_gcd_base", tmp_path)
    text = (tmp_path / "out.html").read_text()
    assert text.startswith(MARKER)
    assert "default-src 'none'; style-src 'unsafe-inline'" in text


def test_output_refusals(tmp_path, capsys):
    flow = FIXTURES / "nangate45_gcd_base"
    other = tmp_path / "other.html"
    other.write_text("<p>mine</p>")
    report = tmp_path / "report.html"
    assert _report(flow, report) == 0
    link = tmp_path / "link.html"
    link.symlink_to(report)
    for out, extra in [(tmp_path / "out.txt", ()), (tmp_path / "absent" / "out.html", ()), (link, ("--force",)),
                       (report, ()), (other, ()), (other, ("--force",)), (tmp_path / "dir.html", ("--force",))]:
        (tmp_path / "dir.html").mkdir(exist_ok=True)
        assert _report(flow, out, *extra) == 2, out
        assert "error: " in capsys.readouterr().err
    assert other.read_text() == "<p>mine</p>" and link.is_symlink()
    assert not (tmp_path / "out.txt").exists()
    assert _report(flow, report, "--force") == 0
    assert not list(tmp_path.glob("*.tmp"))


def test_flow_dir_is_not_written(tmp_path):
    flow = FIXTURES / "nangate45_gcd_high_util"
    before = _snapshot(flow)
    _page(flow, tmp_path)
    assert _snapshot(flow) == before


def test_stopped_flow_says_no_change_is_proposed(tmp_path):
    flow = _flow(tmp_path, {"3_5_place_dp.json": {"detailedplace__timing__setup__ws": -0.5}})
    text = _page(flow, tmp_path).text
    assert "This run did not reach 6_report, so no change is proposed." in text
    assert "No known fix applies" not in text


@pytest.mark.parametrize("name", ["nangate45_gcd_base", "nangate45_gcd_util_75"])
def test_page_does_not_point_at_verbose(tmp_path, name):
    assert "--verbose" not in _page(FIXTURES / name, tmp_path).text


@pytest.mark.parametrize("tag, command", [("v1", True), ("v1.2", False)])
def test_diagnose_offers_fix_only_for_names_fix_accepts(tmp_path, capsys, tag, command):
    flow = tmp_path / "flow"
    shutil.copytree(FIXTURES / "nangate45_gcd_high_util", flow, copy_function=shutil.copyfile)
    for top in ("logs", "reports"):
        base = flow / top / "nangate45" / "gcd" / "base"
        if base.exists():
            base.rename(base.with_name(tag))
    main(_args("diagnose", flow, t=tag))
    out = capsys.readouterr().out
    assert "WHAT TO DO: (inferred) try CORE_UTILIZATION=45" in out
    assert ("flow-orch fix" in out) == command


@pytest.mark.parametrize("tag, given", [("base", ""), ("v1", " --tag v1")])
def test_diagnose_fix_command_can_be_pasted(tmp_path, capsys, tag, given):
    flow = tmp_path / "my flow"
    shutil.copytree(FIXTURES / "nangate45_gcd_high_util", flow, copy_function=shutil.copyfile)
    for top in ("logs", "reports"):
        base = flow / top / "nangate45" / "gcd" / "base"
        if base.exists():
            base.rename(base.with_name(tag))
    main(_args("diagnose", flow, t=tag))
    lines = capsys.readouterr().out.splitlines()
    command = next(x for x in lines if x.startswith("  flow-orch fix")).strip()
    assert command == (f"flow-orch fix --flow-dir '{flow}' --platform nangate45 --design gcd{given} "
                       f"--work-dir NEW_DIR")
    assert main([*shlex.split(command)[1:-1], str(tmp_path / "work")]) == 0


def test_merge_without_layout(tmp_path):
    flow = _flow(tmp_path, {"6_report.json": _finish(0.5), "6_1_merge.log": FOOTER})
    results = flow / "results" / "nangate45" / "gcd" / "base"
    results.mkdir(parents=True)
    (results / "6_final.odb").write_text("x")
    page = _page(flow, tmp_path)
    assert "NOT VERIFIED" in page.chunks and "no complete merged layout from this run" in page.text


_ABC_WARNING = 'Warning: ABC: execution of command "yosys-abc" failed: return code 134.\n'


@pytest.mark.parametrize("log, mark", [
    ("[ERROR XYZ-0001] boom\n" + FOOTER, "FIRST FAILURE: 1 error(s) logged; ABC failed 1 time(s)"),
    (FOOTER, "INCOMPLETE; ABC failed 1 time(s)"),
], ids=["error", "cut off"])
def test_a_stage_mark_does_not_label_the_abc_note(tmp_path, log, mark):
    name = "1_2_yosys.log" if "ERROR" in log else "1_2_yosys.tmp.log"
    flow = _flow(tmp_path, {name: _ABC_WARNING + log})
    page = _page(flow, tmp_path)
    assert [row[-1] for row in page.rows if row[0] == "1_2_yosys"] == [mark]


@pytest.mark.parametrize("extra", [(), ("--verbose",)], ids=["default", "verbose"])
def test_abc_note_follows_the_error_lines(tmp_path, capsys, extra):
    flow = _flow(tmp_path, {"1_2_yosys.log": _ABC_WARNING + "[ERROR XYZ-0001] boom\n"})
    assert main([*_args("diagnose", flow), *extra]) == 1
    out = capsys.readouterr().out.splitlines()
    at = {start: next(i for i, x in enumerate(out) if x.lstrip().startswith(start))
          for start in ("FIRST FAILURE: ", "[ERROR XYZ-0001]", "not in the catalog", "NOTE: ABC failed")}
    assert sorted(at, key=at.get) == list(at)
