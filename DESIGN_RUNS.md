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

## 2026-12-12 — Real fixtures and the end-of-flow timing rule

**Fixture generation.** `scripts/make_fixture.py` runs one ORFS design in Docker in its own isolated work dir
(or packages a finished work dir with `--from-workdir`) and copies only `logs/*.log`, `logs/*.json` and text
reports into `tests/fixtures/<platform>_<design>_<scenario>/`, with a `MANIFEST.json` and a hand-written
`expected.json`. It refuses work dirs that mix platforms, designs or tags; text that references another run's
path (this is what contaminated the earlier local gcd logs); host paths (including `/home/<name>`); symlinks;
and anything over a 2 MB budget. Only nangate45 and asap7 are allowed.

**First fixture.** `tests/fixtures/nangate45_gcd_base`, generated in Docker mode: 48 files, 389,897 bytes in the
manifest (about 528 KB on disk). The flow ran RTL to GDS in 35 seconds with make exit status 0, and the image id
is recorded in the manifest.

Raw setup worst slack by stage, in flow order:

- floorplan +0.049
- global place +0.014
- resizer +0.014
- detailed place +0.011
- CTS −0.030
- global route −0.043
- final report −0.033

The flow's own rules file for this design accepts a final slack down to −0.193, so this run passes the flow's own
thresholds but is not "timing closed". Diagnosis reports first failure `4_1_cts` with RSZ-0062 "Unable to repair
all setup violations" as evidence. `expected.json` was worked out by hand from the raw values before comparing
with the tool.

**The timing rule.** ERROR messages still win (the earliest stage with an ERROR). Otherwise only the last stage
with a setup-slack measurement matters. If it is >= 0 the run is clean, however negative earlier stages were. If
it is negative, the reported stage is the onset: the earliest stage from which every later measured stage is also
negative, because that is where repair stopped closing timing. Rationale: placement timing is estimated and
unrepaired, so early negative slack is common and recovers.

**Verification.** The planner flagged risks, and an independent validator reviewed the change twice. Round 1
found five bugs in the script: symlinks followed, `--force` deleting `expected.json`, negative exit status
unreadable, an over-broad host-path check, and the wrong image recorded in `--from-workdir` mode. Round 2 found
four more: symlinked parent dirs, a home-path regex needing a trailing slash, `--dry-run` writing in
`--from-workdir` mode, and a non-atomic `--force` replacement. All were fixed with regression tests. The second
round of fixes was NOT independently re-reviewed after the correction cap was reached.

**Known limits.**

1. A flow that crashes without an `[ERROR XXX-NNNN]` line (for example a signal, or a Yosys-style `ERROR:` line)
   is reported OK, and `flow-orch diagnose` exits 0, because diagnosis does not read the make exit status
   (recorded in the manifest) or the `flow__errors__count` metric every ORFS json carries. Needs a design decision.
2. `ingest` sorts stages by (phase, substage, name) with a missing substage as 0, so `6_report` sorts before
   `6_1_fill`, `1_synth` before `1_1_*`, and `4_rsz_lec_check` before `4_1_cts`. This only matters for ERROR
   precedence when two stages both log ERRORs, and does not affect the final-stage choice because only
   `6_report` carries final slack.
3. In `--from-workdir` mode the image id is not recorded unless `--image-id` is given, since the current local
   image may not be the one that produced the run.

**Hung run.** An earlier, interrupted attempt at the same clean run hung after global route: the make process
spun at 100% CPU for about 15 minutes with no OpenROAD child and no new log. It was stopped and the run
repeated, finishing in 35 seconds. The cause was not found and it has not recurred.

**Next steps.**

1. Add a timing-clean fixture (a design/platform whose timing closes). Done, see the next entry.
2. Add failing scenarios: `CORE_UTILIZATION` too high (done, see the next entry), and a tight clock (gcd's clock
   is hard-coded in its SDC, so a different design or an SDC override is needed).
3. Decide how diagnosis should treat a crashed flow.
4. Fix the stage ordering in `ingest`.
5. Then the message-id catalog.

## 2026-12-12 — Failing and timing-clean fixtures

Five fixtures now exist under `tests/fixtures`. Each was generated by `scripts/make_fixture.py` in Docker mode in
its own work dir, and each has a hand-written `expected.json` worked out from the raw logs and metrics before
comparing with the tool. Total size on disk is about 2.4 MB, all committed-ready.

1. `nangate45_gcd_base` (previous entry): slack positive through detailed placement, negative from CTS to the end.
   First failure `4_1_cts`.
2. `nangate45_gcd_high_util`: `CORE_UTILIZATION=95`. The flow dies in 5 seconds at `3_1_place_gp_skip_io` with
   `[ERROR FLW-0024] Place density exceeds 1.0`, and make exits with status 2. 17 files, 43,752 bytes. Expected
   first failure `3_1_place_gp_skip_io`, evidence FLW-0024. This is the error-precedence case where nothing after
   the failing stage exists.
3. `nangate45_gcd_util_75`: `CORE_UTILIZATION=75`. Placement passes with positive setup slack, then CTS dies with
   `[ERROR DPL-0038] Utilization greater than 100%, impossible to legalize`; make exits 2 after 9 seconds. 31
   files, 147,565 bytes. Expected first failure `4_1_cts`, evidence DPL-0038. The error is at a later stage than in
   the high_util case, and it shows the error, not the earlier positive slack, is what counts.
4. `asap7_gcd_base`: the flow completes with exit 0 in 52 seconds (48 files, 391,862 bytes), but setup slack (in
   ps) is negative at every measured stage: -131.5 floorplan, -73.0 global place, -73.0 resizer, -77.3 detailed
   place, -70.4 CTS, -94.1 global route, -81.2 final report. It never recovers, so the onset is the first measured
   stage. Expected first failure `2_1_floorplan`, evidence includes RSZ-0062 "Unable to repair all setup
   violations". This is a different timing pattern from nangate45: never positive, versus positive then negative.
5. `nangate45_ibex_base`: the timing-clean fixture. The flow completes with exit 0 in 256 seconds (48 files,
   751,017 bytes) with 1,011 findings, mostly warnings and no errors. Setup slack: floorplan -0.0115, global place
   +0.0107, resizer +0.0107, detailed place +0.0124, CTS -0.0072, global route -0.0153, final report +0.0047. It
   dips negative at floorplan, at CTS and after global route but ends positive, so the end-of-flow rule reports no
   failure (`first_failure` null). The previous per-stage rule would have flagged `2_1_floorplan`, so this fixture
   is the direct regression test for the over-reporting fix.

**What the set covers.** An error at the first placement stage; an error at a later stage after good timing;
timing that fails from the start and never recovers; timing that dips and fails from CTS onward; and timing that
dips mid-flow but closes.

**Attempts discarded because they added nothing.**

- `PLACE_DENSITY_LB_ADDON=0.9` on nangate45 gcd did not fail. The flow ran to completion with exit 0 and a
  diagnosis almost identical to the base run (CTS onset, slack -0.031 at CTS, -0.036 final). The setting has no
  failing effect on this design; not investigated further. Do not rely on FLW-0024 being reachable through this
  variable; `CORE_UTILIZATION=95` reaches it.
- `CORE_UTILIZATION=85` on nangate45 gcd: identical outcome to 95 (same FLW-0024 at the same stage), so redundant.
- `CORE_UTILIZATION=30` on nangate45 gcd: same pattern as the base run (negative from CTS), so redundant.
- asap7 uart: same never-positive pattern as asap7 gcd, so redundant.

**Practical notes.** The interactive shell on this machine is zsh, which does not split unquoted variables. A first
attempt that looped over "scenario VAR=value" strings therefore passed garbled arguments, and the script rejected
them without writing anything. Runs are now launched through a small bash wrapper kept outside the repo. Each run
is capped at 15 minutes.

**Not covered yet.**

- A tight-clock scenario (gcd's clock is hard-coded in its SDC, so it needs a design whose clock can be set, or an
  SDC override).
- Hold violations.
- Routing congestion or DRC failures.
- A flow that crashes without an `[ERROR XXX-NNNN]` line (the known limit in the previous entry; the manifest
  records `make_exit_status` for this).

**Next steps.**

1. Decide how diagnosis treats a crashed flow, using `make_exit_status` and/or `flow__errors__count`, and add a
   fixture for it.
2. Add a tight-clock fixture.
3. Add a routing congestion / DRC fixture.
4. Fix the stage ordering in `ingest`.
5. Start the message-id catalog. FLW-0024, DPL-0038 and RSZ-0062 already show up in fixtures and are the first
   entries.
6. Then the LLM explanation layer.

## 2026-12-12 — Tests run in CI

A GitHub Actions workflow (`.github/workflows/ci.yml`) now runs the test suite on every pull request and on every
push to master. It runs on Python 3.10, the minimum declared in `pyproject.toml`, and on Python 3.14, which is what
the suite has been run with locally. The workflow has read-only permissions and installs the package with its `dev`
extra before running `pytest -q`.

The repo previously had no checks at all, so the gate's CI step waited forever for a result that never came. Having
a check to report is what fixes that.

The 3.10 leg could not be run locally, because only 3.14 is installed here. In its place I read `src/` and `scripts/`
for features newer than 3.10 (`tomllib`, `typing.Self`, `datetime.UTC`, `ExceptionGroup`, `except*`, `StrEnum`,
`TaskGroup` and similar) and found none, and every file compiles under 3.14. That was a reading, not a run,
until GitHub ran it (see below).

The workflow ran on GitHub for the first time on the pull request that added it (pull request 2), and both legs
passed: Python 3.10 in 21 seconds and Python 3.14 in 13 seconds. So the Python 3.10 leg, which could not be run
locally and had only been checked by reading the code, is now confirmed by an actual run.

The same workflow will also run on the open README pull request (pull request 1) once it is brought up to date with
master, because that branch does not contain the workflow yet.

## 2026-12-12 — An aes fixture: slack that recovers, then fails after routing

Added `tests/fixtures/nangate45_aes_base`: nangate45 aes with default settings, generated in Docker with
`scripts/make_fixture.py`. It has 49 files and 325,719 bytes (about 472 KB on disk). The flow ran RTL to GDS in 212
seconds with make exit status 0.

Raw setup worst slack in flow order: floorplan -0.384, global place -0.002, resizer -0.002, detailed place +0.0017,
CTS +0.0012, global route -0.023, final report -0.021.

I worked out the expected result by hand from those values before running the tool. Slack dips negative early and
recovers by detailed placement and CTS, so those dips are ignored by the end-of-flow rule. It goes negative again
after global route and stays negative to the final report, so the first failure should be `5_1_grt`, with reason
text containing "through the final measured stage 6_report". Global route is where wire parasitics first become
real, which is why slack worsens there.

This differs from the other fixtures:

- gcd on nangate45 first fails at CTS and never recovers.
- asap7 gcd is negative at every stage.
- ibex dips and closes.
- aes is positive after placement, so it is the case where the failure begins after global route.

It is also the only fixture that includes a `4_rsz_lec_check` stage log. Its logs contain Yosys "Warning:" lines but
no error lines, so it doubles as clean-log coverage for any future change to how error lines are recognised.

It passes today without any code change.
