"""Say why setup timing misses, from the run's own metrics and worst paths.

Only numbers the flow recorded are printed, plus sums and ratios of them. A
missing metric drops its line, and a path is shown only when its slack agrees
with the stage's worst-slack metric. The one reasoned line is marked inferred.
"""

from __future__ import annotations

from dataclasses import dataclass

from .diagnosis import Diagnosis
from .model import PathDetail, Run, SetupPath

_WS_TOLERANCE = 0.006
_IO_MARGIN = 0.015


@dataclass(frozen=True)
class FromStart:
    """Setup slack over a run that was already failing at its first measurement."""
    ws: tuple[tuple[str, float], ...]  # (Stage.id, slack), every stage that measured it
    tns: tuple[float | None, float | None]  # at the first and the last of those stages
    counts: tuple[tuple[str, float], ...]  # (Stage.id, violating endpoints), where recorded


def _measured(run: Run, suffix: str) -> tuple[tuple[str, float], ...]:
    return tuple((s.id, v) for s in run.stages if (v := run.metric(s.id, suffix)) is not None)


def find_from_start(run: Run, dx: Diagnosis) -> FromStart | None:
    ws = _measured(run, "timing__setup__ws")
    if dx.onset is None or len(ws) < 2 or dx.onset != ws[0][0]:
        return None
    tns = tuple(run.metric(stage, "timing__setup__tns") for stage, _ in (ws[0], ws[-1]))
    return FromStart(ws, tns, _measured(run, "timing__drv__setup_violation_count"))


def from_start_lines(f: FromStart) -> list[str]:
    (first, first_v), (final, final_v) = f.ws[0], f.ws[-1]
    best, best_v = max(f.ws, key=lambda x: x[1])
    out = [f"FAILS FROM THE START: setup slack is negative at all {len(f.ws)} stages that measured it",
           f"  setup WS: {first_v:.3f} at {first}, {final_v:.3f} at {final} (best: {best_v:.3f} at {best})"]
    if None not in f.tns:
        out.append(f"  setup TNS: {f.tns[0]:.3f} at {first}, {f.tns[1]:.3f} at {final}")
    if f.counts:
        ends = dict((f.counts[0], f.counts[-1]))
        out.append("  violating endpoints: " + ", ".join(f"{v:.0f} at {stage}" for stage, v in ends.items()))
    count = dict(f.counts).get(final)
    if count and f.tns[1] is not None:
        out.append(f"  setup TNS divided by violating endpoint count at {final}: {f.tns[1] / count:.3f} "
                   f"(worst slack {final_v:.3f})")
    return out


def _lowest(run: Run, stage: str, section: str) -> SetupPath | None:
    return min((p for p in run.paths if p.stage == stage and p.section == section),
               key=lambda p: p.slack, default=None)


def worst_path(run: Run, stage: str) -> SetupPath | None:
    path = _lowest(run, stage, "max")
    ws = run.metric(stage, "timing__setup__ws")
    if path is None or ws is None or abs(path.slack - ws) > _WS_TOLERANCE:
        return None
    return path


def _end_kind(desc: str, port: str) -> str | None:
    if port in desc:
        return port.split()[0]
    return "register" if "flip-flop" in desc or "latch" in desc else None


def _path_type(p: SetupPath) -> str | None:
    start, end = _end_kind(p.start_desc, "input port"), _end_kind(p.end_desc, "output port")
    return f"{start} to {end}" if start and end else None


def _share(value: float, between: float) -> str:
    return f" ({abs(value) / between * 100:.0f}% of {between:.2f})" if between > 0 else ""


def _arrival_line(d: PathDetail, between: float) -> str:
    terms = [f"clock edge {d.launch_edge:.2f}"] if d.launch_edge else []
    terms.append(f"clock to startpoint {d.launch_clock:.2f}")
    if d.input_delay:
        terms.append(f"input external delay {d.input_delay:.2f}{_share(d.input_delay, between)}")
    if d.input_port_delay:
        terms.append(f"input port delay {d.input_port_delay:.2f}")
    terms.append(f"clock-to-output {d.clk_to_output:.2f}")
    rest = (d.arrival - d.launch_edge - d.launch_clock - d.input_delay - d.input_port_delay
            - d.clk_to_output)
    terms.append(f"{round(rest, 2) + 0.0:.2f} through {len(d.cells)} cells and their wires")
    return f"  arrival {d.arrival:.2f} = " + " + ".join(terms)


def _required_line(d: PathDetail, between: float) -> str:
    out = f"  required {d.required:.2f} = clock edge {d.capture_edge:.2f} + clock network {d.capture_clock:.2f}"
    for label, value in d.adjustments:
        if value:
            out += f" {'-' if value < 0 else '+'} {label} {abs(value):.2f}"
            if label == "output external delay":
                out += _share(value, between)
    return out


def _cell_lines(d: PathDetail) -> list[str]:
    if not d.cells:
        return []
    top = sorted(d.cells, key=lambda c: -c.delay)[:3]
    out = ["  largest cell delays: "
           + "; ".join(f"{c.instance} ({c.cell}) {c.delay:.2f}, fanout {c.fanout}" for c in top)]
    buffers = [c for c in d.cells if "buf" in c.cell.lower()]
    if buffers:
        out.append(f'  {len(buffers)} of the {len(d.cells)} cells have "buf" in their type name; '
                   f"together {sum(c.delay for c in buffers):.2f}")
    return out


def _other_lines(run: Run, p: SetupPath) -> list[str]:
    out = []
    reg = _lowest(run, p.stage, "reg_to_reg")
    if reg is not None and _path_type(p) != "register to register":
        out.append(f"  worst register-to-register path: slack {reg.slack:.2f} ({reg.source.name}:{reg.line})")
    others: dict[str, float] = {}
    for q in run.paths:
        if q.stage == p.stage and q.section == "max" and q.group != p.group:
            others[q.group] = min(q.slack, others.get(q.group, q.slack))
    if others:
        out.append("  worst slack in other path groups: "
                   + ", ".join(f"{group} {slack:.2f}" for group, slack in others.items()))
    return out


def _io_lines(p: SetupPath) -> list[str]:
    d = p.detail
    delay = d.input_delay - sum(v for label, v in d.adjustments if label == "output external delay")
    if delay <= 0:
        return []
    without = p.slack + delay
    if without < -_IO_MARGIN:
        return [f"  (inferred) The I/O delay alone does not explain the miss: without the {delay:.2f} "
                f"this path would still miss by {-without:.2f}"]
    if without > _IO_MARGIN:
        return [f"  (inferred) Without the {delay:.2f} I/O delay this path would meet timing by {without:.2f}"]
    return []


def path_lines(run: Run, p: SetupPath) -> list[str]:
    d = p.detail
    between = d.capture_edge - d.launch_edge if d else 0.0
    head = f"WORST SETUP PATH AT {p.stage} ({p.source.name}:{p.line}): "
    if kind := _path_type(p):
        head += f"{kind}, "
    head += f"misses by {abs(p.slack):.2f}"
    if between > 0:
        head += f", {abs(p.slack) / between * 100:.0f}% of the {between:.2f} between its clock edges"
    out = [head, f"  from {p.startpoint} ({p.start_desc})", f"  to {p.endpoint} ({p.end_desc})"]
    if d is None:
        return out + _other_lines(run, p)
    out += [_arrival_line(d, between), _required_line(d, between)]
    return out + _cell_lines(d) + _other_lines(run, p) + _io_lines(p)


def explain_lines(run: Run, dx: Diagnosis) -> list[str]:
    if dx.onset is None:
        return []
    ws = _measured(run, "timing__setup__ws")
    stages = [ws[-1][0]]
    out = []
    if (start := find_from_start(run, dx)) is not None:
        out = from_start_lines(start)
        stages.append(ws[0][0])
    for stage in stages:
        if (path := worst_path(run, stage)) is not None:
            out += path_lines(run, path)
    return out
