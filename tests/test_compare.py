import json
import os
import re
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from flow_orchestrator import report
from flow_orchestrator.cli import main
from flow_orchestrator.compare import compare, exit_code, lines
from flow_orchestrator.ingest import ingest, run_dirs
from flow_orchestrator.redact import redactor
from test_report import ATTRS, MARKER, TAGS, Page, _shown

FIXTURES = Path(__file__).parent / "fixtures"
P, D, T = "nangate45", "gcd", "base"
BASE = FIXTURES / "nangate45_gcd_base"
WS, TNS = -0.0331449, -0.314956
AREA = 869.82


def _load(flow):
    return ingest(P, D, T, *run_dirs(flow, P, D, T))


def _compare(old, new):
    return compare(*(_load(FIXTURES / f"nangate45_gcd_{name}") for name in (old, new)))


def _copy(tmp_path, name="run"):
    shutil.copytree(BASE, tmp_path / name, copy_function=shutil.copyfile)
    return tmp_path / name


def _set(flow, stage, suffix, value):
    path = run_dirs(flow, P, D, T)[0] / f"{stage}.json"
    data = json.loads(path.read_text())
    keys = [k for k in data if k.endswith(suffix)]
    assert keys
    for k in keys:
        if value is None:
            del data[k]
        else:
            data[k] = value
    path.write_text(json.dumps(data))


def _edited(tmp_path, suffix, old, new):
    flows = _copy(tmp_path, "old"), _copy(tmp_path, "new")
    for flow, value in zip(flows, (old, new)):
        _set(flow, "6_report", suffix, value)
    return compare(*map(_load, flows))


def _kinds(c):
    return {x.label: x.kind for x in c.final}


def _main(old, new, *extra):
    return main(["compare", "--flow-dir", str(old), "--new-flow-dir", str(new), "--platform", P, "--design", D,
                 *extra])


def test_hold_to_drc():
    c = _compare("hold", "drc")
    assert exit_code(c) == 1
    assert c.worse == ("routed DRC 0 -> 9",)
    assert any(x.startswith("hold WS") for x in c.better) and any(x.startswith("hold TNS") for x in c.better)


def test_different_period_is_not_comparable():
    c = _compare("base", "hold")
    assert exit_code(c) == 3
    assert c.blocked == "clock period 0.46 -> 2"
    assert not c.worse and not c.better and not c.stages
    assert c.final and not any(x.kind for x in c.final)
    assert not any(x.startswith(("WORSE", "BETTER", "BY STAGE")) for x in lines(c))


@pytest.mark.parametrize("new, stop", [("util_75", "stops at 4_1_cts [ERROR DPL-0038]"),
                                       ("bad_verilog", "stops at 1_1_yosys_canonicalize [ERROR YOSYS-ERROR]")])
def test_new_stop_is_worse(new, stop):
    c = _compare("base", new)
    assert exit_code(c) == 1
    assert c.worse == (stop,)


def test_stop_gone_is_better_and_finals_are_not_compared():
    c = _compare("high_util", "base")
    assert exit_code(c) == 3
    assert c.better == ("no longer stops at 3_1_place_gp_skip_io [ERROR FLW-0024]",)
    assert all(x.old is None and not x.kind for x in c.final)


def test_cut_off_run_is_incomplete_not_worse():
    c = _compare("base", "killed_place")
    assert exit_code(c) == 3
    assert not c.worse
    assert c.missing == ("the new run did not finish 3_3_place_gp",)
    assert "WORSE: nothing found in what could be compared" in lines(c)


def test_copy_of_a_run(tmp_path, capsys):
    assert _main(BASE, _copy(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "WORSE: nothing beyond the thresholds" in out and "INCOMPLETE" not in out


def test_run_against_itself(capsys):
    assert _main(BASE, BASE) == 2
    assert "both runs are" in capsys.readouterr().err


def test_no_logs(tmp_path, capsys):
    assert _main(BASE, tmp_path) == 2
    assert "no logs at " in capsys.readouterr().err


@pytest.mark.parametrize("suffix, value", [("finish__timing__setup__ws", WS), ("finish__timing__setup__tns", TNS),
                                           ("finish__design__instance__area", AREA)])
@pytest.mark.parametrize("factor, labelled", [(1.04, False), (1.06, True), (0.96, False), (0.94, True)])
def test_threshold(tmp_path, suffix, value, factor, labelled):
    c = _edited(tmp_path, suffix, value, value * factor)
    assert bool(c.worse or c.better) == labelled


@pytest.mark.parametrize("old, new, kind", [(0.001, -0.001, "worse"), (-0.001, 0.001, "better"),
                                            (0.0, -0.001, "worse"), (0.001, 0.5, "")])
def test_sign_crossing(tmp_path, old, new, kind):
    assert _kinds(_edited(tmp_path, "finish__timing__setup__ws", old, new))["setup WS"] == kind


def test_final_hold_missing_in_one(tmp_path):
    new = _copy(tmp_path)
    _set(new, "6_report", "finish__timing__hold__ws", None)
    c = compare(_load(BASE), _load(new))
    assert exit_code(c) == 3
    assert "hold WS was not measured in the new run" in c.missing


def test_leftover_final_report_is_not_compared(tmp_path):
    new = _copy(tmp_path)
    with open(run_dirs(new, P, D, T)[0] / "4_1_cts.log", "a") as f:
        f.write("[ERROR XYZ-0001] boom\n")
    c = compare(_load(BASE), _load(new))
    assert exit_code(c) == 1
    assert all(x.new is None for x in c.final)


def test_same_sdc_different_logged_period(tmp_path):
    new = _copy(tmp_path)
    log = run_dirs(new, P, D, T)[0] / "1_2_yosys.log"
    canonical = log.with_name("1_1_yosys_canonicalize.log")
    for path in (log, canonical):
        path.write_text(path.read_text().replace("Setting clock period to 0.46", "Setting clock period to 2"))
    c = compare(_load(BASE), _load(new))
    assert c.blocked == "clock period 0.46 -> 2"
    assert exit_code(c) == 3


def _sdc(flow):
    return flow / "results" / P / D / T / "6_final.sdc"


def _rewrite(path, old, new):
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def _append(path, text):
    with open(path, "a") as f:
        f.write(text)


def _delay(value, port):
    return f"set_input_delay {value} -clock [get_clocks {{core_clock}}] -add_delay [get_ports {{{port}}}]\n"


def _log(flow, name):
    return run_dirs(flow, P, D, T)[0] / name


def _failing_pair(tmp_path):
    """Two copies where the new one has clearly better setup timing and more area."""
    old, new = _copy(tmp_path, "old"), _copy(tmp_path, "new")
    for flow, ws, area in ((old, WS, AREA), (new, WS / 2, AREA * 1.1)):
        _set(flow, "6_report", "finish__timing__setup__ws", ws)
        _set(flow, "6_report", "finish__design__instance__area", area)
    return old, new


def _assert_timing_unlabelled(c):
    assert exit_code(c) == 1
    assert [x.split()[0] for x in c.worse] == ["area"] and not c.better
    assert "timing not compared: constraints differ" in c.missing
    assert not any(x.label.startswith(("setup", "hold")) for _, changes in c.stages for x in changes)


def test_relaxed_io_delay_labels_no_timing(tmp_path):
    old, new = _failing_pair(tmp_path)
    _append(_sdc(old), _delay("0.0920", "a[0]"))
    _append(_sdc(new), _delay("0.0100", "a[0]"))
    _assert_timing_unlabelled(compare(_load(old), _load(new)))


@pytest.mark.parametrize("periods", [(None, "0.9"), ("0.9", "0.8")])
def test_second_clock_labels_no_timing(tmp_path, periods):
    old, new = _failing_pair(tmp_path)
    for flow, period in zip((old, new), periods):
        if period:
            _append(_sdc(flow), f"create_clock -name other -period {period} [get_ports {{clk2}}]\n")
    _assert_timing_unlabelled(compare(_load(old), _load(new)))


def test_identical_multi_clock_sdcs_are_labelled(tmp_path):
    old, new = _failing_pair(tmp_path)
    for flow in (old, new):
        _append(_sdc(flow), "create_clock -name other -period 0.9 [get_ports {clk2}]\n")
    assert any(x.startswith("setup WS") for x in compare(_load(old), _load(new)).better)


def test_added_port_is_not_a_constraint_change(tmp_path):
    old, new = _failing_pair(tmp_path)
    _append(_sdc(old), _delay("0.0920", "a[0]"))
    _append(_sdc(new), _delay("0.0920", "a[0]") + _delay("0.0920", "extra[0]"))
    c = compare(_load(old), _load(new))
    assert any(x.startswith("setup WS") for x in c.better)
    assert not any("constraints" in x for x in c.missing)


@pytest.mark.parametrize("fixture", sorted(p.name for p in FIXTURES.iterdir() if (p / "logs").is_dir()))
def test_fixtures_have_no_stale_stages(fixture):
    for logs in (FIXTURES / fixture / "logs").glob("*/*/*"):
        platform, design, tag = logs.parts[-3:]
        assert not ingest(platform, design, tag, *run_dirs(FIXTURES / fixture, platform, design, tag)).stale


def test_files_of_later_steps_left_from_an_earlier_run(tmp_path):
    new = _copy(tmp_path)
    for path in (new / "logs" / P / D / T).iterdir():
        if path.name >= "4":
            os.utime(path, (path.stat().st_atime, path.stat().st_mtime - 3600))
    c = compare(_load(BASE), _load(new))
    assert exit_code(c) == 3
    assert all(x.new is None for x in c.final)
    assert any(x.startswith("the new run has files left from an earlier run") and "6_report" in x for x in c.missing)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_value_is_not_measured(tmp_path, value):
    c = _edited(tmp_path, "finish__timing__setup__ws", value, value)
    assert exit_code(c) == 3
    assert "setup WS was not measured in the old run and the new run" in c.missing
    assert "setup WS" not in _kinds(c)


def test_missing_gds_merge_is_listed_when_timing_fails(tmp_path):
    new = _copy(tmp_path)
    _log(new, "6_1_merge.log").unlink()
    _set(new, "6_report", "finish__timing__setup__ws", -1.0)
    c = compare(_load(BASE), _load(new))
    assert "the new run has no log of the GDS merge" in c.missing


def test_leftover_sdc_after_the_stop_is_not_used(tmp_path):
    new = _copy(tmp_path)
    _append(_log(new, "3_3_place_gp.log"), "[ERROR XYZ-0001] boom\n")
    _rewrite(_sdc(new), "-period 0.4600", "-period 2.0000")
    c = compare(_load(BASE), _load(new))
    assert c.blocked is None
    assert exit_code(c) == 1
    assert "timing not compared: constraints differ" not in c.missing


def _edit_floorplan(flow, pattern, new):
    path = _log(flow, "2_1_floorplan.log")
    text, count = re.subn(pattern, new, path.read_text())
    assert count
    path.write_text(text)


@pytest.mark.parametrize("was, shown", [("55", "core utilization 55% -> 45%, "),
                                        ("45", "core utilization 45% in both, ")])
def test_core_utilization(tmp_path, was, shown):
    old, new = _copy(tmp_path, "old"), _copy(tmp_path, "new")
    for flow, value in ((old, was), (new, "45")):
        _edit_floorplan(flow, r"using utilization: [\d.]+%", f"using utilization: {value}.00%")
    assert compare(_load(old), _load(new)).inputs.startswith(shown)


def test_core_utilization_missing(tmp_path):
    old, new = _copy(tmp_path, "old"), _copy(tmp_path, "new")
    for flow in (old, new):
        _edit_floorplan(flow, r".*IFP-0107.*\n", "")
    assert compare(_load(old), _load(new)).inputs.startswith("clock period ")


def test_earlier_stages_only_are_counted(tmp_path):
    old, new = _copy(tmp_path, "old"), _copy(tmp_path, "new")
    _set(new, "4_1_cts", "cts__timing__setup__ws", 1.0)
    out = lines(compare(_load(old), _load(new)))
    assert out[:2] == ["WORSE: nothing beyond the thresholds",
                       "BETTER: nothing at the final stage (1 earlier stage, below)"]


def test_one_sided_rows_are_collapsed():
    out = lines(_compare("base", "killed_place"))
    assert not any(x.endswith("-> -") or " - -> " in x for x in out)
    assert any(x.startswith("  only in the old run: setup WS ") for x in out)


def test_status_and_path_lines():
    out = lines(_compare("base", "util_75"))
    at = next(i for i, x in enumerate(out) if x.startswith("OLD: "))
    assert out[at:at + 4] == [
        "OLD: fails at 4_1_cts (setup)", f"  {run_dirs(FIXTURES / 'nangate45_gcd_base', P, D, T)[0]}",
        "NEW: stops at 4_1_cts [ERROR DPL-0038]", f"  {run_dirs(FIXTURES / 'nangate45_gcd_util_75', P, D, T)[0]}"]


def test_not_comparable_still_says_why_a_run_is_not_verified(tmp_path):
    old, new = _copy(tmp_path, "old"), _copy(tmp_path, "new")
    _set(new, "6_report", "timing__setup__ws", None)
    old_run, new_run = _load(old), _load(new)
    new_run = replace(new_run, sdcs={name: replace(sdc, clock=("core_clock", 2.0))
                                     for name, sdc in new_run.sdcs.items()})
    out = lines(compare(old_run, new_run))
    assert out[0].startswith("NOT COMPARABLE: clock period")
    assert "  the new run is not verified: no setup slack was measured at 6_report" in out
    assert "  the clock period is not known in both runs" not in out


@pytest.mark.parametrize("side,code", [("new", 3), ("old", 0)])
def test_merge_without_layout(tmp_path, side, code):
    flows = {name: _copy(tmp_path, name) for name in ("old", "new")}
    (flows[side] / "results" / P / D / T / "6_final.odb").write_text("x")
    c = compare(_load(flows["old"]), _load(flows["new"]))
    assert exit_code(c) == code
    assert c.missing == (("the new run is not verified: 6_1_merge has a log, but the results hold no complete "
                          "merged layout from this run",) if side == "new" else ())
    assert any(x.startswith("INCOMPLETE") for x in lines(c)) == (side == "new")


@pytest.mark.parametrize("layout", [True, False])
def test_says_when_the_new_layout_was_not_checked(tmp_path, layout):
    flows = [tmp_path / name for name in ("old", "new")]
    for flow in flows:
        shutil.copytree(FIXTURES / "nangate45_ibex_base" / "logs", flow / "logs", copy_function=shutil.copyfile)
    if layout:
        results = flows[1] / "results" / P / "ibex" / T
        results.mkdir(parents=True)
        (results / "6_final.gds").write_text("x")
    c = compare(*(ingest(P, "ibex", T, *run_dirs(flow, P, "ibex", T)) for flow in flows))
    assert exit_code(c) == 0
    assert ("  merged layout not checked" in lines(c)) != layout


def _fixture(name):
    return FIXTURES / f"nangate45_gcd_{name}"


def _html(old, new, out, capsys, *extra):
    capsys.readouterr()
    code = _main(old, new, "--html", str(out), *extra)
    return code, capsys.readouterr().out.splitlines()


def _assert_page_says_it_all(page, text, old, new):
    redact = redactor([("OLD_FLOW_DIR", old), ("NEW_FLOW_DIR", new)])
    cells = {row[0]: row for row in page.rows}
    final = False
    for line in text:
        row = re.match(r"  (.+?) +(\S+) -> (\S+)(?: (\(\S+%\)))?(?:  (worse|better))?$", line) if final else None
        if line == "FINAL":
            final = True
        elif row:
            label, old, new, growth, kind = row.groups()
            assert cells[label] == [label, old, new, " ".join(filter(None, (growth, kind)))]
        else:
            final = final and line.startswith("  only in ")
            assert _shown(redact(line)) in page.text


@pytest.mark.parametrize("old, new, code", [("hold", "drc", 1), ("base", "hold", 3), ("base", "killed_place", 3),
                                            ("base", None, 0)])
def test_html_says_what_the_text_says(tmp_path, capsys, old, new, code):
    flows = _fixture(old), _fixture(new) if new else _copy(tmp_path)
    capsys.readouterr()
    assert _main(*flows) == code
    text = capsys.readouterr().out.splitlines()
    out = tmp_path / "c.html"
    exit_status, printed = _html(*flows, out, capsys)
    assert exit_status == code
    assert printed == [*text, f"REPORT: {out}"]
    content = out.read_text()
    assert content.startswith(MARKER) and content.endswith("\n")
    page = Page(content)
    assert page.tags <= TAGS and page.attrs <= ATTRS
    _assert_page_says_it_all(page, text, *flows)
    assert not list(tmp_path.glob("*.tmp"))


def test_html_with_different_constraints_labels_no_timing(tmp_path, capsys):
    old, new = _failing_pair(tmp_path)
    _append(_sdc(old), _delay("0.0920", "a[0]"))
    _append(_sdc(new), _delay("0.0100", "a[0]"))
    code, text = _html(old, new, tmp_path / "c.html", capsys)
    assert code == 1
    page = Page((tmp_path / "c.html").read_text())
    assert "timing not compared: constraints differ" in page.text
    timing = [row for row in page.rows if row[0].startswith(("setup", "hold"))]
    assert timing and all(not row[-1] for row in timing)
    _assert_page_says_it_all(page, text[:-1], old, new)


def test_html_direction(tmp_path, capsys):
    for old, new, name in (("hold", "drc", "a.html"), ("drc", "hold", "b.html")):
        _html(_fixture(old), _fixture(new), tmp_path / name, capsys)
    a, b = (Page((tmp_path / name).read_text()) for name in ("a.html", "b.html"))
    assert ["routed DRC", "0", "9", "worse"] in a.rows
    assert ["routed DRC", "9", "0", "better"] in b.rows


def test_html_escapes_a_log_file_name(tmp_path, capsys):
    new = _copy(tmp_path)
    (run_dirs(new, P, D, T)[0] / "9_<img src=x onerror=alert(1)>.log").write_text("[ERROR XYZ-0001] <b>boom</b>\n")
    _, text = _html(BASE, new, tmp_path / "c.html", capsys)
    page = Page((tmp_path / "c.html").read_text())
    assert page.tags <= TAGS and page.attrs <= ATTRS
    assert "<img src=x onerror=alert(1)>" in page.text
    _assert_page_says_it_all(page, text[:-1], BASE, new)


@pytest.mark.parametrize("name, before, force", [("c.txt", None, False), ("c.html", f"{MARKER}\n", False),
                                                 ("c.html", "mine\n", True)])
def test_html_refused(tmp_path, capsys, name, before, force):
    out = tmp_path / name
    if before:
        out.write_text(before)
    assert _main(_fixture("hold"), _fixture("drc"), "--html", str(out), *["--force"] * force) == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("error: ") and not captured.out
    assert (out.read_text() if out.exists() else None) == before
    assert list(tmp_path.iterdir()) == ([out] if before else [])


def test_html_symlink_is_refused(tmp_path, capsys):
    target = tmp_path / "target.html"
    target.write_text(f"{MARKER}\n")
    out = tmp_path / "c.html"
    out.symlink_to(target)
    assert _main(_fixture("hold"), _fixture("drc"), "--html", str(out), "--force") == 2
    assert "is a symlink" in capsys.readouterr().err
    assert out.is_symlink() and target.read_text() == f"{MARKER}\n"


def test_force_needs_html(tmp_path, capsys):
    assert _main(_fixture("hold"), _fixture("drc"), "--force") == 2
    captured = capsys.readouterr()
    assert captured.err == "error: --force needs --html\n" and not captured.out


def test_force_replaces_an_earlier_page(tmp_path, capsys):
    out = tmp_path / "c.html"
    out.write_text(f"{MARKER}\nold\n")
    assert _html(_fixture("hold"), _fixture("drc"), out, capsys, "--force")[0] == 1
    assert "routed DRC" in out.read_text()
    assert list(tmp_path.iterdir()) == [out]


@pytest.mark.parametrize("blocked", [None, "clock period " + "<1>\x1b, " * 100 + "end"])
def test_html_does_not_cut_judgment_lines(blocked):
    long = "<a>\x07" + "x" * 1000 + "end"
    c = replace(_compare("hold", "drc"), blocked=blocked, worse=(long,), better=(long,), missing=(long,))
    page = Page(report.compare_html(c, "h", "now", []))
    judged = lines(c)[:lines(c).index(f"  {long}") + 1]
    assert max(map(len, judged)) > 400
    for line in judged:
        assert "".join(x if x.isprintable() else "\ufffd" for x in line.strip()) in page.chunks
    assert page.tags <= TAGS


def test_html_without_final_values_has_no_final_heading():
    c = _compare("hold", "drc")
    assert "Final" in Page(report.compare_html(c, "h", "now", [])).chunks
    page = Page(report.compare_html(replace(c, final=()), "h", "now", []))
    assert "Final" not in page.chunks and f"INPUTS: {c.inputs}" in page.chunks


def test_html_puts_inputs_before_final():
    c = _compare("hold", "drc")
    chunks = Page(report.compare_html(c, "h", "now", [])).chunks
    assert chunks.index(f"INPUTS: {c.inputs}") < chunks.index("Final")


@pytest.mark.parametrize("html", [False, True])
def test_path_that_is_not_utf8_keeps_the_exit_code(tmp_path, capsys, html):
    new = tmp_path / os.fsdecode(b"run\xff")
    shutil.copytree(_fixture("drc"), new, copy_function=shutil.copyfile)
    out = tmp_path / os.fsdecode(b"c\xff.html")
    assert _main(_fixture("hold"), new, *["--html", str(out)] * html) == 1
    printed = capsys.readouterr().out
    assert "run\\udcff" in printed
    assert (f"REPORT: {tmp_path}/c\\udcff.html\n" in printed) == html == out.exists()
