"""Take the user's folder paths out of text that is meant to be shared."""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Callable, Sequence
from pathlib import Path

from .runner import docker

_SEP = r"/(?:\.?/)*"  # a//b and a/./b are a/b
# a home directory on a machine that need not be this one
_ANY_HOME = rf"{_SEP}(?:home|Users){_SEP}[^/\s'\"`<>:;,()\[\]{{}}=|]+"
_END = r"(?![\w-]|\.\w)"  # so that /a/flow does not match in /a/flow2
# a relative directory with plain names can also begin a net name, so it needs to look like a path to files
_TO_FILES = r"""(?=(?!/[^\s'"])|/[^\s'"]*?(?:(?<=/)(?:logs|reports|results|objects|designs)(?![\w-])|\.[A-Za-z]))"""
_BEFORE_PATH = r"""[\s'"`<>:;,()=|]"""  # no brackets: net names have them
_OPTION = r"(?:-[A-Za-z]|\+\w+\+|@)?"


def _parts(path: str) -> list[str]:
    return [p for p in path.split("/") if p not in ("", ".")]


def _forms(directory: str) -> set[str]:
    """The ways a directory may be written. A bare name, the root or an image path is not a path to hide."""
    forms = {directory, os.path.abspath(directory), os.path.realpath(directory)}
    forms = {f for f in forms if os.sep in f and os.path.dirname(f) != f and set(_parts(f)) - {".."}
             and f != "/work" and f != docker.ORFS and not f.startswith(f"{docker.ORFS}/")}
    # as shlex.join writes a path with a quote in it
    return forms | {shlex.quote(f)[1:-1] for f in forms if "'" in f}


def _is_path(head: str, form: str | None) -> bool:
    """Whether a match after `head`, in the same word, is a path to hide. `form` is None for any home."""
    if form and not os.path.isabs(form):
        return re.fullmatch(_OPTION + r"(?:\./)*", head) is not None
    if re.match(rf"{_OPTION}/+{docker.ORFS[1:]}(?![\w-])", head):
        return False
    if form and len(_parts(form)) == 1:  # /flow is not /mnt/flow
        return re.fullmatch(_OPTION, head) is not None
    return re.match(r"[\w\\]", head) is None  # core/home/q is a net name


def redactor(places: Sequence[tuple[str, Path]]) -> Callable[[str], str]:
    """Replace each directory with its placeholder, and home directories with ~."""
    found: dict[str, str] = {}
    for placeholder, directory in [*places, ("~", Path(os.path.expanduser("~")))]:
        for form in _forms(str(directory)):
            found.setdefault(form, placeholder)
    forms = sorted(found, key=len, reverse=True)
    patterns = []
    for f in forms:
        body = _SEP.join(map(re.escape, _parts(f))) + _END
        if os.path.isabs(f):
            patterns.append(_SEP + body)
        else:
            patterns.append(body + ("" if _parts(f)[0] == ".." else _TO_FILES))
    pattern = re.compile("|".join(f"({p})" for p in [*patterns, _ANY_HOME]))

    def replace(m: re.Match[str]) -> str:
        form = forms[m.lastindex - 1] if m.lastindex <= len(forms) else None
        head = re.split(_BEFORE_PATH, m.string[:m.start()])[-1]
        return found.get(form, "~") if _is_path(head, form) else m[0]

    return lambda text: pattern.sub(replace, text)
