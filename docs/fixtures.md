# Fixtures

A fixture is one real ORFS run under `tests/fixtures/<platform>_<design>_<scenario>/`.
It holds logs, text reports, `MANIFEST.json` and a hand-written `expected.json`.
Tests pick up new fixtures without code changes.

## Make one

The script needs the package installed (`pip install -e .`).
Run the flow in Docker, with optional `VAR=value` make settings:

```
python scripts/make_fixture.py --platform nangate45 --design gcd --scenario base --work-root /path/to/work-root CORE_UTILIZATION=40
```

Or package a finished run:

```
python scripts/make_fixture.py --platform nangate45 --design gcd --scenario base --from-workdir /path/to/finished/run
```

Only `nangate45`, `asap7` and `sky130hd` are accepted.

## results/

The script packages no results. `asap7_gcd_base`, `nangate45_aes_base`, `nangate45_gcd_base`,
`nangate45_ibex_tight_clock`, `sky130hd_gcd_base`, `sky130hd_gcd_tight_clock` and `sky130hd_ibex_base` also have
`results/<platform>/<design>/<tag>/6_final.sdc`, added by hand for the asked clock period. Each holds only the
`create_clock` line of the real run. It is not counted in `MANIFEST.json`, and `--force` removes it.

## expected.json

- `first_failure` (required): a stage id, or `null`.
- `reason_contains` (optional): text the diagnosis reason must contain.
- `evidence_codes` (optional): message ids that must appear in the evidence.
- `incomplete` (optional): id of the stage that was cut off. Without it no stage may be cut off.
- `note`: free prose, ignored.

Any other key fails the test.
Write it by hand from the raw `timing__setup__ws` and `timing__fmax` values, or, for a routing failure, from
`detailedroute__route__drc_errors` and `detailedroute__antenna__violating__nets`.

## tests/data/

`drt_antennas_riscv32i.log` is a byte-for-byte copy of the `drt_antennas.log` of a real sky130hd riscv32i run with antenna violations.

## Good to know

- `--dry-run` writes nothing. It prints the Docker command, or with `--from-workdir` the files it would package.
- `--force` replaces an existing fixture but keeps its `expected.json`.
- The script refuses mixed runs, host paths, symlinks and anything over 2 MB.
- With `--from-workdir` the image id is left null unless you pass `--image-id` or `--image`.
