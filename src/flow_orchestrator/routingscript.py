"""Lower the layer adjustments in a routing script, refusing any script that is not fully understood."""

from __future__ import annotations

import re
import unicodedata

_UNSAFE = "[;\"'\\"
_TOKEN = r"[A-Za-z0-9_$:().*-]+"
_RANGE = r"[A-Za-z0-9_$:().*]*-[A-Za-z0-9_$:().*-]*"
_ADJUSTMENT_RE = re.compile(
    rf"[ \t]*set_global_routing_layer_adjustment[ \t]+{_TOKEN}[ \t]+(?P<value>\d+(?:\.\d*)?|\.\d+)[ \t]*")
_LAYERS_RE = re.compile(rf"[ \t]*set_routing_layers(?:[ \t]+-(?:signal|clock)[ \t]+{_RANGE})+[ \t]*")
_TOLERANCE = 1.0  # percentage points


def lower(text: str, logged_percent: float, value: str) -> str:
    """The script with every adjustment above value lowered to it; ValueError says why not."""
    if found := next((c for c in _UNSAFE if c in text), None):
        raise ValueError(f"the script contains {found!r}")
    # str.splitlines breaks lines at some of these and Tcl does not
    if found := next((c for c in text if c not in "\t\r\n" and unicodedata.category(c) in ("Cc", "Zl", "Zp")), None):
        raise ValueError(f"the script contains {found!r}")
    out, adjustments, changed = [], [], False
    for number, line in enumerate(text.splitlines(keepends=True), 1):
        body = line.rstrip("\r\n")
        if m := _ADJUSTMENT_RE.fullmatch(body):
            old = float(m["value"])
            if old > 1:
                raise ValueError(f"line {number} sets an adjustment above 1")
            adjustments.append(old)
            if old > float(value):
                line = f"{line[:m.start('value')]}{value}{line[m.end('value'):]}"
                changed = True
        elif not (_LAYERS_RE.fullmatch(body) or not body.strip(" \t") or body.lstrip(" \t").startswith("#")):
            raise ValueError(f"line {number} is not a command this tool understands")
        out.append(line)
    if not any(abs(a * 100 - logged_percent) <= _TOLERANCE for a in adjustments):
        raise ValueError(f"the script sets no adjustment of {logged_percent:g}%, so it is not the one the run used")
    if not changed:
        raise ValueError(f"the script has no adjustment above {value}")
    return "".join(out)
