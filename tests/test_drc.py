import shutil

import pytest
from test_fixtures import FIXTURES
from test_verify import _log_error, _set

from flow_orchestrator import ingest as ingest_module
from flow_orchestrator.cli import main
from flow_orchestrator.ingest import ingest, run_dirs

DRC = "detailedroute__route__drc_errors"
REPORT = "5_route_drc.rpt"
BRIEF = [
    "ROUTING DRC at 5_2_route (5_route_drc.rpt): 8 Short on metal2, 1 Cut Spacing on via4",
    "  6 separate places, from (11.65, 6.195) to (31.1, 36.26)",
    "  between: _293_ and _416_ (2), _120_ and _191_ (2), _158_ and _247_ (2), and 3 more",
]
PLACES = [
    "  metal2 (11.65, 6.195) - (11.72, 6.44): 2 Short, _293_ and _416_ (5_route_drc.rpt:1)",
    "  metal2 (26.66, 10.64) - (26.73, 10.78): 2 Short, _120_ and _191_ (5_route_drc.rpt:10)",
    "  metal2 (31.03, 17.78) - (31.1, 17.885): 2 Short, _158_ and _247_ (5_route_drc.rpt:19)",
    "  metal2 (21.53, 13.195) - (21.6, 13.265): 1 Short, _074_ and _075_ (5_route_drc.rpt:7)",
    "  metal2 (31.03, 6.93) - (31.1, 7.07): 1 Short, net49 and VSS (5_route_drc.rpt:16)",
    "  via4 (14.445, 36.12) - (14.585, 36.26): 1 Cut Spacing, req_msg[14] and req_msg[30] (5_route_drc.rpt:25)",
]


# entries as OpenROAD wrote them: obstructions have no name, and one may end the line
OBSTRUCTED = (
    "violation type: Metal Spacing\n"
    "\tsrcs: obstruction:  obstruction:  obstruction:  net:net78\n"
    "\tbbox = (14.9500, 20.3000) - (15.0000, 20.5800) on Layer metal1\n",
    "violation type: Metal Spacing\n"
    "\tsrcs: obstruction:  obstruction:  obstruction:  net:dpath.a_lt_b$in0\\[8\\]\n"
    "\tbbox = (14.9500, 18.4800) - (15.0000, 18.6200) on Layer metal2\n",
    "violation type: Short\n"
    "\tsrcs: obstruction:  net:_001_ obstruction: \n"
    "\tbbox = (16.0200, 23.3800) - (16.0900, 23.5200) on Layer metal2\n",
    "violation type: Short\n"
    "\tsrcs: obstruction:  net:_001_ obstruction: \n"
    "\tbbox = (19.2500, 21.5600) - (19.3200, 21.7000) on Layer metal2\n",
)


def _copy(tmp_path, design):
    flow = tmp_path / design
    shutil.copytree(FIXTURES / f"nangate45_{design}", flow, copy_function=shutil.copyfile)
    return flow


@pytest.fixture
def gcd(tmp_path):
    return _copy(tmp_path, "gcd_drc")


def _dirs(flow, design="gcd"):
    return run_dirs(flow, "nangate45", design, "base")


def _cli(flow, capsys, *extra, design="gcd"):
    code = main(["diagnose", "--flow-dir", str(flow), "--platform", "nangate45", "--design", design, *extra])
    return code, capsys.readouterr().out.splitlines()


def _entry(box=(0, 0, 1, 1), layer="metal2", srcs="net:a net:b", rule="Short"):
    x1, y1, x2, y2 = box
    return f"violation type: {rule}\n\tsrcs: {srcs}\n\tbbox = ({x1}, {y1}) - ({x2}, {y2}) on Layer {layer}\n"


def _write(flow, *entries, count=None):
    logs, reports = _dirs(flow)
    (reports / REPORT).write_text("".join(entries))
    _set(logs, "5_2_route", DRC, len(entries) if count is None else count)


def _block(out):
    at = next((i for i, x in enumerate(out) if x.startswith("ROUTING DRC")), len(out))
    return [x for x in out[at:] if not x.startswith("Full detail")]


def test_brief(gcd, capsys):
    code, out = _cli(gcd, capsys)
    assert code == 1 and len(out) == 7
    assert out[3:6] == BRIEF


def test_verbose(gcd, capsys):
    code, out = _cli(gcd, capsys, "--verbose")
    assert code == 1
    assert _block(out) == BRIEF + PLACES


def test_places_of_a_longer_report(tmp_path, capsys):
    flow = _copy(tmp_path, "aes_base")
    logs, reports = _dirs(flow, "aes")
    shutil.copyfile(reports / f"{REPORT}-5.rpt", reports / REPORT)
    _set(logs, "5_2_route", DRC, 7)
    out = _block(_cli(flow, capsys, "--verbose", design="aes")[1])
    assert out[0].endswith("6 Short on metal2, 1 Metal Spacing on metal2")
    assert out[1].startswith("  4 separate places, ")
    places = [x for x in out if x.startswith("  metal2 ")]
    assert len(places) == 4 and "4 Short, net6495 and net6435" in places[0]


def test_setup_failure_comes_first_and_brief_stays_short(gcd, capsys):
    _set(_dirs(gcd)[0], "6_report", "timing__setup__ws", -0.1)
    out = _cli(gcd, capsys)[1]
    at = out.index(BRIEF[0])
    assert any("setup" in x for x in out[:at]) and len(out) <= 15


def test_mid_route_reports_are_not_read(capsys):
    fx = FIXTURES / "nangate45_aes_base"
    assert ingest("nangate45", "aes", "base", *_dirs(fx, "aes")).drc == ()
    assert not _block(_cli(fx, capsys, design="aes")[1])


@pytest.mark.parametrize("entries,found", [((), "0 violations"), ((_entry(),), "1 violation")])
def test_count_mismatch(gcd, capsys, entries, found):
    _write(gcd, *entries, count=9)
    code, out = _cli(gcd, capsys)
    assert code == 1
    assert f"  {REPORT} has {found}, not the 9 counted, so no detail is given" in out
    assert not _block(out)


@pytest.mark.parametrize("content", [
    _entry() + "something else\n",
    _entry() + "violation type: Short\n\tsrcs: net:a\n",
    "\0\1\2\xff",
    _entry(box=("nan", 0, 1, 1)),
    _entry(box=(2, 0, 1, 1)),
    _entry(srcs="a"),
    "\tsrcs: net:a\n" + _entry(),
    _entry(srcs="obstruction: x"),
    "\tcomment: x\n" + _entry(),
    _entry().replace("\tsrcs", "\tcomment: x\n\tsrcs"),
    _entry() + "\tcomment: x\n",
    _entry().replace("\tbbox", "\tcomment: x\n\tcomment: y\n\tbbox"),
    _entry(rule="x" * 5000),
    None,
])
def test_unreadable(gcd, capsys, content):
    report = _dirs(gcd)[1] / REPORT
    if content is None:
        report.unlink()
    else:
        report.write_bytes(content.encode("latin-1"))
    assert ingest("nangate45", "gcd", "base", *_dirs(gcd)).drc is None
    code, out = _cli(gcd, capsys)
    assert code == 1 and not _block(out) and not [x for x in out if "no detail" in x]


def test_oversized_report_is_not_cut_and_read(gcd, monkeypatch):
    size = (_dirs(gcd)[1] / REPORT).stat().st_size
    monkeypatch.setattr(ingest_module, "_REPORT_LIMIT", size)
    assert len(ingest("nangate45", "gcd", "base", *_dirs(gcd)).drc) == 9
    monkeypatch.setattr(ingest_module, "_REPORT_LIMIT", size - 1)
    assert ingest("nangate45", "gcd", "base", *_dirs(gcd)).drc is None


@pytest.mark.parametrize("srcs,line", [
    ("net:a", "  between: a (1)"),
    ("inst:u1 net:a", "  between: instance u1 and a (1)"),
    ("obs:x", "  between: obs:x (1)"),
    ("net:a net:b net:c net:d net:e net:f", "  between: a, b, c, d and 2 more (1)"),
    ("", None),
])
def test_sources(gcd, capsys, srcs, line):
    _write(gcd, _entry(srcs=srcs))
    out = _block(_cli(gcd, capsys, "--verbose")[1])
    assert out[1] == "  1 place, from (0, 0) to (1, 1)"
    assert [x for x in out if x.startswith("  between:")] == ([line] if line else [])
    if not line:
        assert out[2] == f"  metal2 (0, 0) - (1, 1): 1 Short ({REPORT}:1)"


def test_obstructions_without_a_name(gcd, capsys):
    _write(gcd, *OBSTRUCTED)
    out = _block(_cli(gcd, capsys, "--verbose")[1])
    assert out[2] == ("  between: an obstruction and _001_ (2), an obstruction and net78 (1),"
                      r" an obstruction and dpath.a_lt_b$in0\[8\] (1)")
    assert out[3].endswith(f"1 Metal Spacing, an obstruction and net78 ({REPORT}:1)")
    assert len(out) == 7 and all(x.count("an obstruction") == 1 for x in out[3:])


@pytest.mark.parametrize("comment", ["\tcomment: Recheck\n", "\tcomment: \n"])
def test_comment_is_ignored(gcd, capsys, comment):
    entry = _entry().replace("\tbbox", comment + "\tbbox")
    _write(gcd, entry, entry)
    assert _block(_cli(gcd, capsys)[1])[2] == "  between: a and b (2)"


def test_control_characters_are_replaced(gcd, capsys):
    _write(gcd, _entry(srcs="net:a\x1b[2J inst:u\x07", rule="Sh\tort\x1b", layer="m\x9b"))
    out = _block(_cli(gcd, capsys, "--verbose")[1])
    assert all(x.isprintable() for x in out)
    assert out[0].endswith("1 Sh?ort? on m?")
    assert out[2] == "  between: a?[2J and instance u? (1)"


@pytest.mark.parametrize("entries,places", [
    ((_entry(), _entry(box=(1, 1, 2, 2))), "1 place"),
    ((_entry(), _entry(layer="metal3")), "2 separate places"),
    ((_entry(), _entry(box=(2, 0, 3, 1)), _entry(box=(1, 0, 2, 1))), "1 place"),
])
def test_grouping(gcd, capsys, entries, places):
    _write(gcd, *entries)
    assert _block(_cli(gcd, capsys)[1])[1].startswith(f"  {places}, from ")


def test_many_kinds_and_places_are_cut_short(gcd, capsys):
    _write(gcd, *(_entry(box=(i * 2, 0, i * 2 + 1, 1), rule=f"R{i}") for i in range(11)))
    assert _block(_cli(gcd, capsys)[1])[0].endswith("1 R0 on metal2, 1 R1 on metal2, 1 R2 on metal2, and 8 more kinds")
    out = _block(_cli(gcd, capsys, "--verbose")[1])
    assert "1 R10 on metal2" in out[0]
    assert len([x for x in out if x.startswith("  metal2 ")]) == 10
    assert out[-1] == f"  1 more place in {REPORT}"


def test_too_many_violations_to_group(gcd, capsys):
    _write(gcd, *[_entry()] * 2001)
    out = _block(_cli(gcd, capsys, "--verbose")[1])
    assert out[1:] == ["  from (0, 0) to (1, 1)", "  between: a and b (2001)"]


def test_not_shown_with_a_logged_error_elsewhere(gcd, capsys):
    _log_error(_dirs(gcd)[0], "6_report", "XYZ-0001")
    assert not _block(_cli(gcd, capsys, "--verbose")[1])


def test_not_shown_for_a_count_from_a_later_step(gcd, capsys):
    logs = _dirs(gcd)[0]
    (logs / "5_3_fillcell.json").write_text('{"route__drc_errors": 9}')
    code, out = _cli(gcd, capsys, "--verbose")
    assert code == 1 and "5_3_fillcell" in out[1] and not _block(out)


def test_html(gcd, tmp_path):
    _write(gcd, _entry(srcs="net:<script>alert(1)</script>"))
    page = tmp_path / "out.html"
    main(["report", "--flow-dir", str(gcd), "--platform", "nangate45", "--design", "gcd", "-o", str(page)])
    text = page.read_text()
    assert "<script>" not in text and "&lt;script&gt;" in text
    at = text.index("metal2 (0, 0) - (1, 1)")
    opened = text.rindex("<details>", 0, at)
    assert "</details>" not in text[opened:at] and "<details open" not in text
