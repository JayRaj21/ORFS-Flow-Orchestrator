"""Whether the user's mounted files stayed as they were while fix was running."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

_NAMED = 3


def _digest(path: str) -> str:
    sha = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            sha.update(chunk)
    return sha.hexdigest()


def _fail(error: OSError) -> None:
    raise error


def _contents(roots: tuple[Path, ...]) -> dict[str, str]:
    """Each file's digest and each symlink's target; OSError if anything cannot be read."""
    out = {}
    for root in roots:
        for top, dirs, files in os.walk(root, onerror=_fail):
            for name in (*dirs, *files):
                path = os.path.join(top, name)
                mode = os.lstat(path).st_mode
                if stat.S_ISLNK(mode):
                    out[path] = f"link {os.readlink(path)}"
                elif stat.S_ISREG(mode):
                    out[path] = _digest(path)
                elif not stat.S_ISDIR(mode):
                    raise OSError(f"{path} is not a regular file")
    return out


class Snapshot:
    def __init__(self, roots: tuple[Path, ...]):
        self._roots = roots
        self._before, self._error = None, None
        try:
            self._before = _contents(roots)
        except OSError as e:
            self._error = e

    def why_not_unchanged(self) -> str | None:
        """None only if every file was read both times and is the same."""
        error = self._error
        if error is None:
            try:
                after = _contents(self._roots)
            except OSError as e:
                error = e
        if error is not None:
            return f"design files could not be read to check that they stayed unchanged: {error}"
        changed = sorted(p for p in self._before.keys() | after.keys() if self._before.get(p) != after.get(p))
        if not changed:
            return None
        more = f" and {len(changed) - _NAMED} more" if len(changed) > _NAMED else ""
        return f"design files changed while fix was running: {', '.join(changed[:_NAMED])}{more}"
