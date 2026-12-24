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
