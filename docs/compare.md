# compare

```
flow-orch compare [--flow-dir DIR] --platform P --design D [--tag base]
                  [--new-flow-dir DIR] [--new-tag TAG] [--html FILE.html [--force]]
```

Says what got worse and better between an old and a new run of one design. It only reads the two runs.

- `--flow-dir` and `--tag` name the old run.
- `--new-flow-dir` and `--new-tag` name the new one. Each defaults to the old run's.
- `--html` also writes the comparison as one page, with no script, and prints its path after the text.
- The page says what the text says, apart from folder paths. Stage changes are collapsed under `BY STAGE`.
- In the page, the `--flow-dir` directory is shown as `FLOW_DIR`, or as `OLD_FLOW_DIR` and `NEW_FLOW_DIR` if
  the two differ. Any other path in your home directory, or in a `/home/NAME` or `/Users/NAME`, is cut to its last
  name, `…/NAME`; the home itself is `~`. What can still show is listed for [`report`](report.md#paths-in-the-page).
- A directory is replaced as given, as an absolute path and with symlinks resolved. A name with no `/` is left.
- Other paths, and design, platform, tag and file names, are still in the page. Terminal output is not changed.
- The name must end in `.html`. `--force` replaces an earlier `compare` or [`report`](report.md) page, never any other file.

## Sample
```
$ flow-orch compare --flow-dir tests/fixtures/nangate45_gcd_hold --new-flow-dir tests/fixtures/nangate45_gcd_drc --platform nangate45 --design gcd
nangate45/gcd, old -> new, times in ns
WORSE: routed DRC 0 -> 9
BETTER: hold WS -0.186 -> 0.114, hold TNS -5.944 -> 0.000
INPUTS: core utilization 55% in both, clock period 2 in both, netlist not known, constraints not known, OpenROAD same
OLD: fails at 4_1_cts (hold)
  tests/fixtures/nangate45_gcd_hold/logs/nangate45/gcd/base
NEW: fails at 5_2_route (routing)
  tests/fixtures/nangate45_gcd_drc/logs/nangate45/gcd/base
FINAL
  setup WS     1.170 -> 1.170
  setup TNS    0.000 -> 0.000
  hold WS      -0.186 -> 0.114  better
  hold TNS     -5.944 -> 0.000  better
  area         699.0 -> 699.0 (+0.0%)
  utilization  60.2% -> 60.2%
  routed DRC   0 -> 9  worse
  antenna nets 0 -> 0
BY STAGE (labelled changes only)
  4_1_cts: BETTER hold WS -0.186 -> 0.114, hold TNS -5.942 -> 0.000
  5_1_grt: BETTER hold WS -0.184 -> 0.116, hold TNS -5.853 -> 0.000
KEY: WS = worst slack, TNS = sum of negative slacks, negative is a miss
  Labelled: slack or TNS changing sign or by over 5%, area by over 5%, any DRC or antenna change
```

## Output

- `WORSE` and `BETTER` come first. They list the labelled numbers at the final stage, and stops.
- `INCOMPLETE COMPARISON` lists what could not be compared. `NOT COMPARABLE` replaces `WORSE` and `BETTER`.
- `INPUTS` starts with core utilization, from the IFP-0107 line of each run. A floorplan set by `DIE_AREA` and
  `CORE_AREA` may log none, and then it is `not known`, or left out if neither run has it.
- `OLD` and `NEW` give each run's status and its log directory.
- A final number that only one run has is listed under `only in the old run` or `only in the new run`.
- The unit of time is named only if both runs' clock period, setup slack and fmax tell it.

## Exit codes
| Exit | Meaning |
| --- | --- |
| 0 | Comparable, and nothing got worse. The new run may still fail |
| 1 | Something got worse, even if other parts could not be compared |
| 2 | Usage error, no logs, both names are the same run, refused `--html` output, or a read or write error |
| 3 | Not comparable, or nothing worse but the comparison is incomplete |

With `--html`, exit 0, 1 and 3 also mean the page was written. Exit 2 means it was not.

## What is labelled
| Number | Worse or better when |
| --- | --- |
| setup and hold WS | the sign changes, or both are negative and it moves by more than 5% of the old value |
| setup and hold TNS | the same, with 5% |
| area | it moves by more than 5% |
| routed DRC, antenna nets | the count changes at all |
| utilization | never |

- A run that newly stops on a logged error is worse. One that no longer does is better.
- A step that was cut off is never worse. It makes the comparison incomplete.
- Only steps before the one a run stopped at are compared. An SDC left from a later step is not read either.
- A later step whose files are more than 60 s older than an earlier step's is taken as left from an earlier run.
  It is not compared, and the comparison is incomplete.
- A value recorded as NaN or infinity counts as not measured.
- A new run with no log of the GDS merge makes the comparison incomplete.
- So does a new run whose results show that the merge wrote no layout ([diagnose](diagnose.md#results-and-exit-codes)).
- A `merged layout not checked` line under `NEW: OK` means the results have no final layout or database. The exit
  code is the same.
- `FINAL` is taken at `6_report`, the counts after routing.
- `BY STAGE` never changes the exit code. It labels no hold slack before CTS.

## Limits
- Runs with a different clock period are not compared. The period from the SDC and the one in the logs are each
  compared only with themselves.
- If neither is known for both runs, no number is labelled.
- If the constraints differ, no setup or hold number is labelled. Area, DRC, antenna and stops still are. Each SDC
  both runs have is compared as its set of commands without the port, pin, net and cell lists, so a change that only
  adds ports does not count, and neither does moving a port to a value another port already has.
- With more than one `create_clock`, setup and hold are labelled only if the two SDCs are identical.
- Left-over files are told apart by their modification times. Copy a run keeping them (`cp -p`, `rsync -a`). A copy
  that does not keep them can hide left-over files, or make current ones look left over.
- `INPUTS` says whether the netlist, constraints and OpenROAD version differ. It does not say what caused a change.
- A difference within the thresholds, or a flow that does not repeat exactly, is not told apart from a real one.
