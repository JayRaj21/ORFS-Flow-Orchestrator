# Changelog

## Unreleased

- `compare --html FILE.html` also writes the comparison as one HTML page.
- `diagnose` and `report` say which routing DRC rules break, on which layers, where and between which nets.
- `diagnose` and `report` say which nets, pins and layers break antenna limits, and by how much.

## 0.1.0

First release, under the MIT license. `flow-orch` reads the logs and reports of an
OpenROAD-flow-scripts run.

- `diagnose`: names the first stage where a run goes wrong and quotes the log lines.
  It does not report `OK` when the results show the final layout was not fully written.
- `stages`: shows timing, clock skew, DRC and antenna counts stage by stage.
- `report`: writes one HTML page about a run.
- `compare`: says what got worse and better between two runs of one design.
- `watch`: follows a run and says early when it failed or probably will.
- `fix`: proposes a make-variable change for some failures. With `--execute` it
  re-runs the flow in Docker and compares the result.
- `catalog`: lists the known message ids, with their meaning and sources.

Limits:

- The stored test runs cover nangate45, asap7 and sky130hd only.
- Hints exist for 18 message ids, and wording can differ between OpenROAD versions.
- `fix` covers a few placement errors and setup timing, not hold or routing failures.
- KLayout DRC (`make drc`) is not checked.
