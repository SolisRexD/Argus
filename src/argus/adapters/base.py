"""Stage 4: EngineAdapter abstraction + capability negotiation (legacy Argus pattern).

compile() is pure Python and emits a native project / build kit.
build/run happens inside the target engine (optional, separate step).
The core package never imports engine modules.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class Capabilities:
    name: str
    native_format: str
    instance_labeling: bool
    material_slot_labeling: bool
    heightfield_native: bool
    semantics_mechanism: str


class UnsupportedWorld(ValueError):
    pass


class EngineAdapter(ABC):
    name: str

    @abstractmethod
    def capabilities(self) -> Capabilities: ...

    @abstractmethod
    def compile(self, world, world_dir, out_dir) -> dict: ...


def negotiate(world, caps: Capabilities) -> list[str]:
    """Plan decisions; raise on unsupported combinations instead of silent fallback."""
    notes = [f"semantics: {caps.semantics_mechanism}"]
    has_hf = any(n.geometry is not None and n.geometry.kind == "heightfield" for n in world.nodes)
    if has_hf and not caps.heightfield_native:
        notes.append("heightfield will be tessellated to mesh")
    if not caps.instance_labeling:
        raise UnsupportedWorld(f"{caps.name} cannot label instances required by this world")
    return notes
