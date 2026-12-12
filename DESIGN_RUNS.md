# ORFS Flow Orchestrator — design log

Canonical record of decisions, runs and next steps. Newest entry last.

## 2026-12-11 — Project start

**Goal.** Look through every stage of an OpenROAD-flow-scripts (ORFS) run, RTL to GDS,
say where it first goes wrong, and recommend (later: apply and verify) fixes.

**Origin.** Reuses ideas from the `pr-extension` branch of OpenROAD-flow-scripts
(`pr_metrics.py`, `loop_agent.py`, `eco_repair.tcl`, CTS and multicorner diagnostics).
That branch only covers place → route, timing and congestion only, and its tools are
separate scripts that share one parser. This project replaces that with one model.

**Cohesion principle.** Diagnosis and repair are one loop over one data model
(`model.py`), not separate tools:

- A `Run` holds ordered `Stage`s, `Finding`s and `Measurement`s.
- `Finding.code` (the tool message id, e.g. `FLW-0024`) is the key the fix registry uses
  to say "this fix addresses that finding". So diagnosis output and fix selection can't drift apart.
- A fix is judged by re-ingesting the run and comparing the same findings and
  measurements — the "verify" step uses the same code path as "diagnose".
- Everything that knows ORFS file names or make targets lives in `ingest.py` now and
  `runner/` later. Nothing else touches the filesystem layout.

**What changed from pr-extension, and why.**

- Stages are discovered from ORFS's own log numbering (`1_synth` … `5_1_grt`), at substage
  resolution, instead of a hand-kept stage table.
- Numbers come from the per-stage `*.json` metrics ORFS already writes
  (e.g. `cts__timing__setup__ws`, `globalroute__timing__setup__tns`), not regexes over
  `.rpt` text. Same keys on every stage, so one code path covers all of them.
- Findings come from `[ERROR/WARNING TOOL-NNNN]` message ids, which `pr-extension` did not read at all.

**Built so far (milestone 1, steps 1–2 plus a first slice of 4–6).**
`model.py`, `ingest.py`, `diagnosis.first_failure`, `flow-orch diagnose`, 4 unit tests (synthetic logs).

**Run on real logs** (`OpenROAD-flow-scripts/flow/logs/asap7/{gcd,aes,jpeg}/base`):

- gcd: first failure `3_1_place_gp_skip_io`, `FLW-0024` place density error.
- aes: `3_3_place_gp`, setup WS −19.6 with `GPL-0302` (target density too low) alongside.
- jpeg: `3_3_place_gp`, setup WS −3.7.

**Known problem — the local run data is not trustworthy as fixtures.** `logs/asap7/gcd/base`
contains lines that reference `results/asap7/jpeg/pipeline_75` and `pipeline_85`, so logs from
other runs have been written into it. The gcd result above may be an artifact of that mixing.
Do not commit these as fixtures. Next step is to generate fresh single-run logs.

**Also noted.** Negative slack at global placement is expected to be common, because
placement timing is estimated before repair. `first_failure` currently treats any negative
setup slack as a failure, so it will over-report early stages. It needs a per-stage
policy (e.g. only count slack that gets worse or is still negative at the final stage).

**Next steps.**

1. Generate clean fixtures: one clean run and two or three failing runs, each in its own tag.
2. Decide timing policy per stage for `first_failure` (see above).
3. Add a message-id catalog (`FLW-0024` → cause and candidate fix) so findings carry meaning.
4. Floorplan/synth/finish adapters for things the JSON doesn't have (DRC counts, antenna).
5. Then: LLM explanation layer, then the fix loop ported from `loop_agent.py`.

**Environment note.** On this machine the ROS pytest plugins break plain `pytest`; run
`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/pytest`.

## 2026-12-12 — Renamed

Project renamed to "ORFS Flow Orchestrator" (directory `orfs-flow-orchestrator`, distribution name
`orfs-flow-orchestrator`). The Python package `flow_orchestrator` and the `flow-orch` command are unchanged.
