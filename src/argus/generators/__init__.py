"""Generator plugin registry (entry-point extensible)."""
from .road import generate as generate_road
from .terrain import attach_tasks, generate as generate_terrain
from .indoor import generate as generate_indoor
from .urban import generate as generate_urban
from .organic_road import generate as generate_organic_road
from .causal_world import generate as generate_causal_world
from .palimpsest_world import generate as generate_palimpsest_world

GENERATORS = {
    "road": generate_road,
    "terrain": generate_terrain,
    "indoor": generate_indoor,
    "urban": generate_urban,
    "organic_road": generate_organic_road,
    "causal_world": generate_causal_world,
    "palimpsest_world": generate_palimpsest_world,
}
