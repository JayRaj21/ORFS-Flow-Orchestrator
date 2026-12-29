"""A stand-in `docker` executable for tests, steered by FAKE_* environment variables."""

import sys

import pytest

_SCRIPT = f"#!{sys.executable}" + r'''
import os, shutil, signal, sys, time
from pathlib import Path

state = Path(os.environ["FAKE_STATE"])
args = sys.argv[1:]
with open(state / "calls", "a") as f:
    f.write(" ".join(args[:4] if args[0] == "run" else args) + "\n")
mode = os.environ.get("FAKE_MODE", "ok")
if args[0] == "image":
    if mode == "noimage":
        sys.exit(1)
    print("sha256:fake")
elif args[0] == "run" and "--entrypoint" in args:
    if "FAKE_SCRIPT" not in os.environ:
        sys.exit("head: cannot open: No such file or directory")
    sys.stdout.buffer.write(Path(os.environ["FAKE_SCRIPT"]).read_bytes()[:int(args[args.index("-c") + 1])])
elif args[0] == "run":
    name = args[args.index("--name") + 1]
    work = args[args.index("-v") + 1].removesuffix(":/work")
    (state / name).write_text(str(os.getpid()))
    print("make output")
    if mode.startswith("orphan"):
        os.kill(os.getpid(), signal.SIGKILL)
    if os.environ.get("FAKE_SRC"):
        source = Path(os.environ["FAKE_SRC"])
        per_try = source / Path(work).name
        shutil.copytree(per_try if per_try.is_dir() else source, work, dirs_exist_ok=True,
                        copy_function=shutil.copyfile)
    if mode in ("hang", "stuck") or os.environ.get("FAKE_HANG") == Path(work).name:
        time.sleep(60)
    (state / name).unlink()
    sys.exit(int(os.environ.get("FAKE_STATUS", "0")))
elif args[0] == "rm":
    target = state / args[-1]
    if not mode.endswith("stuck") and target.exists():
        try:
            os.kill(int(target.read_text()), signal.SIGKILL)
        except ProcessLookupError:
            pass
        target.unlink()
elif args[0] == "ps":
    name = args[-1].removeprefix("name=^/").removesuffix("$")
    if (state / name).exists():
        print("abc123")
'''


@pytest.fixture
def fake_docker(tmp_path, monkeypatch):
    bin_dir, state = tmp_path / "bin", tmp_path / "state"
    bin_dir.mkdir()
    state.mkdir()
    exe = bin_dir / "docker"
    exe.write_text(_SCRIPT)
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir), prepend=":")
    monkeypatch.setenv("FAKE_STATE", str(state))
    for var in ("FAKE_MODE", "FAKE_SRC", "FAKE_STATUS", "FAKE_HANG", "FAKE_SCRIPT"):
        monkeypatch.delenv(var, raising=False)
    return state
