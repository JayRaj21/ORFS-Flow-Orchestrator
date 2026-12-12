# ORFS Flow Orchestrator

Finds where an OpenROAD-flow-scripts (ORFS) run first goes wrong.
It checks stage by stage, from RTL to GDS.

## Status

Early. Diagnosis only: it reads the logs and metrics of every stage, but only errors and setup timing are judged so far.
The plan and decisions live in `DESIGN_RUNS.md`.

## Install

Needs Python 3.10+.

```
pip install -e .
```

Add `'.[dev]'` instead if you want to run the tests.

## Use

Point it at a finished run:

```
flow-orch diagnose --flow-dir /path/to/flow --platform asap7 --design aes --tag base
```

- It reads an ORFS `flow/` directory laid out as `logs/<platform>/<design>/<tag>/`.
- It prints the first stage where the run goes wrong, and the log lines that show it.
- Exit code: 0 = no failure found, 1 = failure found, 2 = no logs found at that path.

## How it decides

- Logged errors win. The earliest stage with an error is reported.
- With no errors, only the final stage's setup slack matters.
- If that slack is negative, it reports the stage where slack turned negative and stayed negative.
- Early negative slack that later recovers is ignored.

## Tests

```
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest -q
```

The variable is only needed if another pytest plugin (for example from ROS) breaks plain `pytest`.
Real ORFS runs are checked in as fixtures.

## Fixtures

A fixture is one real ORFS run under `tests/fixtures/<platform>_<design>_<scenario>/`.
It holds logs, text reports, `MANIFEST.json` and a hand-written `expected.json`.
Tests pick up new fixtures without code changes.

### Make one

Run the flow in Docker, with optional `VAR=value` make settings:

```
python scripts/make_fixture.py --platform nangate45 --design gcd --scenario base --work-root /path/to/work-root CORE_UTILIZATION=40
```

Or package a finished run:

```
python scripts/make_fixture.py --platform nangate45 --design gcd --scenario base --from-workdir /path/to/finished/run
```

Only `nangate45` and `asap7` are accepted.

### expected.json

- `first_failure` (required): a stage id, or `null`.
- `reason_contains` (optional): text the diagnosis reason must contain.
- `evidence_codes` (optional): message ids that must appear in the evidence.
- `note`: free prose, ignored.

Any other key fails the test.
Write it by hand from the raw `timing__setup__ws` values.

### Good to know

- `--dry-run` writes nothing. It prints the Docker command, or with `--from-workdir` the files it would package.
- `--force` replaces an existing fixture but keeps its `expected.json`.
- The script refuses mixed runs, host paths, symlinks and anything over 2 MB.
- With `--from-workdir` the image id is left null unless you pass `--image-id` or `--image`.

See `DESIGN_RUNS.md` for design decisions and the current known limits.
