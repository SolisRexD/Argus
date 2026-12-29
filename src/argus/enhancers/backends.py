"""Backends run once per episode so a video model can process temporal windows."""
from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import entry_points
import math
from typing import Iterable, Protocol

from PIL import Image


@dataclass(frozen=True)
class EnhanceFrame:
    """Detached inputs. Controls retain the source file encodings, including EXR."""

    index: int
    rgb: Image.Image
    controls: dict[str, bytes]
    frame: dict
    meta: dict


@dataclass(frozen=True)
class EnhancedFrame:
    index: int
    rgb: Image.Image
    retries: int = 0


class EpisodeEnhancer(Protocol):
    model_id: str
    model_version: str

    def enhance(self, frames: Iterable[EnhanceFrame], *, seed: int,
                control_weights: dict[str, float], options: dict) -> Iterable[EnhancedFrame]:
        """Return exactly one RGB result per input, in order and at source resolution."""
        ...


class _Identity:
    model_id = "argus/identity"
    model_version = "1"

    def enhance(self, frames, *, seed, control_weights, options):
        if options:
            raise ValueError("identity accepts no model options")
        for f in frames:
            yield EnhancedFrame(f.index, f.rgb)


class _Grade:
    model_id = "argus/dryrun_grade"
    model_version = "1"

    def enhance(self, frames, *, seed, control_weights, options):
        if options.keys() - {"gain", "gamma"}:
            raise ValueError("dryrun_grade only accepts gain and gamma")
        gain, gamma = options.get("gain", 1.03), options.get("gamma", .97)
        for value in (gain, gamma):
            if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
                raise ValueError("gain and gamma must be finite and positive")
        lut = [round(255 * min(1., gain * (i / 255) ** gamma)) for i in range(256)]
        for f in frames:
            yield EnhancedFrame(f.index, f.rgb.point(lut * 3))


_BACKENDS: dict[str, EpisodeEnhancer] = {"identity": _Identity(), "dryrun_grade": _Grade()}


def register_backend(name: str, backend: EpisodeEnhancer) -> None:
    """Register a process-local backend. Installed plugins may use argus.enhancers entry points."""
    if not name or name in _BACKENDS or name == "cosmos_transfer":
        raise ValueError(f"invalid or duplicate enhancement backend {name!r}")
    _BACKENDS[name] = backend


def get_backend(name: str) -> EpisodeEnhancer:
    if name == "cosmos_transfer":
        from .cosmos_transfer import CosmosTransfer
        return CosmosTransfer()
    if name in _BACKENDS:
        return _BACKENDS[name]
    # Load only the backend explicitly requested by the operator. Entry points
    # refer to no-argument factories, so CLI plugins can initialize lazily.
    found = list(entry_points(group="argus.enhancers", name=name))
    if len(found) != 1:
        raise ValueError(f"unknown or ambiguous enhancement backend {name!r}")
    return found[0].load()()
