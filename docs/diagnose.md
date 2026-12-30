# diagnose and stages

```
flow-orch diagnose [--flow-dir DIR] --platform P --design D [--tag base] [--verbose]
flow-orch stages   [--flow-dir DIR] --platform P --design D [--tag base] [--threshold 5]
```

## What it prints

By default it prints the answer first.

- The first failing stage and why. For setup and hold it is the stage where slack turned negative and stayed negative.
- `got much worse at <stage>` if setup slack got materially worse at a later stage.
- `ALSO FAILS HOLD` or `ALSO FAILS ROUTING` when a second check also fails.
- `NOTE: ABC failed` when ABC failed during synthesis and Yosys only warned: the stage, return code and, if the log
  tells, the module. It never changes the result or exit code. For code 134 from an ABC9 call, it adds what was
  found once on sky130hd ibex: ABC's self-check failed after the result was written. Your run is not checked.
- For counts from `5_2_route`, the report that lists the violations. It is `5_route_drc.rpt` or `drt_antennas.log`, in the reports directory.
- `ROUTING DRC`, which nets and where, in short. See [Routing DRC block](#routing-drc-block).
- `ANTENNA`, which nets, pins and layers break antenna limits, in short. See [Antenna block](#antenna-block).
- For logged errors, up to five of them, each with what the message means and what to try. See [messages.md](messages.md).
- For timing, the worst path at the last stage that measured it, `CLOCK PERIOD REACHED` and `REPAIR GAVE UP`, in short.
- `LIKELY SET EARLIER (inferred)` for DPL-0038, FLW-0024 and DRT-0155, with the file and line of each log line it rests on.
- `WHAT TO DO`, when a setting change can be proposed or a timing failure has none. Without setup slack at `6_report` it
  says that no change is proposed, and why. The `flow-orch fix` command repeats the `--flow-dir`, `--platform`,
  `--design` and `--tag` given, and without `--execute` only prints the plan. For your own design add `--design-config`.
  The command is left out if `fix` would refuse the run's names.
- For timing, a `KEY` of the terms and the unit of time.
- `Full detail: --verbose`, when `--verbose` has more to show.

If the last measured slack is not from `6_report`, the headline says that stage is the last stage measured.
The unit of time is named only if some stage's clock period less its setup slack matches its fmax in that unit.
Otherwise it says `the platform's unit`.

`--verbose` prints the evidence instead of the short forms.

- Every listed log message, with its category, meaning, likely cause and what to try.
- The timing blocks below, in full.
- `LIKELY SET EARLIER` and `REPAIR GAVE UP AT` with the log lines quoted as file:line, whitespace collapsed.

An earlier stage is named only from numbers that earlier logs print. Every required line must be found.

## Results and exit codes

| Result | Meaning | Exit |
| --- | --- | --- |
| `OK` | No failure found. A `merged layout not checked` line is added if the results have no final layout or database | 0 |
| `OK SO FAR` | No failure found, but the logs stop before `6_report` or there is no `6_1_merge` log | 0 |
| `FIRST FAILURE` | Error, setup, hold, routing DRC or antenna failure. Still 1 if a step was also cut off | 1 |
| no logs | No logs found at that path | 2 |
| `INCOMPLETE` | A step did not finish or did not succeed, and no failure was found | 3 |
| `NOT VERIFIED` | No failure found, but the run cannot be called OK | 3 |

`INCOMPLETE:` is printed when a step did not finish or did not succeed without logging an error it recognises.

A run with a `6_1_merge` log is also `NOT VERIFIED` when any of these is true. A copy that does not keep
modification times can cause this.

- The log is more than 60 s older than an earlier step's files.
- The results hold a final GDS, OAS, ODB or DEF, but no non-empty `6_final.gds` or `6_final.oas` that is at most 2 s
  older than the log, `6_final.odb` and `6_final.def`, and the size of `6_1_merged.gds` or `.oas` if that exists.

A run that reached `6_report` is `NOT VERIFIED` when any of these is true.

- A phase between others has no logs.
- `6_report` has no setup slack.
- `6_report` has no hold slack, although earlier stages measured it.
- There are route-phase logs but no final routing DRC or antenna count. Detailed routing was skipped, or the ORFS version does not record them.

## Setup timing blocks

These describe `--verbose`. A timing failure lists log messages only for setup.

- Only messages catalogued as timing are listed. Hold and routing failures list none.
- If the reported stage has none, it says `no known timing-related message was logged at <stage>`.
- If the stage where slack got much worse is different and also has none, both are named (`at <stage> or <onset>`).

`WORST SETUP PATH AT <final stage>` may be added.

- It shows the size of the miss, the path's start and end, and how arrival and required time add up. It also shows the largest cell delays and related slacks.
- It comes from that stage's report. It is shown only if its slack agrees with the stage's metric.

`FAILS FROM THE START` is added when slack is negative at every stage that measured it, and at least two did.

- It shows worst slack (WS), total negative slack (TNS) and violating endpoints, early and final.
- A second path block is added for the first of those stages.

`CLOCK PERIOD REACHED` may be added.

- It is the period the finished layout reached, `1/fmax` from `6_report`, in the platform's time unit. It also shows the period that was asked for.
- The asked period is the `-period` of the `create_clock` in the latest SDC the run wrote after synthesis, normally `results/.../6_final.sdc`.
- If the worst path has I/O delay, a second line says what that path needs should the delay grow with the period. It is left out if the two decimals of the delay in the report are too coarse for that estimate.
- It is not a period to set and not a promise. A new run at that period can still miss. Half-cycle, multicycle and cross-clock paths, and other I/O delays that grow with the period, may need longer.
- It is absent unless final setup slack is negative. So passing, hold-only and routing-only runs have none.
- It is also absent for a logged error or a cut-off step.
- It is absent too if the worst path's detail is not readable.
- It is absent without such an SDC, or if the SDC does not have exactly one `create_clock` (virtual clocks count) with a readable period.
- It is absent unless `6_report` has exactly one per-clock fmax, the clock name matches the SDC and the path group, and `1/fmax` agrees with the asked period minus setup WS.
- It is absent if the reached period would not print above the asked one.

`REPAIR GAVE UP AT` may be added.

- It quotes what `repair_timing` logged before RSZ-0062.
- It can appear twice: for the reported stage and for the stage where slack turned negative.

Values in the path and from-the-start blocks are in the platform's time unit. If the report format is not recognised, lines are left out: a path may show only its start, end and miss, or nothing.

## Hold timing blocks

A hold failure may add two blocks, after any setup blocks.

- `HOLD FAILS FROM THE START` is added when hold slack is negative at every stage that measured it, and at least two did.
- `WORST HOLD PATH AT <last stage that measured hold>` shows the path's start and end and how arrival and required time add up. It is shown only if its slack agrees with the stage's metric.

In the path block:

- Clock skew is the clock to the endpoint minus the clock to the startpoint, for register-to-register paths. It excludes clock uncertainty and reconvergence pessimism, so it is not ORFS's `clock__skew__hold`.
- The report rounds each term, so the required-time terms may not add up to the total. The line then says what they add up to.
- A line marked inferred says whether the miss would remain without the clock uncertainty.

Negative hold before CTS is common, because hold is only repaired at CTS.

## Routing DRC block

`ROUTING DRC at 5_2_route` comes from the final `5_route_drc.rpt`. Mid-route `5_route_drc.rpt-N.rpt` files are not read.

- The first line counts the violations by rule and layer. It shows three kinds, `--verbose` all.
- A place is the violations on one layer whose boxes overlap or touch, directly or through other boxes.
- `from (...) to (...)` spans all violations. Coordinates are as the report gives them.
- `between` counts violations by the set of sources the report names. `instance X` is an instance, `an obstruction` is one
  the report does not name; other names are nets.
- `--verbose` adds one line per place, for up to ten places, most violations first, with the line of the report.
- Above 2000 violations, places are not worked out.

It is left out when detailed routing left no DRC violations, when the count is from a later step, and when the report
is missing or not understood. If the report does not list as many violations as were counted, one line says so.

## Antenna block

`ANTENNA at 5_2_route` comes from the final `drt_antennas.log`. `grt_antennas.log` is not read.

- Only ratios the report marks `(VIOLATED)` count. Pins without a mark are not shown.
- The first line gives the counted nets and pins, then the violations by kind of ratio and layer. It shows three, `--verbose` all.
- `worst` is the violation with the highest ratio relative to its limit.
- `nets` lists up to four nets, worst first, with the number of violating pins on each.
- `--verbose` adds one line per violation, for up to ten, worst first, with the line of the report.

It is left out when detailed routing left no antenna violations, when the count is from a later step, when no count of
violating pins was recorded, and when the report is missing or not understood. If the nets and pins in the report do not
match the counted ones, one line says so.

## How it decides

The order is: logged error, setup, hold, routing.

### Logged errors

- The earliest stage with an error is reported.
- Setup, hold and routing are then not judged.
- A cut-off step is reported only if it ran before the step with the error.

### Setup

- Only the final stage's slack decides. Early negative slack that recovers is ignored.
- A later stage is named as where it got much worse when three things are true. The violation at least doubled in that one stage, the minimum clock period went up by at least 1%, and slack stayed worse than before that stage through the final stage.
- If several steps qualify, the largest drop in slack wins.
- The first failure shown is always the stage where slack turned negative and stayed negative.

### Hold

- Hold fails if the last measured hold slack is negative and was measured at CTS or later.
- The earliest stage from CTS on from which hold stayed negative is reported.
- A setup failure is reported first, with `ALSO FAILS HOLD`.

### Routing

- Routing fails if `detailedroute__route__drc_errors` or `detailedroute__antenna__violating__nets` is above zero.
- Each is taken from the last step that recorded it. In a step after `5_2_route` (a hook that routes again) it also counts without the prefix.
- Of repeated antenna values, the last one is used. Per-iteration and global-route counts are not judged.
- It also fails if the run stopped after routing. The counts of a cut-off step are ignored.

### Cut-off steps

- A step is cut off if only ORFS's temporary log was left.
- It is also cut off if its log lacks the `Elapsed time` line, or the result table that ORFS adds after success.
- Yosys steps are judged by the table only when another Yosys step has it. ORFS added it to them later.
- That a step was killed is always an inference.

## Stages

`stages` prints these at each stage that records them.

- Setup and hold slack and TNS.
- Setup clock skew.
- Routing DRC violations and antenna-violating nets.

The unit of time is named if the clock period, setup slack and fmax tell it, and a `KEY` line follows the table.

It flags these.

- Slack turning negative.
- Negative TNS, minimum clock period or clock skew growing by more than `--threshold` percent (default 5). Skew is compared by size, ignoring sign.
- Nonzero skew after a previous value of exactly zero ("appeared").
- Any DRC or antenna violation.
- ABC failures that Yosys only warned about.

It is a report and gives no verdict.

| Exit | Meaning |
| --- | --- |
| 0 | The log directory exists. An empty one prints `no stage measured anything or logged an error` |
| 2 | The log directory is missing |

## Limits

- `diagnose` never reads make variables.
- What is and is not judged: [What it judges](../README.md#what-it-judges).
