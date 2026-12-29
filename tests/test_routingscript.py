from pathlib import Path

import pytest

from flow_orchestrator.routingscript import lower

FIXTURES = Path(__file__).parent / "fixtures"

LAYERS = "$::env(MIN_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER)"
CLOCK = "$::env(MIN_CLK_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER)"
SKY130 = (f"set_global_routing_layer_adjustment {LAYERS} 0.4\n\n"
          f"set_routing_layers -clock {CLOCK}\nset_routing_layers -signal {LAYERS}\n")
NANGATE45 = ("set_global_routing_layer_adjustment metal2-metal3 0.5\n"
             "set_global_routing_layer_adjustment metal4-$::env(MAX_ROUTING_LAYER) 0.25\n\n"
             f"set_routing_layers -signal {LAYERS} -clock {CLOCK}\n")


def test_sky130hd_shape():
    assert lower(SKY130, 40.0, "0.2") == SKY130.replace("0.4", "0.2")


def test_every_adjustment_above_the_value_is_lowered():
    assert lower(NANGATE45, 50.0, "0.2") == NANGATE45.replace("0.5\n", "0.2\n").replace("0.25", "0.2")


def test_commented_script():
    text = (FIXTURES / "nangate45_gcd_congestion" / "fastroute.tcl").read_text()
    assert lower(text, 95.0, "0.1") == text.replace(" 0.95\n", " 0.1\n")


def test_line_endings_and_spacing_are_kept():
    text = "  set_global_routing_layer_adjustment\tM2   .40  \r\n#x 0.4"
    assert lower(text, 40.0, "0.2") == "  set_global_routing_layer_adjustment\tM2   0.2  \r\n#x 0.4"


def test_one_percentage_point_is_close_enough():
    assert lower(SKY130, 39.0, "0.2") != SKY130


@pytest.mark.parametrize("text,logged,message", [
    (SKY130 + "set x [exec id]\n", 40.0, "contains"),
    ("# see [1]\n" + SKY130, 40.0, "contains"),
    (SKY130 + "set_routing_layers -signal M2-M3; exec id\n", 40.0, "contains"),
    (SKY130.replace("-clock", "\\\n-clock"), 40.0, "contains"),
    (SKY130 + 'puts "x"\n', 40.0, "contains"),
    (SKY130 + "exec id\n", 40.0, "line 5 is not a command"),
    (SKY130 + "set_routing_layers -signal M2\n", 40.0, "line 5 is not a command"),
    (SKY130.replace("0.4", "1.5"), 40.0, "above 1"),
    (SKY130, 25.0, "not the one the run used"),
    ("set_routing_layers -signal M2-M3\n", 40.0, "not the one the run used"),
    (SKY130.replace("0.4", "0.2"), 20.0, "no adjustment above 0.2"),
    *((SKY130.replace("\n\n", f"\n#{c}exec id\n"), 40.0, "contains")
      for c in "\f\v\x1a\x1c\x1d\x1e\x85\u2028\u2029\x00"),
], ids=["substitution", "bracket in a comment", "semicolon", "backslash", "quote", "unknown command",
        "no range", "above one", "other percentage", "no adjustment", "nothing to lower", "form feed",
        "vertical tab", "sub", "file separator", "group separator", "record separator", "next line",
        "line separator", "paragraph separator", "nul"])
def test_refused(text, logged, message):
    with pytest.raises(ValueError, match=message):
        lower(text, logged, "0.2")
