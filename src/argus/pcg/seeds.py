"""Hierarchical deterministic seed tree (RFC-0002 §1, decision 2026-12-22 #1).

root_seed -> topology / placement / observer / randomization streams.
Path-addressable derivation keeps every artifact reproducible from its seed path.
Two sweep modes:
  freeze_world : topology+placement fixed, observer+randomization swept
  freeze_task  : observer(+task) fixed, topology+placement swept together
M1 generators keep their legacy seed path by default (golden hashes unchanged).
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

from ..utils import derived_seed

STREAMS = ("topology", "placement", "observer", "randomization")


@dataclass(frozen=True)
class SeedStream:
    path: tuple[str, ...]
    seed: int

    def derive(self, *parts) -> "SeedStream":
        return SeedStream(self.path + tuple(str(p) for p in parts),
                          derived_seed(self.seed, *parts))

    def rng(self) -> random.Random:
        return random.Random(self.seed)


@dataclass
class SeedTree:
    root: int
    overrides: dict[str, int] = field(default_factory=dict)

    def stream(self, name: str) -> SeedStream:
        if name in self.overrides:
            return SeedStream((name,), self.overrides[name])
        return SeedStream((name,), derived_seed(self.root, name))

    def sweep(self, mode: str, count: int):
        """Yield variant trees. freeze_world keeps world streams identical;
        freeze_task keeps observer/randomization identical."""
        if mode not in ("freeze_world", "freeze_task"):
            raise ValueError(mode)
        for i in range(count):
            ov = dict(self.overrides)
            if mode == "freeze_world":
                for s in ("observer", "randomization"):
                    ov[s] = derived_seed(self.root, s, "sweep", i)
            else:
                w = derived_seed(self.root, "world", i)
                ov["topology"] = derived_seed(w, "topology")
                ov["placement"] = derived_seed(w, "placement")
            yield SeedTree(self.root, ov)

    def to_dict(self) -> dict:
        return {"root": self.root, "overrides": dict(self.overrides),
                "streams": {s: self.stream(s).seed for s in STREAMS}}

    @classmethod
    def from_dict(cls, d: dict) -> "SeedTree":
        return cls(int(d["root"]), {k: int(v) for k, v in d.get("overrides", {}).items()})
