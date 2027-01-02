import os
import signal
import subprocess
import threading
import time

import pytest
from fakedocker import fake_docker  # noqa: F401

from flow_orchestrator.runner import docker

NAME = "flow-orch-0123456789ab"


@pytest.fixture(autouse=True)
def stop_signals_not_ignored():
    previous = {s: signal.getsignal(s) for s in docker.STOP_SIGNALS}
    for s, handler in previous.items():
        if handler == signal.SIG_IGN:
            signal.signal(s, signal.SIG_DFL)
    yield
    for s, handler in previous.items():
        signal.signal(s, handler)


def _cmd(work):
    return docker.docker_command(work, "nangate45", "gcd", {}, "img", 1, 1, name=NAME)


def _calls(state):
    return (state / "calls").read_text().splitlines()


def _signal_when_running(state, signum):
    def send():
        deadline = time.monotonic() + 10
        while not (state / NAME).exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        os.kill(os.getpid(), signum)

    thread = threading.Thread(target=send)
    thread.start()
    return thread


def test_name_is_optional(tmp_path):
    plain = docker.docker_command(tmp_path, "p", "d", {}, "img", 1, 1)
    named = docker.docker_command(tmp_path, "p", "d", {}, "img", 1, 1, name=NAME)
    assert named == plain[:3] + ["--name", NAME] + plain[3:]


@pytest.mark.parametrize("status", [0, 2])
def test_run(tmp_path, fake_docker, monkeypatch, status):
    monkeypatch.setenv("FAKE_STATUS", str(status))
    work = tmp_path / "work"
    out = docker.run_container(work, _cmd(work), NAME, 20)
    assert (out.status, out.timed_out) == (status, False)
    assert (work / "make.out").read_text() == "make output\n"
    assert (work / "run.status").read_text() == f"exit={status} seconds={out.seconds}\n"
    assert not any(c.startswith("rm") for c in _calls(fake_docker))


def _assert_stopped(state, work):
    assert f"rm -f {NAME}" in _calls(state)
    assert f"ps -aq --filter name=^/{NAME}$" in _calls(state)
    assert not (work / "run.status").exists()


def test_timeout(tmp_path, fake_docker, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "hang")
    work = tmp_path / "work"
    start = time.monotonic()
    out = docker.run_container(work, _cmd(work), NAME, 1)
    assert (out.status, out.timed_out) == (None, True)
    assert time.monotonic() - start < 8
    assert not (fake_docker / NAME).exists()
    _assert_stopped(fake_docker, work)


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_interrupt(tmp_path, fake_docker, monkeypatch, signum):
    monkeypatch.setenv("FAKE_MODE", "hang")
    work = tmp_path / "work"
    previous_int = signal.signal(signal.SIGINT, signal.default_int_handler)
    previous_term = signal.getsignal(signal.SIGTERM)
    start = time.monotonic()
    try:
        thread = _signal_when_running(fake_docker, signum)
        with pytest.raises(KeyboardInterrupt):
            docker.run_container(work, _cmd(work), NAME, 30)
        thread.join(timeout=10)
        assert signal.getsignal(signal.SIGTERM) == previous_term
        assert signal.getsignal(signal.SIGINT) == signal.default_int_handler
    finally:
        signal.signal(signal.SIGINT, previous_int)
    assert time.monotonic() - start < 8
    assert not (fake_docker / NAME).exists()
    _assert_stopped(fake_docker, work)


@pytest.mark.parametrize("signum", [signal.SIGHUP, signal.SIGINT])
def test_ignored_signal_stays_ignored(tmp_path, fake_docker, monkeypatch, capsys, signum):
    monkeypatch.setenv("FAKE_MODE", "hang")
    work = tmp_path / "work"
    signal.signal(signum, signal.SIG_IGN)
    thread = _signal_when_running(fake_docker, signum)
    assert docker.run_container(work, _cmd(work), NAME, 2).timed_out
    thread.join(timeout=10)
    assert signal.getsignal(signum) == signal.SIG_IGN
    assert f"stopping container {NAME} ..." in capsys.readouterr().err


def test_unconfirmed_removal_is_reported(tmp_path, fake_docker, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_MODE", "stuck")
    monkeypatch.setattr(docker, "CLIENT_WAIT", 0.2)
    work = tmp_path / "work"
    assert docker.run_container(work, _cmd(work), NAME, 1).timed_out
    assert _calls(fake_docker).count(f"rm -f {NAME}") == 4
    assert f"docker rm -f {NAME}" in capsys.readouterr().err


@pytest.mark.parametrize("when", ["before Popen", "after Popen", "during cleanup"])
@pytest.mark.parametrize("signum", docker.STOP_SIGNALS)
def test_signal_around_startup_and_cleanup(tmp_path, fake_docker, monkeypatch, signum, when):
    monkeypatch.setenv("FAKE_MODE", "hang")
    monkeypatch.setattr(docker, "CLIENT_WAIT", 1)
    real_popen, real_stop = subprocess.Popen, docker.stop_container
    clients = []

    def send():
        os.kill(os.getpid(), signum)
        os.kill(os.getpid(), signum)

    def popen(cmd, *args, **kwargs):
        is_run = cmd[:2] == ["docker", "run"]
        if is_run and when == "before Popen":
            send()
        proc = real_popen(cmd, *args, **kwargs)
        if is_run:
            clients.append(proc)
            if when == "after Popen":
                send()
        return proc

    def stop(name, proc):
        send()
        return real_stop(name, proc)

    monkeypatch.setattr(subprocess, "Popen", popen)
    if when == "during cleanup":
        monkeypatch.setattr(docker, "stop_container", stop)
    work = tmp_path / "work"
    previous = {s: signal.getsignal(s) for s in docker.STOP_SIGNALS}
    with pytest.raises(KeyboardInterrupt):
        docker.run_container(work, _cmd(work), NAME, 1 if when == "during cleanup" else 30)
    assert {s: signal.getsignal(s) for s in docker.STOP_SIGNALS} == previous
    assert clients[0].poll() is not None
    assert not (fake_docker / NAME).exists()
    _assert_stopped(fake_docker, work)


def test_killed_client_leaves_no_container(tmp_path, fake_docker, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_MODE", "orphan")
    work = tmp_path / "work"
    assert docker.run_container(work, _cmd(work), NAME, 20).status == -signal.SIGKILL
    assert f"rm -f {NAME}" in _calls(fake_docker)
    assert not (fake_docker / NAME).exists()
    assert capsys.readouterr().err == ""


def test_killed_client_unremovable_container_is_reported(tmp_path, fake_docker, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_MODE", "orphan-stuck")
    work = tmp_path / "work"
    docker.run_container(work, _cmd(work), NAME, 20)
    assert f"docker rm -f {NAME}" in capsys.readouterr().err


def _design(tmp_path):
    config = tmp_path / "home" / "nangate45" / "chip" / "config.mk"
    config.parent.mkdir(parents=True)
    config.write_text("")
    return config


def test_command_without_user_design(tmp_path):
    cmd = docker.docker_command(tmp_path, "p", "d", {"A": "1"}, "img", 1, 2)
    assert cmd[-6:] == ["-v", f"{tmp_path}:/work", "img", "bash", "-c",
                        "cd /OpenROAD-flow-scripts/flow && make DESIGN_CONFIG=./designs/p/d/config.mk A=1"]
    assert "--mount" not in cmd


@pytest.mark.parametrize("with_make_dir", [False, True])
def test_command_with_user_design(tmp_path, with_make_dir):
    config = _design(tmp_path)
    make_dir = config.parent if with_make_dir else None
    user = docker.user_design(config, "nangate45", None, [], make_dir)
    home = tmp_path.resolve() / "home"
    assert (user.home, user.mounts) == (home, (home,))
    cmd = docker.docker_command(tmp_path, "nangate45", "chip", {"FLOW_VARIANT": "base"}, "img", 1, 1, user=user)
    at = cmd.index("-v") + 2
    assert cmd[at:at + 4] == [
        "--mount", f"type=bind,source={home},target=/OpenROAD-flow-scripts/flow/designs,readonly",
        "--mount", f"type=bind,source={home},target={home},readonly"]
    cwd = user.config.parent if with_make_dir else "/OpenROAD-flow-scripts/flow"
    file = "--file=/OpenROAD-flow-scripts/flow/Makefile " if with_make_dir else ""
    assert cmd[-1] == (f"cd {cwd} && make {file}DESIGN_CONFIG={user.config} "
                       "FLOW_HOME=/OpenROAD-flow-scripts/flow/ WORK_HOME=/work FLOW_VARIANT=base")


def test_user_design_without_standard_layout(tmp_path):
    config = _design(tmp_path)
    user = docker.user_design(config, "sky130hd", None, [tmp_path / "home"], None)
    assert user.home == config.parent.resolve()
    assert user.mounts == (tmp_path.resolve() / "home",)


@pytest.mark.parametrize("directory", [
    "/", "/tmp", "/home/someone", "/usr/share/doc", "/etc/ssl", "/var/tmp", "/proc/self",
    "/OpenROAD-flow-scripts/flow", "/work/x",
])
def test_refused_mount_dir(tmp_path, monkeypatch, directory):
    monkeypatch.setattr(docker.Path, "is_dir", lambda self: True)
    with pytest.raises(ValueError):
        docker.user_design(_design(tmp_path), "nangate45", None, [docker.Path(directory)], None)


@pytest.mark.parametrize("directory", ["/dev/x/y", "/run/x", "/boot/x", "/root/x"])
def test_refused_system_dir(tmp_path, monkeypatch, directory):
    monkeypatch.setattr(docker.Path, "is_dir", lambda self: True)
    with pytest.raises(ValueError, match="system directory"):
        docker.user_design(_design(tmp_path), "nangate45", None, [docker.Path(directory)], None)


def test_refused_submount(tmp_path, monkeypatch):
    monkeypatch.setattr(docker, "_mounted_beneath", lambda path, info: path / "sub")
    with pytest.raises(ValueError, match="mounted beneath"):
        docker.user_design(_design(tmp_path), "nangate45", None, [], None)


def test_refused_characters_below_mounts(tmp_path):
    config = _design(tmp_path)
    spaced = config.with_name("my config.mk")
    spaced.write_text("")
    (config.parent / "a b").mkdir()
    for path, make_dir in ((spaced, None), (config, config.parent / "a b")):
        with pytest.raises(ValueError, match="copy or rename"):
            docker.user_design(path, "nangate45", None, [], make_dir)


def test_refused_user_design_paths(tmp_path, monkeypatch):
    config = _design(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "me" / "here"))
    (tmp_path / "me" / "here").mkdir(parents=True)
    (tmp_path / "a b").mkdir()
    link = tmp_path / "link.mk"
    link.symlink_to(config)
    for arguments, match in [
        ((config, None, [tmp_path / "me"], None), "too broad"),
        ((config, None, [tmp_path / "me" / "here"], None), "too broad"),
        ((config, None, [tmp_path / "a b"], None), "copy or rename"),
        ((config, None, [tmp_path / "absent"], None), "not a directory"),
        ((config, tmp_path, [], None), "too broad"),
        ((config, None, [], tmp_path / "me"), "inside a mounted directory"),
        ((link, None, [], None), "symlink"),
        ((config.parent, None, [], None), "not a regular file"),
    ]:
        path, home, mounts, make_dir = arguments
        with pytest.raises(ValueError, match=match):
            docker.user_design(path, "nangate45", home, mounts, make_dir)


def test_refused_inferred_home_suggests_flag(tmp_path, monkeypatch):
    config = _design(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    with pytest.raises(ValueError, match="set --design-home"):
        docker.user_design(config, "nangate45", None, [], None)


def test_mounted_beneath():
    info = "36 25 0:32 / /a/b\\040c rw - tmpfs tmpfs rw\n37 25 0:33 / /a rw - tmpfs tmpfs rw\n"
    assert docker._mounted_beneath(docker.Path("/a"), info) == docker.Path("/a/b c")
    assert docker._mounted_beneath(docker.Path("/a/b c"), info) is None


@pytest.mark.parametrize("work", ["design", "design/new", "."])
def test_work_dir_overlaps_design(tmp_path, work):
    (tmp_path / "design").mkdir()
    with pytest.raises(ValueError, match="overlaps design directory"):
        docker.check_work_dir(tmp_path / work, [], (tmp_path.resolve() / "design",))


def test_image_id(fake_docker, monkeypatch):
    assert docker.image_id("img") == "sha256:fake"
    monkeypatch.setenv("FAKE_MODE", "noimage")
    assert docker.image_id("img") is None


def test_work_dir_accepted(tmp_path):
    (tmp_path / "empty").mkdir()
    for name in ("new", "empty"):
        assert docker.check_work_dir(tmp_path / name, [tmp_path / "flow"]) == tmp_path.resolve() / name
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("case", ["symlink", "file", "non-empty", "colon", "equals", "contains", "inside"])
def test_work_dir_refused(tmp_path, case):
    flow = tmp_path / "outer" / "flow"
    flow.mkdir(parents=True)
    work = tmp_path / "work"
    if case == "symlink":
        (tmp_path / "target").mkdir()
        work.symlink_to(tmp_path / "target")
    elif case == "file":
        work.write_text("x")
    elif case == "non-empty":
        work.mkdir()
        (work / "x").write_text("x")
    elif case == "colon":
        work = tmp_path / "a:b"
    else:
        work = {"equals": flow, "contains": flow.parent, "inside": flow / "sub"}[case]
    with pytest.raises(ValueError):
        docker.check_work_dir(work, [flow])


def test_read_only_files_are_mounted_after_the_work_dir_and_before_the_image(tmp_path):
    args = (tmp_path, "nangate45", "gcd", {}, "image", 1, 2)
    plain = docker.docker_command(*args)
    cmd = docker.docker_command(*args, readonly=((tmp_path / "a.sdc", "/x/a.sdc"),))
    at = cmd.index("image")
    assert cmd[at - 2:at] == ["-v", f"{tmp_path / 'a.sdc'}:/x/a.sdc:ro"]
    assert cmd[:at - 2] + cmd[at:] == plain
