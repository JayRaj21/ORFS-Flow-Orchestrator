"""The repair_timing summary printed under a timing-onset diagnosis (RSZ-0062)."""
import json
from pathlib import Path

import pytest

from flow_orchestrator import causes, cli

FIXTURES = Path(__file__).parent / "fixtures"
MARK = "REPAIR GAVE UP AT"

GCD_BASE = [
    "REPAIR GAVE UP AT 4_1_cts (RSZ-0062): repair_timing at 4_1_cts started at WNS -0.065 with 12 violating"
    " endpoints and stopped at WNS -0.03 with 22, after growing area +16.6%",
    "  columns: iteration | removed buffers | resized | inserted buffers | cloned | pin swaps | area | WNS | StTNS |"
    " EnTNS | violating endpoints | worst endpoint",
    "  observed 4_1_cts.log:85: 0* | 0 | 0 | 0 | 0 | 0 | +0.0% | -0.065 | -1.4 | -0.5 | 12 | resp_msg[14]",
    "  observed 4_1_cts.log:159: final | 0 | 139 | 22 | 0 | 36 | +16.6% | -0.030 | -0.7 | -0.3 | 22 | resp_msg[14]",
    "  observed 4_1_cts.log:164: [WARNING RSZ-0062] Unable to repair all setup violations.",
]
# fixtures whose onset stage logs RSZ-0062 together with a repair table
WITH_REPAIR = {"nangate45_gcd_base", "asap7_gcd_base", "nangate45_ibex_tight_clock", "sky130hd_gcd_base",
               "sky130hd_gcd_tight_clock", "sky130hd_ibex_base"}
# repair gave up at both the onset stage and the later, materially worse one
TWO_REPAIRS = {"sky130hd_ibex_base"}

ROW = "{it:>8} | 0 | 5 | 1 | 0 | 2 | {area:>+6.1f}% | {wns:>8.3f} | -1.0 | -0.5 | {viol:>6} | ep\n"
JSON = {"floorplan__timing__setup__ws": -0.5}


def _log(*, start=True, final=True, warn=True, area=3.0):
    out = ["repair_timing -setup\n"]
    if start:
        out.append(ROW.format(it="0*", area=0.0, wns=-0.5, viol=9))
    out.append(ROW.format(it="10*", area=1.0, wns=-0.4, viol=9))
    if final:
        out.append(ROW.format(it="final", area=area, wns=-0.3, viol=7))
    if warn:
        out.append("[WARNING RSZ-0062] Unable to repair all setup violations.\n")
    return "".join(out)


def _cli(tmp_path, log, capsys):
    d = tmp_path / "logs" / "p" / "d" / "t"
    d.mkdir(parents=True)
    (d / "2_1_floorplan.log").write_text(log)
    (d / "2_1_floorplan.json").write_text(json.dumps(JSON))
    rc = cli.main(["diagnose", "--verbose", "--flow-dir", str(tmp_path), "--platform", "p",
                   "--design", "d", "--tag", "t"])
    return rc, capsys.readouterr().out


def _fixture(name, capsys):
    m = json.loads((FIXTURES / name / "MANIFEST.json").read_text())
    rc = cli.main(["diagnose", "--verbose", "--flow-dir", str(FIXTURES / name), "--platform", m["platform"],
                   "--design", m["design"], "--tag", m["tag"]])
    return rc, capsys.readouterr().out


def test_gcd_base_golden(capsys):
    _, out = _fixture("nangate45_gcd_base", capsys)
    lines = out.splitlines()
    i = next(i for i, ln in enumerate(lines) if ln.startswith(MARK))
    assert lines[i:] == GCD_BASE


@pytest.mark.parametrize("name", sorted(p.parent.name for p in FIXTURES.glob("*/MANIFEST.json")))
def test_only_repair_fixtures_print_it(name, capsys):
    _, out = _fixture(name, capsys)
    assert out.count(MARK) == (2 if name in TWO_REPAIRS else 1 if name in WITH_REPAIR else 0)


def test_synthetic_summary(tmp_path, capsys):
    rc, out = _cli(tmp_path, _log(), capsys)
    assert rc == 1
    assert ("REPAIR GAVE UP AT 2_1_floorplan (RSZ-0062): repair_timing at 2_1_floorplan started at WNS -0.5 "
            "with 9 violating endpoints and stopped at WNS -0.3 with 7, after growing area +3%") in out


@pytest.mark.parametrize("kw", [{"start": False}, {"final": False}, {"warn": False}],
                         ids=["no-start-row", "no-final-row", "no-warning"])
def test_missing_piece_gives_silence(tmp_path, capsys, kw):
    rc, out = _cli(tmp_path, _log(**kw), capsys)
    assert rc == 1
    assert MARK not in out


def test_table_after_the_warning_is_ignored(tmp_path, capsys):
    log = ("[WARNING RSZ-0062] Unable to repair all setup violations.\n"
           + ROW.format(it="0*", area=0.0, wns=-0.5, viol=9)
           + ROW.format(it="final", area=3.0, wns=-0.3, viol=7))
    _, out = _cli(tmp_path, log, capsys)
    assert MARK not in out


def test_uses_the_last_repair_block_before_the_warning(tmp_path, capsys):
    first = (ROW.format(it="0*", area=0.0, wns=-9.0, viol=99)
             + ROW.format(it="final", area=50.0, wns=-8.0, viol=98))
    _, out = _cli(tmp_path, first + _log(), capsys)
    assert "started at WNS -0.5 with 9" in out and "stopped at WNS -0.3 with 7" in out


def test_malformed_rows_are_not_observations(tmp_path, capsys):
    bad = "final | 0 | 5 | 1 | 0 | 2 | n/a | -0.3 | -1.0 | -0.5 | 7 | ep\n"
    _, out = _cli(tmp_path, _log(final=False) + bad, capsys)
    assert MARK not in out


def test_is_additive_to_the_existing_output(capsys, monkeypatch):
    rc, out = _fixture("nangate45_gcd_base", capsys)
    monkeypatch.setattr(causes, "find_repairs", lambda run, dx: [])
    rc0, out0 = _fixture("nangate45_gcd_base", capsys)
    assert rc == rc0 == 1
    assert out.splitlines()[: -len(GCD_BASE)] == out0.splitlines()


@pytest.mark.parametrize("stages", [("5_1_grt", "2_1_floorplan"), ("2_1_floorplan",)],
                         ids=["both-stages", "onset-only"])
def test_moved_stage_repair_blocks(tmp_path, capsys, stages):
    d = tmp_path / "logs" / "p" / "d" / "t"
    d.mkdir(parents=True)
    for stage, ws, fmax in (("2_1_floorplan", -0.1, 100.0), ("5_1_grt", -0.5, 90.0)):
        (d / f"{stage}.log").write_text(_log() if stage in stages else "")
        (d / f"{stage}.json").write_text(json.dumps({"x__timing__setup__ws": ws, "x__timing__fmax": fmax}))
    cli.main(["diagnose", "--verbose", "--flow-dir", str(tmp_path), "--platform", "p", "--design", "d",
              "--tag", "t"])
    out = capsys.readouterr().out
    assert "FIRST FAILURE: 2_1_floorplan " in out and "  got much worse at 5_1_grt: -0.100 -> -0.500" in out
    assert [ln.split()[4] for ln in out.splitlines() if ln.startswith(MARK)] == list(stages)
