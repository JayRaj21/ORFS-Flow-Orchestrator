import json
import shutil
from pathlib import Path

import pytest

from flow_orchestrator import causes, cli
from flow_orchestrator.diagnosis import Diagnosis, first_failure
from flow_orchestrator.ingest import ingest

FIXTURES = Path(__file__).parent / "fixtures"
CASES = sorted(p.parent for p in FIXTURES.glob("*/MANIFEST.json")
               if not p.parent.name.endswith((".tmp", ".old")))
MARK = "LIKELY SET EARLIER"
EXPECTED_LINKS = {
    "nangate45_gcd_util_75": "2_1_floorplan",
    "nangate45_gcd_high_util": "2_1_floorplan",
    "nangate45_gcd_min_layer_6": "5_1_grt",
}

UTIL_75 = [
    "LIKELY SET EARLIER: 2_1_floorplan (for DPL-0038 at 4_1_cts): core area 824.6 um^2 logged at 2_1_floorplan"
    " is unchanged at 4_1_cts, where utilization reached 103.2%",
    "  observed 2_1_floorplan.log:15: [INFO IFP-0107] Defining die area using utilization: 75.00% and aspect ratio: 1.",
    "  observed 2_1_floorplan.log:20: [INFO IFP-0102] Core area: 824.600 um^2",
    "  observed 2_1_floorplan.log:22: [INFO IFP-0104] Effective utilization: 0.804",
    "  observed 3_5_place_dp.log:11: [INFO DPL-0006] Core area: 824.60 um^2, Instances area: 699.05 um^2,"
    " Utilization: 84.8%",
    "  observed 4_1_cts.log:163: [INFO DPL-0006] Core area: 824.60 um^2, Instances area: 850.67 um^2,"
    " Utilization: 103.2%",
    "  (inferred) The core size fixed at 2_1_floorplan did not change, and cell area added up to 4_1_cts no longer"
    " fit in it; both a small core (floorplan sizing) and cell-area growth inside 4_1_cts are likely contributors",
]
HIGH_UTIL = [
    "LIKELY SET EARLIER: 2_1_floorplan (for FLW-0024 at 3_1_place_gp_skip_io): logged design utilization was"
    " 100% at 2_1_floorplan and 102% at 2_4_floorplan_pdn, before 3_1_place_gp_skip_io",
    "  observed 2_1_floorplan.log:15: [INFO IFP-0107] Defining die area using utilization: 95.00% and aspect ratio: 1.",
    "  observed 2_1_floorplan.log:20: [INFO IFP-0102] Core area: 660.744 um^2",
    "  observed 2_1_floorplan.log:22: [INFO IFP-0104] Effective utilization: 1.004",
    "  observed 2_1_floorplan.log:73: Design area 663 um^2 100% utilization.",
    "  observed 2_4_floorplan_pdn.log:11: Design area 673 um^2 102% utilization.",
    "  (inferred) A core already logged as full at 2_1_floorplan is a likely cause; 3_1_place_gp_skip_io"
    " is where ORFS computes the placement density and refuses it",
]
MIN_LAYER_6 = [
    "LIKELY SET EARLIER: 5_1_grt (for DRT-0155 at 5_2_route): global routing logged layers metal4 to metal10,"
    " but detailed routing allows metal6 to metal10",
    "  observed 5_1_grt.log:104: [INFO GRT-0020] Min routing layer: metal4",
    "  observed 5_1_grt.log:105: [INFO GRT-0021] Max routing layer: metal10",
    "  (inferred) The rejected guide was written by global routing at 5_1_grt, which used a different layer"
    " range, so the layer settings seen there are a likely cause",
]
GOLDEN = {
    "nangate45_gcd_util_75": UTIL_75,
    "nangate45_gcd_high_util": HIGH_UTIL,
    "nangate45_gcd_min_layer_6": MIN_LAYER_6,
}


def _ident(fx):
    m = json.loads((fx / "MANIFEST.json").read_text())
    return m["platform"], m["design"], m["tag"]


def _diagnose(fx, capsys):
    p, d, t = _ident(fx)
    rc = cli.main(["diagnose", "--verbose", "--flow-dir", str(fx), "--platform", p, "--design", d, "--tag", t])
    return rc, capsys.readouterr().out


def _copy(name, tmp_path):
    dst = tmp_path / name
    shutil.copytree(FIXTURES / name, dst, copy_function=shutil.copyfile)
    return dst


def _logfile(fx, name):
    p, d, t = _ident(fx)
    return fx / "logs" / p / d / t / name


def _edit(fx, name, lineno, fn):
    path = _logfile(fx, name)
    lines = path.read_text().splitlines(keepends=True)
    lines[lineno - 1] = fn(lines[lineno - 1])
    path.write_text("".join(lines))


def _delete(fx, name, lineno):
    path = _logfile(fx, name)
    lines = path.read_text().splitlines(keepends=True)
    del lines[lineno - 1]
    path.write_text("".join(lines))


def _cli(tmp_path, files, capsys):
    d = tmp_path / "logs" / "p" / "d" / "t"
    d.mkdir(parents=True)
    for name, body in files.items():
        (d / name).write_text(body if isinstance(body, str) else json.dumps(body))
    rc = cli.main(["diagnose", "--verbose", "--flow-dir", str(tmp_path), "--platform", "p",
                   "--design", "d", "--tag", "t"])
    return rc, capsys.readouterr().out


def _block(out):
    lines = out.splitlines()
    for i, line in enumerate(lines):
        if line.startswith(MARK):
            return lines[i:]
    return None


@pytest.mark.parametrize("name", sorted(GOLDEN))
def test_golden_blocks(name, capsys):
    rc, out = _diagnose(FIXTURES / name, capsys)
    assert rc == 1
    block = _block(out)
    assert block == GOLDEN[name]
    assert block[0].startswith(f"{MARK}: {EXPECTED_LINKS[name]} ")


@pytest.mark.parametrize("fx", CASES, ids=lambda p: p.name)
def test_only_expected_fixtures_link(fx, capsys):
    _, out = _diagnose(fx, capsys)
    assert out.count(MARK) == (1 if fx.name in EXPECTED_LINKS else 0)


@pytest.mark.parametrize("fx", CASES, ids=lambda p: p.name)
def test_links_are_strictly_additive(fx, capsys, monkeypatch):
    rc, out = _diagnose(fx, capsys)
    monkeypatch.setattr(causes, "find_links", lambda run, dx: [])
    rc0, out0 = _diagnose(fx, capsys)
    assert rc == rc0
    block = _block(out)
    stripped = out if block is None else "\n".join(out.splitlines()[: len(out.splitlines()) - len(block)]) + "\n"
    assert stripped == out0


def _assert_no_link(fx, capsys):
    rc, out = _diagnose(fx, capsys)
    assert rc == 1
    assert MARK not in out


def test_util_75_missing_floorplan_core_gives_no_link(tmp_path, capsys):
    fx = _copy("nangate45_gcd_util_75", tmp_path)
    _delete(fx, "2_1_floorplan.log", 20)
    _assert_no_link(fx, capsys)


def test_util_75_core_mismatch_gives_no_link(tmp_path, capsys):
    fx = _copy("nangate45_gcd_util_75", tmp_path)
    _edit(fx, "4_1_cts.log", 163, lambda s: s.replace("824.60 um^2, Instances", "900.00 um^2, Instances"))
    _assert_no_link(fx, capsys)


def test_util_75_utilization_below_100_gives_no_link(tmp_path, capsys):
    fx = _copy("nangate45_gcd_util_75", tmp_path)
    _edit(fx, "4_1_cts.log", 163, lambda s: s.replace("103.2%", "99.0%"))
    _assert_no_link(fx, capsys)


def test_high_util_last_stage_below_100_gives_no_link(tmp_path, capsys):
    fx = _copy("nangate45_gcd_high_util", tmp_path)
    _edit(fx, "2_4_floorplan_pdn.log", 11, lambda s: s.replace("102%", "98%"))
    _assert_no_link(fx, capsys)


def test_high_util_onset_walk_stops_at_first_line_of_the_run(tmp_path, capsys):
    fx = _copy("nangate45_gcd_high_util", tmp_path)
    _edit(fx, "2_1_floorplan.log", 73, lambda s: s.replace("100%", "98%"))
    _, out = _diagnose(fx, capsys)
    assert _block(out)[0].startswith(f"{MARK}: 2_2_floorplan_macro (for FLW-0024")


def test_min_layer_6_matching_range_gives_no_link(tmp_path, capsys):
    fx = _copy("nangate45_gcd_min_layer_6", tmp_path)
    _edit(fx, "5_1_grt.log", 104, lambda s: s.replace("metal4", "metal6"))
    _assert_no_link(fx, capsys)


FLOORPLAN = "[INFO IFP-0102] Core area:     100.000 um^2\n"
DPL_OVER = "[INFO DPL-0006] Core area: 100.00 um^2, Instances area: 101.50 um^2, Utilization: 101.5%\n"
DPL_ERR = "[ERROR DPL-0038] Utilization greater than 100%, impossible to legalize\n"


def test_synthetic_positive_carries_line_numbers(tmp_path, capsys):
    rc, out = _cli(tmp_path, {
        "2_1_floorplan.log": "noise\n" + FLOORPLAN,
        "4_1_cts.log": "a\nb\n" + DPL_OVER + DPL_ERR,
    }, capsys)
    assert rc == 1
    block = _block(out)
    assert block[0].startswith(f"{MARK}: 2_1_floorplan (for DPL-0038 at 4_1_cts)")
    assert block[1] == "  observed 2_1_floorplan.log:2: [INFO IFP-0102] Core area: 100.000 um^2"
    assert block[2].startswith("  observed 4_1_cts.log:3: [INFO DPL-0006]")
    assert sum(1 for line in block if line.startswith(MARK)) == 1


@pytest.mark.parametrize("files", [
    {"2_1_floorplan.log": FLOORPLAN,
     "4_1_cts.log": DPL_OVER + DPL_ERR.replace("[ERROR", "[WARNING")},
    {"2_1_floorplan.log": FLOORPLAN,
     "4_1_cts.log": DPL_OVER + "[ERROR ZZZ-0001] unrelated\n"},
    {"2_1_floorplan.log": "Design area 100 um^2 82% utilization.\n",
     "3_1_place_gp_skip_io.log": "[ERROR FLW-0024] Place density exceeds 1.0\n"},
    {"5_1_grt.log": "[INFO GRT-0020] Min routing layer: metal6\n[INFO GRT-0021] Max routing layer: metal10\n",
     "5_2_route.log": "[ERROR DRT-0155] Guide in net n uses layer metal5 (10) that is outside the allowed"
                      " routing range [metal6 (12), metal10 (20)] with via access on [metal1 (2)].\n"},
    {"5_2_route.log": "[ERROR DRT-0155] Guide in net n uses layer metal5 (10) that is outside the allowed"
                      " routing range [metal6 (12), metal10 (20)] with via access on [metal1 (2)].\n"},
], ids=["warning-severity", "unrelated-error", "flw-below-100",
        "drt-same-range", "drt-no-grt-stage"])
def test_synthetic_negatives(tmp_path, capsys, files):
    _, out = _cli(tmp_path, files, capsys)
    assert MARK not in out


DRT_ERR = ("[ERROR DRT-0155] Guide in net n uses layer metal5 (10) that is outside the allowed"
           " routing range [metal6 (12), metal10 (20)] with via access on [metal1 (2)].\n")
GRT_LAYERS = "[INFO GRT-0020] Min routing layer: metal4\n[INFO GRT-0021] Max routing layer: metal10\n"
FLW_ERR = "[ERROR FLW-0024] Place density exceeds 1.0\n"
FULL = "Design area 100 um^2 100% utilization.\n"


def test_floorplan_only_in_a_later_stage_gives_no_link(tmp_path, capsys):
    _, out = _cli(tmp_path, {
        "4_1_cts.log": DPL_OVER + DPL_ERR,
        "5_1_grt.log": FLOORPLAN,
    }, capsys)
    assert out.splitlines()[1].startswith("FIRST FAILURE: 4_1_cts ")
    assert MARK not in out


@pytest.mark.parametrize("body", [
    DPL_OVER + DPL_ERR.replace("[ERROR", "[WARNING"),
    FLW_ERR.replace("[ERROR", "[WARNING"),
    DRT_ERR.replace("[ERROR", "[WARNING"),
], ids=["dpl-0038", "flw-0024", "drt-0155"])
def test_warning_severity_in_timing_onset_stage_gives_no_link(tmp_path, capsys, body):
    _, out = _cli(tmp_path, {
        "2_1_floorplan.log": FLOORPLAN + FULL + GRT_LAYERS,
        "4_1_cts.log": body,
        "4_1_cts.json": {"cts__timing__setup__ws": -0.2},
    }, capsys)
    assert "FIRST FAILURE: 4_1_cts " in out
    assert "setup worst slack is negative" in out
    assert MARK not in out
    logs = tmp_path / "logs" / "p" / "d" / "t"
    run = ingest("p", "d", "t", logs, tmp_path / "reports")
    warnings = [f for f in run.findings if f.stage == "4_1_cts"]
    assert warnings
    assert causes.find_links(run, Diagnosis("4_1_cts", "", warnings, "4_1_cts")) == []


def test_dpl_utilization_line_after_the_error_gives_no_link(tmp_path, capsys):
    _, out = _cli(tmp_path, {
        "2_1_floorplan.log": FLOORPLAN,
        "4_1_cts.log": DPL_ERR + DPL_OVER,
    }, capsys)
    assert MARK not in out


@pytest.mark.parametrize("core", ["100.50", "100.01"], ids=["half-um2", "seven-thousandths"])
def test_dpl_core_mismatch_beyond_tolerance_gives_no_link(tmp_path, capsys, core):
    _, out = _cli(tmp_path, {
        "2_1_floorplan.log": "[INFO IFP-0102] Core area:     100.003 um^2\n",
        "4_1_cts.log": DPL_OVER.replace("100.00 um^2", f"{core} um^2") + DPL_ERR,
    }, capsys)
    assert MARK not in out


@pytest.mark.parametrize("files", [
    {"5_2_route.log": DRT_ERR, "6_report.log": GRT_LAYERS},
    {"5_2_route.log": GRT_LAYERS + DRT_ERR},
], ids=["grt-lines-in-later-stage", "grt-lines-in-failing-stage"])
def test_drt_ignores_grt_lines_not_in_an_earlier_stage(tmp_path, capsys, files):
    _, out = _cli(tmp_path, files, capsys)
    assert MARK not in out


@pytest.mark.parametrize("files", [
    {"3_1_place_gp_skip_io.log": FULL + FLW_ERR},
    {"3_1_place_gp_skip_io.log": FLW_ERR, "3_3_place_gp.log": FULL},
], ids=["full-in-failing-stage", "full-in-later-stage"])
def test_flw_ignores_design_area_not_in_an_earlier_stage(tmp_path, capsys, files):
    _, out = _cli(tmp_path, files, capsys)
    assert MARK not in out


def test_ingest_observations_and_finding_count(capsys):
    fx = FIXTURES / "nangate45_gcd_util_75"
    p, d, t = _ident(fx)
    run = ingest(p, d, t, fx / "logs" / p / d / t, fx / "reports" / p / d / t)
    obs = [o for o in run.observations if o.kind == "IFP-0102"]
    assert [(o.values, o.source.name, o.line) for o in obs] == [((824.6,), "2_1_floorplan.log", 20)]
    _, out = _diagnose(fx, capsys)
    assert out.splitlines()[0].endswith(f"errors and numbered warnings: {len(run.findings)}")
    assert len(run.findings) == 4
    assert first_failure(run).first_failure == "4_1_cts"
