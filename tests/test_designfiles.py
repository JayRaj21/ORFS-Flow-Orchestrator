import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from flow_orchestrator import designfiles
from flow_orchestrator.runner import docker

P = "nangate45"


def _write(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _check(config, home=None, mounts=(), make_dir=None, design="chip", make_vars=None):
    user = docker.user_design(config, P, home, list(mounts), make_dir)
    return designfiles.check(user, P, design, make_vars or {})


def _standard(tmp_path, extra=""):
    home = tmp_path / "home"
    _write(home, {
        "src/chip/a.sv": "", "src/chip/b.v": "", "src/chip/inc/x.svh": "",
        f"{P}/chip/constraint.sdc": "",
        f"{P}/chip/config.mk": f"""export DESIGN_NICKNAME = chip
export DESIGN_NAME = chip_core
export PLATFORM    = {P}
export VERILOG_FILES = $(sort $(wildcard $(DESIGN_HOME)/src/chip/*.sv)) \\
    $(DESIGN_HOME)/src/chip/b.v
export VERILOG_INCLUDE_DIRS = \\
\t$(DESIGN_HOME)/src/chip/inc/
export SDC_FILE = $(DESIGN_HOME)/$(PLATFORM)/$(DESIGN_NICKNAME)/constraint.sdc  # comment
{extra}
""",
    })
    return home / P / "chip" / "config.mk"


def _flat(tmp_path, body):
    flat = tmp_path / "flat"
    _write(flat, {"gcd.v": "", "constraint.sdc": "",
                  "config.mk": f"DESIGN_NAME = gcd\nDESIGN_NICKNAME = chip\nPLATFORM = {P}\n{body}\n"})
    return flat / "config.mk"


def test_standard_layout(tmp_path):
    report = _check(_standard(tmp_path))
    assert (report.errors, report.warnings, report.unchecked) == ((), (), ())
    assert report.checked == 4


def test_flat_layout_with_make_dir(tmp_path):
    other = tmp_path / "other"
    _write(other, {"pdn.tcl": ""})
    config = _flat(tmp_path, f"VERILOG_FILES = $(dir $(DESIGN_CONFIG))gcd.v\nSDC_FILE=./constraint.sdc\n"
                             f"PDN_TCL = {other}/pdn.tcl\nTAPCELL_TCL = $(PLATFORM_DIR)/tapcell.tcl")
    report = _check(config, mounts=[other], make_dir=config.parent)
    assert (report.errors, report.warnings, report.unchecked) == ((), (), ("TAPCELL_TCL",))
    assert report.checked == 3

    report = _check(config, mounts=[other])
    assert report.errors == (f"SDC_FILE (config.mk:5): ./constraint.sdc -> /OpenROAD-flow-scripts/flow/constraint.sdc: "
                             f"relative to flow/, but exists next to config.mk; add --make-dir {config.parent}",)

    report = _check(config, make_dir=config.parent)
    assert report.errors == ()
    assert report.warnings == (f"PDN_TCL (config.mk:6): {other}/pdn.tcl -> {other}/pdn.tcl: "
                               f"exists but is not mounted; add --mount-dir {other}",)


def test_relative_designs_references(tmp_path):
    config = _standard(tmp_path, f"include designs/{P}/chip/more.mk")
    (config.parent / "more.mk").write_text(f"ADDITIONAL_LEFS = ./designs/{P}/chip/m.lef\n")
    report = _check(config)
    assert report.errors == ()
    assert report.warnings == (f"ADDITIONAL_LEFS (more.mk:1): ./designs/{P}/chip/m.lef -> "
                               f"{config.parent}/m.lef: not found",)


def test_missing_required_file(tmp_path):
    config = _standard(tmp_path)
    (config.parent / "constraint.sdc").rename(config.parent / "old.sdc")
    assert _check(config).errors == (
        f"SDC_FILE (config.mk:8): $(DESIGN_HOME)/$(PLATFORM)/$(DESIGN_NICKNAME)/constraint.sdc -> "
        f"{config.parent}/constraint.sdc: not found",)


def test_wrong_design_home_is_hinted(tmp_path):
    config = _standard(tmp_path)
    (tmp_path / "empty").mkdir()
    errors = _check(config, home=tmp_path / "empty").errors
    assert errors and all(e.endswith("not found; set --design-home") for e in errors)


def test_missing_include(tmp_path):
    errors = _check(_flat(tmp_path, "include $(DESIGN_CONFIG).none"), make_dir=None).errors
    assert len(errors) == 1 and errors[0].startswith("include (config.mk:4): ") and errors[0].endswith("not found")


def test_symlink_escape(tmp_path):
    _write(tmp_path / "outside", {"real.sdc": ""})
    config = _flat(tmp_path, "SDC_FILE = $(dir $(DESIGN_CONFIG))link.sdc")
    (config.parent / "link.sdc").symlink_to(tmp_path / "outside" / "real.sdc")
    assert _check(config).errors[0].endswith(f"exists but is not mounted; add --mount-dir {tmp_path / 'outside'}")
    assert _check(config, mounts=[tmp_path / "outside"]).errors == ()


@pytest.mark.parametrize("body", [
    "ifeq ($(A),1)\nSDC_FILE = /nowhere/a.sdc\nendif",
    "define SDC_FILE\n/nowhere/a.sdc\nendef",
])
def test_conditional_is_unknown(tmp_path, body):
    report = _check(_flat(tmp_path, body))
    assert (report.errors, report.unchecked) == ((), ("SDC_FILE",))


@pytest.mark.parametrize("line", [
    "include $(FLOW_HOME)/platforms/x.mk", "include $(shell echo x.mk)", "$(eval X = 1)",
])
def test_unreadable_include_downgrades(tmp_path, line):
    report = _check(_flat(tmp_path, f"SDC_FILE = /nowhere/a.sdc\n{line}"))
    assert report.errors == ()
    assert any(w.startswith("SDC_FILE (config.mk:4)") for w in report.warnings)


def test_wildcard_without_match_warns(tmp_path):
    config = _flat(tmp_path, "VERILOG_FILES := $(wildcard $(dir $(DESIGN_CONFIG))*.sv)")
    report = _check(config)
    assert report.errors == ()
    assert report.warnings == (f"VERILOG_FILES (config.mk:4): {config.parent}/*.sv: wildcard matches nothing",)


def test_immediate_assignment_does_not_see_later_defaults(tmp_path):
    report = _check(_flat(tmp_path, "SDC_FILE := $(DESIGN_HOME)/none.sdc"))
    assert (report.errors, report.unchecked) == ((), ("SDC_FILE",))


def test_command_line_overrides_file(tmp_path):
    config = _flat(tmp_path, "SDC_FILE = /nowhere/a.sdc")
    assert _check(config, make_vars={"SDC_FILE": str(config.parent / "constraint.sdc")}).errors == ()


@pytest.mark.parametrize("platform,design,expected", [
    (P, "other", "--design is 'other' but config.mk gives DESIGN_NICKNAME (else DESIGN_NAME) 'chip'"),
    ("sky130hd", "chip", "--platform is 'sky130hd' but config.mk gives PLATFORM 'nangate45'"),
])
def test_name_mismatch(tmp_path, platform, design, expected):
    user = docker.user_design(_flat(tmp_path, ""), platform, None, [], None)
    assert designfiles.check(user, platform, design, {}).errors == (expected,)


def test_nickname_defaults_to_design_name(tmp_path):
    config = _flat(tmp_path, "")
    config.write_text(f"DESIGN_NAME = gcd\nPLATFORM = {P}\n")
    assert _check(config, design="gcd").errors == ()
    assert _check(config).errors


def test_nothing_is_executed(tmp_path):
    pwned = tmp_path / "pwned"
    _check(_flat(tmp_path, f"X := $(shell touch {pwned})\nSDC_FILE != touch {pwned}\n"
                           f"$(shell touch {pwned})\nall:\n\ttouch {pwned}"))
    assert not pwned.exists()


def test_include_cycle(tmp_path):
    config = _flat(tmp_path, "include $(DESIGN_CONFIG)")
    assert _check(config).errors == ()


_CHILD = """
import json, sys
from pathlib import Path
from flow_orchestrator import designfiles
from flow_orchestrator.runner import docker
user = docker.user_design(Path(sys.argv[1]), "nangate45", None, [], None)
r = designfiles.check(user, "nangate45", "chip", {})
print(json.dumps([r.errors, r.warnings, r.unchecked]))
"""


def _check_in_time(config):
    env = {**os.environ, "PYTHONPATH": str(Path(designfiles.__file__).parents[1])}
    r = subprocess.run([sys.executable, "-c", _CHILD, str(config)], capture_output=True, text=True,
                       timeout=30, env=env)
    assert (r.returncode, r.stderr) == (0, "")
    return json.loads(r.stdout)


def _limited(warnings):
    return any(w.startswith("not fully checked: ") for w in warnings)


@pytest.mark.parametrize("value", ["/*/*/*/*/*/*/*/zz", "$(wildcard /*/*/*/*/*/*/*/zz)"])
def test_wildcard_over_unmounted_directories(tmp_path, value):
    errors, _, unchecked = _check_in_time(_flat(tmp_path, f"SDC_FILE={value}"))
    assert (errors, unchecked) == ([], ["SDC_FILE"])


def test_unmounted_directories_are_not_listed(tmp_path, monkeypatch):
    _write(tmp_path / "outside", {"a.sdc": ""})
    config = _flat(tmp_path, f"SDC_FILE = {tmp_path}/outside/*.sdc\nVERILOG_FILES = $(wildcard {tmp_path}/outside/*)")
    listed = []
    scandir = os.scandir
    monkeypatch.setattr(designfiles.os, "scandir", lambda p: listed.append(Path(p)) or scandir(p))
    errors = _check(config).errors
    assert len(errors) == 2 and all(e.endswith(f"add --mount-dir {tmp_path / 'outside'}") for e in errors)
    assert listed == []


def test_wildcard_work_is_bounded(tmp_path):
    config = _flat(tmp_path, "SDC_FILE = $(dir $(DESIGN_CONFIG))" + "*/" * 60 + "zz")
    for name in ("a", "b", "c"):
        (config.parent / name).symlink_to(config.parent)
    _, warnings, unchecked = _check_in_time(config)
    assert _limited(warnings) and unchecked == ["SDC_FILE"]


@pytest.mark.parametrize("first", ["", "xxxxxxxx "])
def test_exponential_expansion(tmp_path, first):
    body = f"A0 = {first}\n" + "".join(f"A{n} = $(A{n - 1})$(A{n - 1})\n" for n in range(1, 61))
    errors, warnings, unchecked = _check_in_time(_flat(tmp_path, body + "SDC_FILE = $(A60)"))
    assert errors == [] and _limited(warnings) and unchecked == ["SDC_FILE"]


def test_include_fan_out(tmp_path):
    config = _flat(tmp_path, "include $(dir $(DESIGN_CONFIG))f0.mk")
    for n in range(30):
        (config.parent / f"f{n}.mk").write_text(f"include {config.parent}/f{n + 1}.mk\n" * 2)
    (config.parent / "f30.mk").write_text("")
    errors, warnings, _ = _check_in_time(config)
    assert errors == [] and _limited(warnings)


@pytest.mark.parametrize("body", [
    "".join(f"A{n} = $(A{n + 1})\n" for n in range(2000)) + "SDC_FILE = $(A0)",
    "SDC_FILE = " + "$(" * 3000 + "X" + ")" * 3000,
    "SDC_FILE := " + "$(dir " * 3000 + "X" + ")" * 3000,
    "include " + "$(" * 3000 + "X" + ")" * 3000,
    "SDC_FILE = " + "a" * 200_000,
    "SDC_FILE = " + "a" * 5000,
    "x \\\n" * 200_000 + "SDC_FILE = a",
    "$(" * 40_000 + "\nSDC_FILE = $(B)",
])
def test_no_crash(tmp_path, body):
    _check_in_time(_flat(tmp_path, body))


@pytest.mark.parametrize("name", ["config.mk", "huge.mk"])
def test_huge_makefile(tmp_path, name):
    config = _flat(tmp_path, "include $(dir $(DESIGN_CONFIG))huge.mk")
    (config.parent / "huge.mk").write_text("")
    with open(config.parent / name, "ab") as f:
        f.truncate(1 << 34)
    errors, warnings, _ = _check_in_time(config)
    assert errors == [] and _limited(warnings)


@pytest.mark.parametrize("target", ["absent", "link.sdc"])
def test_dangling_or_looping_link(tmp_path, target):
    config = _flat(tmp_path, "SDC_FILE = $(dir $(DESIGN_CONFIG))link.sdc")
    (config.parent / "link.sdc").symlink_to(target)
    assert _check(config).errors[0].endswith("link.sdc: not found")


def test_relative_link_out_of_design_home(tmp_path):
    other = tmp_path / "other"
    _write(other, {"real.sdc": ""})
    config = _standard(tmp_path)
    link = config.parent / "constraint.sdc"
    link.unlink()
    link.symlink_to("../../../other/real.sdc")
    assert _check(config, mounts=[other]).errors[0].endswith("use an absolute link or copy the file")
    link.unlink()
    link.symlink_to(other / "real.sdc")
    assert _check(config, mounts=[other]).errors == ()


def test_link_chain_through_unmounted_directory(tmp_path):
    config = _flat(tmp_path, "SDC_FILE = $(dir $(DESIGN_CONFIG))link.sdc")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "hop").symlink_to(config.parent / "constraint.sdc")
    (config.parent / "link.sdc").symlink_to(tmp_path / "outside" / "hop")
    assert _check(config).errors[0].endswith(f"add --mount-dir {tmp_path / 'outside'}")


def test_unmounted_link_to_mounted_file(tmp_path):
    config = _flat(tmp_path, f"SDC_FILE = {tmp_path}/link.sdc")
    (tmp_path / "link.sdc").symlink_to(config.parent / "constraint.sdc")
    assert "exists but is not mounted" in _check(config).errors[0]


def test_parent_of_linked_directory(tmp_path):
    other = tmp_path / "other"
    _write(other, {"sub/x": "", "real.sdc": ""})
    config = _flat(tmp_path, "SDC_FILE = $(dir $(DESIGN_CONFIG))link/../real.sdc")
    (config.parent / "link").symlink_to(other / "sub")
    assert _check(config, mounts=[other]).errors == ()
    (config.parent / "real.sdc").write_text("")
    (other / "real.sdc").unlink()
    assert _check(config, mounts=[other]).errors


@pytest.mark.skipif(os.getuid() == 0, reason="root can read anything")
def test_unreadable_include(tmp_path):
    config = _flat(tmp_path, "-include $(dir $(DESIGN_CONFIG))locked.mk")
    locked = config.parent / "locked.mk"
    locked.write_text("")
    locked.chmod(0)
    report = _check(config)
    assert (report.errors, report.warnings) == ((), ())
    config.write_text(config.read_text().replace("-include", "include"))
    assert _check(config).errors[0].endswith("cannot be read")
    config.chmod(0)
    assert _check(config).errors == (f"{config} cannot be read",)


def test_missing_optional_include(tmp_path):
    assert _check(_flat(tmp_path, "-include $(dir $(DESIGN_CONFIG))none.mk")).errors == ()


def test_missing_include_in_conditional(tmp_path):
    config = _flat(tmp_path, "ifdef A\ninclude $(dir $(DESIGN_CONFIG))none.mk\nendif")
    assert _check(config).errors == ()


def test_missing_verilog_is_an_error(tmp_path):
    errors = _check(_flat(tmp_path, "VERILOG_FILES = $(dir $(DESIGN_CONFIG))none.v")).errors
    assert len(errors) == 1 and errors[0].startswith("VERILOG_FILES")


def test_settings_mk_is_read(tmp_path):
    config = _flat(tmp_path, "")
    (config.parent / "settings.mk").write_text("SDC_FILE = /nowhere/a.sdc\n")
    assert _check(config, make_dir=config.parent).errors[0].startswith("SDC_FILE (settings.mk:1)")


def _overridden(tmp_path, body, make_vars):
    user = docker.user_design(_flat(tmp_path, body), P, None, [], None)
    return designfiles.check(user, P, "chip", make_vars, "CORE_UTILIZATION")


@pytest.mark.parametrize("body", [
    "override CORE_UTILIZATION = 90", "override CORE_UTILIZATION += 90", "override export CORE_UTILIZATION := 90",
    "override FLOW_VARIANT = mine", "override DESIGN_NICKNAME = other", "override PLATFORM = sky130hd",
])
def test_conflicting_override(tmp_path, body):
    report = _overridden(tmp_path, f"{body}\ninclude $(FLOW_HOME)/x.mk",
                         {"CORE_UTILIZATION": "40", "FLOW_VARIANT": "base"})
    assert len(report.errors) == 1


@pytest.mark.parametrize("body,warned", [
    ("override CORE_UTILIZATION = 40", False),
    ("CORE_UTILIZATION = 90", False),
    ("override CORE_UTILIZATION ?= 90", False),
    ("ifdef A\noverride CORE_UTILIZATION = 90\nendif", True),
    ("override define CORE_UTILIZATION\n90\nendef", True),
    ("override WORK_HOME = /elsewhere", True),
])
def test_harmless_or_uncertain_override(tmp_path, body, warned):
    report = _overridden(tmp_path, body, {"CORE_UTILIZATION": "40"})
    assert (report.errors, bool(report.warnings)) == ((), warned)


def _files(tmp_path, names, make_dir=True):
    config = _flat(tmp_path, "")
    _write(config.parent, dict.fromkeys(names, ""))
    user = docker.user_design(config, P, None, [], config.parent if make_dir else None)
    return designfiles._Makefiles(user, {}), config.parent


@pytest.mark.parametrize("pattern,expected", [
    ("*.v", ["gcd.v", "x.v"]),
    ("./*.v", ["./gcd.v", "./x.v"]),
    (".//*.v", [".//gcd.v", ".//x.v"]),
    ("rtl", ["rtl"]),
    ("rtl//", ["rtl/"]),
    ("./rtl/", ["./rtl/"]),
    ("rtl//*.v", ["rtl//a.v"]),
    ("*/", ["lrtl/", "rtl/"]),
    ("gcd.v/", ["gcd.v"]),
    ("g*/", []),
    ("[^g]*.v", ["x.v"]),
    ("x[^y].v", []),
])
def test_wildcard_spelling(tmp_path, pattern, expected):
    files, design = _files(tmp_path, ["rtl/a.v", "x.v", ".h/a"])
    (design / "lrtl").symlink_to("rtl")
    assert files.wildcard(pattern, []) == expected


@pytest.mark.parametrize("body", [
    "VERILOG_FILES = $(dir $(DESIGN_CONFIG))$(wildcard *.v)",
    "RTL := $(wildcard rtl)\nVERILOG_FILES = $(dir $(DESIGN_CONFIG))$(RTL)/a.v",
    "SRC := $(wildcard $(dir $(DESIGN_CONFIG))rtl/)\nVERILOG_FILES = $(SRC)a.v",
    "VERILOG_FILES = $(dir $(DESIGN_CONFIG))[^x]*.v",
])
def test_wildcard_result_stays_usable(tmp_path, body):
    config = _flat(tmp_path, body)
    _write(config.parent, {"rtl/a.v": ""})
    report = _check(config, make_dir=config.parent)
    assert (report.errors, report.warnings, report.checked > 0) == ((), (), True)


def test_wildcard_on_mounted_directory(tmp_path):
    other = tmp_path / "other"
    _write(other, {"a.v": ""})
    config = _flat(tmp_path, f"SRC := $(wildcard {other})\nVERILOG_FILES = $(SRC)/a.v")
    report = _check(config, mounts=[other])
    assert (report.errors, report.warnings, report.checked) == ((), (), 1)


@pytest.mark.parametrize("body", [
    "$(eval override CORE_UTILIZATION = 95)",
    "define X\noverride CORE_UTILIZATION = 95\nendef\n$(eval $(X))",
    "Y := $(eval override CORE_UTILIZATION = 95)",
])
def test_eval_warns(tmp_path, body):
    report = _overridden(tmp_path, body, {"CORE_UTILIZATION": "40"})
    assert any(w.endswith("$(eval) content is not read and may override the change") for w in report.warnings)


def test_wildcard_skips_hidden_files(tmp_path):
    files, _ = _files(tmp_path, [".hidden.v"])
    assert files.wildcard("*.v", []) == ["gcd.v"]
    assert files.wildcard(".*.v", []) == [".hidden.v"]


def test_wildcard_finds_dangling_link(tmp_path):
    config = _flat(tmp_path, "VERILOG_FILES = $(wildcard $(dir $(DESIGN_CONFIG))l*.v)")
    (config.parent / "link.v").symlink_to("absent")
    assert _check(config).errors[0].endswith("link.v: not found")


@pytest.mark.skipif(os.getuid() == 0, reason="root can read anything")
def test_wildcard_over_unreadable_directory(tmp_path):
    config = _flat(tmp_path, "VERILOG_FILES = $(wildcard $(dir $(DESIGN_CONFIG))locked/*.v)")
    locked = config.parent / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        report = _check(config)
    finally:
        locked.chmod(0o700)
    assert report.errors == () and report.warnings[0].endswith("wildcard matches nothing")


def test_file_is_not_a_directory(tmp_path):
    config = _flat(tmp_path, "SDC_FILE = $(dir $(DESIGN_CONFIG))gcd.v/../constraint.sdc")
    assert _check(config).errors[0].endswith("not found")


def test_conditional_override_does_not_fix_value(tmp_path):
    config = _flat(tmp_path, "ifdef A\noverride SDC_FILE = a\nendif\nSDC_FILE = /nowhere/a.sdc")
    assert _check(config).errors[0].startswith("SDC_FILE (config.mk:7)")


@pytest.mark.parametrize("limit,value,body,message", [
    ("_MAX_STEPS", 3, "SDC_FILE = $(dir $(DESIGN_CONFIG))constraint.sdc", "too many paths"),
    ("_MAX_READS", 1, "include $(dir $(DESIGN_CONFIG))more.mk", "too many or too large"),
    ("_MAX_FILE", 300, "include $(dir $(DESIGN_CONFIG))more.mk", "too many or too large"),
    ("_MAX_TOTAL", 450, "include $(dir $(DESIGN_CONFIG))more.mk", "too many or too large"),
    ("_MAX_LINE", 200, "X = " + "a" * 300, "is longer than 200 characters"),
    ("_MAX_PATH", 300, "SDC_FILE = " + "a" * 400, "a path is longer than 300"),
    ("_MAX_WORDS", 5, "A = a b c d e f\nSDC_FILE = $(A)", "more than 5 words"),
    ("_MAX_WORDS", 3, "SDC_FILE = $(dir $(DESIGN_CONFIG))*.x", "more than 3 files"),
])
def test_limits(tmp_path, monkeypatch, limit, value, body, message):
    config = _flat(tmp_path, body)
    _write(config.parent, {"more.mk": "#" * 399, **{f"{n}.x": "" for n in range(4)}})
    monkeypatch.setattr(designfiles, limit, value)
    assert any(w.startswith("not fully checked: ") and message in w for w in _check(config).warnings)


def _including(tmp_path, line, files):
    config = _flat(tmp_path, f"{line}\n")
    _write(config.parent, files)
    return config


@pytest.mark.parametrize("directive", ["include", "-include", "sinclude"])
def test_wildcard_include(tmp_path, directive):
    config = _including(tmp_path, f"{directive} $(dir $(DESIGN_CONFIG))*.inc",
                        {"a.inc": "SDC_FILE = /nowhere/a.sdc\n"})
    report = _check(config)
    assert report.errors == (f"SDC_FILE (a.inc:1): /nowhere/a.sdc -> /nowhere/a.sdc: not found",)
    assert report.warnings == ()


def test_wildcard_include_reads_in_sorted_order(tmp_path):
    config = _including(tmp_path, "include $(dir $(DESIGN_CONFIG))*.inc",
                        {"b.inc": "SDC_FILE = $(dir $(DESIGN_CONFIG))constraint.sdc\n",
                         "a.inc": "override VERILOG_FILES = /nowhere/a.v\nSDC_FILE = /nowhere/a.sdc\n",
                         ".h.inc": "SDC_FILE = /nowhere/h.sdc\n"})
    errors = _check(config).errors
    assert len(errors) == 1 and errors[0].startswith("VERILOG_FILES (a.inc:1)")


def test_wildcard_include_without_match(tmp_path):
    config = _including(tmp_path, "include $(dir $(DESIGN_CONFIG))*.inc", {})
    assert _check(config).errors == (
        f"include (config.mk:4): {config.parent}/*.inc -> {config.parent}/*.inc: not found",)
    config.write_text(config.read_text().replace("include", "-include"))
    report = _check(config)
    assert (report.errors, report.warnings) == ((), ())


def test_wildcard_include_negated_class(tmp_path):
    config = _including(tmp_path, "include $(dir $(DESIGN_CONFIG))[^x].inc",
                        {"a.inc": "", "x.inc": "SDC_FILE = /nowhere/x.sdc\n"})
    report = _check(config)
    assert (report.errors, report.warnings) == ((), ())


def test_wildcard_include_of_unmounted_directory(tmp_path, monkeypatch):
    _write(tmp_path / "outside", {"a.inc": ""})
    config = _flat(tmp_path, f"include {tmp_path}/outside/*.inc")
    listed = []
    scandir = os.scandir
    monkeypatch.setattr(designfiles.os, "scandir", lambda p: listed.append(Path(p)) or scandir(p))
    errors = _check(config).errors
    assert len(errors) == 1 and errors[0].endswith(f"add --mount-dir {tmp_path / 'outside'}")
    assert listed == []


def test_wildcard_include_in_image(tmp_path):
    report = _check(_flat(tmp_path, "include $(FLOW_HOME)/platforms/*.mk"))
    assert report.errors == ()
    assert report.warnings[0].endswith("not read: is in the image")


def test_self_including_wildcard_terminates(tmp_path):
    line = "include $(dir $(DESIGN_CONFIG))*.inc\n"
    config = _including(tmp_path, line, {"a.inc": line, "b.inc": line})
    errors, warnings, _ = _check_in_time(config)
    assert (errors, warnings) == ([], [])


_UNCHECKABLE = "cannot be checked and may override the change"


@pytest.mark.parametrize("pattern", ["part[[:digit:]].mk", "part[[=1=]].mk", "part[[.1.]].mk", r"a\*.mk"])
@pytest.mark.parametrize("directive", ["include", "-include", "sinclude"])
def test_unsupported_include_pattern(tmp_path, directive, pattern):
    config = _including(tmp_path, f"{directive} $(dir $(DESIGN_CONFIG)){pattern}\nSDC_FILE = /nowhere/a.sdc",
                        {"part1.mk": "", "a*.mk": ""})
    report = _check(config)
    assert report.errors == ()
    assert report.warnings[0] == f"include (config.mk:4): {config.parent}/{pattern} not read: {_UNCHECKABLE}"


def test_override_behind_unsupported_include_pattern(tmp_path):
    config = _including(tmp_path, "-include $(dir $(DESIGN_CONFIG))part[[:digit:]].mk",
                        {"part1.mk": "override CORE_UTILIZATION = 90\n"})
    user = docker.user_design(config, P, None, [], None)
    report = designfiles.check(user, P, "chip", {"CORE_UTILIZATION": "40"}, "CORE_UTILIZATION")
    assert report.errors == ()
    assert report.warnings == (
        f"include (config.mk:4): {config.parent}/part[[:digit:]].mk not read: {_UNCHECKABLE}",)


@pytest.mark.parametrize("operator", ["=", ":="])
@pytest.mark.parametrize("pattern", ["part[[:alpha:]].v", r"a\[1].v"])
def test_unsupported_wildcard_pattern(tmp_path, operator, pattern):
    config = _flat(tmp_path, f"VERILOG_FILES {operator} $(wildcard $(dir $(DESIGN_CONFIG)){pattern})")
    report = _check(config)
    assert (report.errors, report.unchecked) == ((), ("VERILOG_FILES",))
    assert report.warnings == (f"VERILOG_FILES (config.mk:4): {config.parent}/{pattern}: {_UNCHECKABLE}",)


def test_include_of_unsupported_wildcard(tmp_path):
    config = _flat(tmp_path, r"include $(wildcard a\*.mk)")
    assert _check(config).warnings == (
        rf"include (config.mk:4): $(wildcard a\*.mk) not read: a\*.mk: {_UNCHECKABLE}",)


@pytest.mark.parametrize("pattern", ["part[[:digit:]].v", r"a\*.v"])
def test_unsupported_plain_word(tmp_path, pattern):
    config = _flat(tmp_path, f"VERILOG_FILES = $(dir $(DESIGN_CONFIG)){pattern}")
    report = _check(config)
    assert (report.errors, report.unchecked) == ((), ("VERILOG_FILES",))
    assert report.warnings == (f"VERILOG_FILES (config.mk:4): {config.parent}/{pattern}: {_UNCHECKABLE}",)
