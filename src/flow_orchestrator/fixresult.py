"""What a fix --execute run left behind: facts only, judged again by whoever reads them."""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import fixes, period, verify
from .diagnosis import first_failure
from .ingest import REPORTS, ingest_rerun
from .model import Run

RESULT_NAME = "fix_result.json"
_FORMAT = 1
_LIMIT = 64 * 1024
_VARIABLE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_PERIOD_RE = re.compile(r"[0-9]+\.[0-9]{3}")
SLOWER_DIR = "slower_clock"


@dataclass(frozen=True)
class Tried:
    label: str
    variable: str
    value: str
    timed_out: bool
    verdict: verify.Verdict | None
    problem: str | None  # why there is no verdict
    rerun: Run | None = None  # the run that was judged
    control_failed: bool = False  # the verdict is the control run's, and the change was not run


@dataclass(frozen=True)
class SlowerClock:
    label: str
    suggested: period.Suggested | None
    verdict: verify.Verdict | None
    problem: str | None  # why there is no verdict


@dataclass(frozen=True)
class Results:
    tried: tuple[Tried, ...] = ()
    best: str | None = None
    problem: str | None = None  # why none of the file is shown
    planned: int = 0
    finished: bool = True  # whether fix got as far as its last line
    period: tuple[str, ...] = ()
    near: tuple[str, ...] = ()  # shown after best
    slower: SlowerClock | None = None


def write_atomic(path: Path, text: str, publish: Callable[[Path, Path], None] = os.replace) -> None:
    """Put a complete file at path, never writing through a symlink found there."""
    tmp = path.with_name(f".{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "x", encoding="utf-8") as f:
            f.write(text)
        publish(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def fingerprint(run: Run) -> str:
    """A digest of the files the run was read from, independent of where and when they are."""
    files = [p for p in run.logs_dir.iterdir() if p.suffix in (".log", ".json")] if run.logs_dir.is_dir() else []
    files += [run.reports_dir / name for name in REPORTS.values()]
    parts = [[p.name, hashlib.sha256(p.read_bytes()).hexdigest()] for p in files if p.is_file()]
    parts += [[name, digest] for name, digest in run.synth.items()]
    return hashlib.sha256(json.dumps(sorted(parts)).encode()).hexdigest()


def save(top: Path, original: Run, original_fp: str, runs: list[dict], planned: int, finished: bool,
         slower_clock: dict | None = None) -> None:
    data = {"format": _FORMAT, "platform": original.platform, "design": original.design, "tag": original.tag,
            "original": original_fp, "planned": planned, "finished": finished, "runs": runs,
            **({"slower_clock": slower_clock} if slower_clock else {})}
    write_atomic(top / RESULT_NAME, json.dumps(data, indent=1) + "\n")


def _valid_run(entry) -> bool:
    if not isinstance(entry, dict):
        return False
    variable, status = entry.get("variable"), entry.get("status")
    return (isinstance(variable, str) and _VARIABLE_RE.fullmatch(variable) is not None
            and isinstance(entry.get("value"), str)
            and entry.get("dir") in (".", "control", f"try1_{variable}", f"try2_{variable}", f"try3_{variable}")
            and "status" in entry and (status is None or type(status) is int)
            and isinstance(entry.get("timed_out"), bool)
            and isinstance(entry.get("inputs_changed", False), bool)
            and isinstance(entry.get("rerun"), str) and _DIGEST_RE.fullmatch(entry["rerun"]) is not None)


def _valid_slower(entry) -> bool:
    if not isinstance(entry, dict):
        return False
    variable, value, status = entry.get("variable"), entry.get("value"), entry.get("status")
    kept = (isinstance(variable, str) and _VARIABLE_RE.fullmatch(variable) is not None and isinstance(value, str)
            or variable is None and value is None)
    return (kept and isinstance(entry.get("period"), str) and _PERIOD_RE.fullmatch(entry["period"]) is not None
            and "status" in entry and (status is None or type(status) is int)
            and isinstance(entry.get("timed_out"), bool)
            and isinstance(entry.get("inputs_changed", False), bool)
            and isinstance(entry.get("rerun"), str) and _DIGEST_RE.fullmatch(entry["rerun"]) is not None)


def _read(path: Path) -> dict:
    if not path.is_file():
        raise ValueError(f"no {RESULT_NAME} in {path.parent}")
    with open(path, "rb") as f:
        raw = f.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ValueError(f"{path} is larger than {_LIMIT} bytes")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError(f"{path} is not valid JSON") from None
    if not (isinstance(data, dict) and type(data.get("format")) is int and data["format"] == _FORMAT
            and all(isinstance(data.get(key), str) for key in ("platform", "design", "tag", "original"))
            and type(data.get("planned")) is int and isinstance(data.get("finished"), bool)
            and isinstance(data.get("runs"), list) and all(map(_valid_run, data["runs"]))
            and ("slower_clock" not in data or _valid_slower(data["slower_clock"]))):
        raise ValueError(f"{path} is not a fix result this version can read")
    return data


def _unchanged_run(fix_dir: Path, entry: dict, original: Run) -> Run | None:
    """The recorded run read again, or None if its files are not what they were."""
    work_dir = fix_dir / entry["dir"]
    rerun = ingest_rerun(work_dir, original.platform, original.design, original.tag)
    return rerun if work_dir.is_dir() and fingerprint(rerun) == entry["rerun"] else None


def _slower(fix_dir: Path, entry: dict, original: Run, found: period.Suggested | None) -> SlowerClock:
    """The recorded slower-clock run, judged again if found still suggests what was run."""
    setting = (found.change.variable, found.change.new) if found and found.change else (None, None)
    if found is None or (found.period, *setting) != (entry["period"], entry["variable"], entry["value"]):
        return SlowerClock(f"SLOWER CLOCK: {entry['period']}", None, None,
                           "the re-runs no longer suggest the period and setting that were run")
    label = period.slower_label(found)
    rerun = _unchanged_run(fix_dir, {**entry, "dir": SLOWER_DIR}, original)
    if rerun is None:
        return SlowerClock(label, found, None, "the slower-clock run files changed or are gone")
    if entry.get("inputs_changed"):
        verdict = verify.untrusted_inputs()
    else:
        verdict = verify.judge_slower_clock(original, found.baseline, found.change, found.clock, found.asked,
                                            found.period, found.unit, rerun, entry["status"], entry["timed_out"])
    return SlowerClock(label, found, verdict, None)


def load(fix_dir: Path, run: Run) -> Results:
    """The recorded re-runs, judged again; ValueError if fix_dir holds no usable record."""
    data = _read(fix_dir / RESULT_NAME)
    if [data["platform"], data["design"], data["tag"]] != [run.platform, run.design, run.tag]:
        name = f"{data['platform']}/{data['design']}/{data['tag']}"
        return Results(problem=f"they are for {name}, not this run")
    if data["original"] != fingerprint(run):
        return Results(problem="the original run's files changed since the fix run")

    dx = first_failure(run)
    proposal = fixes.propose(run, dx)
    timing_changes = fixes.propose_timing(run, dx)
    chain, step = [], proposal[1] if proposal else None
    while step:
        chain.append(step)
        step = step.then
    higher = proposal[1].higher if proposal else None
    if higher:
        chain += filter(None, (higher, higher.between))
    controls = {(e["variable"], e["value"]): e for e in data["runs"] if e["dir"] == "control"}
    made = {(e["variable"], e["value"]) for e in data["runs"] if e["dir"] != "control"}
    tried, judged, lowered = [], [], []
    inputs_failed = False
    for entry in data["runs"]:
        variable, value = entry["variable"], entry["value"]
        single, is_control = entry["dir"] == ".", entry["dir"] == "control"
        of_failure = bool(chain) and not is_control
        candidates = chain if of_failure else [] if single else timing_changes
        change = next((c for c in candidates if (c.variable, c.new) == (variable, value)), None)
        # a control run is shown with the try it was made for, if there is one
        if is_control and (variable, value) in made and (change is None or not change.keeps_netlist):
            continue
        label = f"{fixes.shown_name(variable)} -> {value}"
        status, timed_out = entry["status"], entry["timed_out"]
        refused = functools.partial(Tried, label, variable, value, timed_out, None)
        if change is None or (is_control and change.keeps_netlist):
            tried.append(refused("this change is no longer proposed for the original run"))
            continue
        rerun = _unchanged_run(fix_dir, entry, run)
        if rerun is None:
            tried.append(refused(f"the {'control run' if is_control else 're-run'} files changed or are gone"))
            continue
        if is_control:
            if failed := verify.judge_control(run, verify.Control(rerun, status, timed_out)):
                tried.append(Tried(label, variable, value, timed_out, failed, None, rerun, control_failed=True))
            continue
        if of_failure:
            verdict = verify.judge(run, proposal[0], change, rerun, status, timed_out)
            lowered.append((change, verdict, rerun))
        else:
            control = None
            if not change.keeps_netlist and (saved := controls.get((variable, value))):
                control_run = _unchanged_run(fix_dir, saved, run)
                if control_run is None:
                    tried.append(refused("the control run files changed or are gone"))
                    continue
                control = verify.Control(control_run, saved["status"], saved["timed_out"])
            verdict = verify.judge_timing(run, change, rerun, status, timed_out, control)
            if entry.get("inputs_changed"):
                verdict, inputs_failed = verify.untrusted_inputs(), True
            judged.append((change, verdict, rerun))
        tried.append(Tried(label, variable, value, timed_out, verdict, None, rerun))
    best, reached, near = None, (), ()
    if data["finished"]:
        if any(t.control_failed for t in tried):
            best = verify.NO_BEST
        elif inputs_failed:
            best = verify.NO_BEST_INPUTS
        # "." is a run made when no higher value was to follow; with --max-tries 1, planned does not tell
        elif higher and any(e["dir"] != "." for e in data["runs"]) and all(t.problem is None for t in tried):
            best, near = verify.best_utilization(lowered), tuple(period.near_misses(lowered))
        elif judged and all(t.problem is None for t in tried):
            best, reached = verify.best_line(judged), tuple(period.after_tries(run, judged, data["planned"]))
    slower = None
    if entry := data.get("slower_clock"):
        usable = (data["finished"] and not inputs_failed
                  and all(t.problem is None and not t.control_failed for t in tried))
        found = period.suggested(run, judged, data["planned"]) if usable else None
        slower = _slower(fix_dir, entry, run, found)
    return Results(tuple(tried), best, planned=data["planned"], finished=data["finished"],
                   period=reached, near=near, slower=slower)
