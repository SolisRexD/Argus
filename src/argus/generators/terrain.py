"""Composable quadruped terrain generator (terrain_field/1.0, Patch DAG).

Supports three layout modes:
  - "grid"   : randomized multi-tile Patch DAG arena (each feature is an arbitrary-region
               operator composed cleanly with blended transitions and seed-driven layout);
  - "track"  : sequential curriculum obstacle course from spawn -> goal with monotonically
               increasing per-patch difficulty;
  - "legacy" : M2 fixed-coordinate reference layout.

Discrete collision obstacles (stairs, stepping_stones, rubble) carry semantic class
"obstacle" so ClearanceOracle and RobotTaskSpec avoid spawning inside them, while
friction surface overlays remain "terrain" so quadrupeds traverse them.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from rasterio.features import rasterize
from rasterio.transform import from_origin
from shapely.geometry import Polygon

from .. import __version__
from ..ir.core import (GeneratorInfo, HeightfieldGeom, Material, Meta, Node, Physics,
                       PrimitiveGeom, Semantic, Transform, WorldSpec)
from ..ir.extensions import FrictionZone, TerrainFeature, TerrainField, TerrainTask
from ..observers.sampler import ObserverSampler
from ..observers.specs import RobotTaskSpec
from ..ontology import default_ontology
from ..oracles import Oracles
from ..pcg.seeds import SeedTree
from ..utils import fingerprint, quat_from_yaw

DEFAULTS = dict(
    size=(40.0, 40.0),
    res=0.1,
    level=3,
    layout="grid",
    features=("undulation", "slope", "stairs", "stepping_stones", "gap", "rubble"),
)


@dataclass(frozen=True)
class PatchSlot:
    patch_id: str
    kind: str
    cx: float
    cy: float
    width: float
    length: float
    yaw: float
    local_level: int


def _rect_poly(cx: float, cy: float, w: float, l: float, yaw: float = 0.0) -> list[tuple[float, float]]:
    c, s = math.cos(yaw), math.sin(yaw)
    hw, hl = w / 2.0, l / 2.0
    return [
        (float(cx + c * px - s * py), float(cy + s * px + c * py))
        for px, py in ((-hw, -hl), (hw, -hl), (hw, hl), (-hw, hl))
    ]


def _local_coords(X: np.ndarray, Y: np.ndarray, slot: PatchSlot):
    dx = X - slot.cx
    dy = Y - slot.cy
    c, s = math.cos(slot.yaw), math.sin(slot.yaw)
    u = c * dx + s * dy   # along patch local +X (width)
    v = -s * dx + c * dy  # along patch local +Y (length)
    return u, v


class _TerrainBuilder:
    def __init__(self, sx: float, sy: float, res: float, X: np.ndarray, Y: np.ndarray, h: np.ndarray):
        self.sx, self.sy, self.res = sx, sy, res
        self.X, self.Y, self.h = X, Y, h
        self.ny, self.nx = h.shape
        self.nodes: list[Node] = []
        self.features: list[TerrainFeature] = []
        self.zones: list[FrictionZone] = []
        self.dag: list[dict] = []
        self._inst = 0
        self._counts: dict[str, int] = {}

    def _next_tag(self, prefix: str) -> str:
        k = self._counts.get(prefix, 0)
        self._counts[prefix] = k + 1
        return f"{prefix}_{k}"

    def height_at_grid(self, x: float, y: float) -> float:
        ix = int(np.clip(round((x + self.sx / 2) / self.res), 0, self.nx - 1))
        iy = int(np.clip(round((y + self.sy / 2) / self.res), 0, self.ny - 1))
        return float(self.h[iy, ix])

    def add(self, nid: str, geom, cls: str, t=(0, 0, 0), yaw: float = 0.0,
            friction: float = 0.8, material: str | None = None) -> str:
        self._inst += 1
        self.nodes.append(Node(
            id=nid,
            transform=Transform(t=tuple(float(v) for v in t), r_quat=tuple(quat_from_yaw(yaw))),
            geometry=geom,
            semantic=Semantic(cls=cls, instance_id=self._inst),
            physics=Physics(friction=friction),
            material=material,
        ))
        return nid

    def apply_patch(self, slot: PatchSlot, rng):
        poly = _rect_poly(slot.cx, slot.cy, slot.width, slot.length, slot.yaw)
        lv = slot.local_level
        if slot.kind == "slope":
            grade = 0.14 + 0.06 * lv
            u, v = _local_coords(self.X, self.Y, slot)
            hw, hl = slot.width / 2.0, slot.length / 2.0
            mask = (np.abs(u) <= hw) & (np.abs(v) <= hl)
            margin = max(0.8, min(hw, hl) * 0.25)
            blend = np.clip(np.minimum(hw - np.abs(u), hl - np.abs(v)) / margin, 0.0, 1.0)
            self.h += np.where(mask, grade * (u + hw) * blend, 0.0)
            self.features.append(TerrainFeature(kind="slope", params={
                "patch_id": slot.patch_id, "grade": round(grade, 4), "yaw": round(slot.yaw, 4), "polygon": poly,
            }))
        elif slot.kind == "gap":
            depth = 0.28 + 0.09 * lv
            u, v = _local_coords(self.X, self.Y, slot)
            trench_hw = min(slot.width * 0.22, 1.5)
            hl = slot.length * 0.45
            mask = (np.abs(u) <= trench_hw) & (np.abs(v) <= hl)
            self.h -= np.where(mask, depth, 0.0)
            self.features.append(TerrainFeature(kind="gap", params={
                "patch_id": slot.patch_id, "depth_m": round(depth, 4), "width_m": round(2 * trench_hw, 3),
                "polygon": poly,
            }))
        elif slot.kind == "stairs":
            hs = 0.06 + 0.03 * lv
            hd = 0.30
            n_steps = max(3, min(7, int((slot.width * 0.75) / hd)))
            stair_w = min(slot.length * 0.7, 3.6)
            base_z = self.height_at_grid(slot.cx, slot.cy)
            c, s = math.cos(slot.yaw), math.sin(slot.yaw)
            refs = []
            start_u = -(n_steps * hd) / 2.0
            for i in range(n_steps):
                u_i = start_u + (i + 0.5) * hd
                top = base_z + (i + 1) * hs
                box_h = (i + 1) * hs + 0.35
                wx = slot.cx + c * u_i
                wy = slot.cy + s * u_i
                refs.append(self.add(
                    self._next_tag("stair"),
                    PrimitiveGeom(shape="box", size=(hd, stair_w, box_h)),
                    "obstacle",
                    t=(wx, wy, top - box_h / 2.0),
                    yaw=slot.yaw,
                    material="rock",
                ))
            self.features.append(TerrainFeature(
                kind="stairs",
                params={"patch_id": slot.patch_id, "step_h_m": round(hs, 4), "step_d_m": hd, "n": n_steps},
                node_refs=refs,
            ))
        elif slot.kind == "stepping_stones":
            n_stones = max(3, min(6, int(slot.length / 1.4)))
            spacing = (slot.length * 0.75) / max(n_stones - 1, 1)
            c, s = math.cos(slot.yaw), math.sin(slot.yaw)
            refs = []
            for i in range(n_stones):
                v_i = -(slot.length * 0.375) + i * spacing
                u_j = rng.uniform(-0.35, 0.35)
                wx = slot.cx + c * u_j - s * v_i
                wy = slot.cy + s * u_j + c * v_i
                base_z = self.height_at_grid(wx, wy)
                hh = rng.uniform(0.14, 0.32)
                cyl_h = hh + 0.35
                refs.append(self.add(
                    self._next_tag("stone"),
                    PrimitiveGeom(shape="cylinder", radius=0.26, height=cyl_h),
                    "obstacle",
                    t=(wx, wy, base_z + hh - cyl_h / 2.0),
                    material="rock",
                ))
            self.features.append(TerrainFeature(
                kind="stepping_stones",
                params={"patch_id": slot.patch_id, "spacing_m": round(spacing, 3), "count": len(refs)},
                node_refs=refs,
            ))
        elif slot.kind == "rubble":
            n_rocks = 6 + 3 * lv
            c, s = math.cos(slot.yaw), math.sin(slot.yaw)
            refs = []
            for _ in range(n_rocks):
                u_r = rng.uniform(-slot.width * 0.42, slot.width * 0.42)
                v_r = rng.uniform(-slot.length * 0.42, slot.length * 0.42)
                wx = slot.cx + c * u_r - s * v_r
                wy = slot.cy + s * u_r + c * v_r
                sz = rng.uniform(0.10, 0.30)
                zz = self.height_at_grid(wx, wy)
                refs.append(self.add(
                    self._next_tag("rubble"),
                    PrimitiveGeom(shape="box", size=(sz, sz, sz)),
                    "obstacle",
                    t=(wx, wy, zz + sz / 2.0 - 0.02),
                    yaw=rng.uniform(0.0, math.pi),
                    material="rock",
                ))
            self.features.append(TerrainFeature(
                kind="rubble",
                params={"patch_id": slot.patch_id, "count": len(refs), "polygon": poly},
                node_refs=refs,
            ))
        elif slot.kind in ("friction_gravel", "friction_smooth"):
            label = "gravel" if slot.kind == "friction_gravel" else "smooth"
            mu, stiff = (0.45, 2e4) if label == "gravel" else (0.18, 5e4)
            tf = from_origin(-self.sx / 2, self.sy / 2, self.res, self.res)
            m = rasterize([(Polygon(poly), 1)], out_shape=(self.ny, self.nx),
                          transform=tf, fill=0, dtype=np.uint8)[::-1].astype(bool)
            ztop = float(self.h[m].max()) + 0.02 if m.any() else 0.02
            nid = self.add(
                self._next_tag(f"zone_{label}"),
                PrimitiveGeom(shape="prism", polygon=poly, height=0.02),
                "terrain",
                t=(0, 0, ztop - 0.02),
                friction=mu,
                material=label,
            )
            self.zones.append(FrictionZone(
                label=label, polygon=poly, mu=mu, stiffness_n_per_m=stiff, node_ref=nid,
            ))
        else:
            raise ValueError(f"unknown terrain patch kind {slot.kind!r}")

        self.dag.append({
            "patch_id": slot.patch_id,
            "kind": slot.kind,
            "center": [round(slot.cx, 3), round(slot.cy, 3)],
            "size": [round(slot.width, 3), round(slot.length, 3)],
            "yaw": round(slot.yaw, 4),
            "local_level": slot.local_level,
        })


def _plan_grid_slots(sx: float, sy: float, kinds: list[str], level: int, rng) -> tuple[list[PatchSlot], list]:
    """Composable multi-tile Patch DAG: shuffles feature patches onto interior grid tiles."""
    patch_kinds = [k for k in kinds if k != "undulation"] + ["friction_gravel", "friction_smooth"]
    cols = max(2, int(math.ceil(math.sqrt(len(patch_kinds)))))
    rows = max(2, int(math.ceil(len(patch_kinds) / cols)))
    margin_x, margin_y = sx * 0.12, sy * 0.12
    usable_x, usable_y = sx - 2 * margin_x, sy - 2 * margin_y
    cell_w, cell_h = usable_x / cols, usable_y / rows
    tiles = []
    for r in range(rows):
        for c in range(cols):
            cx = -sx / 2 + margin_x + (c + 0.5) * cell_w
            cy = -sy / 2 + margin_y + (r + 0.5) * cell_h
            tiles.append((cx, cy))
    rng.shuffle(tiles)
    slots = []
    for idx, kind in enumerate(patch_kinds):
        cx, cy = tiles[idx % len(tiles)]
        # Keep a clear corridor between tiles so quadruped paths stay traversable.
        pw, pl = cell_w * 0.72, cell_h * 0.72
        yaw = rng.choice([0.0, math.pi / 2, math.pi, -math.pi / 2])
        if kind.startswith("friction_"):
            yaw = 0.0
        slots.append(PatchSlot(f"p{idx}_{kind}", kind, cx, cy, pw, pl, yaw, level))
    spawns = [
        _rect_poly(-sx * 0.40, -sy * 0.40, sx * 0.14, sy * 0.14),
        _rect_poly(sx * 0.40, sy * 0.40, sx * 0.14, sy * 0.14),
    ]
    return slots, spawns


def _plan_track_slots(sx: float, sy: float, kinds: list[str], level: int, rng) -> tuple[list[PatchSlot], list]:
    """Sequential curriculum obstacle course: monotonically increasing difficulty along +X."""
    patch_kinds = [k for k in kinds if k != "undulation"] + ["friction_gravel", "friction_smooth"]
    n = max(1, len(patch_kinds))
    margin_x = sx * 0.14
    span_x = sx - 2 * margin_x
    step_x = span_x / n
    slots = []
    for i, kind in enumerate(patch_kinds):
        frac = i / max(n - 1, 1)
        local_lv = max(1, min(5, int(round(1 + frac * (level - 1)))))
        cx = -sx / 2 + margin_x + (i + 0.5) * step_x
        cy = rng.uniform(-sy * 0.10, sy * 0.10)
        pw = step_x * 0.78
        pl = min(sy * 0.42, 8.0)
        slots.append(PatchSlot(f"track_{i}_{kind}", kind, cx, cy, pw, pl, 0.0, local_lv))
    spawns = [
        _rect_poly(-sx * 0.43, 0.0, sx * 0.10, sy * 0.25),
        _rect_poly(sx * 0.43, 0.0, sx * 0.10, sy * 0.25),
    ]
    return slots, spawns


def _plan_legacy_slots(sx: float, sy: float, kinds: list[str], level: int) -> tuple[list[PatchSlot], list]:
    """M2 fixed-coordinate reference slots."""
    k = min(sx, sy) / 40.0
    preset = {
        "slope": (-8 * k, 0.0, 12 * k, 12 * k, 0.0),
        "gap": (5.5 * k, 0.0, 6.8 * k, 16 * k, 0.0),
        "stairs": (0.0, 10 * k, 4.0 * k, 5.0 * k, 0.0),
        "stepping_stones": (5.5 * k, 0.0, 3.0 * k, 14 * k, 0.0),
        "rubble": (0.0, -0.35 * sy, 0.85 * sx, 0.20 * sy, 0.0),
    }
    slots = [PatchSlot(f"legacy_{name}", name, *preset[name], level)
             for name in kinds if name in preset]
    slots.append(PatchSlot("legacy_gravel", "friction_gravel", -12 * k, 15 * k, 12 * k, 6 * k, 0.0, level))
    slots.append(PatchSlot("legacy_smooth", "friction_smooth", 13 * k, -14 * k, 10 * k, 8 * k, 0.0, level))
    spawns = [
        [(-18 * k, -18 * k), (-12 * k, -18 * k), (-12 * k, -12 * k), (-18 * k, -12 * k)],
        [(12 * k, 12 * k), (18 * k, 12 * k), (18 * k, 18 * k), (12 * k, 18 * k)],
    ]
    return slots, spawns


def generate(config: dict, seed: int, world_id: str = "terrain"):
    cfg = {**DEFAULTS, **config}
    level = int(cfg["level"])
    layout = str(cfg.get("layout", "grid"))
    if layout not in ("grid", "track", "legacy"):
        raise ValueError(f"terrain layout must be grid|track|legacy, got {layout!r}")
    sx, sy = cfg["size"]
    res = float(cfg["res"])
    nx, ny = int(round(sx / res)) + 1, int(round(sy / res)) + 1
    tree = SeedTree(seed)
    rng_t = tree.stream("topology").derive("terrain", layout, level).rng()
    rng_p = tree.stream("placement").derive("terrain", layout, level).rng()
    xs = np.linspace(-sx / 2, sx / 2, nx)
    ys = np.linspace(-sy / 2, sy / 2, ny)
    X, Y = np.meshgrid(xs, ys)

    kinds = list(cfg["features"])
    amp = 0.04 * level if "undulation" in kinds else 0.0
    f1, f2 = rng_t.uniform(0.15, 0.35), rng_t.uniform(0.15, 0.35)
    p1, p2 = rng_t.uniform(0, 6.28), rng_t.uniform(0, 6.28)
    h = amp * (np.sin(X * f1 + p1) * np.cos(Y * f2 + p2))

    builder = _TerrainBuilder(sx, sy, res, X, Y, h)
    if "undulation" in kinds:
        builder.features.append(TerrainFeature(kind="undulation", params={"amp_m": amp}))

    if layout == "grid":
        slots, spawns = _plan_grid_slots(sx, sy, kinds, level, rng_t)
    elif layout == "track":
        slots, spawns = _plan_track_slots(sx, sy, kinds, level, rng_t)
    else:
        slots, spawns = _plan_legacy_slots(sx, sy, kinds, level)

    # Apply continuous heightfield patches first so discrete obstacles sit on final elevations.
    hf_first = [s for s in slots if s.kind in ("slope", "gap")]
    discrete = [s for s in slots if s.kind not in ("slope", "gap")]
    for slot in hf_first + discrete:
        builder.apply_patch(slot, rng_p)
    # Preserve logical slot order in patch_dag (e.g., track order along +X).
    dag_by_id = {d["patch_id"]: d for d in builder.dag}
    builder.dag = [dag_by_id[s.patch_id] for s in slots if s.patch_id in dag_by_id]

    builder.add(
        "terrain",
        HeightfieldGeom(file="attachments/terrain.f32.npy", size=(sx, sy), rows=ny, cols=nx),
        "terrain",
        material="ground",
        friction=0.8,
    )
    world = WorldSpec(
        meta=Meta(
            id=world_id,
            name=f"terrain_{layout}_L{level}_{seed}",
            generator=GeneratorInfo(
                name="argus.terrain",
                version=__version__,
                seed=seed,
                params_hash=fingerprint(cfg),
            ),
        ),
        ontology=default_ontology(),
        materials=[
            Material(id="ground", base_color=(0.45, 0.42, 0.38)),
            Material(id="rock", base_color=(0.5, 0.5, 0.52)),
            Material(id="gravel", base_color=(0.55, 0.5, 0.42)),
            Material(id="smooth", base_color=(0.6, 0.62, 0.65)),
        ],
        nodes=builder.nodes,
        extensions={
            "terrain_field": TerrainField(
                base={"file": "attachments/terrain.f32.npy", "size_m": [sx, sy], "res_m": res},
                layout=layout,
                patch_dag=builder.dag,
                features=builder.features,
                friction_zones=builder.zones,
                difficulty={
                    "level": level,
                    "curriculum": {1: "flat", 2: "gentle", 3: "moderate", 4: "rough", 5: "extreme"},
                },
                spawn_zones=spawns,
            ).model_dump(mode="json")
        },
    )
    return world, {"attachments/terrain.f32.npy": builder.h.astype(np.float32)}, {"config": cfg, "seed_tree": tree.to_dict()}


def attach_tasks(world: WorldSpec, world_dir, n_tasks: int = 4, seed: int = 0) -> WorldSpec:
    """Sample start/goal traversable tasks with HeightFieldOracle + RobotTaskSpec."""
    oracles = Oracles(world, world_dir)
    tf = world.extensions["terrain_field"]
    spec = RobotTaskSpec(level=int(tf["difficulty"]["level"]), n_tasks=n_tasks)
    sampler = ObserverSampler(world, oracles)
    res = sampler.sample(spec, SeedTree(seed).stream("observer").derive("terrain_task"), n_tasks)
    tasks = [
        TerrainTask(
            task_id=f"t{i}",
            start=p.t,
            goal=tuple(p.meta["goal"]),
            path_len_m=p.meta["path_len_m"],
            level=p.meta["level"],
            path=[tuple(q) for q in p.meta["path"]],
        )
        for i, p in enumerate(res.poses)
    ]
    tf["tasks"] = [t.model_dump(mode="json") for t in tasks]
    return world
