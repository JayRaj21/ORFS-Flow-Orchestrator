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

## 2026-12-12 — Crash lines without a message id

**The problem.** A run that crashed used to be reported OK, because the only thing `ingest` recognised was the
bracketed `[ERROR XXX-NNNN]` form. Two new fixtures show the crashes that do not use it, both generated by pointing
a config variable at the wrong file:

- `nangate45_gcd_bad_verilog`: `VERILOG_FILES` pointed at `config.mk`. 1 file, 749 bytes, 1 second, make exit
  status 2. Yosys prints `<file>:1: ERROR: syntax error, unexpected TOK_ID`.
- `nangate45_gcd_bad_sdc`: `SDC_FILE` pointed at `config.mk`. 6 files, 19,534 bytes, 2 seconds, exit status 2. The
  Tcl top level prints `Error: 1_2_yosys.sdc, 1 invalid command name "export"` in `1_synth.log`.

**The decision.** Two new patterns, both anchored at the start of the line. The Yosys one needs either a bare
`ERROR:` or a `<path>:<line>:` location before it, so it cannot match `Build succeeded: 0 errors`, file names such
as `3_1_error.odb`, `[ERROR FLW-0024]` lines, indented text or `ERROR:` in the middle of a quoted string. The Tcl
one needs the exact `Error: <script>, <number> <text>` shape that OpenROAD prints for an uncaught error. Both were
run over every committed fixture log, and the only matches are the two crash lines and two known duplicates.

The findings get the codes `YOSYS-ERROR` and `TCL-ERROR`. They are separate because they point at different fixes
(bad RTL or input files versus a bad script, SDC or config), and neither can collide with a real tool id, which
always ends in digits. The Tcl line's own id is not used as the code, since a Tcl line that quotes an id is a
re-report of something the tool already logged.

Dedupe: high_util and util_75 already print a Tcl line after their bracketed error (`global_place_skip_io.tcl, 15
FLW-0024` and `cts.tcl, 83 Detailed placement failed in CTS: DPL-0038`). Counting those would change their reason
text to two errors. So a Tcl line is dropped when it quotes an id that the same stage's log also reports as a
bracketed ERROR. A Tcl line with no id, or an id that only appears as a warning or in another stage, is kept,
because it still says the stage aborted. This is a heuristic: a Tcl line with no id after a bracketed error would
count twice.

`Warning:` and `WARNING:` variants are out of scope. Warnings never decide `first_failure`, there are 44 such lines
across the 10 clean fixture logs that would only add noise and change finding counts, and no fixture needs them.

**The correction.** The earlier entries suggested `flow__errors__count`. It is 0 in the bad_sdc `1_synth.json` even
though the run crashed, so it is not a usable signal. `make_exit_status` exists only in fixture manifests, not in a
real flow directory, so diagnosis does not use it either.

**Ordering.** Checked and not needed for these fixtures. bad_verilog has a single stage. In bad_sdc only `1_synth`
has an error line, so the first ERROR stage is `1_synth`, which is also correct in true flow order. Limit 2 below
stays.

**Known limits, updated.**

1. Resolved for Yosys `ERROR:` lines and OpenROAD Tcl `Error: <script>, <n>` lines. Still open: a crash that
   writes no error line at all (a signal or an out-of-memory kill) reports OK, and STA-style
   `Error: <file> line <n>, ...` lines are not recognised.
2. Stage ordering is unchanged (see the earlier entry).
3. `--from-workdir` image id is unchanged (see the earlier entry).

**Next steps.**

1. Decide how diagnosis treats a crashed flow. Done for lines that are logged, see above.
2. Add a tight-clock fixture. Done, see the 2026-12-13 entry.
3. Add a routing congestion / DRC fixture.
4. Fix the stage ordering in `ingest`.
5. Start the message-id catalog, including the synthetic codes `YOSYS-ERROR` and `TCL-ERROR` alongside FLW-0024,
   DPL-0038 and RSZ-0062.
6. Then the LLM explanation layer.

## 2026-12-13 — Last two stage-coverage fixtures

Two more real nangate45 runs, added as test data only. Expectations were written by hand from the logs.

- `nangate45_gcd_min_layer_6`: gcd with `MIN_ROUTING_LAYER=metal6`. Placement, CTS and global route finish, then
  detailed routing stops at `5_2_route` with a bracketed `[ERROR DRT-0155]` (a guide uses a layer below the
  allowed range). The repeated Tcl line is not double counted. Make exit status 2, 38 files. Expected first
  failure is `5_2_route` with evidence code `DRT-0155`. This is a configuration conflict caught by the router,
  not routing congestion, so the routing congestion / DRC-violation fixture is still missing. It was chosen over
  `MIN_ROUTING_LAYER=metal5`, which fails identically.
- `nangate45_ibex_tight_clock`: ibex with the clock period cut from 2.2 ns to 1.2 ns, using a copy of the
  constraint file mounted into the container. The default ibex fixture is the control. It was packaged from a
  finished work directory, so its manifest records the container-side SDC path and the ORFS image id. Make exit
  status 0, no errors logged, 48 files. Setup slack is negative at every measured stage, from -0.81 at floorplan
  to -0.89 at the final report. Expected first failure is `2_1_floorplan`.

**Candidates tried and dropped.** `ROUTING_LAYER_ADJUSTMENT=0.9` on aes and on ibex had no effect (results
identical to the base runs). `MAX_ROUTING_LAYER=metal6` and `metal7` on gcd, and `ROUTING_LAYER_ADJUSTMENT=0.95`
on gcd, completed and only failed setup timing at CTS like the base run.

**Next steps.**

1. Add a tight-clock fixture. Done, see above.
2. Add a routing congestion / DRC fixture. Congestion is done, see the 2026-12-13 routing congestion entry.
3. Handle a crash that writes no error line at all. Still open.

## 2026-12-13 — A routing congestion fixture

One more real nangate45 run, added as test data only: `nangate45_gcd_congestion`. It was packaged from a finished
work directory, so its manifest records the container-side script path and the ORFS image id. Make exit status 2,
12 seconds, 41 files, 449,059 bytes. The setting recorded in the manifest is `FASTROUTE_TCL=/sdc/fastroute.tcl`.

**How it was made.** The platform's global-routing capacity script (`fastroute.tcl`) was replaced by a copy,
mounted read-only into the container at `/sdc`. The copy calls `set_global_routing_layer_adjustment` on metal2 up
to the maximum routing layer with 0.95, which removes 95% of the capacity, and keeps the same clock and signal
layer ranges as the platform script. A copy of that script is stored in the fixture folder next to
`MANIFEST.json`, so the run can be reproduced. The tight-clock fixture's modified constraint file is not stored.

**Result.** Placement and CTS finish. Global route runs extra congestion iterations, prints the final congestion
report, and stops at `5_1_grt` with `[ERROR GRT-0116] Global routing finished with congestion`. The Tcl line
`Error: global_route.tcl, 125 GRT-0116` repeats it and is not double counted. The expected first failure is
`5_1_grt` with evidence code `GRT-0116`, written by hand before relying on the tool.

**Why the script had to be replaced.** Earlier attempts with `ROUTING_LAYER_ADJUSTMENT=0.9` (aes, ibex) and 0.95
(gcd) had no effect. nangate45 ships its own `fastroute.tcl`, which the flow sources instead of applying
`ROUTING_LAYER_ADJUSTMENT`. This corrects the "Candidates tried and dropped" note in the previous entry, which
listed those runs only as having no effect without a cause.

This is a different routing case from `nangate45_gcd_min_layer_6`, which is a configuration conflict caught in
detailed routing (`DRT-0155`), not congestion.

**Verification.** With the congestion fixture the suite is 124 tests. Deleting its two error lines from a temp
copy makes diagnosis fall back to timing and name CTS instead, which shows the error evidence is what places the
failure at global route.

**Next steps.**

1. Add a DRC-violation fixture (detailed routing finishing with violations). Still open.
2. Add a hold-violation fixture. Still open.
3. Handle a crash that writes no error line at all. Still open.

## 2026-12-13 — Message-id catalog

`flow-orch diagnose` now says what kind of problem an evidence line is and what to try, for the message ids it knows.

**Decision.** One module, `catalog.py`, holds all the data and the rendering. Each entry has an id, a severity, a
category, a plain meaning, likely causes, likely fixes and a source note. There are five categories: input, config,
capacity, timing and notice. The last one is called `notice` and not `info` because its entries are warnings, and
`info` would be confused with OpenROAD's own `[INFO]` level. A lookup only matches when the id and the severity both
agree with the entry, because ids can be reused: RSZ-0104 is also an unrelated INFO message. Under the evidence
lines, a hint is printed once per id, under the first evidence line whose id and severity both match a catalog entry. Ids that are not catalogued print
nothing extra. The README table is generated by `flow-orch catalog --markdown`, and a test fails if the README
drifts from the catalog.

**Research basis.** The OpenROAD source at the commit pinned by the ORFS submodule (6cb3f2b, 2026-08-21) and the
ORFS flow scripts of that checkout (7ff3adf). The logger calls in the source were the authority, since no messages
file exists.

**The rule.** An item that the sources state is shown as is. An item that was reasoned from the sources is shown
with "(inferred)" in front. When no fix item is documented, the line starts with "No documented fix", and no advice
is invented to fill the gap. A cause nobody traced reads "Not traced in the sources".

**The 15 ids.** TCL-ERROR and YOSYS-ERROR (made up by this tool), DRT-0155, ODB-0137, DPL-0038, FLW-0024, GRT-0116,
RSZ-0062, EST-0027, EST-0350, GPL-0302, GRT-0246, IFP-0028, ORD-0012 and RSZ-0104. GRT-0116 is catalogued without a
fixture, because the congestion fixture is still in an open pull request. It is tested with a synthetic log.

**Still missing.**

1. Timing failures whose onset stage logs no catalogued id get no hint.
2. Cause-versus-symptom reporting is partly done for three ids, see the 2026-12-14 entry. For example, a DPL-0038
   failure at CTS often comes from the CORE_UTILIZATION set at floorplan.
3. EST-0026 is seen in logs but is not researched, so it is not catalogued.
4. The catalog is only as good as the ids it covers.

**Next steps.**

1. Start the message-id catalog. Done, see above.
2. Add a routing congestion / DRC fixture. Still open.
3. Handle a crash that writes no error line at all. Still open.
4. Decide how to report the cause and not only the symptom. Done for three ids, see the 2026-12-14 entry.
5. Then the LLM explanation layer.

## 2026-12-14 — Cause versus symptom

`flow-orch diagnose` can now name an earlier stage whose own log lines explain the first failure, for three error ids.

**Decision.** The numbers come from a new record, `Observation`, kept in `Run.observations`, and not from `Finding`.
Ingest reads a few INFO lines in a separate pass, so findings and finding counts cannot change. A new module,
`causes.py`, holds the rules and the rendering. `Diagnosis` and `first_failure` are untouched. The extra lines are
printed after the last evidence and hint line, so the existing output and exit codes stay as they were.

**The three rules.** Each needs every line it relies on. If one is missing, nothing is printed.

DPL-0038 needs the last DPL-0006 line before the error in the failing stage with utilization above 100%, and an
IFP-0102 core area from an earlier stage that matches the core area on that line within 0.006. The floorplan lines
IFP-0107 and IFP-0104 and the last earlier DPL-0006 are quoted when present. The cause stage is the one that logged
the core area. Instance area also grows inside the failing stage itself: in the util_75 fixture it goes from 708.09
(4_1_cts.log:56) to 850.67 (4_1_cts.log:163) during repair_timing, against 699.05 at 3_5_place_dp. So the inferred
sentence names both a small core (floorplan sizing) and cell-area growth inside the failing stage as likely
contributors, and does not blame the floorplan alone.

The "unchanged core" check is nearly always true in ORFS, because the core never changes after floorplan. In practice
the DPL rule fires on any DPL-0038 that has a floorplan log and a DPL-0006 line above 100%. Its value is quoting the
numbers, not proving the cause.

FLW-0024 needs the last "Design area" line of an earlier stage to show at least 100% utilization. The cause stage is
where the unbroken run of lines at 100% or more starts. The floorplan lines IFP-0107, IFP-0102 and IFP-0104 are quoted
when present.

DRT-0155 needs the guide error itself and, in the latest earlier stage that logs both, the GRT-0020 and GRT-0021
routing layers. It fires only if that range differs from the range the error allows. Only layer names are compared.

**Observed versus inferred.** Everything under "observed" is a log line quoted with its file and line number. The
reasoning sentence is marked "(inferred)". The summary is built only from observed values.

**MANIFEST.json.** It is written into fixtures only, and a real flow directory has none. The CLI never reads it and
the rules do not use it, in line with the 2026-12-12 correction. The CORE_UTILIZATION value shows in the log anyway,
on the IFP-0107 line.

**Dropped.** GRT-0116: the capacity loss is logged in the failing stage itself, and the only earlier trace is a
path to fastroute.tcl, with no baseline for "too much". ODB-0137: it fails right after fastroute.tcl is sourced at
floorplan, and the only earlier stage, synthesis, logs nothing about layers.

**Known limits.** Wording drift normally gives silence. The DRT rule, though, trusts GRT-0020 and GRT-0021 from
whichever earlier stage prints them, and it does not use the rejected guide's layer. A nonstandard flow that prints
those lines in another stage could therefore mislead it. The "Design area" percentage is
rounded. The 0.006 core-area tolerance matches the three-decimal rounding of IFP-0102 against two decimals in
DPL-0006. Stage order is taken from the file names. Timing-onset diagnoses carry warnings, so they never get a link.

**Next steps.**

1. Same-stage growth, such as the repair_timing area table.
2. Timing causes.
3. More fixtures for the three rules.

## 2026-12-15 — README split into a landing page and generated references

The owner asked for a shorter, more professional README. The wide five-column table, with its long cells and `<br>`
line breaks, was the main reason the file was long and hard to read on GitHub. The README now holds a short landing
page with a real example, install and usage notes, a four-column compact table, and links. The full table, with every
likely cause and fix, moved to `docs/messages.md`, together with the notes on how to read it ("likely", "inferred",
"No documented fix", wording drift between versions). The Fixtures section moved to `docs/fixtures.md` with its text kept and its headings one level up; its closing pointer
to DESIGN_RUNS.md was reworded into the README instead.

Both tables are generated from `catalog.py`. `flow-orch catalog --markdown` still prints the full table exactly as
before, so `docs/messages.md` matches the old README block byte for byte. `flow-orch catalog --compact` prints the new
README block, and the two options exclude each other. This supersedes the 2026-12-13 sentence that the README table
is generated by `--markdown`: the README uses `--compact` and `docs/messages.md` uses `--markdown`.

Options considered and rejected. One table per category would be taller and its cells would stay long. Capping the
existing cells would break sentences in the middle. Deriving the short text by truncating the full text would leave
broken fragments. Per-category `<details>` blocks would depend on blank lines rendering correctly and would leave the
raw README long.

The short texts are written by hand, as two new fields on each entry: `short` for the meaning and `try_short` for the
first fix. They may only compress the full text, never add a claim to it, and keep qualifiers that matter, such as
"tool-made id" and "not a failure". The documented or inferred label of the first fix is taken from the full entry
rather than stored twice, so the two tables cannot disagree. Tests check the length caps, the label agreement, that
both generated blocks are current, and that the README example is real output with lines omitted and none edited.
The older entries are left as they were.

## 2026-12-21 — Timing causes: what repair_timing logged before it gave up

`flow-orch diagnose` now prints a summary of the `repair_timing` run in the failing stage when the onset stage logs
`[WARNING RSZ-0062]`. This is the "same-stage growth" and "timing causes" items from the 2026-12-14 next steps, done
in one rule because they read the same table.

**Decision.** Two new observation kinds, `repair_start` (the iteration 0 row of the repair table) and `repair_final`
(the `final` row), each holding area growth %, worst negative slack and violating endpoint count. The rule in
`causes.py` takes the last `final` row before the RSZ-0062 line in the same stage and the last iteration 0 row before
that, so a stage with several repair blocks uses the one that ended in the warning. It needs all three lines. If a row
or the warning is missing, or a row is malformed, nothing is printed. The output is observed values only, each line
quoted with file and line number, and carries no "(inferred)" sentence, because nothing in the table says why repair
stopped.

**Why not `Link`.** A `Link` names a cause stage strictly earlier than the failure, and the repair table is in the
failing stage itself. So there is a separate `Repair` record, `find_repairs` and `repair_lines`, printed after any link
block. Existing output is unchanged: a test strips the new block and compares with the old output. Finding counts are
unchanged, since the rows are observations.

**Coverage.** It prints for `nangate45_gcd_base` (4_1_cts), `asap7_gcd_base` and `nangate45_ibex_tight_clock`
(both 2_1_floorplan). It is silent for `nangate45_aes_base`, whose onset is `5_1_grt`: that log has no repair table
and no RSZ-0062, so the failure there still gets no hint. Clean ibex is untouched.

**Observed in the fixtures, worth knowing.**

- gcd at CTS: the violating endpoints went from 12 to 22 while WNS improved from -0.065 to -0.030 and area grew
  16.6%. Repair helped the worst path and still added violators.
- asap7 gcd and tight-clock ibex at floorplan: repair moved WNS only from -141.9 to -131.5 (ps) and from -1.186 to
  -0.814 (ns), with area growth of 0.2% and 0.8%. Those runs use a restricted move sequence at floorplan
  (`-sequence unbuffer,sizeup,swap,vt_swap`).

Slack values print as the log gives them, in the platform's unit, without conversion (nangate45 is ns, asap7 is ps).
Trailing zeros are dropped (`-0.03` for the logged `-0.030`).

**Known limits.**

1. The rule only fires when the onset stage is the stage that logged RSZ-0062. A timing onset at a stage with no
   repair step (aes at `5_1_grt`) still gets nothing.
2. It reports what repair did, not why timing could not be met. Tying that to SDC clock period, placement or
   utilization would need a baseline the logs do not print.
3. The row pattern assumes the 12-column table of the pinned ORFS checkout. A wording or column change gives
   silence.

**Next steps.**

1. A timing cause for onsets with no repair step, starting with aes at `5_1_grt` (global route parasitics).
2. More fixtures for the three cause rules.
3. Add a DRC-violation fixture and a hold-violation fixture.
4. Handle a crash that writes no error line at all.
5. Fix the stage ordering in `ingest`.
6. Then the LLM explanation layer.

## 2026-12-21 — Stage-by-stage timing report

`diagnose` gives one first failure and judges only final setup slack. The owner asked whether the tool shows trouble
at each point of the flow; it did not, so there is now `flow-orch stages` (`trend.py`).

**Decision.** A separate command, so `diagnose` output, verdict and exit codes are unchanged. One row per stage that
measured timing or logged an error: setup and hold WS and TNS as the metrics JSON gives them, then flags. Each flag
compares with the previous stage that had the same number:

- setup or hold slack turned negative (or is negative at the first measurement);
- an already negative TNS grew by more than the threshold (default 5%);
- the minimum clock period, `1/fmax`, grew by more than the threshold;
- the stage logged errors.

The period is used as a ratio only, so the ns/ps difference between platforms does not matter. A dip that later
recovers stays visible, on purpose: this is a report, and `diagnose` still decides failure.

**What it showed.** `nangate45_aes_base` has negative hold slack (-0.012) and hold TNS -0.56 at `5_1_grt`, which
`diagnose` does not mention. Both recover by the final report.

**Known limits.**

1. The 5% default is a judgement, not derived from data. A very small TNS can show a huge percentage (ibex, 560%).
2. No check of clock skew, critical paths, power, IR drop, antenna or DRC counts. Congestion shows only as an error.
3. `fmax` is the single top-level metric; designs with several clocks are not broken out per clock.

**Next steps.**

1. Let `diagnose` mention hold violations at the final stage, after adding a hold-violation fixture.
2. Add routed DRC and antenna counts and clock skew to the stage report.
3. A timing cause for onsets with no repair step (aes at `5_1_grt`).

## 2026-12-23 — Clock skew, DRC and antenna columns in the stage report

`flow-orch stages` now also shows setup clock skew (`clock__skew__setup`), routed DRC violations
(`route__drc_errors`, the final count, not the per-iteration ones) and antenna-violating nets
(`antenna__violating__nets`). Skew is compared by size, ignoring sign, and its growth uses the same threshold as TNS; nonzero skew after
a previous value of exactly zero is flagged as "appeared". DRC and antenna counts are flagged whenever nonzero. Stages that record only these, such as `5_2_route`, are now listed.

**Coverage gap.** Every committed fixture that records DRC or antenna counts ends at zero, so those two flags are
tested only with synthetic data. A run that finishes with DRC violations is still a missing fixture.

**Limits.** Only setup skew is shown. Skew can be tiny, so a large percentage may be a very small change.
`diagnose` does not use any of the three.

**Direction.** The owner asked whether the project is still on track to be a full flow orchestrator. Diagnosis and
recommendation partly exist; running the flow, applying a fix and verifying it do not (`runner/` is not started).

**Next steps.**

1. A minimal run, change, re-run, compare loop, starting with one fix on one design.
2. Hold-violation and DRC-violation fixtures, and let `diagnose` report them.

## 2026-12-23 — Timing failures: the stage that made it materially worse, and only timing messages

**Evaluation.** Eight sky130hd runs, not committed as fixtures. The expected stage matched in 8 of 8, but the
expectations were written with the tool's own rule, so this verifies the implementation and not the usefulness.

- Helpful: `aes_high_util` (FLW-0024), `gcd_low_capacity` (GRT-0116).
- Partly: `gcd_high_util` (GPL-0301 is not catalogued, so no hint), `gcd_base` (gcd already fails timing at
  floorplan), `gcd_tight_clock` (same stage as `gcd_base`, the default run), `ibex_base` (the bigger drop is at
  global route).
- Not helpful: `ibex_tight_clock` and `aes_base` (only unrelated notices).

**Fix 1: the stage.** Errors still win and a final slack of 0 or more is still clean. The onset is computed as before.
A later stage replaces it when, against the previous measured stage, the violation at least doubled, the minimum clock
period (`1/fmax`) grew by at least 1%, and every later slack stayed below the earlier value. The largest drop wins.
The onset is still named in the reason. Two of the eight change stage: `aes_base` from `2_1_floorplan` to `5_1_grt`,
and `ibex_base` from `4_1_cts` to `5_1_grt`. Rejected: taking the largest period growth would move `gcd_base` to
placement although floorplan already fails badly, and the 5% threshold of `trend.py` would miss `ibex_base`.

**Fix 2: the evidence.** A timing failure lists only messages catalogued as timing, from the reported stage and the
onset stage, and says plainly when there are none.

The evaluation's `expected.txt` holds old-rule answers, so `aes_base` and `ibex_base` now differ on purpose.

**Not fixed.** `stages` prints huge TNS percentages from near-zero bases (`aes_base` 4972%, `ibex_base` 9167%).

**Not tested.** No run was expected to pass, so there is no false-alarm data, and none ended with DRC or antenna
violations.

**Known limits.**

1. The thresholds were chosen after seeing these runs, and only two runs exercise the move, so this is not
   independent validation.
2. `fmax` is one top-level number and may not track worst slack.
3. A slow decline over many stages never doubles in one step, so it stays at the onset.
4. A step is skipped when either of its two stages lacks `fmax`.

## 2026-12-23 — `flow-orch fix`: one change, one re-run, one verdict

**Decisions.** `fix` is a dry run unless `--execute` is given, needs a new or empty `--work-dir`, and makes exactly one
attempt. The original run is only read. Fixes are a registry keyed by message id (`fixes.py`), the comparison is pure
(`verify.py`), and the Docker code moved from `scripts/make_fixture.py` to `runner/`. Logs do not record the original
make settings, so the re-run uses the image's `config.mk` plus any `VAR=value` given.

**The fix.** FLW-0024 and GPL-0301 lower `CORE_UTILIZATION` to `U*50/D`, rounded down to a multiple of 5, where `U` is
the logged utilization and `D` the last logged design area percentage before the failing stage. The target is 50%
because design area grows during the flow (gcd: 57% to 75% on nangate45, 50% to 95% on sky130hd), so aiming for 60%
would probably fail on sky130hd.

**Real runs.** Image `openroad/orfs:latest`, both as expected, originals unchanged.

| Original | Change | make | Verdict |
| --- | --- | --- | --- |
| nangate45 gcd high util (FLW-0024) | 95 -> 45 | status 0, 33 s | original failure gone, run still fails on setup timing from `4_1_cts` |
| sky130hd gcd high util (GPL-0301) | 95 -> 35 | status 0, 50 s | original failure gone, run still fails on setup timing, already negative at floorplan |

A 3 s timeout gave INCONCLUSIVE (exit 3), and SIGINT, SIGTERM, SIGHUP and SIGQUIT gave exit 130. No container was left after any of them.

**Limits.**

1. The 50% target rests on one design on two platforms.
2. The same-design check is partial: it does not cover `PLACE_DENSITY_LB_ADDON`, routing settings or the image version.
3. It could give a false INCONCLUSIVE if floorplan metrics vary with utilization on other designs.
4. Designs whose log directory uses an ORFS design nickname come out INCONCLUSIVE.
5. SIGKILL, and any signal other than SIGINT, SIGTERM, SIGHUP and SIGQUIT, can leave a container running. Of those
   four, one already ignored at start stays ignored and does not stop the run.
6. `FIXED` is shown only by synthetic tests.

**Next steps.**

1. A real run that ends in `FIXED`, on a design that meets timing.
2. A catalog entry for GPL-0301.
3. Hold-violation and DRC-violation fixtures, and let `diagnose` report them.

## 2026-12-23 — First real run to reach FIXED (ibex, nangate45)

The entry above says no real run had reached "fixed". One now has.

**Setup.** ibex on nangate45, which closes timing by default, was forced to fail with `CORE_UTILIZATION=95`. It stopped
at `3_1_place_gp_skip_io` with FLW-0024 (make status 2, 47 s). `flow-orch fix` proposed 95 -> 45 from a 96% design
area logged at `2_4_floorplan_pdn`.

**Result.** The re-run completed to GDS (make status 0, 251 s) and the verdict was `FIXED` (exit 0). Final setup slack
+0.018 ns, hold slack +0.030 ns, 0 routed DRC and 0 antenna violations, no error lines in the logs. Setup slack was
-0.008 ns at `5_1_grt` before recovering, so the margin is small.

**What it does not show.** The failure was created on purpose and is the kind this one fix is built for. It says
nothing about failures with other causes, or about designs that do not ship with ORFS. The run is not committed as a
fixture.

## 2026-12-23 — `flow-orch fix` on the user's own designs

**Decisions.** `--design-config` re-runs the user's own `config.mk`. The design home is mounted over the image's
`flow/designs`, so `./designs/...` references work and a missing user file cannot resolve to a shipped one. The design
home, the config directory and each `--mount-dir` are also mounted at their host paths. Every mount is read-only.
`FLOW_HOME` and `WORK_HOME` are given on the make command line, which wins over an ordinary assignment in `config.mk`.
An `override` line can still replace them; the check warns about `override WORK_HOME`. A static check
(`designfiles.py`) reads the makefiles as text, never executes them, and stops on a missing or unmounted Verilog file,
SDC file or include. `/work` paths are treated as generated and not checked.

**Real runs.** Image `openroad/orfs:latest`, designs copied out of the image to a temporary directory outside the
repository. Each original was run by hand and failed with FLW-0024 (make status 2).

| Design | Layout | Change | make | Verdict |
| --- | --- | --- | --- | --- |
| ibex renamed `mychip`, utilization 95 | `<home>/nangate45/mychip/` | 95 -> 45 | status 0, 240 s | `FIXED` (exit 0) |
| gcd renamed `flatgcd`, utilization 95 | one directory, `--make-dir`, `--mount-dir` | 95 -> 45 | status 0, 32 s | original failure gone, run still fails on setup timing from `4_1_cts` (exit 1) |

Without `--make-dir` the flat design was refused (exit 2, with the hint), without `--mount-dir` it gave a warning, and
with its SDC file renamed it was refused. A `$(shell touch ...)` next to `config.mk` created nothing in the dry run,
and in the re-run it failed with `Read-only file system`. The user files and originals were byte-identical afterwards,
and no container was left.

**Limits.**

1. The file check is partial: it does not see Verilog includes or files sourced by SDC or Tcl scripts.
2. User-modified platforms, tools and `flow/settings.mk` are not used. `settings.mk` is read only from `--make-dir`.
3. Designs with `BLOCKS` are untested, and so are SELinux and rootless Docker.
4. A reference spelled through a symlinked path is reported as not mounted.
5. The design nickname limit in the first `fix` entry is resolved only with `--design-config`.

## 2026-12-24 — Explaining why setup timing misses

**Decision.** For a setup timing failure `diagnose` now also prints how large the miss is, the worst path, where its
time goes, how widespread the violations are and whether the flow improved them. Which stage is blamed, the findings
and the exit codes are unchanged. Only the run's own metrics and reports are read, and no advice is given. Stage
numbers still come from the JSON metrics; report text supplies path detail only, and only `ingest.py` knows the report
names.

**Cross-check.** A path is shown only if its slack is within 0.006 of the stage's `timing__setup__ws`. Its detail is
shown only if every row is recognised and required minus arrival matches the slack within 0.015. A real report's
uncertainty row reads `clock uncertainty` and was parsed correctly in review.

**Real runs** (sky130hd, read only). `diagnose` only gained lines.

| Run | Final miss / time between edges | Path |
| --- | --- | --- |
| riscv32i base | 1.81 / 6.00 (30%) | register to output |
| gcd base | 1.80 / 1.10 (164%) | register to register |
| gcd tight clock | 2.11 / 0.60 (352%) | register to output |
| aes base | 0.17 / 3.60 (5%) | register to register |
| ibex tight clock | 3.93 / 5.00 (79%) | register to output |

**Limits.**

1. nangate45 reports have only two decimals, so small misses and cell delays are coarse.
2. Only one path per group is in the report, and the total endpoint count is not parsed, so no share of failing
   endpoints is given.
3. Counting "buf" in a cell type name is a naming heuristic.

## 2026-12-24 — riscv32i as the user's own design

**Setup.** riscv32i on sky130hd, given to `flow-orch fix` with `--design-config`. As shipped it fails setup timing from
floorplan. With utilization forced to 95 it stopped at `3_1_place_gp_skip_io` with FLW-0024. Both matched expectations
written from the raw logs before the tool was run.

**Result.** The proposed change was 95 -> 50 (25 files checked). The re-run finished with make status 0 in 340 s. The
verdict was that the original failure is gone, but setup timing still fails at `2_1_floorplan`.

| | Final setup slack | Final setup TNS | Violating endpoints |
| --- | --- | --- | --- |
| As shipped | -1.810 | -166.401 | 480 |
| After the fix | -1.786 | -176.892 | 512 |

Routed DRC and antenna violations were 0. This is not a timing improvement: the fix targets utilization only.


## 2026-12-24 — No OK for hold failures or cut-off runs

**Problem.** `diagnose` could print `OK` for a run with negative hold slack, or one whose step was killed.

**Markers,** checked against the image's `flow.sh`, `synth.sh`, `run_command.py` and `genElapsedTime.py`.

| Marker | Written | Means |
| --- | --- | --- |
| `<stage>.tmp.log` | while an OpenROAD step runs; renamed when `flow.sh` exits, also on failure | the step did not end |
| `Elapsed time:` line | by `run_command.py` in a `finally`, so also when only OpenROAD is killed | the step ended, not that it succeeded |
| `Log ... Elapsed ... Peak Memory` table | only after success | the step succeeded |

`6_1_merge`, `6_merge_*`, `6_drc`, `6_lvs`, `6_cdl`, `6_write_net_rc`, `6_write_segment_rc` and
`1_2_yosys_metrics` never get the table. `*_lec_check` logs
have neither marker and are not judged. Yosys steps write straight to `.log`. Metrics JSON is not used as a marker,
because failing steps have one too. ORFS added the table to `flow.sh` on 2025-07-07 and to `synth.sh` on 2026-05-14,
so Yosys steps and the others are judged by the table separately.

**Decisions.** A logged error wins, then setup, then hold. Hold counts only if last measured at CTS or later, since it
is not repaired before that. A run whose logs lack the table everywhere is not judged by the table.\nA run that reached `6_report` is `NOT VERIFIED` if a phase between others has no logs or slack is missing at\n`6_report`. Without a `6_1_merge` log it is `OK SO FAR`. A cut-off step is also reported above an error from a step\nthat runs after it.

**Real runs.** Stored runs were unchanged except the killed riscv32i re-run, which now reports `5_2_route` as
incomplete above its setup failure, and the stored hung-attempt run under `orfs-runs`, which now reports `5_1_grt` as
incomplete (a correct detection).

| Experiment (nangate45) | Result |
| --- | --- |
| gcd, SIGKILL of openroad only during `3_3_place_gp` | no result table, exit 3 |
| gcd, container removed at the same point | only the `.tmp.log`, exit 3 |
| gcd, `make place` to completion | `OK SO FAR`, exit 0 |
| ibex, 170 MB memory limit | OOM in `3_1_place_gp_skip_io` reported as incomplete; setup also fails there, exit 1 |
| gcd, 2.0 period, 0.3 hold uncertainty, hold repair skipped | hold fails from `4_1_cts`, setup met, exit 1 |

No hold warning was logged in the last run. The first and last are stored as fixtures.

**Limits.**

1. An OOM in the very first step, or any OOM with an ORFS version without the table, shows as `OK SO FAR`: no
   other log has the table. A killed first Yosys step that left the `Elapsed time` line is not detected either.
2. A KLayout failure during the GDS merge still writes the `Elapsed time` line. It is detected only if it printed an
   `ERROR:` line or an `[ERROR]` line. ORFS's `def2stream.py` messages, which have no id, were the missed case.
3. A re-run that stops between steps while all the old later logs are still present looks complete.
4. `diagnose` run between a step's `Elapsed time` line and its table would call it incomplete.
5. That a step was killed is always inferred.
6. Missing logs are detected only for a whole phase strictly between two phases that have logs. Deleted leading
   phases, or deleted logs within a phase, still read `OK`.

**No paths.** OpenSTA reports the slack of no paths as 1e+39. A slack that large counts as not measured and is never
printed. An unconstrained run that reached `6_report` is `NOT VERIFIED`, and `fix` never calls it `FIXED`. Hold alone
being unmeasured at every stage, as in a design constrained only by `set_max_delay`, does not stop `OK`.

## 2026-12-24 — `fix` for setup timing failures

**Gate.** Each candidate was measured with real runs before it was implemented (ORFS image `sha256:6431578e08ab`).
Setup WS, TNS and hold WS are at `6_report`; DRC and antenna violations were 0 in every run that has numbers below.

| Run | Setup WS | Setup TNS | Hold WS | Area | Seconds |
| --- | --- | --- | --- | --- | --- |
| nangate45 gcd, base | -0.0331 | -0.315 | 0.0608 | 869.8 | 35 |
| gcd, `ABC_AREA=0` | -0.1621 | -6.502 | | | |
| nangate45 aes, base | -0.0206 | -0.157 | 0.0019 | 18808 | 212 |
| aes, `SKIP_INCREMENTAL_REPAIR=0` | -0.0037 | -0.0037 | 0.0107 | 18991 | 202 |
| gcd, `SKIP_INCREMENTAL_REPAIR=1` (reverse) | -0.0340 | -0.376 | | | |
| sky130hd riscv32i, base | -1.810 | -166.4 | 0.590 | 76208 | 329 |
| riscv32i, `REMOVE_ABC_BUFFERS=0` | -1.475 | -157.9 | 0.624 | 76116 | 409 |
| sky130hd ibex, base | -0.0528 | -0.0528 | 0.413 | 154576 | 731 |
| ibex, `REMOVE_ABC_BUFFERS=0` | +0.0988 | 0 | 0.409 | 154503 | 1204 |

`ABC_AREA` was rejected: it made gcd much worse. The change rejected there was 1 to 0; 0 to 1 is in the 2026-12-26
entry. In the reverse gcd run, leaving repair on was better by only 2.7% of
the miss and took 4.9% more area.

**Decisions.** At most two changes are tried, `SKIP_INCREMENTAL_REPAIR=0` then `REMOVE_ABC_BUFFERS=0`, one run at a
time, each against the original, never combined. A candidate variable passed as `VAR=value` is taken as the original's
setting and kept in the other try. A candidate undone by an `override` in the config is skipped. A run is `IMPROVED` only if setup WS gains at least 5% of the original
miss and TNS is at most 5% worse, so that small shifts are not reported as progress. Constraints and the clock are
never changed. A re-run is judged only if its `1_synth.sdc` and `1_2_yosys.v` are those of the original;
both were identical between repeated runs and between the base and `REMOVE_ABC_BUFFERS=0` runs of riscv32i and ibex,
so nothing is normalised. Constraints can also be added after synthesis (a `POST_FLOORPLAN_TCL`, say), so the latest
SDC both runs wrote must match too; `6_final.sdc` was byte for byte the same between the base and changed runs of aes,
riscv32i and ibex. The netlist's `src` attributes record source paths and are ignored. Setup WS, TNS, instance area and I/O count before `5_1_grt` were exactly equal between the
base and changed runs of aes and gcd, so `SKIP_INCREMENTAL_REPAIR` requires them to be equal.

**Limits.**

1. Each candidate rests on two designs.
2. The second design for `SKIP_INCREMENTAL_REPAIR` (gcd, in reverse) barely shows an effect.
3. That change only helps configs that turned the repair off.
4. ORFS marks `REMOVE_ABC_BUFFERS` as deprecated.
5. Runs can take longer: ibex went from 731 s to 1204 s.
6. For `REMOVE_ABC_BUFFERS`, differences in placement, CTS or routing settings between the original run and the re-run
   cannot be detected.

## 2026-12-25 — `report`, one HTML page per run

**Decisions.** `diagnose` and the page are built from the same summary, so the page cannot say something else.
`fix --execute` records facts only (status, timeout and file digests) in `fix_result.json`; `report` judges the
re-runs again with the same code, and shows nothing as a verdict if the original or a re-run changed. Log text is
escaped, stripped of non-printing characters and, past 400 characters, cut in the middle (suggested commands are not). An existing output is replaced only if it is
an earlier report.

**Limits.**

1. The digests notice changed files, not a deliberately forged `fix_result.json`.
2. Fix results are found only through `--fix-dir`.

## 2026-12-25 — Routing DRC and antenna violations fail a run

**Evidence.** `5_2_route.json` records `detailedroute__route__drc_errors` and
`detailedroute__antenna__violating__nets`; ORFS `util/genRuleFile.py` uses both. Per-iteration keys end in `__iter:N`.
`scripts/detail_route.tcl` checks antennas in a repair loop and once more at the end, so the antenna key appears
several times in one file and the last value is the final one.

A step after detailed routing records them without that prefix: nangate45 gcd with a `PRE_FILLCELL_TCL` hook that
routes again put `route__drc_errors: 10` in `5_3_fillcell.json`.

**Decisions.** Each count is read from the last step that recorded it: with the `detailedroute__` prefix, or with any
prefix but `globalroute__` in a step after `5_2_route`. A step that was cut off is skipped. Either one above zero fails the run, after
logged errors, setup and hold in precedence. A run that reached `6_report` with route logs but without a count is
`NOT VERIFIED`. Global-route antenna counts are not final and are not judged. No fix is proposed for routing.

**Real runs** (`openroad/orfs:latest`; the longer periods are in copies of the SDC):

1. nangate45 gcd, 2.0 ns, `DETAILED_ROUTE_END_ITERATION=1`: 9 DRC violations, exit 1. Stored as `nangate45_gcd_drc`.
2. sky130hd riscv32i, 12.0 ns, `SKIP_ANTENNA_REPAIR_POST_DRT=1`: 3 antenna nets, exit 1. With its own 6.0 ns the
   same setting also gave 3 nets, reported under `ALSO FAILS ROUTING` after the setup failure.
3. Run 1 with `SKIP_DETAILED_ROUTE=1`: neither count recorded, `NOT VERIFIED`, exit 3.
4. Run 1 with default routing: both counts 0, `OK`, exit 0.
5. `fix --execute` on gcd with `CORE_UTILIZATION=95`: with `DETAILED_ROUTE_END_ITERATION=1` the original error went
   and 21 DRC violations were left, exit 1; without it, `FIXED`, exit 0.

`diagnose` printed the same for every earlier stored run before and after the change.

**Limits.**

1. An antenna count of 0 may mean nothing on a platform without antenna rules.
2. A hook that changes the routing after detailed routing is seen only if it records the counts again (for example
   by running `detailed_route` and `check_antennas`). The `listed in` line names only files for counts recorded at
   `5_2_route`, so a count from a later step names none.
3. KLayout DRC (`make drc`) records no metric and is not judged.

## 2026-12-25 — PicoRV32, and a fix for DPL-0036

**Evidence.** The YosysHQ PicoRV32 core on sky130hd with our own `config.mk` and SDC; it is not an ORFS example.

| Run (clock, `CORE_UTILIZATION`) | Seconds | Result |
| --- | --- | --- |
| 10 ns, 40 | 213 | `OK`, setup +4.268, hold +0.448 |
| 4 ns, 40 | 259 | `OK`, setup +0.111, hold +0.457 |
| 2 ns, 40 | 313 | setup fails from `2_1_floorplan` (-1.593), -1.565 at the end (TNS -595.3), hold +0.234 |
| 10 ns, 90 | 30 | make status 2, DPL-0036 at `3_5_place_dp`, 95.5% full, 14 cells unplaced |

The three completed runs had 0 routed DRC violations and antenna nets, and their raw metrics matched the verdicts
(the two `OK` and the setup failure). No fix applies to the 2 ns run, because `repair_timing` already ran at
`2_1_floorplan` and `5_1_grt`. DPL-0036 was unknown to the tool before.

**Decisions.** Every DPL-0036 gets the catalog hint. A lower `CORE_UTILIZATION` is proposed only when the last
DPL-0006 line before the error in the same step logged at least 90% utilization; below that the cause may be
blocked space, which lowering utilization is not known to help. 90 is a judgment. The new value uses the same
formula as for FLW-0024 and GPL-0301: design area was 95% with utilization 90, so 90*50/95 rounded down to a
multiple of 5 gives 45.

**Real run** (`openroad/orfs:latest`): `fix --execute` on the 90 run re-ran with `CORE_UTILIZATION=45`; make status
0 in 230 seconds, `FIXED: DPL-0036 is gone and no error, setup, hold, routing DRC or antenna failure was found`,
setup +4.063, hold +0.454, 0 routed DRC violations and antenna nets.

**Limits.**

1. One failing run.
2. The threshold is a judgment.
3. Designs can be legalized above 90%, so a high utilization does not show that it is the cause.
4. Below 90% only the hint is given.

## 2026-12-26 — `ABC_AREA=1` for setup timing

**Evidence.** PicoRV32 at a 3 ns clock on sky130hd, one setting changed per run. DRC and antenna violations were 0 in
every completed run here and below.

| Run | Setup WS | Setup TNS | Hold WS | Area |
| --- | --- | --- | --- | --- |
| base | -0.659 | -21.0 | 0.346 | 112319 |
| `ABC_AREA=1` | -0.117 | -1.1 | 0.345 | 114310 |
| `ENABLE_DPO=0` | -0.593 | -18.0 | 0.349 | 112208 |
| `CTS_BUF_DISTANCE=100` | -0.602 | -21.9 | 0.347 | 111890 |
| `SETUP_SLACK_MARGIN=0.2` | -0.603 | -34.2 | 0.239 | 114392 |
| `REMOVE_ABC_BUFFERS=1` | -0.603 | -22.0 | 0.170 | 111760 |
| `PLACE_DENSITY` 0.8 | -0.639 | -30.2 | 0.438 | 112925 |
| `SYNTH_HIERARCHICAL` | -0.659 | -21.0 | 0.346 | 112319 |
| `SETUP_MOVE_SEQUENCE` | -0.659 | -21.0 | 0.346 | 112319 |
| utilization 30 | -0.675 | -23.7 | 0.274 | 113974 |
| `SWAP_ARITH_OPERATORS` | -0.788 | -96.9 | 0.139 | 114368 |
| `ADDER_MAP_FILE=` | -1.209 | -196.7 | 0.238 | 110138 |

`ABC_AREA=1` improved two designs: PicoRV32 (-0.659 to -0.117) and riscv32i (-1.810 to -0.557). It had no effect on
sky130hd aes (-0.169), gcd (-1.796) or ibex (-0.053), which are mapped with `ABC_NEW`. On nangate45, gcd was better by
0.129 with 1 than with 0, and ibex was worse (-0.0066 with 1, +0.0047 with 0).

The other settings tried outside PicoRV32 did not help enough: `ENABLE_DPO=0` and `CTS_BUF_DISTANCE=100` gave
riscv32i -1.780 and -1.788 (base -1.810) and gcd -1.753 and -1.796 (base -1.796), and `CTS_BUF_DISTANCE=100` gave aes
-0.213 (base -0.169). Runs were made four at a time, so their durations are not compared. The first ibex runs and aes
with `ENABLE_DPO=0` timed out; the ibex `ABC_AREA=1` result is from a later run.

**Decisions.** `ABC_AREA=1` is proposed only when `1_2_yosys` logged ABC's speed script and an ABC pass, and is tried
after `SKIP_INCREMENTAL_REPAIR=0` and `REMOVE_ABC_BUFFERS=0`; at most the first two candidates that apply are tried.
It writes another netlist, so it is judged only after a control run, the same command without the change, reproduced
the original: OpenROAD version where logged, `1_synth.sdc`, `1_2_yosys.v`, the latest late SDC, setup WS and TNS, hold
WS, instance area and I/O count at every stage, and the final routing DRC and antenna counts. The change must then keep
`1_synth.sdc` and the latest late SDC, which were identical in the riscv32i and PicoRV32 pairs. When the control fails,
the change is not run and no `BEST:` is given, because earlier tries were judged by a partial check.

**Files edited during a run.** Design files are mounted live. Editing `gcd.v` after the control run's synthesis made
the `ABC_AREA=1` run build other RTL and report `FIXED`, because only the SDCs are compared for a change that writes
another netlist. Two checks were added. The `ABC_AREA=1` run must log the control run's RTLIL SHA-1 at
`1_1_yosys_canonicalize`; both use the same command and paths, so the path dependence below does not matter. With
`--design-config`, the mounted files are hashed before the first run and after the `ABC_AREA=1` run, and a change or
an unreadable file makes it `INCONCLUSIVE` with no `BEST:`. `fix_result.json` marks such a try with
`inputs_changed`.

**Why a control run.** A first version compared the SHA-1 of the canonical RTLIL that the `1_1_yosys_canonicalize` log
records, with the ABC pass number and a few floorplan values, in place of the netlist. Validation found that it gave
false `FIXED` and `IMPROVED` verdicts: a synthesis variable that was not passed (`SYNTH_MEMORY_MAX_BITS`) and a
`LIB_FILES` copy with other delays both leave that hash unchanged. The hash also depends on the source paths. A control
run tests the whole set-up instead of a list of inputs.

On the saved runs, the control check accepts PicoRV32 `sweep/base` against `sweep/moves`, and rejects riscv32i `base`
against `rerun2` from `3_3_place_gp` on (final setup WS -1.810 and -1.786, with identical SDCs).

**Limits.**

1. Two designs improved, and nangate45 ibex got worse.
2. Designs mapped with `ABC_NEW` get no proposal.
3. An SDC that names cells differs after synthesis, so such a run is not judged.
4. A missing setting that has no effect on the original but matters with `ABC_AREA=1` passes the control run.
5. A file edited between the original run and the control run is seen only through the SDCs, netlist and metrics.
6. A flow that does not repeat exactly cannot be judged.
7. A file edited and reverted during a run is not seen by the file hashes; an RTL edit is still seen through the RTLIL
   SHA-1 if synthesis read it.

## 2026-12-26 — Combining timing settings: not added to `fix`

**Question.** Do settings that help on their own help more together with `ABC_AREA=1`? Times in ns, all sky130hd. PicoRV32 is at a 3 ns clock. Each row is one full build.

| Design and settings | Setup WS | TNS | Hold WS | Area |
| --- | --- | --- | --- | --- |
| `riscv32i`, `ABC_AREA=1` | -0.557 | -32.5 | 0.598 | 78460 |
| with `REMOVE_ABC_BUFFERS=0` | -0.564 | -9.36 | 0.686 | 78304 |
| PicoRV32, `ABC_AREA=1` | -0.117 | -1.1 | 0.345 | 114310 |
| with `ENABLE_DPO=0` | -0.098 | -0.73 | 0.374 | 114600 |
| with `CTS_BUF_DISTANCE=100` | -0.133 | -1.03 | 0.351 | 113895 |
| with `ENABLE_DPO=0` and `CTS_BUF_DISTANCE=100` | -0.164 | -1.28 | 0.355 | 114009 |
| with `REMOVE_ABC_BUFFERS=1` | -0.315 | -7.18 | 0.254 | 114393 |

All builds finished with no routed DRC or antenna violations. The `ABC_AREA=1` rows are the earlier single-setting runs.

**Decision.** `fix` keeps trying one change at a time.

- No combination closed timing. The best gain in the worst slack over `ABC_AREA=1` alone was 0.019 ns.
- Gains do not add up. `REMOVE_ABC_BUFFERS=1` helped PicoRV32 alone and made it much worse on top of `ABC_AREA=1`.
- On `riscv32i` the combination cut TNS by about 70% and left the worst path where it was.

**Limit.** Two designs, and only `riscv32i` had two of the tool's own changes to combine.

## 2026-12-26 — Explaining hold failures

`diagnose` and `report` now explain a hold failure from the `report_checks -path_delay min` sections: a from-the-start
block and the worst hold path. The path is checked against `timing__hold__ws`, as for setup. Skew is computed from the
two clock arrivals of the path, not taken from `clock__skew__hold`, which includes uncertainty. Setup output is
unchanged. No advice is given. Tested on the fixtures and synthetic reports.

## 2026-12-26 — Clock period reached

A finished run that misses setup, with nothing that closes it, now says what period its final layout reached:
`1/fmax` from `6_report`, which in real runs equals the asked period minus setup WS, I/O paths with fixed delay
included. The asked period comes from the `create_clock` in the latest SDC written after synthesis, not from the
path report, which rounds to two decimals. `1/fmax` must be within 2e-4 of the asked period of `asked - WS`; the
largest miss seen in real runs was 4e-6. The wording is "reached". It never says to use that period or that a run at it will pass, and no SDC is
edited or proposed.

| Run | Asked | Setup WS | Reached |
| --- | --- | --- | --- |
| riscv32i | 6 ns | -1.810 | 7.810 |
| PicoRV32 | 3 ns | -0.659 | 3.659 |
| PicoRV32 | 2 ns | -1.565 | 3.565 |
| ibex tight | 5 ns | -3.929 | 8.929 |
| asap7 gcd | 310 ps | -81.247 | 391.247 |

The ibex figure shows why it is not a promise: the real 10 ns run missed by 0.053.

**Limits.**

1. It describes one finished layout. A new run is placed and routed differently and can still miss.
2. I/O delays that grow with the period need longer. Only the worst path's is estimated, as an inference.
3. Half-cycle, multicycle and cross-clock paths may need longer.
4. Nothing is said for more than one clock, without a readable SDC, or when fmax and setup WS disagree.

## 2026-12-27 — Comparing two runs

`compare` says what got worse and better between an old and a new run of one design. A different clock period
makes the numbers incomparable, so none is labelled. Other constraint differences leave only setup and hold
unlabelled. A stopped run is compared only up to the step it stopped at. A later step whose files are more than 60 s
older than an earlier step's is taken as left from an earlier attempt and not compared. The thresholds are the ones
`fix` judges with.
Netlist, constraints and OpenROAD version are only reported: no change is put down to the RTL.

**Limits.** One run of each is compared, so a flow that does not repeat exactly can show a change that means
nothing. Per-stage labels are context and never change the exit code. Left-over files are recognised by the step
reached and by modification times, so a copy that does not keep times can hide them or make current files look
left over. Files left within 60 s are not told apart by time.

## 2026-12-27 — Parallel `fix` builds: not built

Measured on this 16-thread machine with PicoRV32, sky130hd, at 3.66 ns: one build alone took 344 s; two identical
builds at once took 663 s and 665 s. That is about 1.9 times slower each, so running `fix`'s builds two at a time would
save about 3% when two builds are needed, and take about twice as long when the first change already works. `fix` keeps
building one at a time. One measurement on one design.

## 2026-12-27 — Watching a run

`watch` reads a run's files while ORFS writes them. It uses the same failure rules as `diagnose`, plus one warning:
`LIKELY TO FAIL` when setup misses by 20% of the period or more at `4_1_cts` or `5_1_grt`. It never stops the run.
While watching, a later step whose files are more than 2 s older than an earlier step's is taken as left from an
earlier run; in the 57 stored runs replayed, no file times were out of run order by that much.

Files whose newest log is over 60 s old at the start are not judged until a log is written: a stopped run, a run
about to be redone and a long quiet step look the same on disk, and `clean_*` leaves old logs behind. `OK` also needs
the final layout in the results, because a killed GDS merge can leave a log that looks normal.

**Evidence for 20%**, from the 46 finished runs in the evaluation directories and 7 fixtures with a final setup slack
(several stored runs repeat one another):

- Setup slack negative at `5_1_grt` but met at `6_report`: 5 runs, none short by more than 2.5% of the period.
- Largest gain from `4_1_cts` to `6_report`: 12.3% of the period (sky130 gcd, 0.6 ns period).
- 28 runs were short by 20% or more at CTS or global routing, and all failed.
- sky130 ibex at 5 ns was 78% short at CTS, about 3 of 18 minutes of step time in.
- `likely` on copies of the evaluation runs cut at CTS and at global routing flagged no passing run (7 passed).

**Limits.** Few designs and platforms, and no run that was short by between 11% and 20% and then recovered or
failed to say where the line should be. The warning is not a certainty.

## 2026-12-27 — Answer first in diagnose, report and compare

`diagnose` now prints the answer and `--verbose` the evidence; `compare` starts with what got worse and better. No
verdict or exit code changed. The first failure shown is where setup slack turned negative, with a later material
worsening on its own line. The TNS by endpoint count quotient was dropped, since it is not an average miss. The time
unit is named only when the clock period and fmax tell it. GPL-0301's catalog entry comes from its message text alone;
the OpenROAD source was not read.

## 2026-12-27 — No OK when the GDS merge wrote no layout

**Problem.** A killed GDS merge can leave a normal-looking `6_1_merge` log (limit 2 of "No OK for hold failures or
cut-off runs"), and `diagnose` then said `OK`.

**Rule.** With a `6_1_merge` log, a run is `NOT VERIFIED` if that log is stale, or if its results hold a final GDS,
OAS, ODB or DEF but no non-empty `6_final.gds` or `6_final.oas` that is, within 2 s, as new as the log,
`6_final.odb` and `6_final.def`, and the size of `6_1_merged` if that exists. In the stored real runs the layout is at
least 2.8 s newer than the ODB and DEF, and as large as `6_1_merged`. `compare` marks such a new run incomplete and
`fix` judges such a re-run or control run `INCONCLUSIVE`. Without any of those files nothing is checked, because the
run may be a copy of the logs alone, which keeps exit 0 and gets a note.

**Limits.**

1. Deleting only the GDS and keeping the ODB gives `NOT VERIFIED`.
2. So can a copy that does not keep modification times.
3. A copy of a killed merge without its results still exits 0. Only the note in `diagnose` and `compare` says so.
4. `report --fix-dir` judges stored re-runs again, so an earlier verdict can change.

## 2026-12-27 — sky130hd test runs

Three finished sky130hd gcd runs are now fixtures: `base` (misses setup), `tight_clock` (0.6 ns) and `high_util`
(GPL-0301). gcd only, to keep the repository small. Their `expected.json` was written from the raw metrics and the
error line. `run.status` in the evaluation directories starts with the case name, which `make_fixture.py` does not
read, so they were packaged from copies without the name. The image id is null, since it was not recorded with the runs.

## 2026-12-27 — compare as a page

The page is an option of `compare`, not of `report`, because it takes the same two runs and answers the same question.
Its judgments and exit codes are `compare`'s own: both outputs are built from the same lines, and the page judges
nothing. It starts with the same marker as `report`'s page, so `--force` of either command can replace either page.

## 2026-12-27 — Explaining routing DRC violations

**Evidence.** The stored final `5_route_drc.rpt` files hold three-line entries: rule, sources, box and layer. In
`nangate45_gcd_drc` the 9 violations are at 6 places. All stored antenna logs are empty.

**Rule.** `diagnose` names rules, places and nets only when the count is from `5_2_route` and the report lists as
many violations. A place is boxes on one layer that touch, transitively. No cause or advice is given.

**Limits.**

1. A report left from an earlier run with the same count would be believed.
2. Sources without a name (`obstruction: `) and one `comment:` line before the box are read. Any other unfamiliar
   line still drops the whole block, so another ORFS version may get none.
3. Antenna violations are not explained, since no stored run has one to show the format.
4. With setup and routing failures together, the default output can reach 16 lines (`nangate45_aes_base` with its
   iteration 5 report as the final one).

## 2026-12-27 — Explaining antenna violations

**Evidence.** The `drt_antennas.log` of a sky130hd riscv32i run lists 21 pins with their ratios per layer. Six ratios
are marked `(VIOLATED)`, on 6 pins of 3 nets, which equals the run's counted nets and pins.

**Rule.** `diagnose` names nets, pins and layers only when the count is from `5_2_route` and the marked ratios give the
same numbers of nets and pins. No cause or advice is given.

**Limits.**

1. Only side area on met3 has been seen violated.
2. A report left from an earlier run with the same counts would be believed.
3. A report over 8 MB gets no block.

## 2026-12-27 — Stopping hopeless `fix` builds early: not built

**Question.** Should `fix --execute` stop a build once it is clearly losing? Worked out from the stored runs' step times
and metrics; verdicts below are by hand, not tool output.

**Time at stake.** A logged error already ends `make`, so stopping saves nothing there. Stopping on routing violations
after `5_2_route` saves 2-6% of a build and loses the final slack. Stopping at CTS or global route would save 68-87%.

**No early timing rule is safe.**

- `watch`'s "likely to fail" (a miss of 20% of the period) predicts that timing will not close, not that a change will
  not help. It would have stopped three runs that improved: riscv32i `REMOVE_ABC_BUFFERS=0` (-1.810 -> -1.475) and
  PicoRV32 `CTS_BUF_DISTANCE=100` and `ENABLE_DPO=0`.
- "Worse than the original at the same stage" also fails: the order changes later in the flow (PicoRV32
  `REMOVE_ABC_BUFFERS=1`, riscv32i `ENABLE_DPO=0`, riscv32i utilization re-run).
- A margin does not hold either. From global route to the end, sky130 ibex recovered 0.200 ns when its whole miss was
  0.053 ns.

**Decision.** `fix` lets every build finish.

**Revisit** only for the one safe case: stopping when the verdict is already certain to be `INCONCLUSIVE` (a control run
that no longer matches the original). No stored `fix` run had that happen.

**Limit.** Few designs, mostly sky130hd. Where routing takes hours the saving would matter more, but predicting the
winner would be no easier.

## 2026-12-28 — Global routing congestion: what clears it

**Why.** No stored run had a routing or antenna failure that was not forced, so designs were built at higher
utilizations. The builds that reached detailed routing left no violations. The usable failure was `GRT-0116` on
sky130hd.

**The catalog's advice does not work as written.** ORFS sources `FASTROUTE_TCL` when it is set and reads
`ROUTING_LAYER_ADJUSTMENT` only otherwise (`scripts/floorplan.tcl`). Most platforms, including nangate45, asap7 and
sky130hd, set it, and some designs set their own (the floorplan log then has a `source ...fastroute.tcl` line). Setting
`ROUTING_LAYER_ADJUSTMENT` there changes nothing: `aes` at 40% gave identical routing totals with and without it. The
catalog only said so for nangate45.

**Editing the script does work.** sky130hd `aes` sets an adjustment of 0.4 in its own script (design default 35%
utilization). Builds with a copy of the script, passed as `FASTROUTE_TCL`, two at a time, 3600 s limit:

| Utilization | Adjustment | Global routing overflow | Result |
|---|---|---|---|
| 30% | 0.4 | 0 | routed, 0 violations |
| 40% | 0.4 | 4 | `GRT-0116` |
| 45% | 0.4 | 1024 | `GRT-0116` |
| 60% | 0.4 | 5682 | `GRT-0116` |
| 40% | 0.2 | 0 | routed, 0 violations (setup WS -0.276) |
| 40% | 0.1 | 0 | detailed routing not finished at the limit |
| 45% | 0.2 | 0 | detailed routing not finished at the limit |
| 45% | 0.1 | 0 | routed, 0 violations |

A lower adjustment cleared global routing in all four cases. It does not promise a build that finishes: the two that
hit the limit are unknown, not failed.

**Limit.** One design on one platform.

**`fix` on the real failure.** `fix --execute --timeout 7200` on the 40% `aes` run (`CORE_UTILIZATION=40`) lowered
0.4 to 0.2 in a copy of the design's script. The re-run finished in 1484 s and got past global routing:
`ORIGINAL FAILURE GONE, BUT THE RUN STILL FAILS`, setup timing (WS -0.308 at `5_1_grt`, -0.276 at the end). Run alone, it
was also faster than the 2269 s the same setting took when two builds ran at once.

## 2026-12-29 — One sky130hd fixture larger than gcd

This revisits "gcd only" from 2026-12-27. gcd misses setup from floorplan, so no sky130hd fixture had a failure that
starts late and then gets materially worse. `sky130hd_ibex_base` is the finished default-settings ibex run (make exit
status 0, 731 s): negative from `4_1_cts` (-0.011), much worse at `5_1_grt` (-0.253), -0.053 at the end. It is 52 files
and about 1 MB, under the 2 MB limit, and was packaged like the gcd ones, with a null image id. Its `expected.json`
was written from the raw metrics. riscv32i was not used: it also misses from floorplan and is larger.

## 2026-12-29 — ABC failures that Yosys only warns about

In `sky130hd_ibex_base`, `1_2_yosys.log:271` warns that ABC failed with return code 134 while mapping `ibex_core`, the
top module. Yosys then maps six more modules and finishes normally. `synth_stat.txt` lists 13167 local cells for
`ibex_core`, all `sky130_fd_sc_hd__*`, and the netlist the original run wrote has no `$` cell instance and no `assign`
with logic operators. Nothing shows whether the mapping is logically correct, fully optimised, or worse than without the
failure.

The same warning is in 7 stored runs, 15 lines, always return code 134: `ibex_base` (the fixture's source),
`ibex_tight_clock`, four other ibex variants, one line each, and `swap_arith`, one for each of its 9 modules. All use
`abc_new`; the stored gcd and aes runs also do and have no warning. No riscv32i or SERV run has it. `swap_arith` ended
worse than its base (setup WS -0.788 against -0.659), but it also changed a setting, so that shows no effect.

The sky130hd ibex and `SWAP_ARITH_OPERATORS` numbers in earlier entries come from runs with this warning. They are not
reinterpreted here.

**Decisions.**

- The verdict and exit code do not change: the flow completed and no harm is shown. The note follows the verdict and
  the failure's own lines, so `OK` is never printed without it.
- It is an observation, not a finding. The line has no message id, a finding would change the finding counts, and
  findings are not shown for a timing failure.
- No catalog entry. Entries need an id and are printed only for evidence, and there is no sourced cause or fix.
- Default and `--verbose` print the same text.

**Limits.** One message form is matched. Only return code 134 has been seen. The cause and the effect on the netlist are
unknown.

## 2026-12-29 — SERV as the user's own design

github.com/olofk/serv at commit f200eb2 (ISC), top `serv_rf_top`, sky130hd, written as a user design. Default 40%
utilization and 10 ns unless stated.

| Run | Result |
|---|---|
| 10 / 5 / 4 ns | `OK`, setup WS 4.935 / 0.853 / 0.251 |
| 60% / 70% utilization | `OK` |
| 3.0 ns | fails, -0.415; `ABC_AREA=1` gives -0.060: improved, still fails; control reproduced |
| 2.0 ns | fails, -1.337; fix not tried |
| 95% | `FLW-0024`; `CORE_UTILIZATION=45` gives `FIXED` |
| 80% | `GRT-0116`, overflow 6392, no `GRT-0704`, no proposal |
| 75% | `GRT-0116`, overflow 167, no `GRT-0704`, no proposal |
| 75%, adjustment 0.1 and 0.05 by hand | global routing cleared; detailed routing unfinished after 3600 s with two builds at once, so unknown |

**Decision.** The `GRT-0116` rule is unchanged. It needs the `GRT-0704` line for the current adjustment, and no finished
build shows that a lower value works here.

No SERV synthesis log has the ABC warning.

**Limit.** One design on one platform.

## 2026-12-29 — What the ibex ABC crash is

Reran sky130hd ibex synthesis (`openroad/orfs:latest`, Yosys 0.64+post) with a wrapper around `yosys-abc` that kept the
files of the failing call.

- 9 ABC calls; one failed with 134 (`ibex_core`, `abc_speed_gia_only.script`).
- It died in `&verify`, ABC's self-check, after `&write` had written `output.aig`: assertion
  ``Gia_ObjIsAnd(pObj)' failed``, `src/aig/gia/giaTim.c:799`.
- A separate `&cec` of that output against the call's input (with its box file) reported the networks equivalent.
- A rerun of the script without the check exited 0.
- Yosys read the written file and carried on.

**Conclusion.** On this run the netlist is not affected; only that module's self-check is lost.

**Limits.** One crash, one tool version. The nine in the `SWAP_ARITH_OPERATORS` run were not examined. Box contents are
treated as ABC treats them. Not reported upstream.

## 2026-12-29 — One table over many runs

`summary DIR` lists every run found under a directory, since sweeps and `fix` work directories leave many of them.

- The status and exit code of each row come from the same calls as `diagnose`, on the unmodified run.
- The numbers leave out stale and unreached steps, as `compare` does.
- ORFS records no make variables, so settings are not guessed: the run's path is its name.
- No `--html`, sorting or best-run pick.

## 2026-12-29 — `fix` suggests a clock period

When nothing `fix` tried closes setup timing, it now prints a period to ask for, marked inferred. This supersedes, for
`fix` only, the 2026-12-26 "Clock period reached" decision that the tool never says to use the reached period. No SDC
is edited and no run is made at the suggested period.

The figure is the reached period, or the I/O-scaled one if larger, rounded up to three decimals.

What supports it, all sky130hd:

- Three direct tests, new builds at a suggested period, of which one missed:

| Design | New run at | Setup WS |
| --- | --- | --- |
| PicoRV32, asked 3.0, reached 3.659 (a 22% miss) | 3.66 | +0.0066, met |
| SERV with `ABC_AREA=1` | 3.060 | +0.074, met |
| SERV, asked 3.0, reached 3.415 | 3.416 | -0.025, missed by 0.7% |

  PicoRV32 was built at 3.66, not the 3.659 the code would suggest. The two SERV builds ran at once. Because of the miss,
  the line says "about", not "or longer", and always says a new run can still miss slightly.
- After very large misses the figure was too low, in all four designs where a looser run also failed:

| Design | Asked, miss | Figure from that run | A looser run then reached |
| --- | --- | --- | --- |
| SERV | 2.0, 67% | 3.337 | 3.415 at 3.0 (+2.3%) |
| PicoRV32 | 2.0, 78% | 3.565 | 3.659 at 3.0 (+2.6%) |
| ibex | 5.0, 79% | 8.929, or 9.911 with I/O delay scaled | 10.053 at 10.0 (+1.4% over 9.911) |
| gcd | 0.6, 352% | 2.711 | 2.896 at 1.1 (+6.8%) |

- The tool would not itself suggest the gcd figure: its I/O delay is too coarse to scale.
- The ibex output delay is 20% of the period and the unscaled figure was off by 11%, so the scaled one is used.

No margin is added: the evidence does not support a number. A miss of 50% or more gets a warning instead. That
threshold is a judgment, with no evidence between misses of 22% and 67%.

**Limits.** Three direct tests on two designs. Only the worst path's I/O delay is scaled. Nothing is suggested unless every
planned try was run and was conclusive. A setting that applies and was not tried is named.

## 2026-12-30 — Catalog hints checked against the sources

The hints in the message catalog were checked against the OpenROAD source and the ORFS scripts in the image. Corrected:
`GRT-0116`, `SCRIPT-ERROR`, `EST-0027`, `FLW-0024`, `GRT-0246`, `ODB-0137`, `DRT-0155`, `GPL-0301` and `IFP-0028`.

- With `make print-...` in the image, routing layers set in a design `config.mk` were overridden on nangate45 and sky130hs.
  A value on the make line took effect.
- In KLayout in the image, a cell that the top cell does not use did not survive `copy_tree`.
- `fix` proposes neither `-allow_congestion` nor a routing layer setting, so no proposal is affected.

## 2026-12-30 — `fix` tries one higher utilization after a FIXED

The lowered `CORE_UTILIZATION` aims low, so after it is `FIXED`, `fix --execute` now tries one value halfway back to
the failing one, rounded down to a multiple of 5. `BEST:` names the highest `FIXED` value, not the best slack. The
exit code is that of the first verdict.

What stored runs showed before the change:

| Design | Failed at | First value | Second value | What stored runs show |
| --- | --- | --- | --- | --- |
| sky130hd serv | 95 | 45, `FIXED` | 70 | 70 built: 0 DRC, 0 antenna, setup +4.596, hold +0.333. 75 and 80 hit GRT-0116 |
| nangate45 ibex | 95 | 45, `FIXED` | 70 | 70 never run. 75 built: 0 DRC, 0 antenna, setup only +0.006, hold +0.015 |
| sky130hd picorv32 | 90 | 45, `FIXED` | 65 | No run between 45 and 90, so unknown |
| sky130hd riscv32i | 95 | 50, setup fails | not run | 65 completes, but setup also fails (-1.574). 75 hits GRT-0116 |
| nangate45 gcd | 95 | 45, setup fails at the default clock | not run | 70 hits DPL-0038 |
| sky130hd gcd | 95 | 35, setup fails | not run | 55, 70 and 80 all hit GPL-0301 |
| sky130hd aes | 80 | 45 by the formula | not run | 45 hits GRT-0116 |

Instance area and setup WS at floorplan were the same across utilizations on serv, riscv32i, aes and sky130hd gcd, so
the same-design check holds for the second run.

No third run: on serv the next midpoint is 80, which failed. Going down after a failed second value might help
nangate45 gcd, but that is one small design.

Run with the new code on serv at 95: 45 and 70 were both `FIXED` (115 and 199 seconds), and
`BEST: CORE_UTILIZATION -> 70` showed core area 122197 -> 78871 um^2, setup WS 4.972 -> 4.596 and hold WS
0.335 -> 0.333.

**Limits.** Only serv shows the exact second value building. A second run can be slow in detailed routing and is
limited only by `--timeout`.

## 2026-12-30 — Utilization tries on sky130hd picorv32

`fix --execute` (0.3.4) on a picorv32 run that failed detailed placement (`DPL-0036`) at `CORE_UTILIZATION=90`, then
one more run by hand at 55.

| Utilization | Result | Core area, um^2 | Final setup WS, ns | Seconds |
| --- | --- | --- | --- | --- |
| 45 (first try) | `FIXED` | 185433 | 4.063 | 238 |
| 55 (by hand, not `fix`) | No errors, setup and hold met, 0 DRC, 0 antenna | 151726 | 4.170 | 264 |
| 65 (second try) | `DPL-0036` gone, `GRT-0116` at global routing | | | 75 |

`BEST:` named 45. So the second value raised the result on serv and not on picorv32.

Here a third value between 45 and the failed second one would have given an 18% smaller core. On serv the next value
would have been 80, after a second value that was `FIXED`, and 80 is known to fail. A third try only after a
failed second one is therefore a candidate; it is not implemented, and this is one design.

**Limits.** 55 was run with `make` directly, so it did not get the same-design check that `fix` makes. No value between
55 and 65 was tried.

## 2026-12-30 — A third utilization try on sky130hd picorv32

The same run as above, `fix --execute` with the third try added (not yet released).

| Utilization | Result | Core area, um^2 | Final setup WS, ns | Seconds |
| --- | --- | --- | --- | --- |
| 45 (first try) | `FIXED` | 185433 | 4.063 | 240 |
| 65 (second try) | `DPL-0036` gone, `GRT-0116` at global routing | | | 77 |
| 55 (third try) | `FIXED` | 151726 | 4.170 | 270 |

`BEST:` named 55, and `report --fix-dir` advised keeping 55. Its core is 18% smaller than at 45. Hold WS was 0.454 at
45 and 0.450 at 55.

**Limits.** One design. No value between 55 and 65 was tried, and no fourth try is made.

## 2026-12-31 — Utilization tries on nangate45 ibex

`fix --execute` (0.3.5) on an ibex run that failed with `FLW-0024` at `CORE_UTILIZATION=95`.

| Utilization | Result | Final setup WS, ns | Seconds |
| --- | --- | --- | --- |
| 45 (first try) | `FIXED` | met | 259 |
| 70 (second try) | No errors, setup missed from `4_1_cts` | -0.004 | 308 |
| 55 (third try) | No errors, setup missed from `5_1_grt` | -0.007 | 281 |

`BEST:` named 45. Across the three designs, the further tries raised the value on serv (70) and picorv32 (55) and not on
ibex, where they added about 10 minutes.

Both misses are a few picoseconds, and an earlier run at 75 met setup by 0.006 ns. So on ibex setup slack does not fall
steadily as utilization rises, and a search of this kind can pass over a higher value that meets timing.

**Limits.** The 75 run was made earlier and not by `fix`, and it was not confirmed to use the same settings.

## 2027-01-01 — Do the suggested timing settings work?

`fix --execute` on six runs that failed setup timing, trying the setting that `summary` and `diagnose` name.

| Design | Setting | Missed by, share of period | Final setup WS before → after | Verdict |
| --- | --- | --- | --- | --- |
| sky130hd serv | `ABC_AREA=1` | 0.7% | -0.025 → 0.137 ns | `FIXED` |
| sky130hd ibex | `REMOVE_ABC_BUFFERS=0` | 0.5% | -0.053 → 0.099 ns | `FIXED` |
| nangate45 aes | `SKIP_INCREMENTAL_REPAIR=0` | 2.5% | -0.021 → -0.004 ns | `IMPROVED, STILL FAILS` |
| sky130hd aes | `REMOVE_ABC_BUFFERS=0` | 4.7% | -0.169 → -0.239 ns | `NO CLEAR IMPROVEMENT` |
| sky130hd picorv32 | `ABC_AREA=1` | 22% | -0.659 → -0.117 ns | `IMPROVED, STILL FAILS` |
| asap7 gcd | `ABC_AREA=1` | 26% | -81.247 → -36.387 ps | `IMPROVED, STILL FAILS` |

Two of six were fixed, both missing by under 1% of the period. Three got better and still fail, and one did not clearly
improve (its worst slack got worse, its total negative slack better, -1.292 to -1.031 ns). The asap7 gcd change added
15% to the area. The periods `fix` then suggested were not run.

**Limits.** Six runs, picked to cover the three settings and several designs, so this is no success rate for the 43 runs
with a setting. Settings of the original runs are not in their logs. The three `ABC_AREA` runs had a control run that
reproduced the original; the other three had none.

## 2027-01-01 — Do the suggested clock periods work?

The four runs above that still failed, run again with `make` at the period `fix` suggested and the setting it was
suggested for. Only the period line of `constraint.sdc` was changed, in a copy mounted over the original.

| Design | Setting kept | Period before → run | Setup WS before → after | Timing |
| --- | --- | --- | --- | --- |
| nangate45 aes | `SKIP_INCREMENTAL_REPAIR=0` | 0.82 → 0.824 ns | -0.004 → 0.001 ns | met |
| asap7 gcd | `ABC_AREA=1` | 310 → 355.484 ps | -36.387 → 13.6 ps | met |
| sky130hd aes | none | 3.6 → 3.770 ns | -0.169 → -0.033 ns | missed, 0.9% of the period |
| sky130hd picorv32 | `ABC_AREA=1` | 3.0 → 3.147 ns | -0.117 → -0.050 ns | missed, 1.6% of the period |

All four reached `6_final.gds` with no errors and met hold. Two met setup. The other two missed by less than before,
which `fix` had said could happen. A suggested period is a first guess.

**Limits.** Four runs, each made once. No longer period was tried for the two misses.

## 2027-01-01 — `fix --confirm-period` runs the suggested period

This replaces the earlier choice to make no run at the suggested period. It is opt-in, since it costs a full run and
changes the constraint. Only a copy of the SDC is edited, and a met result is never called `FIXED`: the exit code stays 1.

| Design | Suggested period | Verdict | Setup WS, ns |
| --- | --- | --- | --- |
| nangate45 aes | 0.824 (0.82 asked) | `MEETS A SLOWER CLOCK, NOT THE ONE ASKED` | 0.001 |
| sky130hd aes | 3.770 (3.6 asked) | `STILL MISSES SETUP AT A SLOWER CLOCK` | -0.033 |
| sky130hd picorv32 | 3.147 (3.0 asked) | `STILL MISSES SETUP AT A SLOWER CLOCK` | -0.050 |

The three match the runs made by hand. Of the `constraint.sdc` files in the ORFS image, 49 of 59 can be edited; most
of the rest define more than one clock and are refused.
