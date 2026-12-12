# ORFS Flow Orchestrator

Finds where an OpenROAD-flow-scripts run first goes wrong, stage by stage from RTL to GDS.

    pip install -e .
    flow-orch diagnose --flow-dir path/to/flow --platform asap7 --design aes --tag base

Status: early. Diagnosis only, place → route. See `DESIGN_RUNS.md`.
