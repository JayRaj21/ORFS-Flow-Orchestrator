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
# a trailing slash is not taken, so it stays; %s is where another path to hide begins
_BELOW = r"""(?:(?!%s)/+[^/\s'"`<>:;,=|]+)*"""


def _parts(path: str) -> list[str]:
    return [p for p in path.split("/") if p not in ("", ".")]


def _forms(directory: str) -> set[str]:
    """The ways a directory may be written. A bare name, the root or an image path is not a path to hide."""
    forms = {directory, os.path.abspath(directory), os.path.realpath(directory)}
    forms = {f for f in forms if os.sep in f and os.path.dirname(f) != f and set(_parts(f)) - {".."}
             and f != "/work" and f != docker.ORFS and not f.startswith(f"{docker.ORFS}/")}
    # as an OSError writes a path; the second is for a quote that is escaped only because of what follows
    written = {w for f in forms for w in (repr(f)[1:-1], repr(f + "'\"")[1:-4])}
    # as shlex.join writes a path with a quote in it
    return forms | written | {shlex.quote(f)[1:-1] for f in forms if "'" in f}


def _is_path(head: str, form: str | None) -> bool:
    """Whether a match after `head`, in the same word, is a path to hide. `form` is None for any home."""
    if form and not os.path.isabs(form):
        return re.fullmatch(_OPTION + r"(?:\./)*", head) is not None
    if re.match(rf"{_OPTION}/+{docker.ORFS[1:]}(?![\w-])", head):
        return False
    if form and len(_parts(form)) == 1:  # /flow is not /mnt/flow
        return re.fullmatch(_OPTION, head) is not None
    if form:
        return True
    return re.match(r"[\w\\]", head) is None  # core/home/q is a net name


def _short(below: str, users: set[str]) -> str:
    """A path in a home directory, given by what follows the home: only its last name is shown."""
    parts = _parts(below)
    if not parts:
        return "~"
    name = parts[-1]
    bare = name.rstrip(".)]}!?")
    return f"…{name[len(bare):]}" if bare in users else f"…/{name}"


def redactor(places: Sequence[tuple[str, Path]]) -> Callable[[str], str]:
    """Replace each directory with its placeholder, and cut a path in a home directory to its last name."""
    found: dict[str, str] = {}
    home = os.path.expanduser("~")
    for placeholder, directory in [*places, ("~", Path(home))]:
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
    patterns.append(_ANY_HOME)
    homes = [found[f] == "~" for f in forms] + [True]
    stops = [p for p, f in zip(patterns, forms) if os.path.isabs(f)] + [_ANY_HOME]
    below = _BELOW % "|".join(stops)
    pattern = re.compile("|".join(f"(?P<p{i}>{p})" + (f"(?P<below{i}>{below})" if is_home else "")
                                  for i, (p, is_home) in enumerate(zip(patterns, homes))))

    def replace(m: re.Match[str]) -> str:
        i = next(i for i in range(len(patterns)) if m[f"p{i}"] is not None)
        form = forms[i] if i < len(forms) else None
        head = re.split(_BEFORE_PATH, m.string[:m.start()])[-1]
        if not _is_path(head, form):
            return m[0]
        if not homes[i]:
            return found[form]
        users = {os.path.basename(home), _parts(m[f"p{i}"])[-1]}
        return _short(m[f"below{i}"], users)

    return lambda text: pattern.sub(replace, text)
