import pytest

from flow_orchestrator import sdcperiod

CLOCK = "create_clock -name clk -period {} [get_ports clk]\n"
NANGATE45 = """current_design aes_cipher_top

set clk_name clk
set clk_port_name clk
set clk_period 0.82
set clk_io_pct 0.2

set clk_port [get_ports $clk_port_name]

create_clock -name $clk_name -period $clk_period $clk_port

set non_clock_inputs [all_inputs -no_clocks]

set_input_delay [expr $clk_period * $clk_io_pct] -clock $clk_name $non_clock_inputs
set_output_delay [expr $clk_period * $clk_io_pct] -clock $clk_name [all_outputs]
"""
ASAP7 = NANGATE45.replace("aes_cipher_top", "gcd").replace("0.82", "310")
PICORV32 = """current_design picorv32

set clk_period 3.0
set clk_port [get_ports clk]
create_clock -name clk -period $clk_period $clk_port

set non_clock_inputs [all_inputs -no_clocks]
set_input_delay [expr {$clk_period * 0.2}] -clock clk $non_clock_inputs
set_output_delay [expr {$clk_period * 0.2}] -clock clk [all_outputs]
"""


@pytest.mark.parametrize("text,asked,old", [
    (NANGATE45, 0.82, "set clk_period 0.82"),
    (ASAP7, 310, "set clk_period 310"),
    (PICORV32, 3.0, "set clk_period 3.0"),
    (CLOCK.format(10), 10, "-period 10"),
    ("set p 2\n" + CLOCK.format("${p}"), 2, "set p 2"),
    ("set period 2 ;# ns, see create_clock\n" + CLOCK.format("$period"), 2, "set period 2"),
    ("create_clock -name clk \\\n  -period 2 \\\n  [get_ports clk]\n", 2, "-period 2"),
    ("# create_clock -period 5\n" + CLOCK.format(2) + "  # set clk_period 7\n", 2, "-period 2"),
    ("set clk_period_2 9\nset clk_period 2\n" + CLOCK.format("$clk_period"), 2, "set clk_period 2"),
    (CLOCK.format(355.484), 355.484, "-period 355.484"),
    ("source util.tcl\nset p 2\n" + CLOCK.format("$p"), 2, "set p 2"),
    ("if {1} {\n  set a 1\n}\nset p 2\nset_clock_latency -source 1 clk\n" + CLOCK.format("$p"), 2, "set p 2"),
])
def test_replaced(text, asked, old):
    for ending in (text, text.replace("\n", "\r\n")):
        assert sdcperiod.replace(ending, asked, "9.999") == ending.replace(old, old.rsplit(" ", 1)[0] + " 9.999")


@pytest.mark.parametrize("text", [
    CLOCK.format("[expr 1 + 1]"),
    "set a 2\nset p $a\n" + CLOCK.format("$p"),
    CLOCK.format('"2"'),
    CLOCK.format("{2}"),
    'set p "2"\n' + CLOCK.format("$p"),
    "source clocks.sdc\n",
    CLOCK.format(2) + CLOCK.format(2),
    "if 1 { " + CLOCK.format(2).strip() + " }\n",
    "create_clock -name clk -period 2 [get_ports clk]; set a 1\n",
    "create_clock -name clk [get_ports clk]\n",
    "create_clock -period 2 -period 2 [get_ports clk]\n",
    "set p 2\nincr p\n" + CLOCK.format("$p"),
    "set p 2\nif {[info exists p]} {}\n" + CLOCK.format("$p"),
    "set p 2\nset p 2\n" + CLOCK.format("$p"),
    CLOCK.format("$p") + "set p 2\n",
    CLOCK.format("$p"),
    CLOCK.format(3),
    CLOCK.format(2000),
    "if {0} {\n" + CLOCK.format(2) + "}\n",
    "set p 2\nproc clock {} {\n" + CLOCK.format("$p") + "}\n",
    "if {0} {\nset p 2\n}\n" + CLOCK.format("$p"),
    "set p 2\nset ::p 3\n" + CLOCK.format("$p"),
    "set p 2\nputs $::p\n" + CLOCK.format("$p"),
    "set p 2\nsource other.tcl\n" + CLOCK.format("$p"),
    "set p 2\nif 1 { source other.tcl }\n" + CLOCK.format("$p"),
])
def test_refused(text):
    with pytest.raises(ValueError):
        sdcperiod.replace(text, 2, "9.999")


def test_rounding_of_the_output_sdc():
    assert sdcperiod.replace(CLOCK.format("2.00004"), 2, "3") == CLOCK.format("3")
    with pytest.raises(ValueError, match="not the 2 the run used"):
        sdcperiod.replace(CLOCK.format("2.0001"), 2, "3")
