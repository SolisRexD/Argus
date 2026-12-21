"""Generator plugin registry (entry-point extensible)."""
from .road import generate as generate_road

GENERATORS = {"road": generate_road}
