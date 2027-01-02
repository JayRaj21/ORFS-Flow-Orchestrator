"""Change the clock period in the text of an SDC, refusing any SDC that is not fully understood."""

from __future__ import annotations

import re

from .runner import docker

COPY_NAME = "suggested_period.sdc"
# outside /work, where Docker would create a mount point in the host directory
CONTAINER_PATH = f"{docker.ORFS}/flow-orch/{COPY_NAME}"
_NUMBER = r"(?:\d+(?:\.\d*)?|\.\d+)"
_ROUNDING = 5.1e-5  # of an SDC written with 4 decimals
_CONTINUATION_RE = re.compile(r"\\\r?\n")
_COMMENT_RE = re.compile(r"(?m)(?:^[ \t]*|;[ \t]*)#[^\n]*")
_CREATE_RE = re.compile(r"(?<![\w$])create_clock(?!\w)")
_PERIOD_RE = re.compile(r"(?<!\S)-period(?!\S)")
_SOURCE_RE = re.compile(r"(?m)(?:^|[;\[{])[ \t]*(?:::)?source(?!\S)")
_VALUE_RE = re.compile(r"\s+(\S+)")
_REFERENCE_RE = re.compile(r"\$(?:(\w+)|\{(\w+)\})")


def _spaces(match: re.Match) -> str:
    return " " * len(match[0])


def _in_block(code: str, at: int) -> bool:
    braces = re.findall(r"(?<!\\)[{}]", code[:at])
    return braces.count("{") != braces.count("}")


def _variable_value(code: str, name: str, before: int) -> tuple[int, int]:
    """Where the one number that name is set to stands."""
    if re.search(rf"::{name}(?!\w)", code):
        raise ValueError(f"the SDC uses ::{name}")
    uses = list(re.finditer(rf"(?<![\w:$-])(?<!\$\{{){name}(?![\w:])", code))
    if len(uses) != 1:
        raise ValueError(f"{name} is not set exactly once and otherwise only read as ${name}")
    start = code.rfind("\n", 0, uses[0].start()) + 1
    line = code[start:].split("\n", 1)[0]
    m = re.fullmatch(rf"[ \t]*set[ \t]+{name}[ \t]+({_NUMBER})[ \t\r]*", line)
    if m is None or start > before:
        raise ValueError(f"{name} is not set to a plain number before create_clock")
    if _in_block(code, start):
        raise ValueError(f"{name} is set inside a brace block")
    if _SOURCE_RE.search(code, start, before):
        raise ValueError(f"the SDC sources a file between setting {name} and create_clock")
    return start + m.start(1), start + m.end(1)


def replace(text: str, asked: float, new: str) -> str:
    """The SDC with its one clock period, which must be asked, changed to new; ValueError says why not."""
    # of the same length as text, so that a position in one is a position in the other
    code = _COMMENT_RE.sub(_spaces, _CONTINUATION_RE.sub(_spaces, text))
    created = list(_CREATE_RE.finditer(code))
    if len(created) != 1:
        raise ValueError(f"the SDC has {len(created)} create_clock commands, not one")
    at = created[0].start()
    start = code.rfind("\n", 0, at) + 1
    command = code[start:].split("\n", 1)[0]
    if code[start:at].strip():
        raise ValueError("create_clock does not start its command")
    if _in_block(code, start):
        raise ValueError("create_clock is inside a brace block")
    if ";" in command:
        raise ValueError("the create_clock command contains ';'")
    periods = list(_PERIOD_RE.finditer(command))
    if len(periods) != 1:
        raise ValueError("create_clock does not have exactly one -period")
    value = _VALUE_RE.match(command, periods[0].end())
    word = value[1] if value else ""
    if re.fullmatch(_NUMBER, word):
        first, last = start + value.start(1), start + value.end(1)
    elif m := _REFERENCE_RE.fullmatch(word):
        first, last = _variable_value(code, m[1] or m[2], start)
    else:
        raise ValueError("the clock period is neither a plain number nor a variable")
    old = float(text[first:last])
    if abs(old - asked) > _ROUNDING:
        raise ValueError(f"the SDC sets a period of {old:g}, not the {asked:g} the run used")
    return f"{text[:first]}{new}{text[last:]}"
