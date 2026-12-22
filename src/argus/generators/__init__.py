"""Generator plugin registry (entry-point extensible)."""
from .road import generate as generate_road
from .terrain import attach_tasks, generate as generate_terrain
from .indoor import generate as generate_indoor

GENERATORS = {"road": generate_road, "terrain": generate_terrain, "indoor": generate_indoor}
