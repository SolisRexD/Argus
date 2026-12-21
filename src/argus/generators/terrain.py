"""Composable quadruped terrain generator (M2 closed loop B, terrain_field/1.0).

Features: undulation, slope patches, stairs, stepping stones, gaps, rubble;
friction/stiffness semantic zones; curriculum difficulty levels 1-5.
Reuses HeightFieldOracle + ObserverSampler(RobotTaskSpec) for start/goal tasks.
"""
from __future__ import annotations

import math
import random

import numpy as np
from shapely.geometry import Point, Polygon, box as sbox

from .. import __version__
from ..ir.core import (GeneratorInfo, HeightfieldGeom, Meta, Node, Physics, PrimitiveGeom,
                       Semantic, Transform, WorldSpec, Material)
from ..ir.extensions import FrictionZone, TerrainFeature, TerrainField, TerrainTask
from ..observers.sampler import ObserverSampler
from ..observers.specs import RobotTaskSpec
from ..ontology import default_ontology
from ..oracles import Oracles
from ..pcg.seeds import SeedTree
from ..utils import derived_seed, fingerprint, quat_from_yaw

DEFAULTS = dict(size=(40.0, 40.0), res=0.1, level=3,
                features=("undulation", "slope", "stairs", "stepping_stones", "gap", "rubble"))


def generate(config: dict, seed: int, world_id: str = "terrain"):
    cfg = {**DEFAULTS, **config}
    level = int(cfg["level"])
    sx, sy = cfg["size"]
    res = float(cfg["res"])
    nx, ny = int(round(sx / res)) + 1, int(round(sy / res)) + 1
    tree = SeedTree(seed)
    rng_t = tree.stream("topology").derive("terrain", level).rng()
    rng_p = tree.stream("placement").derive("terrain", level).rng()
    xs = np.linspace(-sx / 2, sx / 2, nx)
    ys = np.linspace(-sy / 2, sy / 2, ny)
    X, Y = np.meshgrid(xs, ys)
    amp = 0.04 * level
    f1, f2 = rng_t.uniform(0.15, 0.35), rng_t.uniform(0.15, 0.35)
    p1, p2 = rng_t.uniform(0, 6.28), rng_t.uniform(0, 6.28)
    h = amp * (np.sin(X * f1 + p1) * np.cos(Y * f2 + p2))
    nodes: list[Node] = []
    inst = [0]
    features: list[TerrainFeature] = []
    zones: list[FrictionZone] = []

    def add(nid, geom, cls, t=(0, 0, 0), yaw=0.0, friction=0.8, material=None):
        inst[0] += 1
        nodes.append(Node(id=nid, transform=Transform(t=tuple(float(v) for v in t),
                          r_quat=tuple(quat_from_yaw(yaw))), geometry=geom,
                          semantic=Semantic(cls=cls, instance_id=inst[0]),
                          physics=Physics(friction=friction), material=material))
        return nid

    k = min(sx, sy) / 40.0   # layout scale relative to the 40 m reference world
    kinds = set(cfg["features"])
    if "slope" in kinds:
        grade = 0.15 + 0.07 * level
        poly = [(-14*k, -6*k), (-2*k, -6*k), (-2*k, 6*k), (-14*k, 6*k)]
        mask = (X >= -14*k) & (X <= -2*k) & (Y >= -6*k) & (Y <= 6*k)
        blend = np.clip(np.minimum(np.minimum(X + 14*k, -2*k - X), np.minimum(Y + 6*k, 6*k - Y)) / (1.5*k), 0, 1)
        h += np.where(mask, grade * (X + 14*k) * blend, 0.0)
        features.append(TerrainFeature(kind="slope", params={"grade": grade, "polygon": poly}))
    if "gap" in kinds:
        depth = 0.3 + 0.1 * level
        poly = [(4*k, -8*k), (7*k, -8*k), (7*k, 8*k), (4*k, 8*k)]
        mask = (X >= 4*k) & (X <= 7*k) & (Y >= -8*k) & (Y <= 8*k)
        h -= np.where(mask, depth, 0.0)
        features.append(TerrainFeature(kind="gap", params={"depth_m": depth, "polygon": poly}))
    if "stairs" in kinds:
        hs, hd, n = 0.06 + 0.035 * level, 0.3, 6
        refs = []
        for i in range(n):
            x0 = -1.5*k + i * hd
            top = 0.0 + (i + 1) * hs
            refs.append(add(f"stair_{i}", PrimitiveGeom(shape="box", size=(hd, 4.0*k, top + 0.3)),
                            "terrain", t=(x0 + hd / 2, 10.0*k, (top - 0.3) / 2), material="rock"))
        features.append(TerrainFeature(kind="stairs", params={"step_h_m": hs, "step_d_m": hd, "n": n},
                                       node_refs=refs))
    if "stepping_stones" in kinds:
        refs = []
        for i in range(6):
            x = 5.5*k
            y = -6.0*k + i * 2.4*k
            hh = rng_p.uniform(0.15, 0.35)
            refs.append(add(f"stone_{i}", PrimitiveGeom(shape="cylinder", radius=0.28, height=hh + 0.4),
                            "terrain", t=(x, y, (hh - 0.4) / 2), material="rock"))
        features.append(TerrainFeature(kind="stepping_stones", params={"spacing_m": 2.4}, node_refs=refs))
    if "rubble" in kinds:
        refs = []
        for i in range(10 + 4 * level):
            x = rng_p.uniform(-0.45*sx, 0.45*sx); y = rng_p.uniform(-0.45*sy, -0.25*sy)
            s = rng_p.uniform(0.1, 0.35)
            zz = float(h[int((y + sy / 2) / res), int((x + sx / 2) / res)])
            refs.append(add(f"rubble_{i}", PrimitiveGeom(shape="box", size=(s, s, s)),
                            "terrain", t=(x, y, zz + s / 2 - 0.02), yaw=rng_p.uniform(0, 3.14),
                            material="rock"))
        features.append(TerrainFeature(kind="rubble", params={"count": len(refs)}, node_refs=refs))
    if "undulation" in kinds:
        features.append(TerrainFeature(kind="undulation", params={"amp_m": amp}))
    # friction / stiffness semantic zones (thin overlays carry the material)
    for label, poly, mu, stiff in (("gravel", [(-18*k, 12*k), (-6*k, 12*k), (-6*k, 18*k), (-18*k, 18*k)], 0.45, 2e4),
                                   ("smooth", [(8*k, -18*k), (18*k, -18*k), (18*k, -10*k), (8*k, -10*k)], 0.18, 5e4)):
        mask = Polygon(poly).contains(Point(0, 0))  # placeholder unused
        from rasterio.features import rasterize
        from rasterio.transform import from_origin
        tf = from_origin(-sx / 2, sy / 2, res, res)
        m = rasterize([(Polygon(poly), 1)], out_shape=(ny, nx), transform=tf, fill=0, dtype=np.uint8)[::-1].astype(bool)
        ztop = float(h[m].max()) + 0.02 if m.any() else 0.02
        nid = add(f"zone_{label}", PrimitiveGeom(shape="prism", polygon=poly, height=0.02),
                  "terrain", t=(0, 0, ztop - 0.02), friction=mu, material=label)
        zones.append(FrictionZone(label=label, polygon=poly, mu=mu, stiffness_n_per_m=stiff, node_ref=nid))
    add("terrain", HeightfieldGeom(file="attachments/terrain.f32.npy", size=(sx, sy), rows=ny, cols=nx),
        "terrain", material="ground", friction=0.8)
    spawns = [[(-18*k, -18*k), (-12*k, -18*k), (-12*k, -12*k), (-18*k, -12*k)],
              [(12*k, 12*k), (18*k, 12*k), (18*k, 18*k), (12*k, 18*k)]]
    world = WorldSpec(
        meta=Meta(id=world_id, name=f"terrain_L{level}_{seed}",
                  generator=GeneratorInfo(name="argus.terrain", version=__version__, seed=seed,
                                          params_hash=fingerprint(cfg))),
        ontology=default_ontology(),
        materials=[Material(id="ground", base_color=(0.45, 0.42, 0.38)),
                   Material(id="rock", base_color=(0.5, 0.5, 0.52)),
                   Material(id="gravel", base_color=(0.55, 0.5, 0.42)),
                   Material(id="smooth", base_color=(0.6, 0.62, 0.65))],
        nodes=nodes, extensions={"terrain_field": TerrainField(
            base={"file": "attachments/terrain.f32.npy", "size_m": [sx, sy], "res_m": res},
            features=features, friction_zones=zones,
            difficulty={"level": level, "curriculum": {1: "flat", 2: "gentle", 3: "moderate",
                                                      4: "rough", 5: "extreme"}},
            spawn_zones=spawns).model_dump(mode="json")})
    return world, {"attachments/terrain.f32.npy": h.astype(np.float32)}, {"config": cfg, "seed_tree": tree.to_dict()}


def attach_tasks(world: WorldSpec, world_dir, n_tasks: int = 4, seed: int = 0) -> WorldSpec:
    """Sample start/goal traversable tasks with HeightFieldOracle + RobotTaskSpec."""
    oracles = Oracles(world, world_dir)
    tf = world.extensions["terrain_field"]
    spec = RobotTaskSpec(level=int(tf["difficulty"]["level"]), n_tasks=n_tasks)
    sampler = ObserverSampler(world, oracles)
    res = sampler.sample(spec, SeedTree(seed).stream("observer").derive("terrain_task"), n_tasks)
    tasks = [TerrainTask(task_id=f"t{i}", start=p.t, goal=tuple(p.meta["goal"]),
                         path_len_m=p.meta["path_len_m"], level=p.meta["level"],
                         path=[tuple(q) for q in p.meta["path"]])
             for i, p in enumerate(res.poses)]
    tf["tasks"] = [t.model_dump(mode="json") for t in tasks]
    return world
