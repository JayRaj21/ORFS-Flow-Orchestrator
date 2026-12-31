# Getting started

From install to a first diagnosis and a first fix. You need Python 3.10+, git and Docker.

## 1. Install
```
git clone https://github.com/JayRaj21/ORFS-Flow-Orchestrator.git
cd ORFS-Flow-Orchestrator
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
docker pull openroad/orfs:latest
```
Run the rest from this directory, with the venv active.

## 2. Get a run to look at
This runs ORFS's `gcd` example on `nangate45` and keeps the output in `../gcd-run`.
It took under a minute on the machine used to write this.

```
mkdir -p ../gcd-run
docker run --rm -u "$(id -u):$(id -g)" -v "$PWD/../gcd-run:/work" openroad/orfs:latest \
  bash -c 'cd /OpenROAD-flow-scripts/flow && make DESIGN_CONFIG=./designs/nangate45/gcd/config.mk WORK_HOME=/work'
```

`--flow-dir` is the directory that holds `logs/<platform>/<design>/<tag>/`: here `../gcd-run`.
If you already run ORFS from a checkout, skip this step and point `--flow-dir` at its `flow/` directory.

## 3. Diagnose it
```
flow-orch diagnose --flow-dir ../gcd-run --platform nangate45 --design gcd
```
Some of the output (your numbers may differ with another image):
```
FIRST FAILURE: 4_1_cts — setup worst slack is negative from there (-0.030) to 6_report (-0.033)
CLOCK PERIOD REACHED: 0.493, asked 0.46 (core_clock, setup only)
  (inferred) A new run at that period can still miss
WHAT TO DO: no known setting fixes this
  (inferred) change the design or ask for a longer period
```

- `FIRST FAILURE` is the verdict: the first stage that went wrong, and why. A clean run says `OK`.
- `WHAT TO DO` is the next step. It appears when a change can be proposed, or timing fails and none can.
- `(inferred)` means reasoning, not something stated in the logs.
- `--verbose` shows all the evidence. Details: [diagnose.md](diagnose.md).

## 4. Fix
`fix` without `--execute` is a dry run: it prints a plan and runs nothing.
On `gcd-run` it prints `NO KNOWN FIX APPLIES` and suggests a clock period. It also says that the
`constraint.sdc` it names is inside the image, so changing it needs your own copy of the design.

To see a fix work, use a stored run that fails because its core utilization is too high.

```
flow-orch fix --flow-dir tests/fixtures/nangate45_gcd_high_util --platform nangate45 --design gcd --work-dir fix-work
```
```
PROPOSED CHANGE: CORE_UTILIZATION 95 -> 45
...
DRY RUN: nothing was run; add --execute to run it
```

Add `--execute` to re-run the flow in Docker and compare:

```
flow-orch fix --flow-dir tests/fixtures/nangate45_gcd_high_util --platform nangate45 --design gcd --work-dir fix-work --execute
```
```
VERDICT: ORIGINAL ERROR GONE; A DIFFERENT FAILURE REMAINS: setup timing at 4_1_cts: setup worst slack is negative from 4_1_cts (-0.037) through the final measured stage 6_report (-0.035)
  the original run stopped at 3_1_place_gp_skip_io, so it cannot show whether this was there before the change
```

So the utilization error is fixed, and the run now gets far enough to miss timing.
`--work-dir` must be new or empty. The re-run is in `fix-work/try1_CORE_UTILIZATION`; a higher utilization would be
tried only if it were `FIXED`. Details: [fix.md](fix.md).

## 5. Make a report
```
flow-orch report --flow-dir tests/fixtures/nangate45_gcd_high_util --platform nangate45 --design gcd --fix-dir fix-work -o report.html
```
Open `report.html` in a browser. `--fix-dir` adds the results of `fix --execute`; leave it out if
you have none. Details: [report.md](report.md).

## Which command when

| You want to | Command |
| --- | --- |
| know why a run failed | [`diagnose`](diagnose.md) |
| see timing, DRC and antenna numbers stage by stage | [`stages`](diagnose.md#stages) |
| share one run as an HTML page | [`report`](report.md) |
| see what changed between two runs of one design | [`compare`](compare.md) |
| follow a run while it is going | [`watch`](watch.md) |
| try a change for a failed run | [`fix`](fix.md) |
| get one table over many runs | [`summary`](summary.md) |
| look up a message id | [`catalog`](messages.md) |

For example, the run before the fix against the run after it, then both of your own runs in one table:
```
flow-orch compare --flow-dir tests/fixtures/nangate45_gcd_high_util --new-flow-dir fix-work/try1_CORE_UTILIZATION --platform nangate45 --design gcd
flow-orch summary ../gcd-run fix-work
```

## Your own design
Diagnosing needs only the run: change `--flow-dir`, `--platform`, `--design` (and `--tag`, if not `base`).

For `fix`, also pass your config. Without it, `--execute` re-runs the image's copy of the design.
```
flow-orch fix --flow-dir YOUR_FLOW_DIR --platform P --design D --work-dir NEW_DIR --design-config path/to/config.mk
```
Settings you gave `make` by hand are not known from the logs: add them as `VAR=value`.
With `--execute`, your `config.mk` runs as code in the container. Read
[Your own design](fix.md#your-own-design) and [Safety](fix.md#safety) first.

## Exit codes
Mostly 0 fine, 1 failed (`compare`: got worse), 2 bad arguments or nothing to read, 3 cannot tell,
4 no known fix (`fix`) or likely to fail (`watch --exit-on-likely`). Each command's page has the exact table.
