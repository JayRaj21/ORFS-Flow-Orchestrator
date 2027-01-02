# Changelog

## Unreleased

- `fix --execute --confirm-period` runs the design once at the suggested clock period when no setup timing try meets
  timing, with a changed copy of the SDC, and says whether setup timing is met at that slower clock.

## 0.3.15

- Under each size of `setup timing` in `Causes`, `summary` counts the runs by the setting `diagnose` suggests trying, in
  place of the size's `next:` line. The settings are inferred and may not meet timing.

## 0.3.14

- `summary` suggests a next action under each line of `Causes`, in the terminal and on the `--html` page.
- Some short hints are corrected, in `diagnose` too: `FLW-0024` names `CORE_UTILIZATION`, and `GRT-0116`,
  `TCL-ERROR`, `YOSYS-ERROR` and `SCRIPT-ERROR` no longer assume a script, file or line.

## 0.3.13

- Under `setup timing` in `Causes`, `summary` splits the runs by how much of the clock period they miss by.

## 0.3.12

- `summary` shows how many runs do not pass for each cause above the table, in the terminal and on the `--html` page.

## 0.3.11

- The `summary --html` page has a `design` column, so its headings name only the folder. Its column titles stay in view
  while scrolling, and a `--failures` page no longer notes `OK` runs whose layout was not checked.

## 0.3.10

- `summary --failures` lists only the runs that are not `OK` or `OK SO FAR`. The counts and the exit code still
  cover all runs.
- `summary --html FILE.html` also writes the table as one HTML page to share.

## 0.3.9

- `summary` fits its table into the terminal, or into 110 columns when the output is not one. Runs are grouped under a
  heading for their parent folder, so `run` holds only the last folder name, and the heading also names the
  `design`, which no longer has a column. The `/base` tag is no longer shown, and a long status continues on the next line.

## 0.3.8

- A `NEAR MISS:` line now depends only on the timing at `6_report`, so a run that missed by more at an earlier stage
  and recovered gets one.

## 0.3.7

- After `BEST:` for a utilization fix, `fix --execute` and `report --fix-dir` add a `NEAR MISS:` line for each higher
  value tried that missed only timing, by at most 1% of the clock period. No verdict or exit code changes.

## 0.3.6

- `fix --max-tries N` limits how many re-runs with a change `--execute` makes. The `ABC_AREA` control run is not
  counted. Without the flag there is no limit, as before.

## 0.3.5

- If the higher `CORE_UTILIZATION` that `fix --execute` tries is not `FIXED`, it now tries one value between it and
  the safe one, where there is such a multiple of 5. `--execute` can now run the flow three times for this fix, and the
  third run is in `<work-dir>/try3_CORE_UTILIZATION`. Older versions cannot read the `fix_result.json` of a run that
  made it.

## 0.3.4

- After a lowered `CORE_UTILIZATION` is `FIXED`, `fix --execute` tries one value halfway back to the failing one,
  and `BEST:` names the highest that is `FIXED`. `--execute` can now run the flow twice for this fix, and those runs
  are in `<work-dir>/try1_CORE_UTILIZATION` and `try2_CORE_UTILIZATION`.
- Corrected hints, checked against the OpenROAD and ORFS sources:
  - `GRT-0116` no longer suggests `-allow_congestion`, which fails at a later reroute in ORFS.
  - `ODB-0137` and `DRT-0155` say that nangate45 and sky130hs ignore the routing layers set in `config.mk`.
  - `SCRIPT-ERROR` no longer gives a cause for an orphan cell.
  - `EST-0027` is about repair commands, not timing reports.
  - `GRT-0246` means no usable diode cell (one with antenna diffusion area) was found.
  - `FLW-0024` says a high `PLACE_DENSITY_LB_ADDON` alone is enough, and its short advice is now to lower or unset it.
  - `GPL-0301` adds cell padding as a cause, and `IFP-0028` an off-grid `CORE_MARGIN`.

## 0.3.3

- In the `report` and `compare --html` pages, a path in a home directory now shows only its last name, such as
  `…/constraint.sdc`, not `~/` and the folders. The home itself is still `~`.

## 0.3.2

- The `report` and `compare --html` pages no longer show your folder paths. `--flow-dir`, `--new-flow-dir` and
  `--fix-dir` are shown as `FLOW_DIR`, `OLD_FLOW_DIR`, `NEW_FLOW_DIR` and `FIX_DIR`; your home directory and
  any other `/home/NAME` or `/Users/NAME` as `~`. The `report` footer gives only the time. Other paths, design and net
  names and log text are still in the page. Terminal output is unchanged.
- `diagnose` prints a `fix` command that can be pasted, with the `--flow-dir`, `--platform`, `--design` and `--tag`
  that were given.
- The clock period suggestion says when the SDC it names is inside the image.
- The verdict `ORIGINAL FAILURE GONE, BUT THE RUN STILL FAILS` now reads
  `ORIGINAL ERROR GONE; A DIFFERENT FAILURE REMAINS`. Verdict kinds, exit codes and `fix_result.json` are unchanged.
- The `diagnose` and `report` header says `errors and numbered warnings`, not `findings`.

## 0.3.1

- When nothing `fix` tried closes setup timing, `fix` and `report --fix-dir` suggest a clock period, as an
  inference, say which SDC to set it in, and name any setting that applies and was not tried. Nothing is edited.

## 0.3.0

- `summary DIR [DIR ...]` prints one line for every run found under the directories: its status and final numbers.
- The ABC note, for return code 134 from an ABC9 call, says what that code turned out to be on sky130hd ibex:
  ABC's self-check, after the result was written. The run being read is not checked.

## 0.2.3

- `diagnose`, `report` and `stages` say when ABC failed during synthesis and Yosys only warned. The verdict and exit
  code do not change.

## 0.2.2

- The advice for `DPL-0036`, `DPL-0038`, `FLW-0024` and `GPL-0301` now says to enlarge `DIE_AREA` and `CORE_AREA`
  in a design that sets them, not to add `CORE_UTILIZATION`.
- `fix` now allows 7200 seconds per run, not 1800, for the `GRT-0116` routing adjustment when `--timeout` is not
  given.

## 0.2.1

- The `GRT-0116` advice now says to lower the adjustment in a copy of the `FASTROUTE_TCL` script. Setting
  `ROUTING_LAYER_ADJUSTMENT` does nothing when a script is set.
- `fix` handles `GRT-0116`: it lowers the adjustment to 0.2, then 0.1, in a copy of the script the run sourced.

## 0.2.0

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
