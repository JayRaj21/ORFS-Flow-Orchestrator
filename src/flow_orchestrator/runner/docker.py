"""Run one ORFS flow in a Docker container, and make sure that container is gone afterwards."""

from __future__ import annotations

import re
import shlex
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ORFS = "/OpenROAD-flow-scripts"
DEFAULT_IMAGE = "openroad/orfs:latest"
NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
VAR_RE = re.compile(r"^[A-Z][A-Z0-9_]*=.*$")
RESERVED_VARS = {"DESIGN_CONFIG", "FLOW_HOME", "WORK_HOME", "PLATFORM", "DESIGN_NAME"}
CLIENT_WAIT = 10
POLL = 0.2
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)
DOCKER_TIMEOUT = 30


@dataclass(frozen=True)
class Outcome:
    status: int | None
    seconds: int
    timed_out: bool


def parse_make_vars(args: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for a in args:
        if not VAR_RE.match(a):
            raise ValueError(f"not a VAR=value argument: {a!r}")
        k, v = a.split("=", 1)
        if k in RESERVED_VARS:
            raise ValueError(f"{k} is set by this script and cannot be overridden")
        out[k] = v
    return out


def docker_command(workdir: Path, platform: str, design: str, make_vars: dict[str, str],
                   image: str, uid: int, gid: int, name: str | None = None) -> list[str]:
    make = ["make", f"DESIGN_CONFIG=./designs/{platform}/{design}/config.mk",
            *[f"{k}={v}" for k, v in make_vars.items()]]
    return [
        "docker", "run", "--rm", *(["--name", name] if name else []), "-u", f"{uid}:{gid}",
        "-e", f"FLOW_HOME={ORFS}/flow/", "-e", "WORK_HOME=/work",
        "-e", f"YOSYS_EXE={ORFS}/tools/install/yosys/bin/yosys",
        "-e", f"OPENROAD_EXE={ORFS}/tools/install/OpenROAD/bin/openroad",
        "-e", "KLAYOUT_CMD=/usr/bin/klayout",
        "-v", f"{workdir}:/work", image,
        "bash", "-c", f"cd {ORFS}/flow && {shlex.join(make)}",
    ]


def image_id(image: str) -> str | None:
    try:
        r = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", image],
                           capture_output=True, text=True, timeout=DOCKER_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def check_work_dir(work_dir: Path, protected: list[Path]) -> Path:
    if work_dir.is_symlink():
        raise ValueError(f"work dir {work_dir} is a symlink")
    resolved = work_dir.resolve()
    if ":" in str(resolved):
        raise ValueError(f"work dir {resolved} contains ':'")
    if resolved.exists():
        if not resolved.is_dir():
            raise ValueError(f"work dir {resolved} is not a directory")
        if any(resolved.iterdir()):
            raise ValueError(f"work dir {resolved} is not empty")
    for p in protected:
        p = p.resolve()
        if resolved.is_relative_to(p) or p.is_relative_to(resolved):
            raise ValueError(f"work dir {resolved} overlaps the original run at {p}")
    return resolved


def _docker(*args: str) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True,
                              timeout=DOCKER_TIMEOUT, start_new_session=True)
    except (OSError, subprocess.SubprocessError):
        return None


def is_gone(name: str) -> bool:
    r = _docker("ps", "-aq", "--filter", f"name=^/{name}$")
    return r is not None and r.returncode == 0 and not r.stdout.strip()


def stop_container(name: str, proc: subprocess.Popen) -> bool:
    print(f"stopping container {name} ...", file=sys.stderr)
    for _ in range(3):
        _docker("rm", "-f", name)
        try:
            proc.wait(timeout=CLIENT_WAIT)
            break
        except subprocess.TimeoutExpired:
            continue
    else:
        proc.kill()
        proc.wait()
        _docker("rm", "-f", name)
    return is_gone(name)


def remove_leftover(name: str) -> bool:
    if is_gone(name):
        return True
    _docker("rm", "-f", name)
    return is_gone(name)


def _wait(proc: subprocess.Popen, deadline: float, received: list[int]) -> int | None:
    while not received:
        try:
            return proc.wait(timeout=max(0.0, min(POLL, deadline - time.monotonic())))
        except subprocess.TimeoutExpired:
            if time.monotonic() >= deadline:
                break
    return None


def run_container(work_dir: Path, cmd: list[str], name: str, timeout: int) -> Outcome:
    work_dir.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    received: list[int] = []
    # only record the signal: raising could lose the Popen handle or cut the cleanup short
    # a signal ignored at start (nohup, background job) stays ignored
    previous = {s: signal.signal(s, lambda signum, frame: received.append(signum))
                for s in STOP_SIGNALS if signal.getsignal(s) != signal.SIG_IGN}
    try:
        with open(work_dir / "make.out", "wb") as out:
            # own session: a terminal Ctrl-C reaches only this process, which then stops the container
            proc = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
            status = _wait(proc, start + timeout, received)
            removed = remove_leftover(name) if status is not None else stop_container(name, proc)
        if not removed:
            print(f"could not confirm that container {name} is gone; remove it with: "
                  f"docker rm -f {name}", file=sys.stderr)
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)
    if received:
        raise KeyboardInterrupt
    seconds = int(round(time.monotonic() - start))
    if status is None:
        return Outcome(None, seconds, True)
    (work_dir / "run.status").write_text(f"exit={status} seconds={seconds}\n")
    return Outcome(status, seconds, False)
