"""What a fix --execute run left behind: facts only, judged again by whoever reads them."""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import fixes, verify
from .diagnosis import first_failure
from .ingest import REPORTS, ingest_rerun
from .model import Run

RESULT_NAME = "fix_result.json"
_FORMAT = 1
_LIMIT = 64 * 1024
_VARIABLE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Tried:
    label: str
    variable: str
    value: str
    timed_out: bool
    verdict: verify.Verdict | None
    problem: str | None  # why there is no verdict
    rerun: Run | None = None  # the run that was judged


@dataclass(frozen=True)
class Results:
    tried: tuple[Tried, ...] = ()
    best: str | None = None
    problem: str | None = None  # why none of the file is shown
    planned: int = 0
    finished: bool = True  # whether fix got as far as its last line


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


def save(top: Path, original: Run, original_fp: str, runs: list[dict], planned: int, finished: bool) -> None:
    data = {"format": _FORMAT, "platform": original.platform, "design": original.design, "tag": original.tag,
            "original": original_fp, "planned": planned, "finished": finished, "runs": runs}
    write_atomic(top / RESULT_NAME, json.dumps(data, indent=1) + "\n")


def _valid_run(entry) -> bool:
    if not isinstance(entry, dict):
        return False
    variable, status = entry.get("variable"), entry.get("status")
    return (isinstance(variable, str) and _VARIABLE_RE.fullmatch(variable) is not None
            and isinstance(entry.get("value"), str)
            and entry.get("dir") in (".", f"try1_{variable}", f"try2_{variable}")
            and "status" in entry and (status is None or type(status) is int)
            and isinstance(entry.get("timed_out"), bool)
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
            and isinstance(data.get("runs"), list) and all(map(_valid_run, data["runs"]))):
        raise ValueError(f"{path} is not a fix result this version can read")
    return data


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
    tried, judged = [], []
    for entry in data["runs"]:
        variable, value = entry["variable"], entry["value"]
        single = entry["dir"] == "."
        candidates = ([proposal[1]] if proposal else []) if single else timing_changes
        change = next((c for c in candidates if (c.variable, c.new) == (variable, value)), None)
        label = f"{variable} -> {value}"
        if change is None:
            tried.append(Tried(label, variable, value, entry["timed_out"], None, "this change is no longer proposed for the original run"))
            continue
        work_dir = fix_dir / entry["dir"]
        rerun = ingest_rerun(work_dir, run.platform, run.design, run.tag)
        if not work_dir.is_dir() or fingerprint(rerun) != entry["rerun"]:
            tried.append(Tried(label, variable, value, entry["timed_out"], None, "the re-run files changed or are gone"))
            continue
        status, timed_out = entry["status"], entry["timed_out"]
        if single:
            verdict = verify.judge(run, proposal[0], change, rerun, status, timed_out)
        else:
            verdict = verify.judge_timing(run, change, rerun, status, timed_out)
            judged.append((change, verdict, rerun))
        tried.append(Tried(label, variable, value, timed_out, verdict, None, rerun))
    complete = all(t.problem is None for t in tried)
    best = verify.best_line(judged) if data["finished"] and judged and complete else None
    return Results(tuple(tried), best, planned=data["planned"], finished=data["finished"])
