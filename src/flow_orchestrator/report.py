"""What diagnose says about a run, as lines for the terminal and as one HTML page."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from html import escape
from pathlib import Path

from . import catalog, causes, compare, drc, fixes, period, runtable, timing, trend, verify
from .diagnosis import (Diagnosis, abc_failure_lines, cut_lines, first_failure, headline, hold_lines, ok_lines,
                        ok_status, routing_lines, shown_stage)
from .fixresult import Results, Tried
from .model import FINAL_STAGE, Run
from .redact import redactor
from .runner import docker

MARKER = "<!doctype html><!-- flow-orch report -->"
_SHOWN = 5  # evidence messages
_TEXT_LIMIT = 400
_FIX_NOTE = "Without --execute this only prints the plan. For your own design add --design-config."
_JUDGED = ("Judged: logged errors, unfinished steps, setup and hold timing, and routing DRC and antenna violations "
           "left after detailed routing. KLayout DRC (make drc) is not judged.")
_STYLE = """
body { font: 15px/1.4 system-ui, sans-serif; max-width: 62em; margin: 1.5em auto; padding: 0 1em; }
h1 { font-size: 1.2em; margin-bottom: 0; }
h2 { font-size: 1.05em; margin: 1.2em 0 .4em; }
p, ul { margin: .3em 0; }
.status { font-size: 1.5em; font-weight: bold; }
.note { color: #666; font-size: .9em; }
.scroll { overflow-x: auto; }
table { border-collapse: collapse; font-size: .9em; }
th, td { border-bottom: 1px solid #ccc; padding: .15em .6em; text-align: right; }
th:first-child, td:first-child, th:last-child, td:last-child { text-align: left; }
details, .line { margin: .3em 0; }
details div { margin-left: 1.5em; }
thead th { position: sticky; top: 0; background: Canvas; box-shadow: 0 1px #888; }
table.designed th:nth-child(2), table.designed td:nth-child(2) { text-align: left; white-space: nowrap; }
"""
_REDACT: ContextVar[Callable[[str], str]] = ContextVar("redact")


@dataclass(frozen=True)
class Summary:
    status: str
    exit_code: int  # as diagnose
    head: list[str]
    messages: list[str] = field(default_factory=list)
    detail: list[str] = field(default_factory=list)
    brief: list[str] = field(default_factory=list)
    todo: list[str] = field(default_factory=list)
    key: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # shown after the failure's own lines


def _message_lines(run: Run, dx: Diagnosis, explain=catalog.hint_lines) -> list[str]:
    out = []
    logged = {f.stage for f in dx.evidence}
    if dx.onset is not None and dx.first_failure not in logged:
        neither = dx.onset != dx.first_failure and dx.onset not in logged
        where = f"{dx.first_failure} or {dx.onset}" if neither else dx.first_failure
        out.append(f"  no known timing-related message was logged at {where}")
    seen = set()
    for f in dx.evidence[:_SHOWN]:
        out.append(f"  [{f.severity.name} {f.code}] {f.message}  ({f.source.name}:{f.line})")
        if f.code not in seen:
            seen.add(f.code)
            e = catalog.lookup(f.code, f.severity)
            about = explain(e) if e else [f"not in the catalog: no advice for this {f.severity.name.lower()}"]
            out += [f"      {line}" for line in about]
    return out


def _detail_lines(run: Run, dx: Diagnosis) -> list[str]:
    out = timing.explain_lines(run, dx)
    out += period.lines(run)
    for link in causes.find_links(run, dx):
        out += causes.link_lines(link)
    for r in causes.find_repairs(run, dx):
        out += causes.repair_lines(r)
    out += drc.explain_lines(run, dx)
    return out


def _brief_lines(run: Run, dx: Diagnosis) -> list[str]:
    # with a setup onset the evidence is only timing warnings, which --verbose lists
    out = _message_lines(run, dx, catalog.short_lines) if dx.onset is None else []
    out += timing.brief_lines(run, dx)
    out += period.brief(run)
    for link in causes.find_links(run, dx):
        out += causes.link_brief(link)
    for r in causes.find_repairs(run, dx):
        out += causes.repair_brief(r)
    out += drc.brief_lines(run, dx)
    return out


def _no_final_setup(run: Run) -> str | None:
    if run.metric(FINAL_STAGE, "timing__setup__ws") is not None:
        return None
    if any(s.id == FINAL_STAGE for s in run.stages):
        return f"no setup slack was measured at {FINAL_STAGE}, so no change is proposed"
    return f"this run did not reach {FINAL_STAGE}, so no change is proposed"


NO_SETTING = "no known setting"


def timing_step(run: Run, dx: Diagnosis) -> str:
    """The settings fix would try for a setup failure, or why it proposes none."""
    if changes := fixes.propose_timing(run, dx):
        return f"try {' or '.join(fixes.setting(c.variable, c.new) for c in changes)}"
    # a cut run can have a final report left from an earlier run
    if dx.cut:
        return "did not finish"
    if run.metric(FINAL_STAGE, "timing__setup__ws") is not None:
        return NO_SETTING
    if any(s.id == FINAL_STAGE for s in run.stages):
        return f"no setup slack measured at {FINAL_STAGE}"
    return f"stopped before {FINAL_STAGE}"


def _todo_lines(run: Run, dx: Diagnosis, command: str | None) -> list[str]:
    if dx.cut:
        return []
    proposal = fixes.propose(run, dx)
    if changes := [proposal[1]] if proposal else fixes.propose_timing(run, dx):
        settings = " or ".join(fixes.setting(c.variable, c.new) for c in changes)
        refused = docker.name_refusal(run.platform, run.design, run.tag)
        todo = f"WHAT TO DO: (inferred) try {settings}"
        if refused or command is None:
            return [todo]
        return [f"{todo}, using", f"  {command}", f"  {_FIX_NOTE}"]
    if dx.onset is None and dx.hold is None:
        return []
    if why := _no_final_setup(run):
        return [f"WHAT TO DO: {why}"]
    out = ["WHAT TO DO: no known setting fixes this"]
    if period.reached(run):
        out.append("  (inferred) change the design or ask for a longer period")
    return out


def _key_lines(run: Run, dx: Diagnosis) -> list[str]:
    if dx.onset is None and dx.hold is None:
        return []
    return ["KEY: slack = time to spare, negative is a miss; TNS = sum of negative slacks; endpoint = where a path",
            f"  ends; {period.times(run)}."]


def summarize(run: Run, dx: Diagnosis, command: str | None = None) -> Summary:
    head = cut_lines(dx.cut) if dx.cut else []
    abc = abc_failure_lines(run)
    if dx.first_failure is None:
        if dx.cut:
            return Summary("INCOMPLETE", 3, head, notes=abc)
        if dx.unverified:
            return Summary("NOT VERIFIED", 3, [f"NOT VERIFIED: {dx.unverified}"], notes=abc)
        return Summary(ok_status(run), 0, ok_lines(run, dx), notes=abc)
    status = "INCOMPLETE, FAILURE FOUND" if dx.cut else "FAILURE FOUND"
    first, *more = headline(run, dx)
    head = [*head, f"FIRST FAILURE: {first}", *more, *hold_lines(run, dx), *routing_lines(run, dx)]
    return Summary(status, 1, head, _message_lines(run, dx), _detail_lines(run, dx), _brief_lines(run, dx),
                   _todo_lines(run, dx, command), _key_lines(run, dx), abc)


def _rerun_counts(t: Tried) -> str:
    if routing := first_failure(t.rerun).routing:
        return "" if routing in t.verdict.headline else f"It also fails routing: {routing}."
    counts = _counts(trend.stage_rows(t.rerun))
    return f"Not judged, but check: the re-run has {' and '.join(counts)}." if counts else ""


def _mismatched(t: Tried) -> bool:
    return t.verdict.headline.endswith("probably a missing VAR=value")


def _control_advice(t: Tried) -> str:
    if t.timed_out:
        return "Run fix again with a longer --timeout."
    if t.verdict.synth_differs:
        return ("Pass any missing VAR=value or --design-config, check that no file changed since the original run, "
                "and run fix again. If nothing differs, the flow does not repeat exactly and this change cannot be "
                "judged.")
    return "Remove what stopped it, then run fix again."


def _tried_line(t: Tried, arrow: str) -> str:
    what = f"{fixes.shown_name(t.variable)} {arrow}"
    if t.control_failed:
        return f"{what} was not run: {t.verdict.headline}. {_control_advice(t)}"
    if t.timed_out:
        return f"{what} timed out before it could be judged: run fix again with a longer --timeout."
    if t.verdict.synth_differs:
        return (f"{what} was not evaluated: {t.verdict.headline}. Pass the missing VAR=value or --design-config "
                f"and run fix again before trying another change.")
    if _mismatched(t):
        return (f"{what} was not evaluated: {t.verdict.headline}. Pass the missing VAR=value or --design-config "
                f"and run fix again.")
    if t.verdict.kind == "still_fails":
        failure = t.verdict.headline.split(": ", 1)[1]
        kept = (f"Keep {fixes.setting(t.variable, t.value)}: it removed the original error, but the run still fails: "
                f"{failure}.")
        return " ".join(filter(None, [kept, _rerun_counts(t)]))
    if t.verdict.kind == "inconclusive":
        return f"{what} was not evaluated: {t.verdict.headline}"
    if t.verdict.kind == "worse_elsewhere":
        return f"{what} was tried and is not one to keep as it is. {t.verdict.headline}"
    return f"{what} was already tried: see Fix results below."


def _changes(run: Run, dx: Diagnosis, tried: dict[str, Tried], command: str, refusal: str | None) -> list[str]:
    proposal = fixes.propose(run, dx)
    fixed = next((t for t in reversed(tried.values()) if t.verdict.kind == "fixed"), None)
    if fixed and proposal and proposal[1].higher:  # the highest value, as BEST does, not the last recorded
        fixed = max((t for t in tried.values() if t.verdict.kind == "fixed"), key=lambda t: float(t.value))
    if fixed:
        rest = "Nothing further to try."
        if proposal and (higher := proposal[1].higher):
            t = tried.get(f"{fixes.shown_name(higher.variable)} -> {higher.new}")
            if t and verify.judged_not_fixed(t.verdict) and higher.between:
                higher = higher.between
                t = tried.get(f"{fixes.shown_name(higher.variable)} -> {higher.new}")
            if t is None or t.verdict.kind == "inconclusive":
                rest = (f"{fixes.setting(higher.variable, higher.new)} was not judged; it would give a smaller core "
                        f"if it builds.")
        return [f"FIXED on a re-run: keep {fixes.setting(fixed.variable, fixed.value)}. {rest}"]
    if proposal:
        target, change = proposal
        proposed = []
        while change:
            proposed.append((change, f"{change.old} -> {change.new}"))
            t = tried.get(f"{fixes.shown_name(change.variable)} -> {change.new}")
            change = change.then if t and verify.same_error_again(target, t.verdict, t.rerun) else None
    else:
        proposed = [(c, f"-> {c.new}") for c in fixes.propose_timing(run, dx)]
    blocked = any(t.verdict.synth_differs for t in tried.values())
    timed_out = any(t.timed_out for t in tried.values())
    mismatched = any(_mismatched(t) for t in tried.values())
    control_failed = any(t.control_failed for t in tried.values())
    out, untried = [], False
    for change, arrow in proposed:
        if t := tried.get(f"{fixes.shown_name(change.variable)} -> {change.new}"):
            out.append(_tried_line(t, arrow))
        elif not blocked:
            untried = True
            line = f"Try {fixes.shown_name(change.variable)} {arrow}. (inferred) {change.why}"
            if proposal and change.higher:
                line += f" If that is FIXED, fix also tries {change.higher.new}."
            out.append(line)
    if not (untried or blocked or timed_out or mismatched or control_failed):
        return out
    if refusal:
        return [*out, f"No fix command is given, because fix refuses this run: {refusal}"]
    out.append(f"{command} --timeout SECONDS" if timed_out else command)
    out.append(_FIX_NOTE)
    out.append(fixes.SETTINGS_NOTE)
    if not proposal and (missing := verify.missing_synth(run)):
        out.append(f"--execute will refuse: the original run has no readable {' or '.join(missing)}.")
    return out


def _code_hints(dx: Diagnosis, removed: str | None) -> list[str]:
    out = {}
    for f in dx.evidence[:_SHOWN]:
        e = catalog.lookup(f.code, f.severity)
        if e is not None and e.fixes and f.code != removed:
            out[f.code] = f"{f.code}: {catalog.try_text(e)}"
    return list(out.values())


def _counts(rows: list[trend.Row]) -> list[str]:
    out = []
    for name, what in (("drc", "routing DRC violation(s)"), ("antenna", "net(s) with antenna violations")):
        measured = [r for r in rows if getattr(r, name) is not None]
        if measured and (count := getattr(measured[-1], name)):
            out.append(f"{count:.0f} {what} at {measured[-1].stage}")
    return out


def _slower_advice(results: Results | None) -> list[str]:
    s = results.slower if results else None
    if s is None or s.verdict is None:
        return []
    found = s.suggested
    at = f"{found.period} {found.unit}" if found.unit else found.period
    if s.verdict.kind == "slower_met":
        keeping = f", keeping {fixes.setting(found.change.variable, found.change.new)}" if found.change else ""
        return [f"Setup timing is met at {at}, slower than the {found.asked:g} asked{keeping}. Use it only if the "
                f"design allows a slower clock."]
    if s.verdict.kind == "slower_missed":
        return [f"The suggested {at} was run and still misses setup."]
    return []


def actions(run: Run, dx: Diagnosis, summary: Summary, rows: list[trend.Row], results: Results | None,
            command: str, refusal: str | None) -> list[str]:
    out = []
    if dx.cut:
        log = next(s.log for s in run.stages if s.id == dx.cut.stage)
        out.append(f"If {dx.cut.stage} is still running, wait for it. Otherwise check the end of {log} "
                   f"and run the flow again.")
    elif summary.status == "NOT VERIFIED":
        out.append("Complete what is missing, then make this report again.")
    elif summary.status == "OK SO FAR":
        out.append("Finish the flow, then make this report again.")
    elif summary.status == "OK":
        out.append("Nothing to fix among the things judged.")
    if dx.first_failure is not None:
        tried = {t.label: t for t in results.tried if t.verdict} if results else {}
        settled = any(t.verdict.kind == "fixed" or t.verdict.synth_differs for t in tried.values())
        gone = any(t.verdict.kind == "still_fails" for t in tried.values())
        removed = fixes.propose(run, dx)[0].code if gone else None
        found = _changes(run, dx, tried, command, refusal) + ([] if settled else _code_hints(dx, removed))
        advice = [line.strip() for line in summary.todo[1:]] or ["See the detail below."]
        timing_failure = dx.onset is not None or dx.hold is not None
        why = _no_final_setup(run) if timing_failure else None
        none_found = f"{why[0].upper()}{why[1:]}." if why else " ".join(["No known fix applies.", *advice])
        out += found or [none_found]
        out += _slower_advice(results)
    unjudged = _counts(rows) if dx.routing is None else []
    return out + [f"Not judged, but check: {count}." for count in unjudged]


@contextmanager
def _redacting(places: Sequence[tuple[str, Path]]) -> Iterator[None]:
    token = _REDACT.set(redactor(places))
    try:
        yield
    finally:
        _REDACT.reset(token)


def _text(value: str, limit: int | None = _TEXT_LIMIT) -> str:
    """All text that does not come from this module goes through here."""
    value = _REDACT.get()(value)  # before the cut, which could split a path
    value = "".join(c if c.isprintable() else "\ufffd" for c in value)
    if limit and len(value) > limit:
        half = limit // 2
        value = f"{value[:half]}... ({len(value) - 2 * half} characters) ...{value[-half:]}"
    return escape(value, quote=True)


def _action(action: str) -> str:
    # a cut command cannot be run
    return f"<li>{_text(action, None if action.startswith('flow-orch ') else _TEXT_LIMIT)}</li>"


def _line(line: str, limit: int | None = _TEXT_LIMIT) -> str:
    return f'<div class="line">{_text(line.strip(), limit)}</div>'


def _details(summary: str, body: list[str]) -> str:
    if not body:
        return _line(summary)
    return f"<details><summary>{_text(summary.strip())}</summary>{''.join(map(_line, body))}</details>"


def _blocks(lines: list[str], indent: int) -> list[str]:
    """A line indented at most `indent` spaces heads a block; deeper lines are its body."""
    blocks: list[tuple[str, list[str]]] = []
    for line in lines:
        if blocks and len(line) - len(line.lstrip(" ")) > indent:
            blocks[-1][1].append(line)
        else:
            blocks.append((line, []))
    return [_details(head, body) for head, body in blocks]


def _row(cells: tuple[str, ...], tag: str = "td") -> str:
    return "<tr>" + "".join(f"<{tag}>{_text(c)}</{tag}>" for c in cells) + "</tr>"


def _table(run: Run, dx: Diagnosis, rows: list[trend.Row], key: list[str]) -> list[str]:
    headers, cells = trend.table_cells(rows)
    by_stage = {c[0]: c for c in cells}
    cut = dx.cut.stage if dx.cut else None
    body, quiet = [], []
    for stage in run.stages:
        row = by_stage.get(stage.id)
        if row is None:
            if stage.id != cut:
                quiet.append(stage.id)
                continue
            row = (stage.id, *["-"] * (len(headers) - 2), "")
        worse = dx.first_failure if dx.first_failure != shown_stage(dx) else None
        found = (("FIRST FAILURE", shown_stage(dx)), ("GOT MUCH WORSE", worse), ("INCOMPLETE", cut))
        marks = [mark for mark, at in found if at == stage.id]
        # a mark labels what follows its colon, and a note on ABC is not what failed
        joint = "; " if row[-1].startswith(trend.ABC_FLAG) else ": "
        last = joint.join(x for x in (", ".join(marks), row[-1]) if x)
        body.append(_row((*row[:-1], last)))
    out = ["<h2>Stages</h2>"]
    if not rows:
        out += [_line(line) for line in trend.table_lines(rows)]
    if body:
        out.append(f'<div class="scroll"><table>{_row(headers, "th")}{"".join(body)}</table></div>')
        notes = key or ["Slack and skew are in the platform's time unit."]
        out += [f'<p class="note">{_text(note.strip())}</p>' for note in notes]
    if quiet:
        names = ", ".join(quiet)
        out.append(f'<p class="note">{_text(f"Measured nothing and logged no error: {names}")}</p>')
    return out


def _fix_results(results: Results) -> list[str]:
    out = ["<h2>Fix results</h2>"]
    if results.problem:
        return [*out, _line(f"Fix results not shown: {results.problem}")]
    out.append('<p class="note">Judged again from the re-run logs.</p>')
    for t in results.tried:
        if t.verdict is None:
            out.append(_line(f"{t.label}: not shown: {t.problem}"))
            continue
        out.append(_line(t.label))
        out.append(_line(f"VERDICT: {t.verdict.headline}"))
        if t.verdict.notes:
            worse = [note for note in t.verdict.notes if note.endswith(" WORSE")]
            out.append(_details("; ".join(["Notes", *worse]), list(t.verdict.notes)))
    if not results.finished:
        out.append(_line(f"The fix run did not finish: {len(results.tried)} of {results.planned} planned "
                         f"tries recorded, so there is no BEST."))
    out += map(_line, results.period)
    if results.best:
        out.append(_line(results.best))
    out += map(_line, results.near)
    if s := results.slower:
        if s.verdict is None:
            out.append(_line(f"{s.label}: not shown: {s.problem}"))
        else:
            out.append(_line(s.label))
            out.append(_line(f"VERDICT: {s.verdict.headline}"))
            if s.verdict.notes:
                worse = [note for note in s.verdict.notes if note.endswith(" WORSE")]
                out.append(_details("; ".join(["Notes", *worse]), list(s.verdict.notes)))
    return out


def _head(title: str) -> list[str]:
    return [MARKER,
            '<html lang="en"><head><meta charset="utf-8">',
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
            f"<title>{_text(title)}</title><style>{_STYLE}</style></head><body>"]


def to_html(run: Run, dx: Diagnosis, summary: Summary, rows: list[trend.Row], actions: list[str],
            results: Results | None, made: str, places: Sequence[tuple[str, Path]]) -> str:
    with _redacting(places):
        return _run_page(run, dx, summary, rows, actions, results, made)


def _run_page(run: Run, dx: Diagnosis, summary: Summary, rows: list[trend.Row], actions: list[str],
              results: Results | None, made: str) -> str:
    name = f"{run.platform}/{run.design}/{run.tag}"
    out = [*_head(f"{name}: {summary.status}"),
           f"<h1>{_text(name)}</h1>",
           f'<p class="status">{_text(summary.status)}</p>',
           *map(_line, [*summary.head, *summary.notes]),
           f'<p class="note">{_JUDGED}</p>',
           "<h2>What to do</h2>",
           f"<ul>{''.join(map(_action, actions))}</ul>"]
    if results:
        out += _fix_results(results)
    out += _table(run, dx, rows, summary.key)
    out += ["<h2>Detail</h2>",
            _line(f"{name}: {len(run.stages)} stages, errors and numbered warnings: {len(run.findings)}"),
            *map(_line, summary.brief)]
    full = _blocks(summary.messages, 2)
    if len(dx.evidence) > _SHOWN:
        full.append(_line(f"{_SHOWN} of {len(dx.evidence)} messages shown"))
    full += _blocks(summary.detail, 0)
    if full:
        out.append(f"<details><summary>Full detail</summary>{''.join(full)}</details>")
    out += [f'<p class="note">{_text(f"Made {made}")}</p>', "</body></html>"]
    return "\n".join(out) + "\n"


def compare_html(c: compare.Comparison, heading: str, made: str, places: Sequence[tuple[str, Path]]) -> str:
    with _redacting(places):
        return _compare_page(c, heading, made)


def _compare_page(c: compare.Comparison, heading: str, made: str) -> str:
    first, *more = compare.verdict_lines(c)
    out = [*_head(heading),
           f"<h1>{_text(heading)}</h1>",
           *map(_line, compare.status_lines(c)),
           f'<p class="status">{_text(first, None)}</p>',
           *(_line(line, None) for line in more)]
    if not c.blocked:
        out.append(_line(f"INPUTS: {c.inputs}"))
    if c.final:
        out.append("<h2>Final</h2>")
    if rows := compare.final_rows(c):
        body = "".join(_row((label, old, new, " ".join(filter(None, (growth, kind)))))
                       for label, old, new, growth, kind in rows)
        out.append(f'<div class="scroll"><table>{_row(("number", "old", "new", "change"), "th")}{body}</table></div>')
    out += map(_line, compare.one_sided_lines(c))
    if stages := compare.stage_lines(c):
        out.append(_details(stages[0], stages[1:]))
    out += [f'<p class="note">{_text(note.strip())}</p>' for note in (*compare.key_lines(c), f"Made {made}")]
    out.append("</body></html>")
    return "\n".join(out) + "\n"


def _without_user(path: str) -> str:
    """A path below a DIR that is above the home directory still names the user."""
    user = re.escape(os.path.basename(os.path.expanduser("~")))
    return re.sub(rf"""(?<![^/\s'"]){user}(?![^/\s'":;,)\]])""", "\u2026", path) if user else path


def summary_html(rows: list[runtable.Row], unread: list[tuple[runtable.Row, str]], made: str,
                 places: Sequence[tuple[str, Path]], failures: bool = False, complete: bool = True) -> str:
    redact = redactor(places)

    # only after the redactor, which knows a home directory by the user name in it
    def shown(text: str) -> str:
        return _without_user(redact(text))

    rows = [replace(r, label=shown(r.label), name=_without_user(r.name), status=redact(r.status),
                    cause=None if r.cause is None else redact(r.cause)) for r in rows]
    unread_lines = [f"{shown(r.label)} {_without_user(r.name)}: {shown(why)}" for r, why in unread]
    # without the DIRs: a relative one can be spelled like a platform/design, which is not a path
    with _redacting(()):
        return _summary_page(rows, unread_lines, made, failures, complete)


def _next(action: str) -> str:
    return f'<div class="note">{_text(f"next: {action}")}</div>'


def _step_items(steps: list[tuple[int, str]]) -> str:
    return "".join(f"<li>{_text(f'{n}  {step}')}</li>" for n, step in steps)


def _cause_item(rows: list[runtable.Row], n: int, text: str) -> str:
    sizes = "".join(f"<li>{_text(f'{part}  {size}')}<ul>{_step_items(steps)}</ul>{_next(do) if do else ''}</li>"
                    for part, size, steps, do in runtable.sizes(rows, text))
    do = runtable.action(rows, text)
    return f"<li>{_text(f'{n}  {text}')}{_next(do) if do else ''}{f'<ul>{sizes}</ul>' if sizes else ''}</li>"


def _summary_page(rows: list[runtable.Row], unread: list[str], made: str, failures: bool, complete: bool) -> str:
    titles, groups = runtable.grouped(runtable.listed(rows, failures), design_column=True)
    body = []
    for heading, runs in groups:
        if heading is not None:
            body.append(f'<tr><th colspan="{len(titles) + 1}">{_text(heading)}</th></tr>')
        body += [_row((*cells, status)) for cells, status in runs]
    causes = "".join(_cause_item(rows, n, text) for n, text in runtable.causes(rows))
    left = ' class="designed"' if "design" in titles else ""
    # no scrolling box around this table: the column titles could not stay in view inside one
    table = (f'<table{left}><thead>{_row((*titles, "status"), "th")}</thead>'
             f'<tbody>{"".join(body)}</tbody></table>')
    counts, *notes = runtable.intro(rows, failures)
    # a page of failures lists no OK run, so a note about those would be out of place
    notes_below = [n for n in runtable.footnotes(rows, failures) if not (failures and n.startswith("OK runs "))]
    out = [*_head("flow-orch summary"),
           "<h1>flow-orch summary</h1>",
           f'<p class="status">{_text(counts)}</p>',
           *map(_line, notes),
           *([] if complete else [_line("Some directories could not be listed; runs may be missing")]),
           *([_line("Causes:"), f"<ul>{causes}</ul>"] if causes else []),
           *([table] if groups else []),
           *map(_line, unread),
           *(f'<p class="note">{_text(note)}</p>' for note in (*notes_below, f"Made {made}")),
           "</body></html>"]
    return "\n".join(out) + "\n"
