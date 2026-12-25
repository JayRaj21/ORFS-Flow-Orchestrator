import json
import re
from pathlib import Path

import pytest

from flow_orchestrator import cli
from flow_orchestrator.diagnosis import first_failure
from flow_orchestrator.ingest import ingest

FIXTURES = Path(__file__).parent / "fixtures"
CASES = sorted(p.parent for p in FIXTURES.glob("*/MANIFEST.json")
               if not p.parent.name.endswith((".tmp", ".old")))
HOME_RE = re.compile(r"\\?/(?:home|Users)\\?/[^/\\\s'\"]+")
EXPECTED_KEYS = {"first_failure", "reason_contains", "evidence_codes", "incomplete", "note"}


def _skip_param():
    return [pytest.param(None, marks=pytest.mark.skip(reason="no fixtures yet"))]


PARAMS = [pytest.param(p, id=p.name) for p in CASES] or _skip_param()


def _ident(fx):
    m = json.loads((fx / "MANIFEST.json").read_text())
    return m["platform"], m["design"], m["tag"]


@pytest.mark.parametrize("fx", PARAMS)
def test_fixture_diagnosis(fx):
    p, d, t = _ident(fx)
    run = ingest(p, d, t, fx / "logs" / p / d / t, fx / "reports" / p / d / t)
    assert run.stages
    exp_file = fx / "expected.json"
    assert exp_file.is_file(), f"{fx.name}: expected.json is missing"
    exp = json.loads(exp_file.read_text())
    assert "first_failure" in exp, "expected.json needs first_failure"
    assert set(exp) <= EXPECTED_KEYS, f"unknown keys: {sorted(set(exp) - EXPECTED_KEYS)}"
    dx = first_failure(run)
    assert dx.first_failure == exp["first_failure"], dx.reason
    assert (dx.cut.stage if dx.cut else None) == exp.get("incomplete")
    if "reason_contains" in exp:
        assert exp["reason_contains"] in dx.reason
    codes = {f.code for f in dx.evidence}
    for code in exp.get("evidence_codes", []):
        assert code in codes


@pytest.mark.parametrize("fx", PARAMS)
def test_fixture_cli(fx):
    p, d, t = _ident(fx)
    run = ingest(p, d, t, fx / "logs" / p / d / t, fx / "reports" / p / d / t)
    incomplete = "incomplete" in json.loads((fx / "expected.json").read_text())
    want = 1 if first_failure(run).first_failure is not None else 3 if incomplete else 0
    rc = cli.main(["diagnose", "--flow-dir", str(fx), "--platform", p, "--design", d, "--tag", t])
    assert rc == want


@pytest.mark.parametrize("fx", PARAMS)
def test_manifest_has_no_host_paths(fx):
    m = json.loads((fx / "MANIFEST.json").read_text())
    values = list(m.values()) + list(m.get("make_vars", {}).values())
    for v in values:
        if isinstance(v, str):
            assert not HOME_RE.search(v)
