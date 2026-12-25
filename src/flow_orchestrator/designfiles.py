"""Check that the files a user's config.mk names will be visible in the container.

The makefiles are only read as text: nothing in them is executed, so the answer is partial.
"""

from __future__ import annotations

import fnmatch
import os
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path

from .runner import docker

_SUFFIXES = ("_FILE", "_FILES", "_DIRS", "_TCL", "_DEF", "_LEFS", "_LIBS", "_GDS", "_CONSTRAINTS",
             "_CFG", "_PLACEMENT")
_REQUIRED = {"VERILOG_FILES", "SDC_FILE"}
_FUNCTIONS = {"dir", "abspath", "realpath", "sort", "wildcard"}
_MODIFIERS = r"(?:(?:export|override|private)\s+)*"
_ASSIGN_RE = re.compile(rf"^\s*(?P<mods>{_MODIFIERS})(?P<name>(?:\$[({{][^\s:=)}}]*[)}}]|[^\s:=?+!$#])+)"
                        r"\s*(?P<op>::=|:=|\?=|\+=|!=|=)\s*(?P<value>.*)$")
_DEFINE_RE = re.compile(rf"^{_MODIFIERS}define\s+([^\s:=?+!]+)")
_INCLUDE_RE = re.compile(r"^(-include|sinclude|include)\s+(.*)$")
_CONDITIONALS = {"ifeq", "ifneq", "ifdef", "ifndef"}
_MAGIC = re.compile(r"[*?\[]")
# make accepts escapes and POSIX bracket classes, which fnmatch does not
_UNSUPPORTED = re.compile(r"\\|\[\[[:=.]")
_UNCHECKABLE = "cannot be checked and may override the change"
# bounds that keep a hostile or broken makefile from hanging or crashing the check
_MAX_FILE = 1 << 20
_MAX_TOTAL = 4 << 20
_MAX_READS = 100
_MAX_LINE = 100_000
_MAX_LENGTH = 100_000
_MAX_WORDS = 10_000
_MAX_DEPTH = 100
_MAX_WORK = 5_000_000
_MAX_PATH = 4096
_MAX_HOPS = 40
_MAX_STEPS = 300_000


@dataclass(frozen=True)
class Report:
    errors: tuple[str, ...]
    warnings: tuple[str, ...]
    checked: int
    unchecked: tuple[str, ...]
    blocked: str | None = None  # the error in errors saying an override undoes the change


@dataclass(frozen=True)
class _Part:
    raw: str
    where: str
    expanded: bool = False  # set by := and +=, which expand at the assignment
    value: str | None = None
    notes: tuple[str, ...] = ()


@dataclass
class _Var:
    parts: list[_Part]
    simple: bool = False
    unknown: bool = False
    fixed: bool = False  # set on the command line or by override: only override changes it


@dataclass(frozen=True)
class _Seen:
    state: str  # "ok", "missing", "image" (cannot be known) or "hidden" (not in the container)
    path: str
    linked: bool


class _Limit(Exception):
    pass


def _logical_lines(text: str):
    start, pieces = 0, []
    for n, line in enumerate(text.split("\n"), 1):
        if pieces:
            line = line.lstrip()
        else:
            start = n
        if (len(line) - len(line.rstrip("\\"))) % 2:
            pieces.append(line[:-1].rstrip())
            continue
        yield start, " ".join([*pieces, line])
        pieces = []
    if pieces:
        yield start, " ".join(pieces)


def _tokens(text: str) -> list[str]:
    out, current, depth = [], "", 0
    for c in text:
        depth += (c in "({") - (c in ")}")
        if c.isspace() and depth <= 0:
            if current:
                out.append(current)
            current = ""
        else:
            current += c
    return [*out, current] if current else out


def _closing(text: str, start: int) -> int | None:
    opening = text[start]
    closing = ")" if opening == "(" else "}"
    depth = 0
    for i in range(start, len(text)):
        depth += (text[i] == opening) - (text[i] == closing)
        if not depth:
            return i
    return None


def _under(path: str, root) -> bool:
    root = str(root)
    return path == root or path.startswith(root.rstrip("/") + "/")


def _in_image(path: str) -> bool:
    return any(_under(path, d) for d in ("/work", docker.ORFS, *docker.SYSTEM_DIRS))


def _components(path: str) -> list[str]:
    return [c for c in path.split("/") if c not in ("", ".")]


def _literal_prefix(path: str) -> str:
    literal = []
    for name in path.split("/"):
        if _MAGIC.search(name):
            break
        literal.append(name)
    return "/".join(literal) or "/"


def _has_rule_colon(text: str) -> bool:
    depth = 0
    for c in text:
        depth += (c in "({") - (c in ")}")
        if c == ":" and depth <= 0:
            return True
    return False


def _short(text: str) -> str:
    return text if len(text) <= 200 else f"{text[:200]}..."


class _Makefiles:
    def __init__(self, user: docker.UserDesign, make_vars: dict[str, str]):
        self.user = user
        self.cwd = str(user.make_dir or docker.FLOW)
        command_line = {**make_vars, "DESIGN_CONFIG": str(user.config), "FLOW_HOME": f"{docker.FLOW}/",
                        "WORK_HOME": "/work"}
        self.vars = {k: _Var([_Part(v, "command line")], fixed=True)
                     for k, v in command_line.items()}
        # ORFS sets these after it has included config.mk
        self.late = {
            "DESIGN_DIR": str(user.config.parent),
            "DESIGN_HOME": "$(FLOW_HOME)/designs",
            "PLATFORM_HOME": "$(FLOW_HOME)/platforms",
            "PLATFORM_DIR": "$(PLATFORM_HOME)/$(PLATFORM)",
            "SCRIPTS_DIR": "$(FLOW_HOME)/scripts",
            "UTILS_DIR": "$(FLOW_HOME)/util",
            "DESIGN_NICKNAME": "$(DESIGN_NAME)",
        }
        self.reading: set[str] = set()
        self.reads = self.read_size = self.depth = self.work = self.steps = 0
        self.limits: set[str] = set()
        self.overridden: dict[str, str] = {}
        self.include_errors: list[str] = []
        self.blocked: str | None = None
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.downgrade = False

    def limit(self, what: str) -> None:
        if what not in self.limits:
            self.limits.add(what)
            self.warnings.append(f"not fully checked: {what}")

    # expansion: None means unknown

    def expand(self, text: str, final: bool, notes: list[str]) -> str | None:
        try:
            return self._expand(text, final, notes, frozenset())
        except _Limit as e:
            self.limit(str(e))
            return None

    def charge(self, amount: int) -> None:
        self.work += amount
        if self.work > _MAX_WORK:
            raise _Limit("variable expansion takes too much work")

    def bounded(self, length: int) -> None:
        if length > _MAX_LENGTH:
            raise _Limit(f"a value expands to more than {_MAX_LENGTH} characters")

    def _expand(self, text: str, final: bool, notes: list[str], active: frozenset) -> str | None:
        self.charge(1 + len(text))
        if self.depth >= _MAX_DEPTH:
            raise _Limit(f"variable references are nested more than {_MAX_DEPTH} deep")
        self.depth += 1
        try:
            out, i = "", 0
            while (j := text.find("$", i)) >= 0:
                out += text[i:j]
                end = _closing(text, j + 1) if text[j + 1:j + 2] in ("(", "{") else None
                if end is None:
                    return None
                inner = text[j + 2:end]
                call = re.match(r"([^\s,]*)[\s,]\s*(.*)$", inner, re.DOTALL)
                if call:
                    value = self.function(call[1], call[2], final, notes, active)
                else:
                    name = self._expand(inner, final, notes, active)
                    value = None if name is None or ":" in name else self.value(name, final, notes, active)
                if value is None:
                    return None
                out += value
                self.charge(len(value))
                self.bounded(len(out))
                i = end + 1
            out += text[i:]
            self.bounded(len(out))
            if len(out.split()) > _MAX_WORDS:
                raise _Limit(f"a value expands to more than {_MAX_WORDS} words")
            return out
        finally:
            self.depth -= 1

    def value(self, name: str, final: bool, notes: list[str], active: frozenset) -> str | None:
        if name in active:
            return None
        active = active | {name}
        var = self.vars.get(name)
        if var is None:
            if final and name in self.late:
                return self._expand(self.late[name], final, notes, active)
            return None
        if var.unknown:
            return None
        values, length = [], 0
        for part in var.parts:
            if part.expanded:
                self.charge(1 + len(part.notes))
                notes += part.notes
                value = part.value
            else:
                value = self._expand(part.raw, final, notes, active)
            if value is None:
                return None
            values.append(value)
            length += len(value) + 1
            self.bounded(length - 1)
        return " ".join(values)

    def function(self, name: str, argument: str, final: bool, notes: list[str],
                 active: frozenset) -> str | None:
        if name not in _FUNCTIONS:
            return None
        value = self._expand(argument, final, notes, active)
        if value is None:
            return None
        words = value.split()
        if name == "dir":
            return " ".join(w[:w.rfind("/") + 1] or "./" for w in words)
        if name == "sort":
            return " ".join(sorted(set(words)))
        if name == "abspath":
            return " ".join(self.absolute(w) for w in words)
        if name == "realpath":
            return " ".join(self.realpath(w) for w in words)
        matches, length = [], 0
        for word in words:
            found = self.wildcard(word, notes)
            if found is None:
                return None
            matches += found
            length += sum(len(f) + 1 for f in found)
            self.bounded(length - 1)
        return " ".join(matches)

    def wildcard(self, pattern: str, notes: list[str]) -> list[str] | None:
        if _UNSUPPORTED.search(pattern):
            notes.append(f"{_short(pattern)}: {_UNCHECKABLE}")
            return None
        path = self.join(pattern)
        literal = _literal_prefix(path)
        seen = self.walk(literal)
        if seen.state == "image":
            return [pattern] if self.beside_config(pattern) else None
        found = self.matches(pattern)
        if found is None:
            return None
        if not found:
            if seen.state == "hidden" and os.path.isdir(literal):
                return [pattern]  # reported as not mounted when the file is checked
            notes.append(f"{pattern}: wildcard matches nothing")
        return found

    # container paths

    def join(self, word: str) -> str:
        if len(word) > _MAX_PATH:
            raise _Limit(f"a path is longer than {_MAX_PATH} characters")
        return posixpath.join(self.cwd, word)

    def absolute(self, word: str) -> str:
        return posixpath.normpath(self.join(word))

    def realpath(self, word: str) -> str:
        seen = self.walk(self.join(word))
        return seen.path if seen.state == "ok" else self.absolute(word)

    def host(self, path: str) -> Path | None:
        """Where a container path comes from on the host, or None if it is not the user's."""
        if _under(path, docker.DESIGNS):
            return self.user.home / path[len(docker.DESIGNS):].lstrip("/")
        return Path(path) if self.mounted(path) else None

    def mounted(self, path: str) -> bool:
        return any(_under(path, m) for m in self.user.mounts)

    def ancestor(self, path: str) -> bool:
        return any(str(m) != path and _under(str(m), path) for m in (docker.DESIGNS, *self.user.mounts))

    def step(self) -> None:
        self.steps += 1
        if self.steps > _MAX_STEPS:
            raise _Limit("there are too many paths to look up")

    def walk(self, path: str) -> _Seen:
        """Resolve an absolute container path one component at a time, following links as the container would."""
        pending = _components(path)[::-1]
        current, hops = "/", 0
        while pending:
            self.step()
            name = pending.pop()
            if name == "..":
                current = posixpath.dirname(current)
                continue
            entry = posixpath.join(current, name)
            host = self.host(entry)
            if host is None:
                if not (self.ancestor(entry) or _in_image(entry)):
                    return _Seen("hidden", posixpath.join(entry, *pending[::-1]), hops > 0)
            elif os.path.islink(host):
                hops += 1
                if hops > _MAX_HOPS:
                    return _Seen("missing", entry, True)
                target = os.readlink(host)
                if target.startswith("/"):
                    current = "/"
                pending += _components(target)[::-1]
                continue
            elif not (os.path.isdir(host) if pending else os.path.exists(host)):
                return _Seen("missing", entry, hops > 0)
            current = entry
        if self.host(current) is None:
            return _Seen("image" if _in_image(current) else "hidden", current, hops > 0)
        return _Seen("ok", current, hops > 0)

    def matches(self, pattern: str) -> list[str] | None:
        """What a wildcard finds, spelled as make would, or None if that means listing a directory
        that is not the user's."""
        pattern = re.sub(r"/+$", "/", pattern)
        found, magic = [""], False
        for piece in re.findall(r"[^/]*/+|[^/]+", pattern):
            name = piece.rstrip("/")
            separator = piece[len(name):]
            magic = bool(_MAGIC.search(name))
            if not magic:
                found = [f + piece for f in found]
                continue
            glob = name.replace("[^", "[!")
            listed = []
            for directory in found:
                seen = self.walk(self.join(directory))
                host = self.host(seen.path) if seen.state == "ok" else None
                if host is None:
                    if seen.state == "image" or (seen.state == "hidden" and self.ancestor(seen.path)):
                        return None
                    continue
                try:
                    with os.scandir(host) as entries:
                        for entry in entries:
                            self.step()
                            if (fnmatch.fnmatchcase(entry.name, glob)
                                    and (name.startswith(".") or not entry.name.startswith("."))):
                                listed.append(directory + entry.name + separator)
                                if len(listed) > _MAX_WORDS:
                                    raise _Limit(f"a wildcard matches more than {_MAX_WORDS} files")
                except (NotADirectoryError, PermissionError):
                    continue
            found = listed
        out = []
        for match in found:
            if match.endswith("/") and not self.directory(match):
                if magic:
                    continue
                match = match.rstrip("/")
            if self.present(self.join(match)):
                out.append(match)
        return sorted(out)

    def directory(self, word: str) -> bool:
        seen = self.walk(self.join(word))
        return seen.state == "ok" and os.path.isdir(self.host(seen.path))

    def present(self, path: str) -> bool:
        """Whether the path exists, or is a link that leads nowhere."""
        if self.walk(path).state == "ok":
            return True
        directory, name = posixpath.split(path)
        seen = self.walk(directory)
        host = self.host(seen.path) if seen.state == "ok" else None
        return host is not None and os.path.lexists(host / name)

    def beside_config(self, word: str) -> bool:
        if self.user.make_dir is not None or word.startswith("/"):
            return False
        return bool(self.matches(posixpath.join(str(self.user.config.parent), word)))

    def inspect(self, word: str) -> tuple[str, str | None] | None:
        """(host path, what is wrong or None), or None if the path cannot be checked."""
        path = self.join(word)
        shown = posixpath.normpath(path)
        shown = str(self.host(shown) or shown)
        found = [(path, self.walk(path))]
        if found[0][1].state != "ok" and _MAGIC.search(word):
            matches = self.matches(path)
            if matches is None:
                return None
            found = [(m, self.walk(m)) for m in matches] or found
        unknown = False
        for match, seen in found:
            if seen.state == "image" and not seen.linked:
                if not self.beside_config(word):
                    unknown = True
                    continue
                return shown, (f"relative to flow/, but exists next to {self.user.config.name}; "
                               f"add --make-dir {self.user.config.parent}")
            problem = self.problem(match, seen)
            if problem is None and seen.state == "image":
                unknown = True
            elif problem:
                return shown, problem
        return None if unknown else (shown, None)

    def problem(self, path: str, seen: _Seen) -> str | None:
        if seen.state == "ok":
            return None
        if seen.state != "missing":
            # "//" would hide the designs prefix; ".." stays, for the host to resolve after its links
            flat = "/" + "/".join(_components(path))
            on_host = self.host(flat) or Path(flat)
            if os.path.exists(on_host):
                real = os.path.realpath(on_host)
                if seen.state == "image":
                    if _in_image(real):
                        return None
                    if self.mounted(real):
                        return ("is a link that leads out of the mounted directories in the container; "
                                "use an absolute link or copy the file")
                if not self.mounted(real):
                    return self.not_mounted(real)
                if os.path.exists(seen.path):
                    return self.not_mounted(seen.path)
                return "is a link that does not resolve in the container"
            if seen.state == "image":
                return None
            literal = _literal_prefix(seen.path)
            if os.path.exists(literal if literal != seen.path else seen.path):
                return self.not_mounted(literal)
        problem = "not found"
        normal = posixpath.normpath(path)
        if _under(normal, docker.DESIGNS):
            rel = Path(normal).relative_to(docker.DESIGNS)
            if rel.parts and not os.path.exists(self.user.home / rel.parts[0]):
                problem += "; set --design-home"
        return problem

    def not_mounted(self, path: str) -> str:
        add = path if os.path.isdir(path) else posixpath.dirname(path)
        return f"exists but is not mounted; add --mount-dir {add}"

    # parsing

    def read(self, key: str, file: Path, name: str, conditional: int = 0) -> None:
        if key in self.reading:
            return
        with open(file, encoding="utf-8", errors="replace") as f:
            content = f.read(_MAX_FILE + 1)
        self.reads += 1
        self.read_size += len(content)
        if self.reads > _MAX_READS or len(content) > _MAX_FILE or self.read_size > _MAX_TOTAL:
            self.limit(f"{name} not read: too many or too large makefiles")
            self.downgrade = True
            return
        self.reading.add(key)
        in_rule, define = False, 0
        for number, line in _logical_lines(content):
            if len(line) > _MAX_LINE:
                self.limit(f"{name}:{number} is longer than {_MAX_LINE} characters")
                self.downgrade = True
                continue
            text = re.sub(r"(?<!\\)#.*", "", line).replace("\\#", "#").strip()
            words = text.split()
            first = words[0] if words else ""
            where = f"{name}:{number}"
            if re.search(r"\$[({]eval\b", text) and not (in_rule and line.startswith("\t")):
                self.warnings.append(f"{where}: $(eval) content is not read and may override the change")
            if define:
                define += bool(_DEFINE_RE.match(text)) - (first == "endef")
                if m := _ASSIGN_RE.match(text):
                    self.mark_unknown(m["name"])
                continue
            if not text or (in_rule and line.startswith("\t")):
                continue
            if m := _DEFINE_RE.match(text):
                self.mark_unknown(m[1], where if "override" in m[0].split() else None)
                define = 1
            elif first in _CONDITIONALS:
                conditional += 1
            elif first == "endif":
                conditional -= 1
            elif first == "else":
                continue
            elif m := _ASSIGN_RE.match(text):
                in_rule = False
                self.assign(m, where, conditional > 0)
            elif m := _INCLUDE_RE.match(text):
                in_rule = False
                self.include(m[1] == "include", m[2], where, conditional)
            else:
                if re.search(r"\$[({](eval|foreach)\b", text):
                    self.downgrade = True
                if first == "undefine":
                    for variable in words[1:]:
                        self.mark_unknown(variable)
                elif words[:2] == ["override", "undefine"]:
                    for variable in words[2:]:
                        self.mark_unknown(variable, where)
                in_rule = first not in ("export", "unexport", "vpath") and _has_rule_colon(text)
        self.reading.discard(key)

    def mark_unknown(self, name: str, override: str | None = None) -> None:
        var = self.vars.get(name)
        if override:
            self.overridden[name] = override
        if override or var is None or not var.fixed:
            self.vars[name] = _Var([], unknown=True, fixed=var is not None and var.fixed)

    def assign(self, m: re.Match, where: str, conditional: bool) -> None:
        name = self.expand(m["name"], False, [])
        if name is None:
            return
        override = "override" in m["mods"].split()
        var = self.vars.get(name)
        if var is not None and var.fixed and not override:
            return
        op = m["op"]
        if op == "?=" and var is not None and not conditional:
            return
        if override:
            self.overridden[name] = where
        fixed = (var is not None and var.fixed) or (override and not conditional)
        if conditional or op == "!=":
            self.vars[name] = _Var([], unknown=True, fixed=fixed)
            return
        if op == "+=" and var is not None:
            if not var.unknown:
                var.parts += self.parts(m["value"], where, var.simple)
            var.fixed = fixed
            return
        simple = op in (":=", "::=")
        self.vars[name] = _Var(self.parts(m["value"], where, simple), simple=simple, fixed=fixed)

    def parts(self, value: str, where: str, simple: bool) -> list[_Part]:
        out = []
        for token in _tokens(value):
            if simple:
                notes: list[str] = []
                expanded = self.expand(token, False, notes)
                out.append(_Part(token, where, True, expanded, tuple(notes)))
            else:
                out.append(_Part(token, where))
        return out

    def include(self, required: bool, argument: str, where: str, conditional: int) -> None:
        notes: list[str] = []
        value = self.expand(argument, False, notes)
        if value is None:
            why = next((n for n in notes if n.endswith(_UNCHECKABLE)), "cannot be worked out")
            self.skip_include(where, argument, why)
            return
        for word in value.split():
            if _UNSUPPORTED.search(word):
                self.skip_include(where, word, _UNCHECKABLE)
                continue
            try:
                # like make, a pattern that matches nothing stays as a file name
                names = (self.matches(word) if _MAGIC.search(word) else None) or [word]
                for name in names:
                    self.include_one(required, name, where, conditional)
            except _Limit as e:
                self.limit(str(e))
                self.skip_include(where, word, "a limit of the check was reached")

    def include_one(self, required: bool, word: str, where: str, conditional: int) -> None:
        seen = self.inspect(word)
        if seen is None:
            self.skip_include(where, word, "is in the image")
            return
        shown, problem = seen
        resolved = self.walk(self.join(word))
        host = self.host(resolved.path) if resolved.state == "ok" else None
        if problem is None and host is not None and os.path.isfile(host):
            try:
                self.read(resolved.path, host, posixpath.basename(word), conditional)
                return
            except PermissionError:
                if not required:
                    return
                problem = "cannot be read"
        if conditional or not required:
            if problem is None or not problem.startswith("not found"):
                self.skip_include(where, word, problem or "is not a file")
        else:
            self.include_errors.append(f"include ({where}): {word} -> {shown}: {problem or 'not a file'}")
            self.downgrade = True

    def skip_include(self, where: str, word: str, why: str) -> None:
        self.warnings.append(f"include ({where}): {_short(word)} not read: {why}")
        self.downgrade = True

    # report

    def check_files(self) -> tuple[int, tuple[str, ...]]:
        checked, unchecked = 0, {}
        for name, var in self.vars.items():
            if not name.endswith(_SUFFIXES):
                continue
            if var.unknown:
                unchecked[name] = None
            for part in var.parts:
                notes = list(part.notes)
                value = part.value if part.expanded else self.expand(part.raw, True, notes)
                self.warnings += [f"{name} ({part.where}): {n}" for n in notes]
                if value is None:
                    unchecked[name] = None
                    continue
                for word in value.split():
                    if word.startswith("-"):
                        continue
                    if _UNSUPPORTED.search(word):
                        self.warnings.append(f"{name} ({part.where}): {_short(word)}: {_UNCHECKABLE}")
                        unchecked[name] = None
                        continue
                    try:
                        seen = self.inspect(word)
                    except _Limit as e:
                        self.limit(str(e))
                        seen = None
                    if seen is None:
                        unchecked[name] = None
                        continue
                    checked += 1
                    host, problem = seen
                    if problem:
                        sink = self.errors if name in _REQUIRED else self.warnings
                        sink.append(f"{name} ({part.where}): {_short(part.raw)} -> {host}: {problem}")
        return checked, tuple(unchecked)

    def check_names(self, platform: str, design: str) -> None:
        for flag, given, variable in (("--platform", platform, "PLATFORM"),
                                      ("--design", design, "DESIGN_NICKNAME")):
            value = self.expand(f"$({variable})", True, [])
            where = self.overridden.get(variable)
            if value is None:
                if where:
                    self.warnings.append(f"{where}: override {variable} may not agree with {flag}")
            elif value.strip() != given:
                source = "DESIGN_NICKNAME (else DESIGN_NAME)" if flag == "--design" else variable
                # an override is certain even when an include was not read
                sink = self.include_errors if where else self.errors
                sink.append(f"{flag} is {given!r} but {self.user.config.name} gives "
                            f"{source} {_short(value.strip())!r}")

    def check_overrides(self, make_vars: dict[str, str], changed: str | None) -> None:
        for name in dict.fromkeys(["FLOW_VARIANT", changed]):
            if name not in self.overridden or name not in make_vars:
                continue
            where, value = self.overridden[name], self.expand(f"$({name})", True, [])
            if value is None:
                self.warnings.append(f"{where}: override {name} may replace the value {make_vars[name]!r}")
            elif value.strip() != make_vars[name]:
                message = (f"{where}: override {name} gives {_short(value.strip())!r}, so "
                           f"{name}={make_vars[name]} would not take effect; remove 'override'")
                self.include_errors.append(message)
                if name == changed:
                    self.blocked = message
        if "WORK_HOME" in self.overridden:
            self.warnings.append(f"{self.overridden['WORK_HOME']}: override WORK_HOME can send output away "
                                 f"from the work directory")


def _printable(messages: list[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(m.encode("utf-8", "backslashreplace").decode() for m in messages))


def check(user: docker.UserDesign, platform: str, design: str, make_vars: dict[str, str],
          changed: str | None = None) -> Report:
    files = _Makefiles(user, make_vars)
    if user.make_dir:
        # ORFS reads it with -include
        files.include(False, "settings.mk", "Makefile", 0)
    try:
        files.read(str(user.config), user.config, user.config.name)
    except PermissionError:
        files.include_errors.append(f"{user.config} cannot be read")
    files.check_names(platform, design)
    files.check_overrides(make_vars, changed)
    checked, unchecked = files.check_files()
    errors, warnings = files.errors, files.warnings
    if files.downgrade:
        errors, warnings = [], warnings + errors
    blocked = _printable([files.blocked])[0] if files.blocked else None
    return Report(_printable(files.include_errors + errors), _printable(warnings), checked, unchecked, blocked)
