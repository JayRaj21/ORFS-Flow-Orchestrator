"""Say why setup or hold timing misses, from the run's own metrics and worst paths.

Only numbers the flow recorded are printed, plus sums and ratios of them. A
missing metric drops its line, and a path is shown only when its slack agrees
with the stage's worst-slack metric. Reasoned lines are marked inferred.
"""

from __future__ import annotations

from dataclasses import dataclass

from .diagnosis import Diagnosis, format_hold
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


def worst_hold_path(run: Run, stage: str) -> SetupPath | None:
    path = _lowest(run, stage, "min")
    ws = run.metric(stage, "timing__hold__ws")
    if path is None or ws is None or abs(path.slack - ws) > _WS_TOLERANCE or path.slack > 0:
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


def _launch_terms(d: PathDetail, between: float) -> tuple[list[str], float]:
    terms = [f"clock edge {d.launch_edge:.2f}"] if d.launch_edge else []
    terms.append(f"clock to startpoint {d.launch_clock:.2f}")
    if d.input_delay:
        terms.append(f"input external delay {d.input_delay:.2f}{_share(d.input_delay, between)}")
    if d.input_port_delay:
        terms.append(f"input port delay {d.input_port_delay:.2f}")
    terms.append(f"clock-to-output {d.clk_to_output:.2f}")
    rest = (d.arrival - d.launch_edge - d.launch_clock - d.input_delay - d.input_port_delay
            - d.clk_to_output)
    return terms, round(rest, 2) + 0.0


def _through_term(d: PathDetail, rest: float) -> str:
    return f"{rest:.2f} through {len(d.cells)} cells and their wires"


def _arrival_line(d: PathDetail, between: float) -> str:
    terms, rest = _launch_terms(d, between)
    terms.append(_through_term(d, rest))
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
    section, reg_section = (("min", "min_reg_to_reg") if p.section.startswith("min")
                            else ("max", "reg_to_reg"))
    reg = _lowest(run, p.stage, reg_section)
    if reg is not None and _path_type(p) != "register to register":
        out.append(f"  worst register-to-register path: slack {reg.slack:.2f} ({reg.source.name}:{reg.line})")
    others: dict[str, float] = {}
    for q in run.paths:
        if q.stage == p.stage and q.section == section and q.group != p.group:
            others[q.group] = min(q.slack, others.get(q.group, q.slack))
    if others:
        out.append("  worst slack in other path groups: "
                   + ", ".join(f"{group} {slack:.2f}" for group, slack in others.items()))
    return out


def io_lines(p: SetupPath) -> list[str]:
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
    return out + _cell_lines(d) + _other_lines(run, p) + io_lines(p)


def hold_start_lines(run: Run) -> list[str]:
    ws = _measured(run, "timing__hold__ws")
    if len(ws) < 2 or not all(v < 0 for _, v in ws):
        return []
    (first, first_v), (final, final_v) = ws[0], ws[-1]
    best, best_v = max(ws, key=lambda x: x[1])
    return [f"HOLD FAILS FROM THE START: hold slack is negative at all {len(ws)} stages that measured it",
            f"  hold WS: {format_hold(first_v)} at {first}, {format_hold(final_v)} at {final} "
            f"(best: {format_hold(best_v)} at {best})"]


def _hold_arrival_line(d: PathDetail) -> str:
    terms, rest = _launch_terms(d, 0.0)
    measured = bool(d.cells) and rest >= 0
    if measured:
        terms.append(_through_term(d, rest))
    line = f"  arrival {d.arrival:.2f} = " + " + ".join(terms)
    total = d.arrival - rest
    if measured or abs(rest) < 0.005:
        return line
    return f"{line} (these rounded terms add up to {round(total, 2) + 0.0:.2f})"


def _hold_required_lines(d: PathDetail) -> list[str]:
    line = _required_line(d, 0.0)
    total = d.capture_edge + d.capture_clock + sum(v for _, v in d.adjustments)
    off = abs(d.required - total)
    if off < 0.005:
        return [line]
    # each term and the total are rounded to 0.01, so each can be off by 0.005
    if off <= 0.005 * (len(d.adjustments) + 2) + 1e-9:
        return [f"{line} (these rounded terms add up to {round(total, 2) + 0.0:.2f})"]
    return []


def _uncertainty_lines(p: SetupPath) -> list[str]:
    uncertainty = sum(v for label, v in p.detail.adjustments if label == "clock uncertainty")
    if uncertainty <= 0:
        return []
    without = p.slack + uncertainty
    if without < -_IO_MARGIN:
        return [f"  (inferred) The clock uncertainty alone does not explain the miss: without the "
                f"{uncertainty:.2f} this path would still miss hold by {-without:.2f}"]
    if without > _IO_MARGIN:
        return [f"  (inferred) Without the {uncertainty:.2f} clock uncertainty this path would meet hold "
                f"by {without:.2f}"]
    return []


def _amount(p: SetupPath) -> str:
    amount = f"{abs(p.slack):.2f}"
    return "less than 0.01" if amount == "0.00" else amount


def hold_path_lines(run: Run, p: SetupPath) -> list[str]:
    d = p.detail
    head = f"WORST HOLD PATH AT {p.stage} ({p.source.name}:{p.line}): "
    kind = _path_type(p)
    if kind:
        head += f"{kind}, "
    head += f"data arrives {_amount(p)} too early"
    out = [head, f"  from {p.startpoint} ({p.start_desc})", f"  to {p.endpoint} ({p.end_desc})"]
    if d is None:
        return out + _other_lines(run, p)
    out += [_hold_arrival_line(d), *_hold_required_lines(d)]
    if kind == "register to register":
        out.append(f"  clock skew {round(d.capture_clock - d.launch_clock, 2) + 0.0:.2f} = clock to endpoint "
                   f"{d.capture_clock:.2f} - clock to startpoint {d.launch_clock:.2f}")
    return out + _cell_lines(d) + _other_lines(run, p) + _uncertainty_lines(p)


def hold_explain_lines(run: Run, dx: Diagnosis) -> list[str]:
    if dx.hold is None:
        return []
    out = hold_start_lines(run)
    path = worst_hold_path(run, _measured(run, "timing__hold__ws")[-1][0])
    if path is not None:
        out += hold_path_lines(run, path)
    return out


def _setup_explain_lines(run: Run, dx: Diagnosis) -> list[str]:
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


def explain_lines(run: Run, dx: Diagnosis) -> list[str]:
    return _setup_explain_lines(run, dx) + hold_explain_lines(run, dx)


def _brief_end(desc: str, port: str) -> str:
    kind = _end_kind(desc, port)
    if kind is None:
        return desc
    return kind if kind == "register" else f"{kind} port"


def _brief_path(p: SetupPath, what: str, miss: str) -> list[str]:
    out = [f"WORST {what} PATH at {p.stage} ({p.source.name}:{p.line}): {miss}",
           f"  from {p.startpoint} ({_brief_end(p.start_desc, 'input port')})",
           f"  to {p.endpoint} ({_brief_end(p.end_desc, 'output port')})"]
    if d := p.detail:
        line = f"  arrives {d.arrival:.2f}, required {d.required:.2f}"
        if d.cells:
            top = max(d.cells, key=lambda c: c.delay)
            line += f"; {len(d.cells)} cells, largest cell delay {top.delay:.2f}: {top.instance} ({top.cell})"
        out.append(line)
    return out


def brief_lines(run: Run, dx: Diagnosis) -> list[str]:
    out = []
    if dx.onset is not None and (p := worst_path(run, _measured(run, "timing__setup__ws")[-1][0])) is not None:
        between = p.detail.capture_edge - p.detail.launch_edge if p.detail else 0.0
        miss = f"misses by {_amount(p)}"
        if between > 0:
            percent = abs(p.slack) / between * 100
            share = "under 1%" if percent < 1 else f"{percent:.0f}%"
            miss += f" ({share} of the {between:.2f} between its clock edges)"
        out += _brief_path(p, "SETUP", miss) + (io_lines(p) if p.detail else [])
    if dx.hold is not None and (p := worst_hold_path(run, _measured(run, "timing__hold__ws")[-1][0])) is not None:
        out += _brief_path(p, "HOLD", f"data arrives {_amount(p)} too early")
        out += _uncertainty_lines(p) if p.detail else []
    return out
