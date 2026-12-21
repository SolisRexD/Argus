"""Adapter registry. M1 ships gazebo + blender; mujoco/isaacsim (M2), ue5 (M4)."""
from .base import Capabilities, EngineAdapter, UnsupportedWorld, negotiate
from .blender import BlenderAdapter
from .gazebo import GazeboAdapter

ADAPTERS = {"gazebo": GazeboAdapter, "blender": BlenderAdapter}
ROADMAP = {"mujoco": "Milestone 2", "isaacsim": "Milestone 2", "ue5": "Milestone 4"}


def get_adapter(name: str) -> EngineAdapter:
    if name in ADAPTERS:
        return ADAPTERS[name]()
    if name in ROADMAP:
        raise UnsupportedWorld(f"adapter {name!r} arrives in {ROADMAP[name]} (see RFC-0001)")
    raise KeyError(f"unknown engine {name!r}; available: {sorted(ADAPTERS)}")
