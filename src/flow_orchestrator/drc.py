"""Which nets and where: the final routing DRC violations, grouped into places, and antenna violations."""

from __future__ import annotations

from collections import Counter

from .diagnosis import ANTENNA_COUNT, ANTENNA_PINS, DRC_COUNT, ROUTE_STAGE, Diagnosis, routing_counts
from .ingest import ANTENNA_REPORT, DRC_REPORT
from .model import AntennaViolation, DrcViolation, Run

_KINDS = 3  # kind and layer pairs in a brief header
_GROUPS = 3
_NAMES = 4
_PLACES = 10
_GROUPING_LIMIT = 2000  # violations; finding places compares boxes pairwise


def _number(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".")


def _area(violations: tuple[DrcViolation, ...]) -> tuple[str, str]:
    x1, y1, x2, y2 = zip(*(v.box for v in violations))
    return (f"({_number(min(x1))}, {_number(min(y1))})", f"({_number(max(x2))}, {_number(max(y2))})")


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _name(source: str) -> str:
    kind, name = source.split(":", 1)
    if not name:
        return "an obstruction" if kind == "obstruction" else f"unnamed {kind}"
    if kind == "net":
        return name
    return f"instance {name}" if kind == "inst" else source


def _names(sources) -> str:
    names = list(dict.fromkeys(map(_name, sources)))
    if len(names) > _NAMES:
        names = [*names[:_NAMES], f"{len(names) - _NAMES} more"]
    return " and ".join(filter(None, (", ".join(names[:-1]), *names[-1:])))


def _touch(a: tuple, b: tuple) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _places(violations: tuple[DrcViolation, ...]) -> list[tuple[DrcViolation, ...]]:
    """Violations on one layer whose boxes touch, transitively; most violations first, then file order."""
    parent = list(range(len(violations)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(violations):
        for j in range(i):
            b = violations[j]
            if a.layer == b.layer and _touch(a.box, b.box):
                parent[root(i)] = root(j)
    places: dict[int, list[DrcViolation]] = {}
    for i, v in enumerate(violations):
        places.setdefault(root(i), []).append(v)
    return sorted(map(tuple, places.values()), key=len, reverse=True)


def _kinds(violations: tuple[DrcViolation, ...], shown: int | None) -> str:
    counts = Counter((v.rule, v.layer) for v in violations).most_common()
    out = [f"{n} {rule} on {layer}" for (rule, layer), n in counts[:shown]]
    if rest := len(counts) - len(out):
        out.append(f"and {rest} more {'kind' if rest == 1 else 'kinds'}")
    return ", ".join(out)


def _between(violations: tuple[DrcViolation, ...]) -> list[str]:
    groups: dict[frozenset, list[tuple[str, ...]]] = {}
    for v in violations:
        if v.sources:
            groups.setdefault(frozenset(v.sources), []).append(v.sources)
    ranked = sorted(groups.values(), key=len, reverse=True)
    out = [f"{_names(s for sources in g for s in sources)} ({len(g)})" for g in ranked[:_GROUPS]]
    if rest := len(ranked) - len(out):
        out.append(f"and {rest} more")
    return [f"  between: {', '.join(out)}"] if out else []


def _final(run: Run, dx: Diagnosis) -> tuple[int, tuple[DrcViolation, ...]] | None:
    """(count, violations) if detailed routing's own count and report are both there."""
    if dx.routing is None or run.drc is None:
        return None
    counted = routing_counts(run)[DRC_COUNT]
    if counted is None or counted[0] != ROUTE_STAGE or not counted[1]:
        return None
    return int(counted[1]), run.drc


def _block(run: Run, dx: Diagnosis, shown: int | None) -> tuple[list[str], list[tuple[DrcViolation, ...]]]:
    """The header lines, and the places they counted."""
    if (final := _final(run, dx)) is None:
        return [], []
    count, violations = final
    if len(violations) != count:
        return [f"  {DRC_REPORT} has {_plural(len(violations), 'violation')}, not the {count} counted,"
                " so no detail is given"], []
    places = _places(violations) if count <= _GROUPING_LIMIT else []
    start, end = _area(violations)
    where = f"from {start} to {end}"
    if places:
        what = "1 place" if len(places) == 1 else f"{len(places)} separate places"
        where = f"{what}, {where}"
    return [f"ROUTING DRC at {ROUTE_STAGE} ({DRC_REPORT}): {_kinds(violations, shown)}",
            f"  {where}", *_between(violations)], places


def _place_line(place: tuple[DrcViolation, ...]) -> str:
    start, end = _area(place)
    rules = ", ".join(f"{n} {rule}" for rule, n in Counter(v.rule for v in place).most_common())
    what = ", ".join(filter(None, (rules, _names(s for v in place for s in v.sources))))
    return f"  {place[0].layer} {start} - {end}: {what} ({place[0].source.name}:{place[0].line})"


def _antenna_counts(run: Run, dx: Diagnosis) -> tuple[int, int] | None:
    """(nets, pins) if detailed routing's own counts and report are all there."""
    if dx.routing is None or run.antennas is None:
        return None
    counted = routing_counts(run)[ANTENNA_COUNT]
    pins = run.metric(ROUTE_STAGE, ANTENNA_PINS)
    if counted is None or counted[0] != ROUTE_STAGE or not counted[1] or pins is None:
        return None
    return int(counted[1]), int(pins)


def _percent_over(v: AntennaViolation) -> str:
    return f"{(v.ratio / v.required - 1) * 100:.1f}% over"


def _antenna_kinds(violations: tuple[AntennaViolation, ...], shown: int | None) -> str:
    counts = Counter((v.kind, v.layer) for v in violations).most_common()
    out = [f"{n} {kind} on {layer}" for (kind, layer), n in counts[:shown]]
    if rest := len(counts) - len(out):
        out.append(f"and {rest} more {'kind' if rest == 1 else 'kinds'}")
    return ", ".join(out)


def _antenna_block(run: Run, dx: Diagnosis, shown: int | None) -> tuple[list[str], list[AntennaViolation]]:
    """The header lines, and the violations they counted, worst first."""
    if (counted := _antenna_counts(run, dx)) is None:
        return [], []
    nets, pins = counted
    violations = run.antennas
    found = {(v.net, v.pin) for v in violations}
    per_net = Counter(net for net, _ in found)
    if (len(per_net), len(found)) != counted:
        return [f"  {ANTENNA_REPORT} has {_plural(len(per_net), 'net')} and {_plural(len(found), 'pin')}"
                f" with violations, not the {nets} and {pins} counted, so no detail is given"], []
    ranked = sorted(violations, key=lambda v: v.ratio / v.required, reverse=True)
    worst = ranked[0]
    order = list(dict.fromkeys(v.net for v in ranked))
    names = [f"{net} ({_plural(per_net[net], 'pin')})" for net in order[:_NAMES]]
    if rest := len(order) - len(names):
        names.append(f"and {rest} more")
    return [f"ANTENNA at {ROUTE_STAGE} ({ANTENNA_REPORT}): {_plural(nets, 'net')}, {_plural(pins, 'pin')};"
            f" over the limit: {_antenna_kinds(violations, shown)}",
            f"  worst: {worst.pin} on {worst.net}, {worst.layer} {worst.kind} ratio {worst.ratio:.2f},"
            f" limit {worst.required:.2f} ({_percent_over(worst)})",
            f"  nets: {', '.join(names)}"], ranked


def _antenna_line(v: AntennaViolation) -> str:
    return (f"  {v.net} {v.pin} ({v.cell}), {v.layer} {v.kind}: {v.ratio:.2f}, limit {v.required:.2f},"
            f" {_percent_over(v)} ({v.source.name}:{v.line})")


def _printable(lines: list[str]) -> list[str]:
    """Names come from the report, so their control characters must not reach the terminal."""
    return ["".join(c if c.isprintable() else "?" for c in line) for line in lines]


def brief_lines(run: Run, dx: Diagnosis) -> list[str]:
    return _printable(_block(run, dx, _KINDS)[0] + _antenna_block(run, dx, _KINDS)[0])


def explain_lines(run: Run, dx: Diagnosis) -> list[str]:
    out, places = _block(run, dx, None)
    out += map(_place_line, places[:_PLACES])
    if (rest := len(places) - _PLACES) > 0:
        out.append(f"  {_plural(rest, 'more place')} in {DRC_REPORT}")
    antenna, ranked = _antenna_block(run, dx, None)
    out += antenna + [_antenna_line(v) for v in ranked[:_PLACES]]
    if (rest := len(ranked) - _PLACES) > 0:
        out.append(f"  {_plural(rest, 'more violation')} in {ANTENNA_REPORT}")
    return _printable(out)
