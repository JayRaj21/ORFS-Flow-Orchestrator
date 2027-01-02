"""Run one ORFS flow in a Docker container, and make sure that container is gone afterwards."""

from __future__ import annotations

import re
import shlex
import signal
import subprocess
import sys
import time
import uuid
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
FLOW = f"{ORFS}/flow"
DESIGNS = f"{FLOW}/designs"
SYSTEM_DIRS = tuple(Path(p) for p in ("/usr", "/etc", "/bin", "/sbin", "/lib", "/lib64", "/proc", "/sys",
                                      "/dev", "/run", "/var", "/boot", "/root"))
_PATH_RE = re.compile(r"/[A-Za-z0-9_./+@-]+")
_READ_LIMIT = 64 * 1024


@dataclass(frozen=True)
class Outcome:
    status: int | None
    seconds: int
    timed_out: bool


@dataclass(frozen=True)
class UserDesign:
    config: Path
    home: Path  # mounted over the image's flow/designs
    mounts: tuple[Path, ...]  # mounted at the same path as on the host
    make_dir: Path | None


def name_refusal(platform: str, design: str, tag: str) -> str | None:
    """Why fix does not accept the run's names, if it does not."""
    for label, value in (("platform", platform), ("design", design), ("tag", tag)):
        if not NAME_RE.match(value):
            return f"--{label} must match [A-Za-z0-9_-]+: {value!r}"
    return None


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


def _check_chars(path: Path) -> None:
    if not _PATH_RE.fullmatch(str(path)):
        raise ValueError(f"{str(path)!r}: make and Docker cannot handle spaces, colons and similar "
                         f"characters in this path; copy or rename it")


def _mounted_beneath(path: Path, mountinfo: str) -> Path | None:
    for line in mountinfo.splitlines():
        fields = line.split()
        if len(fields) < 5:
            continue
        point = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4]))
        if point != path and point.is_relative_to(path):
            return point
    return None


def _check_mountable(path: Path) -> None:
    _check_chars(path)
    if not path.is_dir():
        raise ValueError(f"{path} is not a directory")
    if len(path.parts) <= 2 or Path.home().resolve().is_relative_to(path) or path.parent == Path("/home"):
        raise ValueError(f"{path} is too broad to mount")
    for used in (Path("/work"), Path(ORFS)):
        if path.is_relative_to(used) or used.is_relative_to(path):
            raise ValueError(f"{path} overlaps {used}, which the container uses")
    if any(path.is_relative_to(d) for d in SYSTEM_DIRS):
        raise ValueError(f"{path} is in a system directory")
    try:
        mountinfo = Path("/proc/self/mountinfo").read_text(errors="replace")
    except OSError:
        return
    beneath = _mounted_beneath(path, mountinfo)
    if beneath is not None:
        raise ValueError(f"{path} has another filesystem mounted beneath it at {beneath}")


def user_design(config: Path, platform: str, home: Path | None, mount_dirs: list[Path],
                make_dir: Path | None) -> UserDesign:
    config = config.parent.resolve() / config.name
    if config.is_symlink() or not config.is_file():
        raise ValueError(f"design config {config} is a symlink or not a regular file")
    _check_chars(config)
    if home is None:
        home = config.parent.parent.parent if config.parent.parent.name == platform else config.parent
        try:
            _check_mountable(home)
        except ValueError as e:
            raise ValueError(f"inferred design home: {e}; set --design-home") from None
    else:
        home = home.resolve()
    dirs = dict.fromkeys([home, config.parent, *(d.resolve() for d in mount_dirs)])
    for d in dirs:
        _check_mountable(d)
    mounts = tuple(d for d in dirs if not any(d != other and d.is_relative_to(other) for other in dirs))
    if make_dir is not None:
        make_dir = make_dir.resolve()
        _check_chars(make_dir)
        if not make_dir.is_dir() or not any(make_dir.is_relative_to(m) for m in mounts):
            raise ValueError(f"--make-dir {make_dir} is not a directory inside a mounted directory")
    return UserDesign(config, home, mounts, make_dir)


def mount_pairs(user: UserDesign) -> list[tuple[Path, str]]:
    return [(user.home, DESIGNS), *((m, str(m)) for m in user.mounts)]


def _mount_args(user: UserDesign) -> list[str]:
    return [arg for source, target in mount_pairs(user)
            for arg in ("--mount", f"type=bind,source={source},target={target},readonly")]


def docker_command(workdir: Path, platform: str, design: str, make_vars: dict[str, str],
                   image: str, uid: int, gid: int, name: str | None = None,
                   user: UserDesign | None = None, readonly: tuple[tuple[Path, str], ...] = ()) -> list[str]:
    cwd, mounts = FLOW, []
    head = ["make", f"DESIGN_CONFIG=./designs/{platform}/{design}/config.mk"]
    if user is not None:
        cwd = user.make_dir or FLOW
        head = ["make", *([f"--file={FLOW}/Makefile"] if user.make_dir else []),
                f"DESIGN_CONFIG={user.config}", f"FLOW_HOME={FLOW}/", "WORK_HOME=/work"]
        mounts = _mount_args(user)
    make = [*head, *[f"{k}={v}" for k, v in make_vars.items()]]
    return [
        "docker", "run", "--rm", *(["--name", name] if name else []), "-u", f"{uid}:{gid}",
        "-e", f"FLOW_HOME={ORFS}/flow/", "-e", "WORK_HOME=/work",
        "-e", f"YOSYS_EXE={ORFS}/tools/install/yosys/bin/yosys",
        "-e", f"OPENROAD_EXE={ORFS}/tools/install/OpenROAD/bin/openroad",
        "-e", "KLAYOUT_CMD=/usr/bin/klayout",
        "-v", f"{workdir}:/work", *mounts,
        *[arg for source, target in readonly for arg in ("-v", f"{source}:{target}:ro")], image,
        "bash", "-c", f"cd {shlex.quote(str(cwd))} && {shlex.join(make)}",
    ]


def image_id(image: str) -> str | None:
    try:
        r = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", image],
                           capture_output=True, text=True, timeout=DOCKER_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def check_work_dir(work_dir: Path, protected: list[Path], mounted: tuple[Path, ...] = ()) -> Path:
    if work_dir.is_symlink():
        raise ValueError(f"work dir {work_dir} is a symlink")
    resolved = work_dir.resolve()
    if ":" in str(resolved):
        raise ValueError(f"work dir {resolved} contains ':'")
    for p in mounted:
        if resolved.is_relative_to(p) or p.is_relative_to(resolved):
            raise ValueError(f"work dir {resolved} overlaps design directory {p}")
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


def read_file(image: str, path: str, uid: int, gid: int, user: UserDesign | None) -> str:
    """The text of a file as a flow in the image would see it; it is read, never executed."""
    name = f"flow-orch-{uuid.uuid4().hex[:12]}"
    cmd = ["docker", "run", "--rm", "--name", name, "--network", "none", "-u", f"{uid}:{gid}",
           *(_mount_args(user) if user else []), "--entrypoint", "head", image,
           "-c", str(_READ_LIMIT + 1), "--", path]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=DOCKER_TIMEOUT, start_new_session=True)
    except (OSError, subprocess.SubprocessError) as e:
        raise ValueError(f"could not read {path} in the image: {e}") from None
    finally:
        if not remove_leftover(name):
            print(f"could not confirm that container {name} is gone; remove it with: docker rm -f {name}",
                  file=sys.stderr)
    if r.returncode != 0:
        raise ValueError(f"could not read {path} in the image: {r.stderr.decode(errors='replace').strip()}")
    if len(r.stdout) > _READ_LIMIT:
        raise ValueError(f"{path} is larger than {_READ_LIMIT} bytes")
    try:
        return r.stdout.decode()
    except UnicodeDecodeError:
        raise ValueError(f"{path} is not UTF-8 text") from None
