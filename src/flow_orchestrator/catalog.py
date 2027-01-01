"""Catalog of known message ids: what they mean, likely causes and what to try.

Every item comes from reading the OpenROAD and ORFS sources. An item that is
reasoned rather than stated in a source is marked inferred. The README
holds the compact table (`flow-orch catalog --compact`) and docs/messages.md
holds the full table (`flow-orch catalog --markdown`); both are generated from
this module.
"""

from __future__ import annotations

from dataclasses import dataclass

from .model import Severity

CATEGORIES: dict[str, str] = {
    "input": "A file the flow reads (RTL, SDC or a Tcl script) is wrong or broken.",
    "config": "Flow settings contradict each other or the platform.",
    "capacity": "The design does not fit the space or routing resources it was given.",
    "timing": "The design does not meet its timing constraints.",
    "notice": "A warning that does not stop the flow by itself; whether it matters depends on the design.",
}

NO_FIX = "No documented fix"
NO_CAUSE = "Not traced in the sources"


@dataclass(frozen=True)
class Item:
    text: str
    inferred: bool = False


@dataclass(frozen=True)
class Entry:
    id: str
    severity: Severity
    category: str
    meaning: str
    causes: tuple[Item, ...]
    fixes: tuple[Item, ...]
    source: str
    short: str
    try_short: str = ""


def _d(text: str) -> Item:
    return Item(text)


def _i(text: str) -> Item:
    return Item(text, inferred=True)


E, W = Severity.ERROR, Severity.WARNING

_FIXED_AREA = _i("For a design that sets DIE_AREA and CORE_AREA, enlarge those instead: adding CORE_UTILIZATION as well stops the floorplan")

ENTRIES: tuple[Entry, ...] = (
    Entry(
        "TCL-ERROR", E, "input",
        "A Tcl script stopped with an uncaught error. This id is made up by this tool; the text starts with the script name and line number.",
        (
            _i("A setting points at the wrong file, such as an SDC_FILE or PDN_TCL that is not an SDC or power-grid script"),
            _i("A broken command in a Tcl, SDC or config script"),
        ),
        (_i("Open the script at the line named in the message, and check the setting that points to that file"),),
        "This tool's ingest: Tcl Error lines that name a script and line but carry no bracketed id. Not an OpenROAD id",
        "A Tcl script stopped with an uncaught error (tool-made id)",
        "Open the script at the line named in the message",
    ),
    Entry(
        "YOSYS-ERROR", E, "input",
        "Synthesis (Yosys) stopped with an error. This id is made up by this tool; the text after it is Yosys's own and can name the file and line.",
        (
            _i("A wrong file in a design setting, such as a non-Verilog file listed in VERILOG_FILES"),
            _i("A syntax or content error in the RTL or another file Yosys reads"),
        ),
        (_i("Open the file and line named in the message, and check which setting points Yosys at that file"),),
        "This tool's ingest: Yosys ERROR lines without a message id. Not an OpenROAD id",
        "Synthesis (Yosys) stopped with an error (tool-made id)",
        "Open the file and line named in the message",
    ),
    Entry(
        "SCRIPT-ERROR", E, "input",
        "A flow script printed [ERROR] with no message id, as ORFS's def2stream.py does. This id is made up by this tool; the text is the script's own.",
        (_i("For a cell with no matching GDS/OAS cell, the GDS files given to the flow (GDS_FILES, ADDITIONAL_GDS) do not cover every LEF cell"),),
        (_i("Check the files the message is about, and the settings that list them"),),
        "This tool's ingest: [ERROR] lines without a message id; ORFS flow/util/def2stream.py. Not an OpenROAD id",
        "A flow script printed an error without an id (tool-made id)",
        "Check the files the message is about",
    ),
    Entry(
        "DRT-0155", E, "config",
        "Detailed routing found a global-route guide on a layer outside the range it is allowed to route on.",
        (
            _d("The guide's layer is outside the allowed routing layers, which ORFS sets from MIN_ROUTING_LAYER and MAX_ROUTING_LAYER"),
            _i("The guide may be for a clock net routed from MIN_CLK_ROUTING_LAYER, which is below a raised MIN_ROUTING_LAYER"),
        ),
        (_i("Keep MIN_CLK_ROUTING_LAYER at or above MIN_ROUTING_LAYER. nangate45 and sky130hs ignore these in config.mk, so use the make line"),),
        "OpenROAD src/drt/src/io/GuideProcessor.cpp (DRT 155); ORFS set_routing_layers -signal call, Makefile and config.mk of platforms nangate45 and sky130hs",
        "A global-route guide uses a layer outside the allowed range",
        "Keep MIN_CLK_ROUTING_LAYER no lower than MIN_ROUTING_LAYER",
    ),
    Entry(
        "ODB-0137", E, "config",
        "The clock routing layer range is empty: its lowest layer is not below its highest. Equal layers also fail, despite the wording.",
        (
            _d("The minimum clock routing layer is the same as or above the maximum clock routing layer"),
            _i("On nangate45 the clock range is MIN_CLK_ROUTING_LAYER (metal4) to MAX_ROUTING_LAYER, so a MAX_ROUTING_LAYER of metal4 or below fails"),
        ),
        (_i("Keep MIN_CLK_ROUTING_LAYER below MAX_ROUTING_LAYER. nangate45 and sky130hs ignore both in config.mk, so set them on the make line"),),
        "OpenROAD src/odb/src/swig/tcl/odb.tcl (proc define_clock_layer_range); ORFS Makefile, flow/platforms/nangate45/fastroute.tcl, and config.mk of platforms nangate45 and sky130hs",
        "The clock routing layer range is empty (min not below max)",
        "Keep MIN_CLK_ROUTING_LAYER below MAX_ROUTING_LAYER",
    ),
    Entry(
        "DPL-0036", E, "capacity",
        "Detailed placement could not find a legal position for some cells. The DPL-0035 lines logged just before it name them.",
        (
            _i("The core is nearly full, so few legal positions are left (see the DPL-0006 utilization logged before the error)"),
            _i("The space around those cells is blocked, for example by macros or placement blockages, even though the core is not full"),
        ),
        (
            _i("If the DPL-0006 utilization is high, lower CORE_UTILIZATION or use a larger core"),
            _i("Otherwise look at where the DPL-0035 cells sit and what blocks the space around them"),
            _FIXED_AREA,
        ),
        "OpenROAD src/dpl/src/Opendp.cpp (DPL 34/35/36); ORFS flow/scripts/detail_place.tcl",
        "Detailed placement found no legal spot for some cells",
        "If full, enlarge CORE_AREA if set, else lower utilization",
    ),
    Entry(
        "DPL-0038", E, "capacity",
        "Detailed placement gave up: the movable cells plus the fixed cells inside the core need more than 100% of the core area.",
        (
            _d("The core is too small for the cell area, counting fixed instances such as macros and tap cells"),
            _i("At CTS, buffers added by repair and clock tree synthesis can push an already dense core over 100%"),
        ),
        (_i("Reduce cell area relative to the core: lower CORE_UTILIZATION or use a larger core"), _FIXED_AREA),
        "OpenROAD src/dpl/src/Opendp.cpp (DPL 38); ORFS flow/scripts/cts.tcl",
        "Detailed placement gave up: cells need over 100% of the core",
        "Lower CORE_UTILIZATION or enlarge CORE_AREA",
    ),
    Entry(
        "FLW-0024", E, "capacity",
        "ORFS refused to start global or macro placement because the computed placement density is above 1.0.",
        (
            _d("The computed density (minimum density plus a share of the free space set by PLACE_DENSITY_LB_ADDON, plus 0.01) is above 1.0"),
            _i("A high add-on is enough: it fails if (1 - minimum density) x (1 - add-on) is under 0.01, so 0.99 fails almost any design"),
        ),
        (
            _i("Lower CORE_UTILIZATION or PLACE_DENSITY_LB_ADDON, or unset the add-on so PLACE_DENSITY is used"),
            _d("The message asks you to check that PLACE_DENSITY_LB_ADDON is between 0 and 0.99"),
            _FIXED_AREA,
        ),
        "ORFS flow/scripts/util.tcl (proc place_density_with_lb_addon) and flow/scripts/variables.yaml",
        "ORFS refused placement: computed density is above 1.0",
        "Lower PLACE_DENSITY_LB_ADDON, or unset it",
    ),
    Entry(
        "GPL-0301", E, "capacity",
        "Global placement stopped because the utilization it computed is above 100%.",
        (
            _i("The core is too small for the cell area, for example because CORE_UTILIZATION is very high"),
            _i("Cell padding (CELL_PAD_IN_SITES_GLOBAL_PLACEMENT) counts toward the cell area too"),
        ),
        (_i("Lower CORE_UTILIZATION or use a larger core"), _FIXED_AREA),
        "OpenROAD src/gpl/src/placerBase.cpp (GPL 301 and cell padding)",
        "Global placement stopped: utilization is above 100%",
        "Lower CORE_UTILIZATION or enlarge CORE_AREA",
    ),
    Entry(
        "GRT-0116", E, "capacity",
        "Global routing finished with congestion (overflow). An error unless congestion is allowed or CUGR is used, when it is warning GRT-0115.",
        (
            _d("Routing demand exceeds the available track capacity in some regions"),
            _d("A high layer adjustment removes routing capacity. It comes from the FASTROUTE_TCL script, or from ROUTING_LAYER_ADJUSTMENT if none is set"),
            _i("A dense placement, for example a high CORE_UTILIZATION (not stated in the sources)"),
        ),
        (
            _d("Lower the adjustment in a copy of the FASTROUTE_TCL script passed as FASTROUTE_TCL, or ROUTING_LAYER_ADJUSTMENT if no script is set"),
            _d("Through GLOBAL_ROUTE_ARGS (it replaces the defaults), raise -congestion_iterations. -allow_congestion fails at a later reroute in ORFS"),
            _d("Look at the congestion regions in the DRC Viewer or congestion.rpt, and debug with make global_route_issue"),
        ),
        "OpenROAD src/grt/src/GlobalRouter.cpp (GRT 115/116), GlobalRouter.tcl and grt README; ORFS variables.yaml, floorplan.tcl, global_route.tcl, and fastroute.tcl of platforms nangate45, asap7 and sky130hd",
        "Global routing finished with congestion (overflow)",
        "Lower the layer adjustment in a copy of FASTROUTE_TCL",
    ),
    Entry(
        "RSZ-0062", W, "timing",
        "After repair_timing, the worst setup slack is still below the target margin, so some setup violations remain.",
        (_d("Paths stay slower than the constraints allow, given the SDC clock period, the setup slack margin, the netlist and the placement"),),
        (),
        "OpenROAD src/rsz/src/policy/OptimizationPolicy.cc (RSZ 62)",
        "Setup violations remain after repair_timing",
    ),
    Entry(
        "EST-0027", W, "notice",
        "A repair command ran before parasitics were estimated, so wire load models were used.",
        (_d("repair_design, repair_timing or repair_clock_nets ran before estimate_parasitics"),),
        (),
        "OpenROAD src/est/src/EstimateParasitics.tcl (EST 27) and src/rsz/src/Resizer.tcl",
        "Repair ran without parasitics, so wire load models were used",
    ),
    Entry(
        "EST-0350", W, "notice",
        "While building parasitics from the route, a pin had no routed connection.",
        (),
        (),
        "OpenROAD src/est/src/MakeWireParasitics.cpp (EST 350)",
        "A pin had no routed connection when building parasitics",
    ),
    Entry(
        "GPL-0302", W, "notice",
        "The target placement density was too low for the free area, so the placer raised it to the design's uniform density.",
        (
            _d("PLACE_DENSITY is set lower than the design needs"),
            _i("A high CORE_UTILIZATION raises the density the design needs"),
        ),
        (_d("The placer adjusts it itself, and variables.yaml says to use the recommended minimum density from the log"),),
        "OpenROAD src/gpl/src/nesterovBase.cpp (GPL 302); ORFS variables.yaml (PLACE_DENSITY)",
        "Target density too low, so the placer raised it",
        "The placer adjusts it, and the log has a recommended minimum",
    ),
    Entry(
        "GRT-0246", W, "notice",
        "Antenna repair did not run because no usable diode cell (CORE ANTENNACELL with diffusion area) was found.",
        (_d("No loaded cell of class CORE ANTENNACELL has a pin with antenna diffusion area above zero"),),
        (),
        "OpenROAD src/grt/src/GlobalRouter.cpp (GRT 246) and RepairAntennas.cpp",
        "Antenna repair skipped: no usable diode cell found",
    ),
    Entry(
        "IFP-0028", W, "notice",
        "The core area's lower-left corner was moved up to the next site-grid point. This is a snap, not a failure.",
        (
            _d("The requested lower-left corner is not on the site grid"),
            _i("An explicit CORE_AREA or CORE_MARGIN that puts the lower-left corner off the grid"),
        ),
        (),
        "OpenROAD src/ifp/src/InitFloorplan.cc (IFP 28); ORFS variables.yaml (CORE_AREA, CORE_MARGIN)",
        "Core corner snapped to the site grid, not a failure",
    ),
    Entry(
        "ORD-0012", W, "notice",
        "OpenROAD runs in hierarchical mode (-hier), which the message calls in development and not for production use.",
        (
            _d("OPENROAD_HIERARCHICAL is set, so ORFS passes -hier"),
            _i("The loaded database may already contain hierarchy"),
        ),
        (_i("Leave OPENROAD_HIERARCHICAL at its default of 0 unless hierarchical mode is wanted"),),
        "OpenROAD src/OpenRoad.cc (ORD 11/12); ORFS variables.yaml (OPENROAD_HIERARCHICAL)",
        "OpenROAD runs in hierarchical mode (-hier)",
        "Leave OPENROAD_HIERARCHICAL at 0 unless -hier is wanted",
    ),
    Entry(
        "RSZ-0104", W, "notice",
        "A buffering or repair step skipped a net that has only one pin (a dangling net). It does not stop the flow.",
        (_d("The net has a single terminal in the netlist"),),
        (_d("The message asks you to check whether the dangling net is intended"),),
        "OpenROAD src/rsz/src/BufferedNet.cc (RSZ 104; the id is also reused for an unrelated INFO message)",
        "A one-pin (dangling) net was skipped, the flow continues",
        "The message asks to check the dangling net is intended",
    ),
)

_BY_ID: dict[str, Entry] = {e.id: e for e in ENTRIES}


def lookup(code: str, severity: Severity) -> Entry | None:
    e = _BY_ID.get(code)
    if e is None or e.severity != severity:
        return None
    return e


def _causes(e: Entry, fmt) -> list[str]:
    return [fmt(i) for i in e.causes] or [NO_CAUSE]


def _fixes(e: Entry, fmt) -> list[str]:
    out = [fmt(i) for i in e.fixes]
    if all(i.inferred for i in e.fixes):
        out.insert(0, NO_FIX)
    return out


def _plain(i: Item) -> str:
    return f"(inferred) {i.text}" if i.inferred else i.text


def _md(i: Item) -> str:
    return f"*(inferred)* {i.text}" if i.inferred else i.text


def try_text(e: Entry) -> str:
    return "; ".join(_fixes(e, _plain))


def hint_lines(e: Entry) -> list[str]:
    return [
        f"category: {e.category}",
        f"meaning: {e.meaning}",
        f"likely cause: {'; '.join(_causes(e, _plain))}",
        f"what to try: {try_text(e)}",
    ]


def short_advice(e: Entry) -> str:
    return _plain(Item(e.try_short, e.fixes[0].inferred)) if e.fixes else NO_FIX


def short_lines(e: Entry) -> list[str]:
    return [f"meaning: {e.meaning}", f"what to try: {short_advice(e)}"]


def _ordered() -> list[Entry]:
    order = list(CATEGORIES)
    return sorted(ENTRIES, key=lambda x: (order.index(x.category), x.id))


def to_markdown() -> str:
    lines = ["**Categories**", ""]
    lines += [f"- **{name}**: {text}" for name, text in CATEGORIES.items()]
    lines += [
        "",
        "| ID | Category | What it means | Likely causes | What to try |",
        "| --- | --- | --- | --- | --- |",
    ]
    for e in _ordered():
        lines.append(
            f"| `{e.id}`<br>{e.severity.name.lower()} | {e.category} | {e.meaning} | "
            f"{'<br>'.join(_causes(e, _md))} | {'<br>'.join(_fixes(e, _md))} |"
        )
    return "\n".join(lines) + "\n"


def _try_cell(e: Entry) -> str:
    parts = []
    if all(i.inferred for i in e.fixes):
        parts.append(NO_FIX)
    if e.fixes:
        parts.append(_md(Item(e.try_short, e.fixes[0].inferred)))
    return "; ".join(parts)


def to_markdown_compact() -> str:
    lines = [
        "| ID | Category | Meaning | First thing to try |",
        "| --- | --- | --- | --- |",
    ]
    for e in _ordered():
        lines.append(
            f"| `{e.id}` {e.severity.name.lower()} | {e.category} | {e.short} | {_try_cell(e)} |"
        )
    return "\n".join(lines) + "\n"


def to_text() -> str:
    out = []
    for e in ENTRIES:
        out.append(f"{e.id} ({e.severity.name.lower()})")
        out += [f"    {l}" for l in hint_lines(e)]
        out.append(f"    source: {e.source}")
    return "\n".join(out) + "\n"
