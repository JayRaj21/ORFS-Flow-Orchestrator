# Same layer ranges as the platform script, but with most routing capacity removed
# so that global routing cannot find enough tracks.
set_global_routing_layer_adjustment metal2-$::env(MAX_ROUTING_LAYER) 0.95

set_routing_layers -clock $::env(MIN_CLK_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER)
set_routing_layers -signal $::env(MIN_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER)
