"""Following a run as its files appear, with an injected clock."""

import os
import shutil
from pathlib import Path

import pytest

from flow_orchestrator import cli, watch
from flow_orchestrator.ingest import ingest, run_dirs
from flow_orchestrator.model import run_order

FIXTURES = Path(__file__).parent / "fixtures"
P = "nangate45"
T0 = 1_700_000_000.0


class Clock:
    """sleep advances time and does the next scripted file action."""

    def __init__(self, actions=()):
        self.t = T0
        self.actions = list(actions)
        self.lines = []
        self.polls = 0

    def sleep(self, seconds):
        self.polls += 1
        assert self.polls < 2000
        self.t += seconds
        if self.actions:
            self.actions.pop(0)()

    def now(self):
        return self.t

    def watch(self, flow, design, idle=900, exit_on_likely=False):
        logs, reports = run_dirs(flow, P, design, "base")
        return watch.watch(P, design, "base", logs, reports, idle, exit_on_likely,
                           sleep=self.sleep, monotonic=self.now, wall=self.now, out=self.lines.append)

    def starting(self, prefix):
        return [x for x in self.lines if x.startswith(prefix)]


def _fixture(name):
    return FIXTURES / f"nangate45_{name}"


def _files(flow):
    return sorted(p for top in ("logs", "results", "reports") for p in (flow / top).rglob("*") if p.is_file())


def _write(path, data, mtime):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (mtime, mtime))


def _replay(source, flow, design):
    """One action per step, in run order, writing that step's files, then a quiet poll."""
    logs = run_dirs(source, P, design, "base")[0]
    run = ingest(P, design, "base", logs, logs)
    clock = Clock()

    def action(stage):
        def do():
            for p in (stage.metrics_json, stage.log):
                if p:
                    _write(flow / p.relative_to(source), p.read_bytes(), clock.t)
        return do

    clock.actions = [a for s in sorted(run.stages, key=run_order) for a in (action(s), lambda: None)]
    for p in _files(source):
        if not p.is_relative_to(source / "logs"):
            _write(flow / p.relative_to(source), p.read_bytes(), T0)
    run_dirs(flow, P, design, "base")[0].mkdir(parents=True)
    return clock


def _copy(source, flow, mtime=T0):
    for p in _files(source):
        _write(flow / p.relative_to(source), p.read_bytes(), mtime)


def _stored(source, flow, design, mtime=T0):
    """A finished copy whose log mtimes follow run order."""
    _copy(source, flow, mtime)
    logs = run_dirs(flow, P, design, "base")[0]
    for i, stage in enumerate(sorted(ingest(P, design, "base", logs, logs).stages, key=run_order)):
        for p in (stage.metrics_json, stage.log):
            if p:
                os.utime(p, (mtime + i * 0.01, mtime + i * 0.01))


def _layout(flow, design, mtime=T0 + 10_000, data=b"gds"):
    _write(flow / "results" / P / design / "base" / "6_final.gds", data, mtime)


def _sdc(flow, design, name="4_cts.sdc", text=None):
    results = flow / "results" / P / design / "base"
    text = (results / "6_final.sdc").read_text() if text is None else text
    _write(results / name, text.encode(), T0)


def test_util_75_fails_at_cts(tmp_path):
    clock = _replay(_fixture("gcd_util_75"), tmp_path, "gcd")
    assert clock.watch(tmp_path, "gcd") == 1
    assert clock.lines[0].startswith("WATCHING ")
    assert clock.lines[1].startswith("WAITING for ")
    assert "FAILED at 4_1_cts: 1 error message(s) logged" in clock.lines
    assert any("[ERROR DPL-0038]" in x for x in clock.lines)
    assert clock.lines[-1] == "The run was not stopped by this tool."


def test_ibex_base_ends_as_diagnose(tmp_path, capsys):
    source = _fixture("ibex_base")
    clock = _replay(source, tmp_path, "ibex")
    _layout(tmp_path, "ibex")
    rc = clock.watch(tmp_path, "ibex")
    assert rc == cli.main(["diagnose", "--flow-dir", str(tmp_path), "--platform", P, "--design", "ibex"]) == 0
    assert not clock.starting("LIKELY") and not clock.starting("FAILED")
    assert clock.lines[-1] in capsys.readouterr().out
    assert clock.starting("5_2_route")[0].endswith("DRC 0, antenna 0")


def test_layout_copied_after_the_merge_log_is_ok(tmp_path):
    clock = _replay(_fixture("ibex_base"), tmp_path, "ibex")
    _write(tmp_path / "results" / P / "ibex" / "base" / "6_final.odb", b"odb", T0)
    clock.actions += [lambda: None] * 3 + [lambda: _layout(tmp_path, "ibex", mtime=clock.t)]
    assert clock.watch(tmp_path, "ibex") == 0
    assert not clock.starting("NOT ") and clock.lines[-1].startswith("OK: ")


@pytest.mark.parametrize("copied, code", [(True, 0), (False, 3)])
def test_partly_copied_layout(tmp_path, copied, code):
    clock = _replay(_fixture("ibex_base"), tmp_path, "ibex")
    _write(tmp_path / "results" / P / "ibex" / "base" / "6_1_merged.gds", b"gds", T0 + 10_000)
    _layout(tmp_path, "ibex", data=b"g")
    if copied:
        clock.actions += [lambda: None] * 3 + [lambda: _layout(tmp_path, "ibex")]
    assert clock.watch(tmp_path, "ibex") == code
    assert clock.lines[-1].startswith("OK: " if copied else "NOT CONFIRMED: 6_1_merge")
    assert bool(clock.starting("NOT ")) != copied


@pytest.mark.parametrize("flag, code", [(True, 4), (False, 1)])
def test_ibex_tight_warns_at_cts(tmp_path, flag, code):
    clock = _replay(_fixture("ibex_tight_clock"), tmp_path, "ibex")
    _sdc(tmp_path, "ibex")
    seen = []

    class Lines(list):
        def append(self, line):
            if line.startswith("LIKELY"):
                seen.append(list((tmp_path / "logs").rglob("5_2_route*")))
            super().append(line)

    clock.lines = Lines()
    assert clock.watch(tmp_path, "ibex", exit_on_likely=flag) == code
    assert seen == [[]]
    (line,) = clock.starting("LIKELY TO FAIL")
    assert line == ("LIKELY TO FAIL: setup misses by 72% of the 1.2 clock period at 4_1_cts. "
                    "The largest later gain seen in stored runs was about 12%.")


def _likely(flow):
    logs, reports = run_dirs(flow, P, "ibex", "base")
    run = watch.current(ingest(P, "ibex", "base", logs, reports))
    run.stages = [s for s in run.stages if run_order(s) <= (4, 1, "4_1_cts")]
    return watch.likely(run)


def test_no_likely_without_period_or_repair(tmp_path):
    _stored(_fixture("ibex_tight_clock"), tmp_path, "ibex")
    assert _likely(tmp_path) is None
    _sdc(tmp_path, "ibex")
    assert _likely(tmp_path)[0] == "4_1_cts"
    clocks = "create_clock -name a -period 1.2 [get_ports a]\ncreate_clock -name b -period 1.2 [get_ports b]\n"
    _sdc(tmp_path, "ibex", text=clocks)
    assert _likely(tmp_path) is None
    _sdc(tmp_path, "ibex")
    log = run_dirs(tmp_path, P, "ibex", "base")[0] / "4_1_cts.log"
    lines = log.read_text().splitlines(True)
    _write(log, "".join(x for x in lines if not x.startswith("repair_timing")).encode(), log.stat().st_mtime)
    assert _likely(tmp_path) is None


def test_drc_fails_at_route(tmp_path):
    clock = _replay(_fixture("gcd_drc"), tmp_path, "gcd")
    assert clock.watch(tmp_path, "gcd") == 1
    assert clock.starting("FAILED at 5_2_route: detailed routing at 5_2_route left 9")
    assert not list((tmp_path / "logs").rglob("6_report*"))


def test_hold_waits_for_report(tmp_path):
    clock = _replay(_fixture("gcd_hold"), tmp_path, "gcd")
    seen = []

    class Lines(list):
        def append(self, line):
            if line.startswith(("FAILED", "LIKELY")):
                seen.append(bool(list((tmp_path / "logs").rglob("6_report.log"))))
            super().append(line)

    clock.lines = Lines()
    assert clock.watch(tmp_path, "gcd") == 1
    assert seen == [True]
    assert clock.starting("FAILED at 4_1_cts: hold worst slack")


def test_leftover_error_is_not_reported(tmp_path):
    logs = run_dirs(tmp_path, P, "gcd", "base")[0]
    _write(logs / "3_1_place_gp_skip_io.log", b"[ERROR GPL-0001] old\n", T0 - 20)
    _write(logs / "2_1_floorplan.log", b"started\n", T0)
    clock = Clock()
    assert clock.watch(tmp_path, "gcd", idle=20) == 3
    assert not clock.starting("FAILED") and not clock.starting("ALREADY")


def _then_replay(clock, source, flow, new, design):
    """Make the clock's actions a new run of source, written over the files already in flow."""
    replay = _replay(source, new, design)

    def step(action):
        def do():
            replay.t = clock.t
            action()
            for p in _files(new):
                if p.stat().st_mtime == clock.t:
                    _write(flow / p.relative_to(new), p.read_bytes(), clock.t)

        return do

    clock.actions += [step(a) for a in replay.actions]


def test_old_failed_run_then_new_run(tmp_path):
    source, flow = _fixture("gcd_util_75"), tmp_path / "flow"
    _stored(source, flow, "gcd", T0 - 1000)
    clock = Clock([lambda: None] * 3)
    _then_replay(clock, source, flow, tmp_path / "new", "gcd")
    assert clock.watch(flow, "gcd") == 1
    assert clock.lines[1].startswith("NOTE: no output for 1000 s; not judging these files")
    assert clock.lines[2].startswith("ALREADY DONE: 1 steps, up to 1_1_yosys_canonicalize")
    assert len(clock.starting("FAILED at 4_1_cts")) == 1


@pytest.mark.parametrize("pattern", ["1_*", "[56]_*"])
def test_old_passing_run_with_files_deleted_is_not_judged(tmp_path, pattern):
    _stored(_fixture("ibex_base"), tmp_path, "ibex", T0 - 1000)
    _layout(tmp_path, "ibex", T0 - 900)
    logs = run_dirs(tmp_path, P, "ibex", "base")[0]
    clock = Clock([lambda: [p.unlink() for p in logs.glob(pattern)]])
    assert clock.watch(tmp_path, "ibex", idle=60) == 3
    assert clock.lines[1].startswith("NOTE: ")
    assert clock.lines[2:] == ["NO NEW OUTPUT for 60 s: nothing new was written"]


def test_old_likely_run_then_new_run(tmp_path):
    source, flow = _fixture("ibex_tight_clock"), tmp_path / "flow"
    _stored(source, flow, "ibex", T0 - 1000)
    _sdc(flow, "ibex")
    for p in run_dirs(flow, P, "ibex", "base")[0].glob("[56]_*"):
        p.unlink()
    clock = Clock([lambda: None] * 3)
    _then_replay(clock, source, flow, tmp_path / "new", "ibex")
    assert clock.watch(flow, "ibex", exit_on_likely=True) == 4
    assert clock.lines[2].startswith("ALREADY DONE: 1 steps, up to 1_1_yosys_canonicalize")
    assert clock.starting("4_1_cts")
    assert clock.lines[-1].startswith("LIKELY TO FAIL")


def test_quiet_live_run_that_failed_routing_is_reported_once_it_writes(tmp_path):
    source = _fixture("gcd_drc")
    _stored(source, tmp_path, "gcd", T0 - 1000)
    logs = run_dirs(tmp_path, P, "gcd", "base")[0]
    running = logs / "5_3_fillcell.tmp.log"
    (logs / "5_3_fillcell.log").unlink(missing_ok=True)
    (logs / "5_3_fillcell.json").unlink(missing_ok=True)
    _write(running, b"running\n", T0 - 500)
    clock = Clock([lambda: None, lambda: _write(running, b"running\nstill\n", clock.t)])
    assert clock.watch(tmp_path, "gcd") == 1
    assert clock.lines[1].startswith("NOTE: ")
    assert clock.starting("FAILED at 5_2_route: detailed routing")


def test_second_run_warns_again(tmp_path):
    source, flow = _fixture("ibex_tight_clock"), tmp_path / "flow"
    clock = _replay(source, flow, "ibex")
    _sdc(flow, "ibex")
    logs = run_dirs(source, P, "ibex", "base")[0]
    stages = sorted(ingest(P, "ibex", "base", logs, logs).stages, key=run_order)
    upto = [stage.id for stage in stages].index("4_1_cts")
    clock.actions = clock.actions[:2 * upto + 2] + [lambda: None]
    _then_replay(clock, source, flow, tmp_path / "new", "ibex")
    assert clock.watch(flow, "ibex") == 1
    assert len(clock.starting("LIKELY TO FAIL")) == 2


@pytest.mark.parametrize("data, mtime", [(None, None), (b"", T0 + 10_000), (b"gds", T0 - 100)])
def test_no_ok_without_merged_layout(tmp_path, data, mtime):
    clock = _replay(_fixture("ibex_base"), tmp_path, "ibex")
    if data is not None:
        _layout(tmp_path, "ibex", mtime, data)
    assert clock.watch(tmp_path, "ibex") == 3
    assert clock.lines[-1].startswith("NOT CONFIRMED: 6_1_merge")
    assert not clock.starting("OK")


def test_no_ok_without_merged_layout_on_short_idle_timeout(tmp_path):
    _stored(_fixture("ibex_base"), tmp_path, "ibex")
    clock = Clock()
    assert clock.watch(tmp_path, "ibex", idle=5) == 3
    assert clock.lines[-1].startswith("NOT CONFIRMED: ")


def test_error_line_completed_between_polls(tmp_path):
    log = run_dirs(tmp_path, P, "gcd", "base")[0] / "2_1_floorplan.log"
    clock = Clock()
    _write(log, b"[ERROR IFP-0024] No unit", T0)
    clock.actions = [lambda: _write(log, b"[ERROR IFP-0024] No units in the library.\n", clock.t)]
    assert clock.watch(tmp_path, "gcd") == 1
    assert any("No units in the library." in x for x in clock.lines)


def test_partial_json_and_rename_during_ingest(tmp_path, monkeypatch):
    logs = run_dirs(tmp_path, P, "gcd", "base")[0]
    _write(logs / "2_1_floorplan.tmp.log", b"running\n", T0)
    _write(logs / "1_synth.json", b'{"a": ', T0)
    real, calls = watch.ingest, []

    def ingest_once_renamed(*args):
        calls.append(args)
        if len(calls) == 1:
            (logs / "2_1_floorplan.tmp.log").rename(logs / "2_1_floorplan.log")
            raise FileNotFoundError(str(logs / "2_1_floorplan.tmp.log"))
        return real(*args)

    monkeypatch.setattr(watch, "ingest", ingest_once_renamed)
    clock = Clock()
    assert clock.watch(tmp_path, "gcd", idle=20) == 3
    assert len(calls) > 1
    assert clock.starting("NO NEW OUTPUT for 20 s")


def test_only_tmp_log(tmp_path):
    _write(run_dirs(tmp_path, P, "gcd", "base")[0] / "2_1_floorplan.tmp.log", b"running\n", T0)
    clock = Clock()
    assert clock.watch(tmp_path, "gcd", idle=30) == 3
    assert clock.t == T0 + 30
    assert clock.lines[-3] == "NO NEW OUTPUT for 30 s"
    assert clock.lines[-2].startswith("INCOMPLETE: 2_1_floorplan")


def test_step_that_did_not_succeed(tmp_path):
    logs = run_dirs(tmp_path, P, "gcd", "base")[0]
    footer = b"Elapsed time: 0:01\n"
    _write(logs / "2_1_floorplan.log", footer + b"Log Ext Elapsed/s Peak Memory/MB\n", T0)
    _write(logs / "2_2_floorplan_macro.log", footer, T0)
    clock = Clock()
    assert clock.watch(tmp_path, "gcd") == 3
    assert clock.t == T0 + watch.SETTLE_SECONDS
    assert clock.starting("INCOMPLETE: 2_2_floorplan_macro did not succeed")


def test_log_dir_appears_late(tmp_path):
    clock = _replay(_fixture("gcd_util_75"), tmp_path, "gcd")
    logs = run_dirs(tmp_path, P, "gcd", "base")[0]
    logs.rmdir()
    first = clock.actions[0]
    clock.actions[0] = lambda: (logs.mkdir(), first())
    clock.actions[:0] = [lambda: None] * 3
    assert clock.watch(tmp_path, "gcd") == 1
    assert len(clock.starting("WAITING for ")) == 1


def test_log_dir_never_appears(tmp_path):
    clock = Clock()
    assert clock.watch(tmp_path, "gcd", idle=60) == 3
    assert clock.lines[1:] == [f"WAITING for {run_dirs(tmp_path, P, 'gcd', 'base')[0]}", "NO NEW OUTPUT for 60 s"]


def _main(flow):
    return cli.main(["watch", "--flow-dir", str(flow), "--platform", P, "--design", "gcd"])


def test_ctrl_c(tmp_path, monkeypatch):
    def interrupt(_):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.time, "sleep", interrupt)
    assert _main(tmp_path) == 130


def test_missing_flow_dir(tmp_path):
    assert _main(tmp_path / "none") == 2


def test_unreadable_logs(tmp_path):
    logs = run_dirs(tmp_path, P, "gcd", "base")[0]
    _write(logs, b"not a directory", T0)
    assert _main(tmp_path) == 2
