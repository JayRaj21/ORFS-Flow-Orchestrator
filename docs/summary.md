# summary

```
flow-orch summary DIR [DIR ...]
```

One line for every run found at or below the directories. It only reads them.

- A run is a flow directory's `logs/<platform>/<design>/<tag>/` with at least one stage log. All of them are listed, so
  there is no `--platform`, `--design` or `--tag`.
- With one `DIR`, the `run` column is the flow directory relative to it, `.` if it is `DIR` itself. With several, it is
  the path as given. A run named twice is listed once.
- With more than one platform, design or tag, a `design` column holds `platform/design/tag`.

## Sample
```
$ flow-orch summary tests/fixtures
20 runs: 1 OK, 18 failed, 1 incomplete
times in the platform's unit
run                          design               clock  util    setup    hold    area  status
asap7_gcd_base               asap7/gcd/base         310   65%  -81.247  27.623      57  fails at 2_1_floorplan (setup)
nangate45_aes_base           nangate45/aes/base    0.82     -   -0.021   0.002   18808  fails at 5_1_grt (setup)
nangate45_gcd_bad_pdn        nangate45/gcd/base    0.46   55%        -       -       -  stops at 2_4_floorplan_pdn [ERROR TCL-ERROR]
nangate45_gcd_bad_sdc        nangate45/gcd/base       -     -        -       -       -  stops at 1_synth [ERROR TCL-ERROR]
nangate45_gcd_bad_verilog    nangate45/gcd/base    0.46     -        -       -       -  stops at 1_1_yosys_canonicalize [ERROR YOSYS-ERROR]
nangate45_gcd_base           nangate45/gcd/base    0.46   55%   -0.033   0.061     870  fails at 4_1_cts (setup)
nangate45_gcd_congestion     nangate45/gcd/base    0.46   55%        -       -       -  stops at 5_1_grt [ERROR GRT-0116]
nangate45_gcd_drc            nangate45/gcd/base       2   55%    1.170   0.114     699  fails at 5_2_route (routing)
nangate45_gcd_high_util      nangate45/gcd/base    0.46   95%        -       -       -  stops at 3_1_place_gp_skip_io [ERROR FLW-0024]
nangate45_gcd_hold           nangate45/gcd/base       2   55%    1.170  -0.186     699  fails at 4_1_cts (hold)
nangate45_gcd_killed_place   nangate45/gcd/base    0.46   55%        -       -       -  did not succeed at 3_3_place_gp
nangate45_gcd_low_max_layer  nangate45/gcd/base    0.46   55%        -       -       -  stops at 2_1_floorplan [ERROR ODB-0137]
nangate45_gcd_min_layer_6    nangate45/gcd/base    0.46   55%        -       -       -  stops at 5_2_route [ERROR DRT-0155]
nangate45_gcd_util_75        nangate45/gcd/base    0.46   75%        -       -       -  stops at 4_1_cts [ERROR DPL-0038]
nangate45_ibex_base          nangate45/ibex/base    2.2   50%    0.005   0.035   29394  OK
nangate45_ibex_tight_clock   nangate45/ibex/base    1.2   50%   -0.888   0.010   32294  fails at 2_1_floorplan (setup)
sky130hd_gcd_base            sky130hd/gcd/base      1.1   40%   -1.796   0.586    5281  fails at 2_1_floorplan (setup)
sky130hd_gcd_high_util       sky130hd/gcd/base      1.1   95%        -       -       -  stops at 3_1_place_gp_skip_io [ERROR GPL-0301]
sky130hd_gcd_tight_clock     sky130hd/gcd/base      0.6   40%   -2.111   0.448    5254  fails at 2_1_floorplan (setup)
sky130hd_ibex_base           sky130hd/ibex/base      10   50%   -0.053   0.413  154576  fails at 4_1_cts (setup)
OK runs whose merged layout was not checked: 1
KEY: util = requested core utilization; setup, hold = final worst slack, negative is a miss
Details of one run: flow-orch diagnose --flow-dir DIR/RUN --platform P --design D --tag T
```

## Output

- The first line counts the runs by what `diagnose` says of them.
- `status` is the verdict of [`diagnose`](diagnose.md), in the short form `compare` uses.
- `clock` is the period from the SDC, else the one logged. `util` is the requested core utilization, from the IFP-0107
  line.
- `setup`, `hold` and `area` are taken at `6_report`. They are `-` for a run that did not reach it.
- A column that no run has a value for is left out.
- The unit of time is named only if every run's clock period, setup slack and fmax tell the same one.
- `has older files` marks a run with files left from an earlier run. No numbers are taken from them.
- A run that cannot be read is listed as `not read`, and the reason is printed to stderr.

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
