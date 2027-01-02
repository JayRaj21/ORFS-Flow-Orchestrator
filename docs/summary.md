# summary

```
flow-orch summary [--failures] DIR [DIR ...] [--html FILE.html [--force]]
```

One line for every run found at or below the directories. It only reads them.

- A run is a flow directory's `logs/<platform>/<design>/<tag>/` with at least one stage log. All of them are listed, so
  there is no `--platform`, `--design` or `--tag`.
- With one `DIR`, a run is named by its flow directory relative to it, `.` if it is `DIR` itself. With several, by the
  path as given. A run named twice is listed once.
- Runs are grouped by the folder their flow directory is in. A heading line names the folder, `./` for none, and the
  `run` column holds the rest. If no run is in a folder, there are no headings.
- With more than one platform, design or tag, each heading also names the `platform/design` of its runs, and a folder
  whose runs differ has one heading for each. A tag other than `base` is added, as `platform/design/tag`.
- The table is as wide as the terminal, or 110 columns when the output is not one. A longer `status` continues on the
  next line. Names are never cut, so a long one can make a line wider.

## Sample
```
$ flow-orch summary tests/fixtures
20 runs: 1 OK, 18 failed, 1 incomplete
times in the platform's unit
Causes:
  7  setup timing
       next: (inferred) settings to try; they may not meet timing
       1  missed by 1% of the clock period or less
          1  try REMOVE_ABC_BUFFERS=0
       2  by 1% to 10%
          1  no known setting
          1  try SKIP_INCREMENTAL_REPAIR=0
       4  by more than 10%
          2  no known setting
          2  try ABC_AREA=1
          next: (inferred) where no setting is known, change the design or period
  2  A Tcl script stopped with an uncaught error (TCL-ERROR)
       next: (inferred) Open any file and line the message names
  1  A global-route guide uses a layer outside the allowed range (DRT-0155)
       next: (inferred) Keep MIN_CLK_ROUTING_LAYER no lower than MIN_ROUTING_LAYER
  1  Detailed placement gave up: cells need over 100% of the core (DPL-0038)
       next: (inferred) Lower CORE_UTILIZATION or enlarge CORE_AREA
  1  Global placement stopped: utilization is above 100% (GPL-0301)
       next: (inferred) Lower CORE_UTILIZATION or enlarge CORE_AREA
  1  Global routing finished with congestion (overflow) (GRT-0116)
       next: Lower the routing layer adjustment
  1  ORFS refused placement: computed density is above 1.0 (FLW-0024)
       next: (inferred) Lower CORE_UTILIZATION or PLACE_DENSITY_LB_ADDON
  1  Synthesis (Yosys) stopped with an error (YOSYS-ERROR)
       next: (inferred) Open any file and line the message names
  1  The clock routing layer range is empty (min not below max) (ODB-0137)
       next: (inferred) Keep MIN_CLK_ROUTING_LAYER below MAX_ROUTING_LAYER
  1  did not succeed
       next: run flow-orch diagnose on one to see where it stopped
  1  hold timing
       next: run flow-orch diagnose on one to see where hold slack is negative
  1  routing DRC or antenna violations
       next: run flow-orch diagnose on one to see the violation counts
  run                          clock  util    setup    hold    area  status
asap7/gcd
  asap7_gcd_base                 310   65%  -81.247  27.623      57  fails at 2_1_floorplan (setup)
nangate45/aes
  nangate45_aes_base            0.82     -   -0.021   0.002   18808  fails at 5_1_grt (setup)
nangate45/gcd
  nangate45_gcd_bad_pdn         0.46   55%        -       -       -  stops at 2_4_floorplan_pdn [ERROR
                                                                     TCL-ERROR]
  nangate45_gcd_bad_sdc            -     -        -       -       -  stops at 1_synth [ERROR TCL-ERROR]
  nangate45_gcd_bad_verilog     0.46     -        -       -       -  stops at 1_1_yosys_canonicalize [ERROR
                                                                     YOSYS-ERROR]
  nangate45_gcd_base            0.46   55%   -0.033   0.061     870  fails at 4_1_cts (setup)
  nangate45_gcd_congestion      0.46   55%        -       -       -  stops at 5_1_grt [ERROR GRT-0116]
  nangate45_gcd_drc                2   55%    1.170   0.114     699  fails at 5_2_route (routing)
  nangate45_gcd_high_util       0.46   95%        -       -       -  stops at 3_1_place_gp_skip_io [ERROR
                                                                     FLW-0024]
  nangate45_gcd_hold               2   55%    1.170  -0.186     699  fails at 4_1_cts (hold)
  nangate45_gcd_killed_place    0.46   55%        -       -       -  did not succeed at 3_3_place_gp
  nangate45_gcd_low_max_layer   0.46   55%        -       -       -  stops at 2_1_floorplan [ERROR ODB-0137]
  nangate45_gcd_min_layer_6     0.46   55%        -       -       -  stops at 5_2_route [ERROR DRT-0155]
  nangate45_gcd_util_75         0.46   75%        -       -       -  stops at 4_1_cts [ERROR DPL-0038]
nangate45/ibex
  nangate45_ibex_base            2.2   50%    0.005   0.035   29394  OK
  nangate45_ibex_tight_clock     1.2   50%   -0.888   0.010   32294  fails at 2_1_floorplan (setup)
sky130hd/gcd
  sky130hd_gcd_base              1.1   40%   -1.796   0.586    5281  fails at 2_1_floorplan (setup)
  sky130hd_gcd_high_util         1.1   95%        -       -       -  stops at 3_1_place_gp_skip_io [ERROR
                                                                     GPL-0301]
  sky130hd_gcd_tight_clock       0.6   40%   -2.111   0.448    5254  fails at 2_1_floorplan (setup)
sky130hd/ibex
  sky130hd_ibex_base              10   50%   -0.053   0.413  154576  fails at 4_1_cts (setup)
OK runs whose merged layout was not checked: 1
KEY: util = requested core utilization; setup, hold = final worst slack, negative is a miss
Details of one run: flow-orch diagnose --flow-dir DIR/RUN --platform P --design D --tag T
```

## Output

- The first line counts the runs by what `diagnose` says of them.
- `Causes` counts the runs that are not `OK` or `OK SO FAR`, largest first. Each is counted once, under its first
  failure: the first logged error of the stage `diagnose` names, with the catalog's short wording if it has one, else
  setup timing, hold timing, or routing DRC or antenna violations. A run with no failure found is counted as
  `did not finish`, `did not succeed` or `not verified`, and one that cannot be read as `not read`. There is no
  `Causes` block if no run is counted.
- The `next:` line under a cause is a suggested next action. For a message in the
  [catalog](messages.md) it is the catalog's short advice, marked `(inferred)` where the catalog marks it. The
  others point to `diagnose`: `flow-orch fix` does not have a change for every run, so run `diagnose` first to see
  whether it names one.
- The lines under `setup timing` split its runs by the miss as a share of the clock period; a miss of exactly 1% is in
  the first and of exactly 10% in the second. Empty ones are left out. The miss is the negative setup worst slack at the
  last stage that measured it, not counting stages with files left from an earlier run: `6_report` if the run reached
  it, else an earlier stage for a run that stopped or did not finish. The period is the shortest clock of the latest
  SDC. `size unknown` counts the runs where the period is not known or that slack is not negative.
- Under each size, the runs are counted by the settings to try, the same ones `diagnose` names
  after `WHAT TO DO:`, largest count first. `A or B` means `fix` tries both. These are inferred suggestions and may not
  meet timing. `no known setting` means `fix` has no change for the run. It also proposes none for a run that `did not
  finish` (a step did not finish or did not succeed), that `stopped before 6_report`, or that has `no setup slack
  measured at 6_report`. Under `by more than 10%`, a `next:` line is added if a run there has no known setting and
  `diagnose` gives the clock period it reached.
- `status` is the verdict of [`diagnose`](diagnose.md), in the short form `compare` uses.
- `clock` is the period from the SDC, else the one logged. `util` is the requested core utilization, from the IFP-0107
  line.
- `setup`, `hold` and `area` are taken at `6_report`. They are `-` for a run that did not reach it.
- A column that no run has a value for is left out.
- The unit of time is named only if every run's clock period, setup slack and fmax tell the same one.
- The [`fix --confirm-period`](fix.md#running-the-suggested-period) run is listed as `slower_clock`, with its own period under `clock`. An `OK` there holds for that clock only.
- `has older files` marks a run with files left from an earlier run. No numbers are taken from them.
- A run that cannot be read is listed as `not read`, and the reason is printed to stderr.

## Only the failures
`--failures` lists only the runs that are not `OK` or `OK SO FAR`: failed, incomplete, not verified and not read.

- The first line still counts all runs, and the next says how many are not listed. `Causes` is the same.
- Headings, columns and the unit of time follow the listed runs.
- The counts of runs with older files and with an unchecked layout are over all runs, and say so if any run is hidden.
- If no run is left, `No runs left to list` stands in place of the table.
- The warnings and the exit code are the same as without it.
- With `--html`, the page lists the same runs and gives the same count of runs not listed.

## HTML page

`--html FILE.html` also writes the table as one self-contained page to share, and prints `REPORT: FILE.html` after the
table. The file is written under the rules of [`compare --html`](compare.md): the name ends in `.html`, and `--force`
replaces an earlier `flow-orch` page and nothing else. The exit code does not change, except that it is 2 if the page
cannot be written. No page is written if no runs are found.

- A path into a `DIR` is shown starting `DIR`, or with several `DIR_1`, `DIR_2`, in the order given. With several, runs
  of a `DIR` given as a bare folder name stay under that name.
- Paths in a home directory are cut to their last name, and a folder named like your user is shown as `…`.
- The reason a run is `not read` is on the page, below the table.
- The page says if some directories could not be listed, without naming them.
- Run, design and folder names are otherwise shown as they are. Read the page before you share it.

The page differs from the terminal table in layout: the `design` has its own column, so a heading names only the folder, and
the column titles stay in view while scrolling.

## Exit codes
| Exit | Meaning |
| --- | --- |
| 0 | Every run is `OK` or `OK SO FAR` |
| 1 | At least one run failed |
| 2 | Usage error, a `DIR` is not a directory, or no runs were found |
| 3 | None failed, but at least one is incomplete, not verified or not read, or a directory could not be listed |

## Limits
- A run that never wrote a log is not listed, because nothing marks it as a run. Check the count on the first line.
- Runs nested inside another run's `logs`, `results`, `reports` or `objects` directory are not searched.
- A directory that cannot be listed is named in a warning, and the exit code is then 1 or 3, even if no run was found.
  Skipped symlinks do not change the exit code.
- Symlinked directories below `DIR` are not searched, only counted in a warning. Naming one as `DIR` works.
- The settings of a run are not recorded by ORFS. Name your directories after what you changed.
- ABC failures that `diagnose` notes are not shown.
- Left-over files are told apart by their modification times, as in [`compare`](compare.md#limits).
