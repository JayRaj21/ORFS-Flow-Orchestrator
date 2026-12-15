#!/usr/bin/env python3
"""Create an isolated ORFS run (or package a finished one) as a test fixture."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

PLATFORMS = ("nangate45", "asap7")
NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
VAR_RE = re.compile(r"^[A-Z][A-Z0-9_]*=.*$")
RESERVED_VARS = {"DESIGN_CONFIG", "FLOW_HOME", "WORK_HOME", "PLATFORM", "DESIGN_NAME"}
REF_RE = re.compile(r"/(?:logs|results|reports|objects)/([^/\s]+)/([^/\s]+)/([^/\s'\"]+)")
EXCLUDED_REPORT_SUFFIXES = {".webp", ".png", ".jpg", ".jpeg", ".gif", ".gds", ".gz", ".odb", ".def"}
ORFS = "/OpenROAD-flow-scripts"
DEFAULT_IMAGE = "openroad/orfs:latest"
CONTAINER_PATHS = ("/work", ORFS)
HOME_RE = re.compile(r"\\?/(?:home|Users)\\?/[^/\\\s'\"]+")


class FixtureError(Exception):
    pass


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


def tag_of(make_vars: dict[str, str]) -> str:
    return make_vars.get("FLOW_VARIANT", "base")


def docker_command(workdir: Path, platform: str, design: str, make_vars: dict[str, str],
                   image: str, uid: int, gid: int) -> list[str]:
    make = ["make", f"DESIGN_CONFIG=./designs/{platform}/{design}/config.mk",
            *[f"{k}={v}" for k, v in make_vars.items()]]
    return [
        "docker", "run", "--rm", "-u", f"{uid}:{gid}",
        "-e", f"FLOW_HOME={ORFS}/flow/", "-e", "WORK_HOME=/work",
        "-e", f"YOSYS_EXE={ORFS}/tools/install/yosys/bin/yosys",
        "-e", f"OPENROAD_EXE={ORFS}/tools/install/OpenROAD/bin/openroad",
        "-e", "KLAYOUT_CMD=/usr/bin/klayout",
        "-v", f"{workdir}:/work", image,
        "bash", "-c", f"cd {ORFS}/flow && {shlex.join(make)}",
    ]


def run_flow(workdir: Path, cmd: list[str]) -> tuple[int, int]:
    workdir.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    with open(workdir / "make.out", "wb") as out:
        status = subprocess.run(cmd, stdout=out, stderr=subprocess.STDOUT).returncode
    seconds = int(round(time.monotonic() - start))
    (workdir / "run.status").write_text(f"exit={status} seconds={seconds}\n")
    return status, seconds


def read_run_status(workdir: Path) -> tuple[int | None, int | None]:
    f = workdir / "run.status"
    if not f.is_file():
        return None, None
    try:
        text = f.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise FixtureError(f"unparseable {f.name}") from None
    m = re.fullmatch(r"\s*exit=(-?\d+)\s+seconds=(\d+)\s*", text)
    if not m:
        raise FixtureError(f"unparseable {f.name}")
    return int(m.group(1)), int(m.group(2))


def image_id(image: str) -> str | None:
    try:
        r = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", image],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def _subdirs(d: Path) -> set[str]:
    return {p.name for p in d.iterdir() if p.is_dir()} if d.is_dir() else set()


def _check_isolation(workdir: Path, platform: str, design: str, tag: str) -> None:
    logs = workdir / "logs"
    tagdir = logs / platform / design / tag
    if not tagdir.is_dir() or not (any(tagdir.glob("*.log")) or any(tagdir.glob("*.json"))):
        raise FixtureError(f"no *.log/*.json under logs/{platform}/{design}/{tag}")
    for level, expected in ((logs, platform), (logs / platform, design),
                            (logs / platform / design, tag)):
        extra = _subdirs(level) - {expected}
        if extra:
            raise FixtureError(f"{level.relative_to(workdir)} contains other entries: {sorted(extra)}")


def _refuse_symlink(p: Path, workdir: Path) -> None:
    raise FixtureError(f"{p.relative_to(workdir)} is a symlink; refusing to follow it")


def _check_symlinked_parents(workdir: Path, platform: str, design: str, tag: str) -> None:
    for top in ("logs", "reports"):
        p = workdir / top
        for part in (None, platform, design, tag):
            if part is not None:
                p = p / part
            if p.is_symlink():
                _refuse_symlink(p, workdir)


def _select(workdir: Path, platform: str, design: str, tag: str) -> list[Path]:
    logs = workdir / "logs" / platform / design / tag
    files = []
    for p in logs.iterdir():
        if p.suffix in (".log", ".json") and not p.name.endswith(".tmp.log"):
            if p.is_symlink():
                _refuse_symlink(p, workdir)
            if p.is_file():
                files.append(p)
    reports = workdir / "reports" / platform / design / tag
    if reports.is_symlink():
        _refuse_symlink(reports, workdir)
    if reports.is_dir():
        for root, dirs, names in os.walk(reports, followlinks=False):
            for n in dirs:
                if (Path(root) / n).is_symlink():
                    _refuse_symlink(Path(root) / n, workdir)
            for n in names:
                p = Path(root) / n
                if p.suffix.lower() in EXCLUDED_REPORT_SUFFIXES:
                    continue
                if p.is_symlink():
                    _refuse_symlink(p, workdir)
                files.append(p)
    return sorted(files)


def _host_leaks(workdir: Path) -> list[re.Pattern]:
    out = []
    for leak in (str(workdir.resolve()), str(Path.home())):
        bare = leak.rstrip("/")
        if len(leak) < 4 or any(c == bare or c.startswith(bare + "/") for c in CONTAINER_PATHS):
            continue
        out.append(re.compile(r"(?<![\w.\-])" + re.escape(bare) + r"(?![\w.\-])"))
    return out


def _has_host_path(text: str, leaks: list[re.Pattern]) -> bool:
    return any(leak.search(text) for leak in leaks) or bool(HOME_RE.search(text))


def select_files(workdir: Path, platform: str, design: str, tag: str) -> list[Path]:
    _check_symlinked_parents(workdir, platform, design, tag)
    _check_isolation(workdir, platform, design, tag)
    return _select(workdir, platform, design, tag)


def package(workdir: Path, platform: str, design: str, tag: str, dest: Path, max_kb: int,
            manifest: dict | None = None) -> list[str]:
    workdir = Path(workdir)
    files = select_files(workdir, platform, design, tag)

    leaks = _host_leaks(workdir)
    for f in files:
        text = f.read_bytes().decode("utf-8", errors="replace")
        for m in REF_RE.finditer(text):
            if m.groups() != (platform, design, tag):
                raise FixtureError(f"{f.name} references another run: {m.group(0)}")
        if _has_host_path(text, leaks):
            raise FixtureError(f"{f.name} contains a host path")

    total = sum(f.stat().st_size for f in files)
    if total > max_kb * 1024:
        biggest = ", ".join(f"{f.name} ({f.stat().st_size} B)"
                            for f in sorted(files, key=lambda p: p.stat().st_size, reverse=True)[:5])
        raise FixtureError(f"fixture is {total} bytes, over the {max_kb} KB budget; largest: {biggest}")

    tmp = dest.with_name(dest.name + ".tmp")
    old = dest.with_name(dest.name + ".old")
    if tmp.is_symlink():
        raise FixtureError(f"{tmp} is a symlink; refusing to use or remove it")
    if old.exists() or old.is_symlink():
        raise FixtureError(f"{old} exists from an interrupted replacement; inspect and remove it")
    if tmp.exists():
        shutil.rmtree(tmp)
    rel: list[str] = []
    try:
        for f in files:
            r = f.relative_to(workdir)
            (tmp / r).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, tmp / r)
            rel.append(r.as_posix())
        if manifest is not None:
            write_manifest(tmp, **manifest, total_bytes=total, file_count=len(rel))
        kept = dest / "expected.json"
        if kept.is_file():
            shutil.copy2(kept, tmp / "expected.json")
            print("preserved existing expected.json")
        if dest.exists():
            dest.rename(old)
            try:
                tmp.rename(dest)
            except BaseException:
                old.rename(dest)
                raise
            shutil.rmtree(old)
        else:
            tmp.rename(dest)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return sorted(rel)


def _check_make_vars(make_vars: dict[str, str], workdir: Path) -> None:
    leaks = _host_leaks(workdir)
    for k, v in make_vars.items():
        if _has_host_path(v, leaks):
            raise FixtureError(f"make variable {k} contains a host path")


def write_manifest(dest: Path, **fields) -> None:
    (dest / "MANIFEST.json").write_text(json.dumps(fields, indent=2, sort_keys=True) + "\n")


def _name(value: str) -> str:
    if not NAME_RE.match(value):
        raise argparse.ArgumentTypeError(f"must match [A-Za-z0-9_-]+: {value!r}")
    return value


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--platform", required=True, choices=PLATFORMS)
    ap.add_argument("--design", required=True, type=_name)
    ap.add_argument("--scenario", required=True, type=_name)
    ap.add_argument("--from-workdir", type=Path)
    ap.add_argument("--work-root", type=Path)
    ap.add_argument("--image")
    ap.add_argument("--image-id")
    ap.add_argument("--fixtures-dir", type=Path, default=Path("tests/fixtures"))
    ap.add_argument("--max-kb", type=int, default=2048)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--allow-incomplete", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("make_vars", nargs="*", metavar="VAR=value")
    a = ap.parse_args(argv)

    try:
        make_vars = parse_make_vars(a.make_vars)
        if a.from_workdir is None and a.work_root is None:
            raise FixtureError("--work-root is required unless --from-workdir is given")
        tag = tag_of(make_vars)
        name = f"{a.platform}_{a.design}_{a.scenario}"
        dest = a.fixtures_dir / name

        if a.from_workdir is not None:
            mode = "from-workdir"
            workdir = a.from_workdir
            status, seconds = read_run_status(workdir)
            if status is None and not a.allow_incomplete:
                raise FixtureError("no run.status in workdir (run unfinished); use --allow-incomplete")
            _check_make_vars(make_vars, workdir)
            if a.dry_run:
                print(f"would package into {dest}:")
                for f in select_files(workdir, a.platform, a.design, tag):
                    print(f.relative_to(workdir).as_posix())
                return 0
        else:
            mode = "docker"
            unresolved = a.work_root / name
            workdir = unresolved.resolve()
            _check_make_vars(make_vars, workdir)
            image = a.image or DEFAULT_IMAGE
            cmd = docker_command(workdir, a.platform, a.design, make_vars, image,
                                 os.getuid(), os.getgid())
            if a.dry_run:
                print(shlex.join(cmd))
                return 0

        if dest.exists() and not a.force:
            raise FixtureError(f"{dest} already exists; use --force to replace it")

        if mode == "docker":
            if unresolved.is_symlink():
                raise FixtureError(f"{unresolved} is a symlink; refusing to use or remove it")
            if workdir.exists() and any(workdir.iterdir()):
                if not a.force:
                    raise FixtureError(f"{workdir} is not empty; use --force to remove it")
                shutil.rmtree(workdir)
            status, seconds = run_flow(workdir, cmd)
            image_name, image_sha = image, image_id(image)
        else:
            image_name, image_sha = a.image, a.image_id

        a.fixtures_dir.mkdir(parents=True, exist_ok=True)
        package(workdir, a.platform, a.design, tag, dest, a.max_kb, manifest=dict(
            schema=1, platform=a.platform, design=a.design, tag=tag, scenario=a.scenario,
            mode=mode, orfs_image=image_name, orfs_image_id=image_sha, make_vars=make_vars,
            make_exit_status=status, wall_clock_seconds=seconds))
    except (FixtureError, ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    print(dest)
    print("Now hand-write expected.json next to MANIFEST.json (see docs/fixtures.md).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
