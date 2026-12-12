# ORFS Flow Orchestrator

Finds where an OpenROAD-flow-scripts run first goes wrong, stage by stage from RTL to GDS.

    pip install -e .
    flow-orch diagnose --flow-dir path/to/flow --platform asap7 --design aes --tag base

Status: early. Diagnosis only, place → route. See `DESIGN_RUNS.md`.

## Fixtures

Real, small ORFS runs are committed under `tests/fixtures/<platform>_<design>_<scenario>/` and checked by `tests/test_fixtures.py` with no per-fixture test code. Generate one by running the flow in Docker, or by packaging a finished work dir (nangate45 and asap7 only):

    python scripts/make_fixture.py --platform nangate45 --design gcd --scenario base --work-root /path/to/work-root CORE_UTILIZATION=40
    python scripts/make_fixture.py --platform nangate45 --design gcd --scenario base --from-workdir /path/to/finished/run

Add `--dry-run` to print the Docker command only, or, with `--from-workdir`, the destination and the files that would be packaged, without writing anything. The fixture holds `logs/`, text `reports/` and a `MANIFEST.json`; write `expected.json` next to them by hand from the raw `timing__setup__ws` values. Its keys are `first_failure` (required: a stage id or `null`), `reason_contains` (optional substring of the diagnosis reason), `evidence_codes` (optional list of message ids that must appear in the evidence) and `note` (free prose, ignored). Any other key fails the test. With `--from-workdir` the manifest records `orfs_image` and `orfs_image_id` as null unless you pass `--image` or `--image-id`, because the image on this machine may not be the one that produced the run; re-running with `--force` keeps an existing `expected.json`.
