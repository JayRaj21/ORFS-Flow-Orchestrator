# ORFS Flow Orchestrator

[![tests](https://github.com/JayRaj21/ORFS-Flow-Orchestrator/actions/workflows/ci.yml/badge.svg)](https://github.com/JayRaj21/ORFS-Flow-Orchestrator/actions/workflows/ci.yml)

Finds the first stage where an OpenROAD-flow-scripts (ORFS) run goes wrong, from RTL to GDS, and quotes the log lines that show it.
For known message ids it adds a hint: the kind of problem, likely causes and what to try.

**Status:** early. It reads the logs and metrics of every stage, and for three error ids, and for some setup timing failures, it can propose a change, re-run the flow and compare.
Only errors, cut-off steps, setup and hold timing, and routing DRC and antenna violations left after detailed routing are judged so far, and it can point to an earlier stage for three error ids.

## Example

A stored failing run; some lines are omitted, none are edited.

<!-- BEGIN sample: real output, lines omitted only -->
```
$ flow-orch diagnose --flow-dir tests/fixtures/nangate45_gcd_util_75 --platform nangate45 --design gcd
nangate45/gcd/base: 14 stages, 4 findings
FIRST FAILURE: 4_1_cts — 1 error message(s) logged
  [ERROR DPL-0038] Utilization greater than 100%, impossible to legalize  (4_1_cts.log:164)
      category: capacity
      meaning: Detailed placement gave up: the movable cells plus the fixed cells inside the core need more than 100% of the core area.
      likely cause: The core is too small for the cell area, counting fixed instances such as macros and tap cells; (inferred) At CTS, buffers added by repair and clock tree synthesis can push an already dense core over 100%
      what to try: No documented fix; (inferred) Reduce cell area relative to the core: lower CORE_UTILIZATION or use a larger core
LIKELY SET EARLIER: 2_1_floorplan (for DPL-0038 at 4_1_cts): core area 824.6 um^2 logged at 2_1_floorplan is unchanged at 4_1_cts, where utilization reached 103.2%
  observed 2_1_floorplan.log:20: [INFO IFP-0102] Core area: 824.600 um^2
  observed 4_1_cts.log:163: [INFO DPL-0006] Core area: 824.60 um^2, Instances area: 850.67 um^2, Utilization: 103.2%
  (inferred) The core size fixed at 2_1_floorplan did not change, and cell area added up to 4_1_cts no longer fit in it; both a small core (floorplan sizing) and cell-area growth inside 4_1_cts are likely contributors
```
<!-- END sample -->

Lines marked `(inferred)` are reasoning, not stated in the log or the sources.

## Install

Needs Python 3.10+.

```
pip install -e .
```

Use `'.[dev]'` instead to run the tests.

## Usage

```
flow-orch diagnose --flow-dir /path/to/flow --platform asap7 --design aes --tag base
flow-orch stages   --flow-dir /path/to/flow --platform asap7 --design aes [--threshold 5]
flow-orch catalog [--markdown | --compact]
```

- It reads an ORFS `flow/` directory laid out as `logs/<platform>/<design>/<tag>/`; `--tag` defaults to `base`.
- It prints the first failing stage and up to five log lines that show it, with a hint once per known id.
- It fails a run whose final detailed-routing DRC or antenna count is above zero, and, for counts from `5_2_route`, names `5_route_drc.rpt` or `drt_antennas.log` in the reports directory, where the violations are listed. With a setup or hold failure it adds `ALSO FAILS ROUTING`.
- For DPL-0038, FLW-0024 and DRT-0155 it may add a `LIKELY SET EARLIER` block quoting earlier log lines (file:line, whitespace collapsed).
- It prints `INCOMPLETE:` when a step did not finish or did not succeed without logging an error it recognises. When no failure is found but the logs stop before `6_report`, or there is no `6_1_merge` log, it prints `OK SO FAR:` instead of `OK:`. A run that reached `6_report` gets `NOT VERIFIED:` instead when a phase between others has no logs, `6_report` has no setup slack, or it has no hold slack although earlier stages measured it. It also gets `NOT VERIFIED:` when it has route-phase logs but no final routing DRC or antenna count was recorded (detailed routing was skipped, or an ORFS version that does not record them).
- Exit code: 0 = no failure found (`OK` or `OK SO FAR`), 1 = error, setup, hold, routing DRC or antenna failure found (also if a step was cut off), 2 = no logs found at that path, 3 = no failure was found but a step was cut off or the run could not be verified.
- A timing failure lists only messages catalogued as timing. When the reported stage has none, it says `no known timing-related message was logged at <stage>`; if the stage where slack turned negative is a different one and has none either, both are named (`at <stage> or <onset>`).
- When setup timing fails it may add a `WORST SETUP PATH AT <final stage>` block: the size of the miss, the path's start and end, how arrival and required time add up, the largest cell delays, and related slacks. It comes from that stage's report and is shown only if its slack agrees with the stage's metric.
- When slack is negative at every stage that measured it (and at least two did), it also adds a `FAILS FROM THE START` block (worst slack, TNS and violating endpoints, early and final, and final TNS divided by the final violating endpoint count) and a second path block for the first of those stages. TNS can leave out pins that the violation count includes, so that quotient is not an average miss.
- Values in both blocks are in the platform's time unit. If the report format is not recognised, lines are left out: a path may show only its start, end and miss, or nothing.
- It may add a `REPAIR GAVE UP AT` block quoting what `repair_timing` logged before RSZ-0062. It can appear twice: for the reported stage and for the stage where slack turned negative.
- `stages` prints setup and hold slack and TNS, setup clock skew, routing DRC violations and antenna-violating nets at each stage that records them. It flags slack turning negative; negative TNS, minimum clock period or clock skew growing by more than `--threshold` percent (skew is compared by size, ignoring sign); nonzero skew after a previous value of exactly zero ("appeared"); and any DRC or antenna violation. It is a report and gives no verdict, so it exits 0 (2 if there are no logs).
- `catalog` lists every known id with its sources, `--markdown` prints the full table and `--compact` prints the table below.

## Report

```
flow-orch report --flow-dir /path/to/flow --platform nangate45 --design gcd -o report.html
                 [--tag base] [--force] [--fix-dir /path/to/fix-work-dir]
```

- It writes one HTML page about a run: the verdict, what to do, a stage table and the rest of `diagnose` collapsed. The page has no script and loads nothing.
- Routing DRC and antenna violations left after detailed routing are judged; KLayout DRC (`make drc`) is not.
- The output name must end in `.html`. `--force` replaces an earlier report, never any other file.
- `--fix-dir` adds the results of a `fix --execute` run, judged again from its logs. They are left out, with the reason, if the original run or a re-run changed since. The verdict at the top is always the original's.
- `fix --execute` now writes `fix_result.json` in `--work-dir` for this.
- Exit code: 0 = page written, whatever the verdict; 2 = nothing written (no logs, refused output, unusable `--fix-dir`, or a read or write error).

## Fix and re-run

```
flow-orch fix --flow-dir /path/to/flow --platform nangate45 --design gcd --work-dir /path/to/new-dir
              [--tag base] [--image openroad/orfs:latest] [--timeout 1800] [--execute]
              [--design-config /path/to/config.mk] [--design-home DIR] [--make-dir DIR] [--mount-dir DIR ...]
              [VAR=value ...]
```

- It diagnoses the run and proposes one change for an error, or up to two for a setup timing failure. Without `--execute` it only prints the proposal and the Docker command: nothing is run or written, and Docker is not called.
- With `--execute` it runs the flow in Docker in `--work-dir` (which must be new or empty), compares each re-run with the original and prints a verdict. The image must already be present; it is never pulled.
- The original run is only read, never writable or modified. Work directories are never deleted.
- Fixes exist for FLW-0024, GPL-0301 and DPL-0036 (a lower `CORE_UTILIZATION`, aiming for about 50% design area at the last stage before the failure; for DPL-0036 only when its step logged at least 90% utilization) and for setup timing failures with no logged error (below).
- For setup timing it tries, in this order, whichever of these apply:
  - `SKIP_INCREMENTAL_REPAIR=0`, when `5_1_grt` finished without logging a `repair_timing` command.
  - `REMOVE_ABC_BUFFERS=0`, when `2_1_floorplan` logged RSZ-0026 (buffers removed) and no `repair_timing` command. ORFS marks this variable as deprecated.
  - `ABC_AREA=1`, when `1_2_yosys` logged ABC's speed script and an ABC pass. It writes a different netlist, and gave better setup slack on some designs and worse on others. Not proposed when the netlist was mapped with `ABC_NEW`.
- At most two are tried: the first two of this order that apply.
- The clock period and I/O delays are never changed.
- A timing re-run is only judged if it wrote the same constraints and netlist as the original (for `ABC_AREA=1`, see the next two points). In `results/<platform>/<design>/<tag>/`, `1_synth.sdc`, `1_2_yosys.v` (ignoring its `src` attributes, which record where the source files were) and the latest SDC both runs wrote after synthesis (normally `6_final.sdc`) must be identical. With `--execute`, an original without them is refused before any container starts; a dry run says so. The netlist records the Yosys version, so an original made with another version gives `INCONCLUSIVE`. If `1_synth.sdc` or the netlist differs after the first run, the second is not started.
- `ABC_AREA=1` changes the netlist, so it is judged only after a control run, the same command without the change, reproduced the original: the OpenROAD version where logged, `1_synth.sdc`, `1_2_yosys.v`, the latest SDC after synthesis, setup WS and TNS, hold WS, instance area and I/O count at every stage, and the routing DRC and antenna counts must match, and the control run must end without an error. If it does not, `ABC_AREA=1` is not run, the run is `INCONCLUSIVE`, and no `BEST:` is given, because an earlier change tried in the same `fix` was compared with the original by the partial check only. The `ABC_AREA=1` run must then keep `1_synth.sdc` and the latest SDC after synthesis identical. It can rename cells, so an SDC that names cells differs and the run is `INCONCLUSIVE`.
- The control run costs one more flow run, so `--execute` can then run the flow up to three times. It uses `<work-dir>/control`, `--timeout` applies to it too, and it is not made if an earlier change ends the `fix` first. A missing setting that does not affect the original but matters with `ABC_AREA=1` passes the control run. A file that was edited between the original run and the control run is seen only through the SDCs, netlist and metrics above.
- The `ABC_AREA=1` run must also log the same RTLIL SHA-1 at `1_1_yosys_canonicalize` as the control run; if it differs or is missing, the run is `INCONCLUSIVE`. With `--design-config`, the files in every mounted directory are hashed before the first run and again after the `ABC_AREA=1` run (symlinks are not followed, only their targets compared). If any file was added, removed or changed, or could not be read, the run is `INCONCLUSIVE` and no `BEST:` is given. Unrelated files count too, such as `.git` or editor files. A file edited and reverted during the runs is not seen.
- A variable a timing fix would change may be passed as `VAR=value` with the original run's value. Each run replaces only its own variable and keeps the others. The variable a utilization fix sets is refused.
- With two candidates, `--execute` can try the flow twice (not counting a control run), one run after the other: `--timeout` applies to each run, each uses `<work-dir>/try1_<VAR>` or `try2_<VAR>`, the changes are not combined, and it stops after the first `FIXED`. The last line, `BEST:`, names the change that helped most, if any did, or else any that helped setup timing but made something else worse. If the second run cannot be started, the first one still counts.
- The settings the original run used are not known from its logs. Without `--design-config` the re-run uses the image's `designs/<platform>/<design>/config.mk`, so pass any non-default settings as `VAR=value`.
- `--design-config` re-runs your own design: your `config.mk` and the files it names are mounted read-only. Two layouts work without more flags:
  - `<home>/<platform>/<name>/config.mk` (as in ORFS): `<home>` is used as `$(DESIGN_HOME)`.
  - Anything else: the directory of `config.mk` is used.
- `--design-home DIR` sets what `$(DESIGN_HOME)` means (use it instead of `DESIGN_HOME=...`). `--make-dir DIR` is the directory your original `make` ran in, if it was not ORFS `flow/`; it must be inside a mounted directory. `--mount-dir DIR` (repeatable) mounts a directory that is referenced by absolute path. These three need `--design-config`.
- With `--design-config`, `--design` only names the log directory (`DESIGN_NICKNAME`, else `DESIGN_NAME`). If the config gives another name or platform, the command is refused.
- Before building the command it reads your makefiles as text and checks the files they name. A missing or unmounted Verilog file, SDC file or include stops it (exit 2); other problems are warnings. An `override` that would undo the change or the run's names also stops it; for timing fixes, only that change is skipped, with a note, unless none is left. The check is partial, and `FILES:` says what was not checked.
- The check that both runs are the same design is partial: for the utilization fix it compares instance area and setup slack at floorplan only; for the timing fixes it compares the synthesis constraints, netlist and final constraints files, the OpenROAD version where logged, and the clock period, floorplan utilization and core area lines where logged, plus the I/O count at floorplan for `REMOVE_ABC_BUFFERS`, or setup slack, TNS, instance area and I/O count at every stage before `5_1_grt` for `SKIP_INCREMENTAL_REPAIR`. For `ABC_AREA` it compares what the control run point above lists. For `REMOVE_ABC_BUFFERS`, differences in placement, CTS or routing settings between the original run and the re-run cannot be detected.
- `VAR=value` is evaluated by make inside the container: `$(shell ...)` in a value runs there, with write access to the work directory and with network access. Write a literal `$` as `$$`. Do not pass values from others unchecked.
- A `config.mk` given with `--design-config` is code. With `--execute` it runs in the container as your user id: it can read everything mounted, write the work directory and use the network. A dry run only reads it as text.
- A timeout, Ctrl-C, SIGTERM, SIGHUP or SIGQUIT removes the container. A signal that was already ignored at start (as SIGHUP is under `nohup`) stays ignored and does not stop the run. Other signals, SIGKILL included, are not handled and may leave it running (`docker ps --filter name=flow-orch-`).
- `FIXED` means the original failure is gone, no error is logged, setup and hold slack were measured at `6_report`, the final routing DRC and antenna counts were recorded, no step is cut off and no setup, hold, routing DRC or antenna failure is found. A run can lose the original error and still fail, and the verdict says so.
- Timing verdicts, each with setup WS and TNS, hold WS, area, routed DRC and antenna nets as `original -> re-run`:
  - `FIXED`: final setup slack is not negative, hold is clean and no routing DRC or antenna violation is left.
  - `TIMING MET, BUT WORSE ELSEWHERE`: the same, but routed DRC or antenna violations went up.
  - `IMPROVED, STILL FAILS`: setup WS gained at least 5% of the original miss and TNS is at most 5% worse; or setup timing is met and nothing got worse, but routing DRC or antenna violations are left.
  - `SETUP BETTER, BUT WORSE ELSEWHERE`: setup gained that much, but hold turned negative or more negative, or routed DRC or antenna violations went up.
  - `NO CLEAR IMPROVEMENT`, `NOT FIXED` (the re-run logged an error) and `INCONCLUSIVE` (which includes a run with timing met whose routed DRC or antenna count was not measured in both runs).
- Exit code: 0 = dry run with a proposal, any run `FIXED`, or an original reported `OK` or `OK SO FAR`; 1 = at least one conclusive run and none `FIXED`; 2 = bad arguments, no logs, unsafe work directory, or Docker or image missing; 3 = every run inconclusive; 4 = no known fix applies (including hold-only and routing-only failures, an original that did not reach `6_report`, one that is cut off or `NOT VERIFIED`, and with `--execute` a timing failure whose original lacks a constraints or netlist file); 130 = interrupted.

## How it decides

- Logged errors win, and the earliest stage with an error is reported.
- With no errors, setup is judged by the final stage's slack only. Early negative slack that recovers is ignored.
- If it is negative, a later stage is reported when the violation at least doubled in that one stage, the minimum clock period went up by at least 1%, and every later stage, including the final one, stayed worse than the value before that step. If several steps qualify, the largest drop in slack wins. Otherwise the stage where slack turned negative and stayed negative is reported.
- When a later stage is reported, the reason still names the stage where slack turned negative.
- An earlier stage is named only from numbers that earlier logs print, and only if every required line is found.
- With no errors, hold fails if the last measured hold slack is negative and was measured at CTS or later. The earliest stage from CTS on from which hold stayed negative is reported. A setup failure is reported first, with `ALSO FAILS HOLD`.
- With no errors, routing fails if `detailedroute__route__drc_errors` or `detailedroute__antenna__violating__nets` is above zero. Each is taken from the last step that recorded it; in a step after `5_2_route` (a hook that routes again) it counts without that prefix too. These are the final counts: per-iteration and global-route counts are not judged, and of repeated antenna values the last one is used. It fails also if the run stopped after routing, but the counts of a step that was cut off are ignored.
- The order of precedence is logged error, setup, hold, routing. With a logged error routing is not judged.
- KLayout DRC (`make drc`) is a separate step that records no metric and is not judged.
- A step is cut off if only ORFS's temporary log was left, or its log lacks the `Elapsed time` line or the result table that ORFS adds after success. That a step was killed is always an inference. Yosys steps are judged by the table only when another Yosys step has it, since ORFS added it to them later.
- With a logged error, a cut-off step is reported only if it ran before the step with the error, and then `fix` proposes nothing.
- It never reads make variables.

## Message reference

- Hints exist only for the 17 ids below; other ids get none. The table shows only the first suggestion for each id; the full lists are in docs/messages.md.
- "Likely" means likely: a message can have other causes. *(inferred)* means reasoned, not stated in the sources. "No documented fix" means the sources give none.
- Wording and ids can differ between OpenROAD versions; the catalog was read from one pinned OpenROAD version.

<!-- BEGIN message-catalog: generated by flow-orch catalog --compact, do not edit -->
| ID | Category | Meaning | First thing to try |
| --- | --- | --- | --- |
| `SCRIPT-ERROR` error | input | A flow script printed an error without an id (tool-made id) | No documented fix; *(inferred)* Check the files the message is about |
| `TCL-ERROR` error | input | A Tcl script stopped with an uncaught error (tool-made id) | No documented fix; *(inferred)* Open the script at the line named in the message |
| `YOSYS-ERROR` error | input | Synthesis (Yosys) stopped with an error (tool-made id) | No documented fix; *(inferred)* Open the file and line named in the message |
| `DRT-0155` error | config | A global-route guide uses a layer outside the allowed range | No documented fix; *(inferred)* Keep MIN_CLK_ROUTING_LAYER no lower than MIN_ROUTING_LAYER |
| `ODB-0137` error | config | The clock routing layer range is empty (min not below max) | No documented fix; *(inferred)* Keep MIN_CLK_ROUTING_LAYER below MAX_ROUTING_LAYER |
| `DPL-0036` error | capacity | Detailed placement found no legal spot for some cells | No documented fix; *(inferred)* If the core is nearly full, lower CORE_UTILIZATION |
| `DPL-0038` error | capacity | Detailed placement gave up: cells need over 100% of the core | No documented fix; *(inferred)* Lower CORE_UTILIZATION or use a larger core |
| `FLW-0024` error | capacity | ORFS refused placement: computed density is above 1.0 | The message asks to check PLACE_DENSITY_LB_ADDON is 0-0.99 |
| `GRT-0116` error | capacity | Global routing finished with congestion (overflow) | Lower ROUTING_LAYER_ADJUSTMENT (no effect on nangate45) |
| `RSZ-0062` warning | timing | Setup violations remain after repair_timing | No documented fix |
| `EST-0027` warning | notice | Parasitics not estimated, so wire load models were used | No documented fix |
| `EST-0350` warning | notice | A pin had no routed connection when building parasitics | No documented fix |
| `GPL-0302` warning | notice | Target density too low, so the placer raised it | The placer adjusts it, and the log has a recommended minimum |
| `GRT-0246` warning | notice | Antenna repair skipped: no diode cell found | No documented fix |
| `IFP-0028` warning | notice | Core corner snapped to the site grid, not a failure | No documented fix |
| `ORD-0012` warning | notice | OpenROAD runs in hierarchical mode (-hier) | No documented fix; *(inferred)* Leave OPENROAD_HIERARCHICAL at 0 unless -hier is wanted |
| `RSZ-0104` warning | notice | A one-pin (dangling) net was skipped, the flow continues | The message asks to check the dangling net is intended |
<!-- END message-catalog -->

Every likely cause and fix, with the categories explained: [docs/messages.md](docs/messages.md).

## Development

```
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest -q
```

The variable is only needed if another pytest plugin (for example from ROS) breaks plain `pytest`.
Tests run on real ORFS runs stored in `tests/fixtures/`; new fixtures are picked up without code changes. To add one see [docs/fixtures.md](docs/fixtures.md).
Design decisions and known limits: [DESIGN_RUNS.md](DESIGN_RUNS.md).
