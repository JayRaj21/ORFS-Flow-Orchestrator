# fix

```
flow-orch fix [--flow-dir DIR] --platform P --design D --work-dir NEW_DIR
              [--tag base] [--image openroad/orfs:latest] [--timeout SECONDS] [--execute]
              [--max-tries N] [--confirm-period]
              [--design-config config.mk] [--design-home DIR] [--make-dir DIR] [--mount-dir DIR ...]
              [VAR=value ...]
```

## What it does

- It diagnoses the run. It proposes one change for an error (GRT-0116 can have a second step, and a lower utilization [higher second and third values](#a-higher-utilization)), or up to two for a setup timing failure.
- Without `--execute` it only prints the proposal and the Docker command. Nothing is run or written, and Docker is not called.
- With `--execute` it runs the flow in Docker in `--work-dir`, compares each re-run with the original and prints a verdict.
- `--work-dir` must be new or empty.
- `--image` names the Docker image. It must already be present and is never pulled.
- `--max-tries` [limits the re-runs](#limiting-the-tries). Without it there is no limit.
- `--confirm-period` [runs the suggested clock period](#running-the-suggested-period) once when no try meets setup timing.
- `--timeout` is in seconds and applies to each run. The default is 1800, or 7200 for the [routing adjustment](#routing-adjustment).

## Which changes it tries

| For | Change | When |
| --- | --- | --- |
| FLW-0024, GPL-0301 | lower `CORE_UTILIZATION` | Earlier logs print the utilization and the design area, and the new value is lower than the current one (at least 5) |
| DPL-0036 | lower `CORE_UTILIZATION` | Same, and the failing step logged at least 90% utilization |
| GRT-0116 | lower the [routing adjustment](#routing-adjustment) | `2_1_floorplan` sourced one routing script, and the failing step logged GRT-0704 |
| setup timing | `SKIP_INCREMENTAL_REPAIR=0` | `5_1_grt` finished without logging a `repair_timing` command |
| setup timing | `REMOVE_ABC_BUFFERS=0` | `2_1_floorplan` logged RSZ-0026 (buffers removed) and no `repair_timing` command |
| setup timing | `ABC_AREA=1` | `1_2_yosys` logged ABC's speed script and an ABC pass |

- The utilization change aims for about 50% design area at the last stage before the failure. If that is `FIXED`, [higher values](#a-higher-utilization) are tried.
- Setup timing changes are only for runs with no logged error.
- They are tried in the table's order. At most two are tried: the first two that apply.
- The changes are not combined, and it stops after the first `FIXED`.
- The tries never change the clock period and I/O delays. When nothing tried meets setup timing, a period may be [suggested](#suggested-clock-period), and with `--confirm-period` [run](#running-the-suggested-period) in a copy of the SDC.
- ORFS marks `REMOVE_ABC_BUFFERS` as deprecated.
- `ABC_AREA=1` writes a different netlist. It gave better setup slack on some designs and worse on others.
- `ABC_AREA=1` is not proposed when the netlist was mapped with `ABC_NEW`.

Where the runs go:

- With two candidates, `--execute` runs them one after the other (not counting a control run).
- Each uses `<work-dir>/try1_<VAR>` or `try2_<VAR>`.
- If the second run cannot be started, the first one still counts.
- Before `BEST:`, `CLOCK PERIOD REACHED` may be printed, as in [diagnose](diagnose.md#setup-timing-blocks). It describes the best run after the tries, or the original run if none clearly helped. It is absent if a try met setup timing, or if no `BEST:` can be given because of the control run or changed files.
- When no fix applies, it describes the original run and is printed before `NO KNOWN FIX APPLIES`.
- `BEST:` names the change that helped most, if any did. Otherwise it names any that helped setup timing but made something else worse. It is the last line, unless `--confirm-period` adds the [slower clock](#running-the-suggested-period) after it.

## Limiting the tries

`--max-tries N` (a whole number, at least 1) makes `--execute` do at most `N` re-runs with a change.

- It cuts off the end of the list: the higher utilizations, the second routing adjustment or the second timing change.
- The `--confirm-period` [run](#running-the-suggested-period) is not counted either. `--max-tries 1 --confirm-period` is at most one setting, its control run if needed, and one slower-clock run.
- The `ABC_AREA` [control run](#the-abc_area-control-run) has no change and is not counted. With `--max-tries 1`, `ABC_AREA=1` can still take two flow runs. If the limit leaves `ABC_AREA=1` out, no control run is made.
- A change skipped because `config.mk` overrides it is not counted.
- A dry run prints only the commands that can run, and a `NOTE:` line names what the limit leaves out. Those changes are not checked against your makefiles.
- The exit code, `BEST:` and any suggested clock period cover the runs made. `report --fix-dir` shows what was not tried.

## A higher utilization

The lowered utilization is on the safe side, so after it is `FIXED`, a higher value is tried for a smaller core, and if that fails, one in between.

- The second value is halfway between the first value and the failing one, rounded down to a multiple of 5 (95 and 45 give 70). There is none if that is not above the first value.
- The second run is made only if the first is `FIXED`.
- The third value is halfway between the first and second values, rounded down to a multiple of 5 (45 and 70 give 55). There is none unless it is strictly between them.
- The third run is made only if the second is judged and is not `FIXED`. It is not made if the second is `FIXED`, inconclusive, timed out, could not be started or was stopped with Ctrl-C.
- A dry run prints all the commands. `--execute` can run the flow up to three times, one after another, and `--timeout` applies to each.
- The runs use `<work-dir>/try1_CORE_UTILIZATION`, `try2_CORE_UTILIZATION` and `try3_CORE_UTILIZATION`. With no second value, the one run uses `<work-dir>` itself.
- If a later run cannot be started, the earlier ones still count.
- `BEST:` names the highest value tried that is `FIXED`, not the one with the best slack. If two runs are `FIXED`, it shows core area, setup WS and hold WS of both, where logged. Check them, because the margin can be thin.
- Without a `FIXED` run there is no `BEST:`.
- A `NEAR MISS:` line after `BEST:` names each higher value that missed only timing by little, highest first, with its
  worst miss at `6_report`. It needs a judged run that completed with no error and no routing DRC or antenna failure,
  with setup and hold slack at `6_report` no worse than -1% of the clock period. Earlier stages may have missed by more. The period is the shortest one in the run's
  SDC; if that is not known, there is no line. It changes neither `BEST:`, the verdicts nor the exit code.
- The exit code is that of the first verdict. Ctrl-C during a later run still exits 130.

## Suggested clock period

When nothing tried closes setup timing, `SUGGESTED CLOCK PERIOD` follows the `CLOCK PERIOD REACHED` block. It is inferred, and `fix` edits nothing.

- It is printed when no fix applies, or when every planned try ran, was conclusive and none met setup timing. `report --fix-dir` shows the same lines.
- The figure is the period reached, or the larger one if the worst path's I/O delay grows with the period, rounded up to three decimals. No margin is added, and a new run at that period can still miss slightly.
- After tries it describes the best run and names the setting to keep.
- A setting that applies to the original run and was not tried, because only two are tried, `--max-tries` left it out or `config.mk` overrides it, is named on a `not tried` line. It might meet the period asked for.
- It names the SDC that synthesis copied, as logged (it may be a path inside the container). If that is not clear, or its clock differs from the one used later, it says "in the design's SDC".
- After a miss of half the period or more, expect to need longer.
- It is not printed if the I/O delay is too coarse to scale, or if `6_report` is older than an earlier step.

## Running the suggested period

With `--execute --confirm-period`, when every setup timing try ran, was conclusive, none met setup timing and a period is suggested, the flow is run once more at that period. It keeps the setting the period was suggested for. It costs one more full run and changes the constraint, so it is off by default.

- `BEST:` and `fix_result.json` are written first, so stopping this run loses nothing.
- The SDC that the re-run copied is read in a container, and only the number of its clock period is changed, in a copy at `<work-dir>/suggested_period.sdc`. Your files and the image are not changed.
- The copy is mounted read-only and passed as `SDC_FILE`, which replaces any `SDC_FILE=` you gave. The run uses `<work-dir>/slower_clock` and `--timeout` applies to it. There is no second attempt at a longer period.
- The SDC needs exactly one `create_clock` with one `-period`, given as a plain number or as a variable set to one by a single `set name NUMBER` line before it. The number must be the period the run used.
- Otherwise, or when the run cannot be made, one `SLOWER CLOCK not run: <reason>` line is printed. An `override` of `SDC_FILE` in your `config.mk` is one reason. The tries still run.
- A failure without a setup timing try, or with every timing change blocked, prints a `NOTE:` and runs no slower clock. A control run that fails stops it too. So do changed design files: nothing is run if they changed before this run started.
- A dry run says that it may be run. It prints no command, because the period is not known yet.

It is judged only if it read the copy, used the same OpenROAD version and logged the same RTLIL SHA-1 as the best re-run (else the last one), the kept setting took effect, and its output SDCs show the one clock at the new period. The notes list the numbers as `original -> re-run` and say whether I/O delays changed with the period.

| Verdict | Meaning |
| --- | --- |
| `MEETS A SLOWER CLOCK, NOT THE ONE ASKED` | Setup timing is met at the new period, and nothing else fails |
| `STILL MISSES SETUP AT A SLOWER CLOCK` | Setup slack is still negative |
| `SETUP MET AT A SLOWER CLOCK, BUT STILL FAILS` | Hold or routing fails |
| `NOT SHOWN TO MEET A SLOWER CLOCK` | The run logged an error |
| `INCONCLUSIVE` | Cannot be judged. This includes setup met without a routed DRC or antenna count |

The exit code does not change: it stays 1 when the slower clock is met.

## Routing adjustment

ORFS sources the `FASTROUTE_TCL` script when it is set and reads `ROUTING_LAYER_ADJUSTMENT` only otherwise. So `fix` lowers the adjustment in a copy of the script the original run sourced.

- The current value is the one in the GRT-0704 warning. Without that warning nothing is proposed.
- It tries 0.2, then 0.1, keeping only values below the current one. 0.1 runs only if 0.2 still overflows: it hits GRT-0116 again, or logs warning GRT-0115 (congestion allowed). Any other verdict, a timeout included, stops.
- Each try uses `<work-dir>/try1_FASTROUTE_TCL` or `try2_FASTROUTE_TCL`. The copy is `fastroute_<value>.tcl` there, passed as `FASTROUTE_TCL=/work/fastroute_<value>.tcl`.
- Every adjustment above the new value is lowered to it. Nothing else in the script changes.
- With `--execute` the script is first read in a container, with the same read-only mounts as the flow. It is read, not run.
- The script is refused (exit 4, nothing written) if it cannot be read, is over 64 KB, or holds anything but comments, `set_global_routing_layer_adjustment` and `set_routing_layers`. Any `[`, `;`, quote or backslash refuses it too, as does a script with no adjustment within 1 percentage point of the logged one.
- A dry run does not read the script, so it can still be refused. Its command needs the copy and does not work alone.
- Detailed routing can take much longer than other steps, so the default `--timeout` is 7200 here. On sky130hd `aes`, two of four re-runs did not finish in 3600 seconds. A `--timeout` you give is used as it is.
- A re-run that logs GRT-0115 did not clear the congestion. It is never `FIXED`.
- A re-run that timed out is `INCONCLUSIVE`. The headline says so when global routing had finished without GRT-0116, or with GRT-0115.

The evidence that a lower adjustment clears global routing comes from one design on one platform.

## Your own design

The settings the original run used are not known from its logs.

- Without `--design-config` the re-run uses the image's `designs/<platform>/<design>/config.mk`. Pass any non-default settings as `VAR=value`.
- A variable a timing fix would change may be passed with the original run's value. Each run replaces only its own variable and keeps the others.
- The variable a utilization or routing fix sets is refused.

`--design-config` re-runs your own design. Your `config.mk` and the files it names are mounted read-only.

| Layout of `config.mk` | Used as |
| --- | --- |
| `<home>/<platform>/<name>/config.mk` (as in ORFS) | `<home>` is `$(DESIGN_HOME)` |
| anything else | the directory of `config.mk` is used |

These three flags need `--design-config`.

- `--design-home DIR` sets what `$(DESIGN_HOME)` means. Use it instead of `DESIGN_HOME=...`.
- `--make-dir DIR` is the directory your original `make` ran in, if it was not ORFS `flow/`. It must be inside a mounted directory.
- `--mount-dir DIR` (repeatable) mounts a directory that is referenced by absolute path.

With `--design-config`, `--design` only names the log directory (`DESIGN_NICKNAME`, else `DESIGN_NAME`). If the config gives another name or platform, the command is refused.

Before building the command it reads your makefiles as text and checks the files they name.

- A missing or unmounted Verilog or SDC file stops it (exit 2). So does a missing required include.
- If some makefile content could not be read, a Verilog or SDC problem is only a warning.
- Conditional and optional includes never stop it. Other problems are warnings.
- An `override` that would undo the change or the run's names also stops it. For timing fixes only that change is skipped, with a note, unless none is left.
- The check is partial. `FILES:` says what was not checked.

## Safety

- The original run is only read, never writable or modified.
- Work directories are never deleted.
- A `config.mk` given with `--design-config` is code. With `--execute` it runs in the container as your user id: it can read everything mounted, write the work directory and use the network.
- A dry run only reads it as text.
- `VAR=value` is evaluated by make inside the container. `$(shell ...)` in a value runs there, with write access to the work directory and with network access.
- Write a literal `$` as `$$`. Do not pass values from others unchecked.

Stopping a run:

- A timeout, Ctrl-C, SIGTERM, SIGHUP or SIGQUIT removes the container.
- A signal that was already ignored at start (as SIGHUP is under `nohup`) stays ignored and does not stop the run.
- Other signals, SIGKILL included, are not handled and may leave the container running. Find it with `docker ps --filter name=flow-orch-`.

## How runs are compared

A timing re-run is only judged if it wrote the same constraints and netlist as the original. These files are in `results/<platform>/<design>/<tag>/` and must be identical.

| File | Note |
| --- | --- |
| `1_synth.sdc` | |
| `1_2_yosys.v` | Its `src` attributes are ignored. They record where the source files were |
| latest SDC written after synthesis by both runs | Normally `6_final.sdc` |

- With `ABC_AREA=1` the netlist differs by design. See [the control run](#the-abc_area-control-run).
- With `--execute`, an original without these files is refused before any container starts. A dry run says so.
- The netlist records the Yosys version. An original made with another version gives `INCONCLUSIVE`.
- If `1_synth.sdc` or the netlist differs after the first run, the second is not started.

The check that both runs are the same design is partial.

| Fix | What is compared |
| --- | --- |
| utilization | Instance area and setup slack at floorplan, nothing else |
| routing adjustment | Instance area, setup WS and TNS and I/O count at floorplan, and the clock period, floorplan utilization and core area lines |
| both timing fixes below | The three files above, the OpenROAD version where logged, and the clock period, floorplan utilization and core area lines where logged |
| `REMOVE_ABC_BUFFERS` | Also the I/O count at floorplan |
| `SKIP_INCREMENTAL_REPAIR` | Also setup slack, TNS, instance area and I/O count at every stage before `5_1_grt` |
| `ABC_AREA` | What the control run compares |

For `REMOVE_ABC_BUFFERS`, differences in placement, CTS or routing settings between the two runs cannot be detected.

## The ABC_AREA control run

`ABC_AREA=1` changes the netlist. It is judged only after a control run, the same command without the change, reproduced the original.

These must match, and the control run must end without an error:

- The OpenROAD version, where logged.
- `1_synth.sdc`, `1_2_yosys.v` and the latest SDC after synthesis.
- Setup WS and TNS, hold WS, instance area and I/O count at every stage.
- The routing DRC and antenna counts.

If the control run does not reproduce the original:

- `ABC_AREA=1` is not run, and the run is `INCONCLUSIVE`.
- No `BEST:` is given. An earlier change tried in the same `fix` was compared by the partial check only.

Cost:

- It is one more flow run, so `--execute` can run the flow up to three times.
- It uses `<work-dir>/control`, and `--timeout` applies to it too.
- It is not made if an earlier change ends the `fix` first.

Checks on the `ABC_AREA=1` run:

- It must keep `1_synth.sdc` and the latest SDC after synthesis identical. It can rename cells, so an SDC that names cells differs and the run is `INCONCLUSIVE`.
- It must log the same RTLIL SHA-1 at `1_1_yosys_canonicalize` as the control run. If it differs or is missing, the run is `INCONCLUSIVE`.

With `--design-config`, mounted files are also checked.

- Every mounted directory is hashed before the first run and again after the `ABC_AREA=1` run. Symlinks are not followed, only their targets compared.
- If any file was added, removed, changed or could not be read, the run is `INCONCLUSIVE` and no `BEST:` is given.
- Unrelated files count too, such as `.git` or editor files.
- A file edited and reverted during the runs is not seen.

What the control run cannot detect:

- A missing setting that does not affect the original but matters with `ABC_AREA=1`.
- A file edited between the original run and the control run is seen only through the SDCs, netlist and metrics above.

## Verdicts

A run can lose the original error and still fail, and the verdict says so.

### Utilization and routing fixes

| Verdict | Meaning |
| --- | --- |
| `FIXED` | The original error is gone, no error is logged, and no step is cut off. Setup and hold slack were measured at `6_report`, the final routing DRC and antenna counts were recorded, and nothing fails |
| `ORIGINAL ERROR GONE; A DIFFERENT FAILURE REMAINS` | A later error, or a setup, hold, routing DRC or antenna failure |
| `NOT FIXED` | The same error is logged, or another error stopped it before getting past that stage |
| `INCONCLUSIVE` | The re-run cannot be judged |

The routing adjustment fix gets the same verdicts.

### Timing fixes

Each verdict comes with setup WS and TNS, hold WS, area, routed DRC and antenna nets as `original -> re-run`.

| Verdict | Meaning |
| --- | --- |
| `FIXED` | Final setup slack is not negative, hold is clean and no routing DRC or antenna violation is left |
| `TIMING MET, BUT WORSE ELSEWHERE` | The same for timing, but routed DRC or antenna violations went up |
| `IMPROVED, STILL FAILS` | Setup WS gained at least 5% of the original miss and TNS is at most 5% worse. Or setup timing is met and nothing got worse, but routing DRC or antenna violations are left |
| `SETUP BETTER, BUT WORSE ELSEWHERE` | Setup gained that much, but hold turned negative or more negative, or routed DRC or antenna violations went up |
| `NO CLEAR IMPROVEMENT` | None of the above |
| `NOT FIXED` | The re-run logged an error |
| `INCONCLUSIVE` | Cannot be judged. This includes timing met, but a routed DRC or antenna count not measured in both runs |

A re-run or control run whose results show that the GDS merge wrote no layout is `INCONCLUSIVE`.

## Exit codes

| Exit | Meaning |
| --- | --- |
| 0 | Dry run with a proposal, any run `FIXED`, or an original reported `OK` or `OK SO FAR` |
| 1 | At least one conclusive run and none `FIXED` |
| 2 | Bad arguments, no logs, unsafe work directory, failed makefile check, or Docker or image missing |
| 3 | Every run inconclusive |
| 4 | No known fix applies |
| 130 | Interrupted |

The [slower-clock run](#running-the-suggested-period) does not change the exit code, except that Ctrl-C during it exits 130.

Exit 4 includes:

- Hold-only and routing-only failures other than GRT-0116.
- With `--execute`, a routing script that is refused.
- A setup timing failure with no setup slack at `6_report`.
- An original that is cut off, or `NOT VERIFIED` with no failure found.
- With `--execute`, a timing failure whose original lacks a constraints or netlist file.

## Limits

- A fix is proposed only for the errors and setup timing cases above.
- A cut-off step means `fix` proposes nothing.
- The same-design checks are [partial](#how-runs-are-compared).
- `--confirm-period` does not handle several clocks, computed periods or a clock created in a sourced file, and it runs nothing when no setting was tried.
- The SDC copy is at another path than the original. An SDC or config that uses the original's location may behave differently.
