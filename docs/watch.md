# watch

```
flow-orch watch [--flow-dir DIR] --platform P --design D [--tag base] [--idle-timeout 900] [--exit-on-likely]
```

Start it before or during a run. It reads the run's files every 5 s and prints one line per finished step.
It only reads: it never stops the run or writes anything. Ctrl-C stops watching, not the run.

```
WATCHING flow/logs/nangate45/ibex/base (Ctrl-C stops watching, not the run)
2_1_floorplan  setup -0.814, hold 0.045
4_1_cts  setup -0.866, hold 0.000
LIKELY TO FAIL: setup misses by 72% of the 1.2 clock period at 4_1_cts. The largest later gain seen in stored runs was about 12%.
5_1_grt  setup -0.895, hold 0.000
5_2_route  DRC 0, antenna 0
```
(A replay of a stored run; some lines are omitted.)

## Results and exit codes

| Result | Meaning | Exit |
| --- | --- | --- |
| `OK`, `OK SO FAR` | The run finished, no failure was found and the merged layout is there | 0 |
| `FAILED` | The run failed | 1 |
| usage, unreadable | Bad arguments, no `--flow-dir` directory, or files that cannot be read | 2 |
| not known | No new output, a step that did not succeed, or a finished run that is not verified or has no merged layout | 3 |
| `LIKELY TO FAIL` | Only with `--exit-on-likely` | 4 |
| Ctrl-C | Watching was stopped | 130 |

## Rules

- `FAILED` means a logged error, routing violations left after `5_2_route`, or any failure `diagnose` finds once
  `6_report` has finished.
- `LIKELY TO FAIL` is a warning, printed once. Setup slack at `4_1_cts` or `5_1_grt` misses by 20% or more of the
  period in the SDC that step wrote. There must be one clock, and at `4_1_cts` timing repair must have run.
- Hold never warns. Smaller setup misses are only shown as numbers.
- A failure, a warning or the finish must be seen on two reads in a row.
- Files of a later step that are more than 2 s older than an earlier step's are taken as left from an earlier run.
- If the newest log is more than 60 s old when `watch` starts, it prints a `NOTE` and judges nothing until a log is
  written. Deleting files, as the `clean_*` targets do, does not count. After a new write, older files of later
  steps are dropped and earlier steps are kept. If nothing is written, it exits 3 after the idle timeout. Use
  `diagnose` for the files as they are.
- A run that ended less than 60 s before `watch` starts is reported at once.
- A finished run is `OK` only if `6_final.gds` or `6_final.oas` in the results is not empty, no older than the
  `6_1_merge` log, `6_final.odb` and `6_final.def` (2 s allowed), and the size of `6_1_merged.gds` or `.oas` if that
  exists. If it is still not so after 30 s without change, the result is `NOT CONFIRMED`.
- A step with no result table is reported as not succeeded after 30 s without change.

## Limits

- A logged error is not always fatal: with `GENERATE_ARTIFACTS_ON_FAILURE` the flow goes on.
- A hook that routes again could clear violations that were already reported.
- `make place` or `make route` end without `6_report`, so `watch` ends with exit 3 after the idle timeout.
- A step that writes nothing for longer than `--idle-timeout` also ends it with exit 3. Raise the timeout for
  large designs.
