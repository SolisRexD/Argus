"""Engine-independent material slot binding for M13.

Geometry producers declare a surface role.  This module resolves that role to a
CC0 ArtLibrary material profile while keeping the choice deterministic for a
material seed.  It accepts both the M13 ``material_profile`` records and the
older texture_pbr catalog records.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import math
import random
from typing import Any, Mapping


CC0 = "cc0"

ROLE_HINTS: dict[str, tuple[str, ...]] = {
    "road_asphalt": ("asphalt", "road", "bitumen", "tarmac"),
    "sidewalk_paver": ("pavement", "paver", "brick", "sidewalk", "concrete"),
    "curb_stone": ("curb", "concrete", "stone"),
    "roof_tile": ("roof", "tile", "terracotta", "slate"),
    "roof_flat": ("concrete", "roof", "plaster"),
    "wall_plaster": ("plaster", "stucco", "wall", "paint"),
    "wall_brick": ("brick", "wall", "masonry"),
    "wall_concrete": ("concrete", "cement", "wall"),
    "metal": ("metal", "steel", "iron", "aluminum"),
    "metal_dark": ("metal", "steel", "iron"),
    "metal_painted": ("metal", "paint", "powder"),
    "metal_rusted": ("rust", "oxidized", "metal", "iron"),
    "metal_corrugated": ("corrugated", "sheet", "metal", "steel"),
    "wood": ("wood", "timber", "plank"),
    "wood_weathered": ("wood", "timber", "weathered", "plank"),
    "grass": ("grass", "meadow", "leaf", "ground"),
    "mud": ("mud", "soil", "dirt", "ground"),
    "water": ("water", "river", "wet"),
    "decal": ("decal", "stain", "damage", "manhole", "marking"),
}

DEFAULT_TILE_M = {
    "road_asphalt": 3.0, "sidewalk_paver": 1.35, "curb_stone": .60,
    "roof_tile": .75, "roof_flat": 2.0, "wall_plaster": 2.0,
    "wall_brick": 1.2, "metal_dark": .8, "metal_painted": .8,
    "wall_concrete": 1.5, "metal": .8, "metal_rusted": .8, "metal_corrugated": 1.0,
    "wood": 1.0, "wood_weathered": 1.0, "grass": 4.0, "mud": 3.0,
    "water": 4.0, "decal": 1.0,
}

SPECIAL_OPTICAL_ROLES = frozenset({"window_glass", "car_glass", "water", "lamp_glass"})

@dataclass(frozen=True)
class MaterialBinding:
    surface_role: str
    asset_id: str
    physical_tile_size_m: float | tuple[float, float]
    channels: dict[str, str] = field(default_factory=dict)
    wear_profile: str = "moderate"
    wetness: float = 0.0
    material_seed: int = 0
    provenance: str = ""
    slot_id: str | None = None

    @property
    def pbr_asset_id(self) -> str:
        return self.asset_id


def _profile(asset: Mapping[str, Any]) -> Mapping[str, Any]:
    value = asset.get("material_profile")
    if isinstance(value, Mapping):
        return value
    value = (asset.get("pcg") or {}).get("material_profile")
    return value if isinstance(value, Mapping) else {}


def _haystack(asset: Mapping[str, Any]) -> str:
    vals: list[Any] = [asset.get("asset_id"), asset.get("semantic_hint"),
                       asset.get("semantic_class"), asset.get("open_vocab"),
                       asset.get("tags"), _profile(asset).get("surface_role")]
    return " ".join(str(v).lower() for v in vals)


def _stable_int(seed: int, role: str, slot_id: str | None = None) -> int:
    # Keep the historical role-only stream stable.  Slot-aware callers get a
    # separate deterministic stream without perturbing legacy material choices.
    raw = (f"argus-m13-material:{int(seed)}:{role}:{slot_id}"
           if slot_id is not None else f"argus-m13-material:{int(seed)}:{role}").encode()
    return int.from_bytes(hashlib.sha256(raw).digest()[:8], "big")


def _tile_size(value: Any, default: float | tuple[float, float]) -> float | tuple[float, float]:
    """Normalize scalar or two-axis physical tile sizes without lossy casts."""
    if isinstance(value, Mapping):
        value = (value.get("x", value.get("tx", 1.0)),
                 value.get("y", value.get("ty", value.get("x", 1.0))))
    if isinstance(value, (list, tuple)):
        if len(value) != 2:
            raise ValueError("physical_tile_size_m must be a scalar or [tx, ty]")
        try:
            return (max(.05, float(value[0])), max(.05, float(value[1])))
        except (TypeError, ValueError) as exc:
            raise ValueError("physical_tile_size_m contains a non-numeric value") from exc
    try:
        return max(.05, float(value))
    except (TypeError, ValueError) as exc:
        if isinstance(default, tuple):
            return default
        return max(.05, float(default))


class MaterialBinder:
    """Resolve abstract surface slots to CC0 PBR assets.

    ``material_seed`` affects only this resolver.  A caller may regenerate the
    same geometry with a different material seed without changing node IDs or
    topology.  The binder never copies binary files and never accepts GPL
    records.
    """
    def __init__(self, catalog: Mapping[str, Any], material_seed: int = 0,
                 weather_preset: str = "daylight_dry"):
        self.catalog = catalog
        self.material_seed = int(material_seed)
        self.weather_preset = str(weather_preset)
        self.decisions: list[MaterialBinding] = []

    def _pool(self, role: str) -> list[Mapping[str, Any]]:
        wanted = tuple(ROLE_HINTS.get(role, (role,)))
        out = []
        for asset in self.catalog.get("assets", []):
            if asset.get("license_tier") != CC0 or asset.get("category") != "texture_pbr":
                continue
            pcg_meta = asset.get("pcg") if isinstance(asset.get("pcg"), Mapping) else {}
            if str(asset.get("visual_style") or pcg_meta.get("visual_style") or "").lower() != "photoreal":
                continue
            if str(asset.get("scale_tier") or pcg_meta.get("scale_tier") or "").lower() == "macro_aerial":
                continue
            profile = _profile(asset)
            declared = str(profile.get("surface_role") or "").lower()
            if declared and (declared == role or role in declared):
                out.append(asset)
            elif any(token in _haystack(asset) for token in wanted):
                out.append(asset)
        return sorted(out, key=lambda a: str(a.get("asset_id", "")))

    def bind(self, surface_role: str, *, slot_id: str | None = None,
             wear_profile: str = "moderate", wetness: float | None = None) -> MaterialBinding | None:
        role = str(surface_role)
        if role in SPECIAL_OPTICAL_ROLES:
            return None
        pool = self._pool(role)
        if not pool:
            return None
        rng = random.Random(_stable_int(self.material_seed, role, slot_id))
        asset = pool[rng.randrange(len(pool))]
        profile = _profile(asset)
        default_tile = DEFAULT_TILE_M.get(role, 1.0)
        tile_value = profile.get("physical_tile_size_m",
                                asset.get("physical_tile_size_m",
                                         asset.get("tile_size_m_xy", default_tile)))
        try:
            tile = _tile_size(tile_value, default_tile)
        except ValueError:
            tile = _tile_size(default_tile, default_tile)
        channels = profile.get("channels") or {}
        if not isinstance(channels, Mapping):
            channels = {}
        if wetness is None:
            wetness = .72 if self.weather_preset in {"overcast_wet", "rain", "wet"} else 0.0
        result = MaterialBinding(role, str(asset["asset_id"]), tile,
                                 dict(channels), str(wear_profile),
                                 min(1.0, max(0.0, float(wetness))),
                                 self.material_seed,
                                 f"material_profile={bool(profile)};license_tier=cc0;weather={self.weather_preset}",
                                 slot_id)
        self.decisions.append(result)
        return result

    def bind_slots(self, roles: list[str] | tuple[str, ...], **kwargs) -> dict[str, MaterialBinding]:
        return {role: binding for role in roles if (binding := self.bind(role, slot_id=role, **kwargs)) is not None}

    def apply(self, material: Any, surface_role: str, *, wear_profile: str = "moderate",
              wetness: float | None = None, slot_id: str | None = None) -> MaterialBinding | None:
        binding = self.bind(surface_role, slot_id=slot_id, wear_profile=wear_profile, wetness=wetness)
        if binding is None:
            return None
        material.pbr_asset_id = binding.asset_id
        tile = binding.physical_tile_size_m
        material.uv_scale_m = tile if isinstance(tile, tuple) else (tile, tile)
        textures = dict(getattr(material, "textures", {}) or {})
        textures.update(binding.channels)
        material.textures = textures
        return binding

    def provenance(self) -> list[dict[str, Any]]:
        return [dict(surface_role=b.surface_role, asset_id=b.asset_id,
                     physical_tile_size_m=b.physical_tile_size_m,
                     wear_profile=b.wear_profile, wetness=b.wetness,
                     material_seed=b.material_seed, provenance=b.provenance,
                     slot_id=b.slot_id)
                for b in self.decisions]
