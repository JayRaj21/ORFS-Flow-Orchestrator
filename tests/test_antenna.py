import shutil
from pathlib import Path

import pytest
from test_drc import _cli, _copy, _dirs, _entry, _write
from test_verify import _log_error, _set

from flow_orchestrator import ingest as ingest_module
from flow_orchestrator.cli import main
from flow_orchestrator.ingest import ingest

DATA = Path(__file__).parent / "data" / "drt_antennas_riscv32i.log"
NETS = "detailedroute__antenna__violating__nets"
PINS = "detailedroute__antenna__violating__pins"
REPORT = "drt_antennas.log"
BRIEF = [
    "ANTENNA at 5_2_route (drt_antennas.log): 3 nets, 6 pins; over the limit: 6 side area on met3",
    "  worst: _5301_/B1 on net1399, met3 side area ratio 459.70, limit 400.00 (14.9% over)",
    "  nets: net1399 (1 pin), net1395 (3 pins), net1405 (2 pins)",
]


def _line(net, pin, cell, ratio, over, line):
    return (f"  {net} {pin} (sky130_fd_sc_hd__{cell}), met3 side area: {ratio}, limit 400.00,"
            f" {over}% over (drt_antennas.log:{line})")


LINES = [
    _line("net1399", "_5301_/B1", "a31oi_1", "459.70", "14.9", 520),
    _line("net1395", "_4949_/A", "nand3_1", "434.04", "8.5", 189),
]


def _pair(ratio=500, required=400, kind="Side area", marked=True, label=None):
    label = label or ("Cumulative" if kind.startswith("Cumulative") else "Partial")
    mark = " (VIOLATED)" if marked else " "
    return f"      {label} area ratio: {ratio}\n      Required ratio: {required} ({kind}){mark}\n"


def _layer(name, *pairs):
    return f"    Layer: {name}\n" + "".join(pairs or (_pair(),)) + "\n"


def _pin(name, *layers, cell="cell"):
    return f"  Pin:   {name} ({cell})\n" + "".join(layers or (_layer("met3"),))


def _net(name, *pins):
    return f"Net: {name}\n" + "".join(pins or (_pin("u/A"),)) + "\n"


@pytest.fixture
def gcd(tmp_path):
    flow = _copy(tmp_path, "gcd_drc")
    logs, reports = _dirs(flow)
    _set(logs, "5_2_route", "detailedroute__route__drc_errors", 0)
    _set(logs, "5_2_route", NETS, 3)
    _set(logs, "5_2_route", PINS, 6)
    shutil.copyfile(DATA, reports / REPORT)
    return flow


def _report(flow, content, nets=1, pins=1):
    logs, reports = _dirs(flow)
    (reports / REPORT).write_bytes(content.encode("latin-1"))
    _set(logs, "5_2_route", NETS, nets)
    _set(logs, "5_2_route", PINS, pins)


def _parsed(flow):
    return ingest("nangate45", "gcd", "base", *_dirs(flow)).antennas


def _block(out):
    at = next((i for i, x in enumerate(out) if x.startswith("ANTENNA")), len(out))
    return [x for x in out[at:] if not x.startswith("Full detail")]


def test_brief(gcd, capsys):
    code, out = _cli(gcd, capsys)
    assert code == 1 and _block(out) == BRIEF


def test_verbose(gcd, capsys):
    out = _block(_cli(gcd, capsys, "--verbose")[1])
    assert out[:5] == BRIEF + LINES
    assert [x.rsplit(":", 1)[1] for x in out[5:]] == ["255)", "321)", "1113)", "1523)"]
    assert ["8.5% over" in x for x in out[5:]] == [True, True, False, False]
    assert all("6.8% over" in x for x in out[7:])


def test_parser(gcd):
    found = _parsed(gcd)
    assert [v.line for v in found] == [189, 255, 321, 520, 1113, 1523]
    assert {(v.layer, v.kind, v.required) for v in found} == {("met3", "side area", 400.0)}


@pytest.mark.parametrize("nets,pins", [(2, 6), (3, 5)])
def test_count_mismatch(gcd, capsys, nets, pins):
    _set(_dirs(gcd)[0], "5_2_route", NETS, nets)
    _set(_dirs(gcd)[0], "5_2_route", PINS, pins)
    code, out = _cli(gcd, capsys, "--verbose")
    assert code == 1 and not _block(out)
    assert (f"  {REPORT} has 3 nets and 6 pins with violations, not the {nets} and {pins} counted,"
            " so no detail is given") in out


def test_empty_report(gcd, capsys):
    _report(gcd, "", nets=3, pins=6)
    assert _parsed(gcd) == ()
    out = _cli(gcd, capsys)[1]
    assert f"  {REPORT} has 0 nets and 0 pins with violations, not the 3 and 6 counted, so no detail is given" in out


def test_pins_not_counted(gcd, capsys):
    metrics = _dirs(gcd)[0] / "5_2_route.json"
    metrics.write_text(metrics.read_text().replace(PINS, "unused"))
    code, out = _cli(gcd, capsys, "--verbose")
    assert code == 1 and not _block(out) and not [x for x in out if "no detail" in x]


def test_several_marks_on_one_pin(gcd, capsys):
    _report(gcd, _net("n", _pin("u/A", _layer("met1", _pair(), _pair(kind="Gate area")), _layer("met2"))))
    out = _block(_cli(gcd, capsys, "--verbose")[1])
    assert "1 net, 1 pin;" in out[0] and out[2] == "  nets: n (1 pin)"
    assert len(out) == 6


@pytest.mark.parametrize("kind", ["Gate area", "Cumulative area", "Cumulative side area"])
def test_other_kinds(gcd, kind):
    _report(gcd, _net("n", _pin("u/A", _layer("met3", _pair(ratio=400, kind=kind)))))
    assert [v.kind for v in _parsed(gcd)] == [kind.lower()]


def test_negative_unmarked_ratio_is_understood(gcd):
    _report(gcd, _net("n", _pin("u/A", _layer("met3", _pair(ratio=-1.5, required=0, marked=False)))))
    assert _parsed(gcd) == ()


@pytest.mark.parametrize("content", [
    _net("n") + "something else\n",
    _pin("u/A"),
    "Net: n\n" + _layer("met3"),
    "Net: n\n  Pin:   u/A (cell)\n" + _pair(),
    "Net: n\n  Pin:   u/A (cell)\n    Layer: met3\n      Required ratio: 400 (Side area)\n",
    _net("n", _pin("u/A", _layer("met3", "      Partial area ratio: 1\n\n"), _layer("met4"))),
    _net("n") + "Net: m\n  Pin:   u/A (cell)\n    Layer: met3\n      Partial area ratio: 1\n",
    _net("n", _pin("u/A", _layer("met3", _pair(label="Cumulative")))),
    _net("n", _pin("u/A", _layer("met3", _pair(kind="Cumulative area", label="Partial")))),
    _net("n") + _net("n"),
    _net("n", _pin("u/A"), _pin("u/A")),
    _net("n", _pin("u/A", _layer("met3"), _layer("met3"))),
    _net("n", _pin("u/A", _layer("met3", _pair(ratio="nan")))),
    _net("n", _pin("u/A", _layer("met3", _pair(ratio="9" * 400)))),
    _net("n", _pin("u/A", _layer("met3", _pair(required="9" * 400, marked=False)))),
    _net("n", _pin("u/A", _layer("met3", _pair(required="0.00")))),
    _net("n", _pin("u/A", _layer("met3", _pair(ratio=399)))),
    _net("n").replace("    Layer", "  Layer"),
    _net("x" * 5000),
    "\0\1\2\xff",
    None,
])
def test_unreadable(gcd, capsys, content):
    if content is None:
        (_dirs(gcd)[1] / REPORT).unlink()
    else:
        _report(gcd, content)
    assert _parsed(gcd) is None
    code, out = _cli(gcd, capsys)
    assert code == 1 and not _block(out) and not [x for x in out if "no detail" in x]


def test_oversized_report_is_not_cut_and_read(gcd, monkeypatch):
    size = DATA.stat().st_size
    monkeypatch.setattr(ingest_module, "_REPORT_LIMIT", size)
    assert len(_parsed(gcd)) == 6
    monkeypatch.setattr(ingest_module, "_REPORT_LIMIT", size - 1)
    assert _parsed(gcd) is None


def test_many_kinds_nets_and_violations_are_cut_short(gcd, capsys):
    pins = [_pin("u/A", _layer(f"met{i}")) for i in range(4)]
    nets = [_net(f"n{i}", pin) for i, pin in enumerate(pins)]
    nets.append(_net("n4", *(_pin(f"u{i}/A") for i in range(6))))
    _report(gcd, "".join(nets), nets=5, pins=10)
    brief = _block(_cli(gcd, capsys)[1])
    assert brief[0].endswith("over the limit: 7 side area on met3, 1 side area on met0, 1 side area on met1,"
                             " and 1 more kind")
    assert brief[2] == "  nets: n0 (1 pin), n1 (1 pin), n2 (1 pin), n3 (1 pin), and 1 more"
    out = _block(_cli(gcd, capsys, "--verbose")[1])
    assert out[0].endswith("1 side area on met2") and len(out) == 13
    assert not [x for x in out if "more violation" in x]
    _report(gcd, "".join(nets) + _net("n5"), nets=6, pins=11)
    out = _block(_cli(gcd, capsys, "--verbose")[1])
    assert len(out) == 14 and out[-1] == f"  1 more violation in {REPORT}"


def test_control_characters_are_replaced(gcd, capsys):
    _report(gcd, _net("n\x1b[2J", _pin("u\x07/A", _layer("m\x9b"), cell="c\x1b")))
    out = _block(_cli(gcd, capsys, "--verbose")[1])
    assert len(out) == 4 and all(x.isprintable() for x in out)
    assert out[2] == "  nets: n?[2J (1 pin)"


def test_not_shown_for_a_count_from_a_later_step(gcd, capsys):
    (_dirs(gcd)[0] / "5_3_fillcell.json").write_text('{"antenna__violating__nets": 3}')
    code, out = _cli(gcd, capsys, "--verbose")
    assert code == 1 and "5_3_fillcell" in out[1] and not _block(out)


def test_not_shown_with_a_logged_error_elsewhere(gcd, capsys):
    _log_error(_dirs(gcd)[0], "6_report", "XYZ-0001")
    assert not _block(_cli(gcd, capsys, "--verbose")[1])


def test_drc_block_comes_first(gcd, capsys):
    _write(gcd, _entry())
    out = _cli(gcd, capsys)[1]
    drc = next(i for i, x in enumerate(out) if x.startswith("ROUTING DRC"))
    assert drc < out.index(BRIEF[0])


def test_html(gcd, tmp_path):
    _report(gcd, _net("<script>alert(1)</script>"))
    page = tmp_path / "out.html"
    main(["report", "--flow-dir", str(gcd), "--platform", "nangate45", "--design", "gcd", "-o", str(page)])
    text = page.read_text()
    assert "<script>" not in text and "&lt;script&gt;" in text
    at = text.index("u/A (cell), met3 side area")
    opened = text.rindex("<details>", 0, at)
    assert "</details>" not in text[opened:at] and "<details open" not in text
