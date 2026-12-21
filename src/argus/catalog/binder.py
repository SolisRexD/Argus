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
            if slot.license == "cc0_or_registered" and lic not in self.policy["licenses"]:
                continue
            if slot.license == "any_registered" and not lic:
                continue
            conf = a.get("confidence", "low")
            if CONF_ORDER.get(conf, 0) < CONF_ORDER[self.policy["min_confidence"]]:
                continue
            if self.policy["require_verified"] and not a.get("verified_by_human", False):
                continue
            if a.get("semantic_class") == slot.semantic_class:
                out.append((2, a))
            elif slot.open_vocab and set(slot.open_vocab) & set(a.get("tags", [])):
                out.append((1, a))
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
                target = [sum(slot.size_range_m[k]) / 2 if k in slot.size_range_m else dims[i]
                          for i, k in enumerate("xyz")]
                scale = tuple(target[i] / dims[i] if dims[i] > 1e-6 else 1.0 for i in range(3))
            b = Binding(slot.slot_id, "asset", "exact_class" if top == 2 else "vocab", False,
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

    def provenance(self) -> list[dict]:
        return [vars(b) for b in self.decisions]
