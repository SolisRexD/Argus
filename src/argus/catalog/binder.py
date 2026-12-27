"""Semantic slot binder (RFC-0002 §2, decision #3): generators declare slots,
Binder resolves catalog assets or falls back to bbox proxies. Never hardcodes paths.
Profiles: dev (medium confidence + proxy fallback) / release (verified + strict license).
Every decision (hit level, proxy flag, reason) is recorded for provenance.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict, Field

CONF_ORDER = {"low": 0, "medium": 1, "high": 2}
CC0_LICENSES = ("CC0 1.0 Universal", "CC0", "CC0-1.0", "public domain", "Public Domain")
PROFILES = {
    "dev": {"min_confidence": "medium", "require_verified": False,
            "licenses": CC0_LICENSES, "allow_proxy": True},
    "release": {"min_confidence": "high", "require_verified": True,
                "licenses": CC0_LICENSES, "allow_proxy": True},
}


class SemanticSlot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slot_id: str
    semantic_class: str
    open_vocab: list[str] = []
    size_range_m: dict[str, tuple[float, float]] = {}
    clearance_class: str = "vehicle_3p5"
    physics_grade: dict = Field(default_factory=lambda: {"body": "static"})
    license: str = "cc0_or_registered"
    support: str = "terrain"
    constraints: list[dict] = []


@dataclass
class Binding:
    slot_id: str
    kind: str                      # asset | proxy
    hit_level: str                 # exact_class | vocab | proxy
    proxy: bool
    reason: str
    asset_id: str | None = None
    scale: tuple[float, float, float] | None = None
    proxy_size: tuple[float, float, float] | None = None


class BinderError(ValueError):
    pass


class Binder:
    def __init__(self, catalog: dict, profile: str = "dev", overrides: dict | None = None):
        self.catalog = catalog
        self.policy = {**PROFILES[profile], **(overrides or {})}
        self.profile = profile
        self.decisions: list[Binding] = []

    def _candidates(self, slot: SemanticSlot):
        out = []
        for a in self.catalog.get("assets", []):
            lic = a.get("license") or ""
            # Hard isolation boundary: the built-in dev/release profiles may never
            # bind GPL-isolated assets, even when vocabulary/class matches exactly.
            tier = a.get("license_tier")
            if tier is None:  # legacy hand-written catalogs
                tier = "cc0" if lic in CC0_LICENSES else "other"
            if tier != "cc0":
                continue
            conf = a.get("confidence", "low")
            if CONF_ORDER.get(conf, 0) < CONF_ORDER[self.policy["min_confidence"]]:
                continue
            if self.policy["require_verified"] and not a.get("verified_by_human", False):
                continue
            dims = a.get("dimensions_m")
            size_score = 0
            if dims and slot.size_range_m:
                fits = 0
                for i, k in enumerate("xyz"):
                    if k in slot.size_range_m:
                        lo, hi = slot.size_range_m[k]
                        if lo <= dims[i] <= hi:
                            fits += 1
                size_score = fits
            if a.get("semantic_class") == slot.semantic_class:
                out.append((2 + size_score, a))
            elif slot.open_vocab and (set(slot.open_vocab) & set(a.get("tags", []))
                                      or set(slot.open_vocab) & set(a.get("open_vocab", []))):
                out.append((1 + size_score, a))
        return out

    def bind(self, slot: SemanticSlot, rng: random.Random) -> Binding:
        cands = self._candidates(slot)
        if cands:
            top = max(s for s, _ in cands)
            pool = [a for s, a in cands if s == top]
            a = rng.choice(pool)
            scale = None
            dims = a.get("dimensions_m")
            if dims and slot.size_range_m:
                ratios = [ (sum(slot.size_range_m[k]) / 2) / dims[i]
                           for i, k in enumerate("xyz") if k in slot.size_range_m and dims[i] > 1e-6 ]
                if ratios:
                    u = sum(ratios) / len(ratios)   # UNIFORM scale: no per-axis stretch
                    scale = (u, u, u)
            b = Binding(slot.slot_id, "asset",
                        "exact_class" if a.get("semantic_class") == slot.semantic_class else "vocab", False,
                        f"profile={self.profile};license={a.get('license')};conf={a.get('confidence')}",
                        asset_id=a["asset_id"], scale=scale)
        elif self.policy["allow_proxy"]:
            size = tuple(sum(slot.size_range_m[k]) / 2 if k in slot.size_range_m else 1.0
                         for k in "xyz")
            b = Binding(slot.slot_id, "proxy", "proxy", True,
                        f"no catalog match under profile={self.policy}", proxy_size=size)
        else:
            raise BinderError(f"slot {slot.slot_id}: no asset and proxy disabled")
        self.decisions.append(b)
        return b

    def bind_ref(self, slot: SemanticSlot, rng: random.Random):
        """Binding + real AssetRef (fallback bbox included) for IR insertion."""
        from ..ir.core import AssetRef, PrimitiveGeom
        b = self.bind(slot, rng)
        if b.kind != "asset":
            size = b.proxy_size or (1.0, 1.0, 1.0)
            ref = AssetRef(asset_id=f"proxy_{slot.slot_id}",
                           fallback=PrimitiveGeom(shape="box", size=size))
            return b, ref
        a = next(x for x in self.catalog["assets"] if x["asset_id"] == b.asset_id)
        dims = a.get("dimensions_m") or [1.0, 1.0, 1.0]
        size = tuple(dims)   # UNSCALED centered box; caller writes Node.transform.s = b.scale
        mesh_sha = next((f["sha256"] for f in a.get("files", [])
                         if f["path"] == a.get("mesh_rel_path")), None)
        ref = AssetRef(asset_id=a["asset_id"], root_var=a.get("root_var"), rel_path=a.get("rel_path"),
                       content_hash=mesh_sha, mesh_rel_path=a.get("mesh_rel_path"),
                       dimensions_m=tuple(dims), pivot_offset=tuple(a.get("pivot_offset") or (0, 0, 0)),
                       pcg=dict(a.get("pcg") or {}),
                       fallback=PrimitiveGeom(shape="box", size=size))
        return b, ref

    def provenance(self) -> list[dict]:
        return [vars(b) for b in self.decisions]
