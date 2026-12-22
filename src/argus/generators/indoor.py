"""Indoor layout generator (M3b): single generative truth -> rectangular partition
-> shared-wall openings (door >= 0.9 m + swing forbidden sector) -> segmented wall
boxes (piers + lintel) + floors/ceilings + per-room lights -> real 3D-DOM tree
root -> storey -> room -> furniture filled via LayoutSolver + Prefab + Binder.
Consumes M3a kernel only; no wheel reinvention.
"""
from __future__ import annotations

import math
import random

import numpy as np
from shapely.geometry import Polygon

from .. import __version__
from ..catalog.binder import Binder, SemanticSlot
from ..ir.core import (CameraIntrinsics, Environment, GeneratorInfo, Light, Meta, Node,
                       PrimitiveGeom, Semantic, Sensor, Socket, Transform, WorldSpec, Material)
from ..ir.extensions import IndoorLayout, Opening, Portal, Room, Storey
from ..ontology import default_ontology
from ..pcg.layout import LayoutSolver, PlaceRequest, SupportSurface
from ..pcg.prefab import Prefab, instantiate
from ..utils import derived_seed, fingerprint, quat_from_yaw

DEFAULTS = dict(width=10.0, depth=8.0, hallway_w=2.0, wall_t=0.12, door_w=0.95,
                door_h=2.1, ceil_h=2.6, storeys=1,
                room_kinds=((("living", "bedroom"), ("study",)), (("study", "guest"), ("bedroom",))))
SLOT_SIZES = {
    "sofa": {"x": (1.8, 2.4), "y": (0.8, 1.0), "z": (0.7, 0.9)},
    "table": {"x": (1.0, 1.4), "y": (0.6, 0.8), "z": (0.4, 0.5)},
    "bed": {"x": (1.9, 2.1), "y": (1.4, 1.6), "z": (0.4, 0.6)},
    "cabinet": {"x": (0.8, 1.2), "y": (0.4, 0.6), "z": (1.0, 1.4)},
    "shelf": {"x": (0.8, 1.2), "y": (0.3, 0.4), "z": (1.4, 1.8)},
    "lamp": {"x": (0.15, 0.3), "y": (0.15, 0.3), "z": (0.3, 0.5)},
    "clock": {"x": (0.15, 0.3), "y": (0.1, 0.2), "z": (0.2, 0.35)},
    "chair": {"x": (0.45, 0.6), "y": (0.45, 0.6), "z": (0.8, 1.0)},
}
ONTOLOGY_ALIAS = {"clock": "appliance"}
ROOM_SLOTS = {
    "living": [("sofa", "edge_parallel"), ("table", "free"), ("lamp", "on:table")],
    "bedroom": [("bed", "edge_parallel"), ("cabinet", "edge"), ("lamp", "on:cabinet")],
    "guest": [("bed", "edge_parallel"), ("lamp", "on:bed")],
    "study": [("workstation", "edge")],
    "hallway": [("shelf", "edge"), ("clock", "on:shelf")],
}
WORKSTATION = Prefab(prefab_id="workstation", nodes=[
    {"local_id": "desk", "geometry": {"shape": "box", "size": (1.2, 0.7, 0.75)}, "cls": "table",
     "t": (0, 0, 0.375), "sockets": [{"name": "top_surface", "t": (0, 0, 0.375), "kind": "support",
                                     "polygon": [[-0.6, -0.35], [0.6, -0.35], [0.6, 0.35], [-0.6, 0.35]]}]},
    {"local_id": "chair", "parent": "desk", "geometry": {"shape": "box", "size": (0.5, 0.5, 0.9)},
     "cls": "chair", "t": (0, -0.75, 0.45), "yaw": 0.0},
], sub_slots=[{"slot_id": "lamp", "semantic_class": "lamp", "open_vocab": ["lamp", "light"],
               "size_range_m": SLOT_SIZES["lamp"], "attach_node": "desk", "socket": "top_surface",
               "offset": (0.4, 0, 0)}])


class _IndoorBuilder:
    def __init__(self, cfg, seed, catalog):
        self.cfg = cfg
        self.rng = random.Random(derived_seed("indoor", seed, cfg["storeys"]))
        self.binder = Binder(catalog, "dev")
        self.nodes: list[Node] = []
        self.refs = []
        self.iid = 0
        self.rooms: list[Room] = []
        self.storeys: list[Storey] = []
        self.openings: list[Opening] = []
        self.portals: list[Portal] = []
        self.wall_lines: list[dict] = []
        self.lights: list[Light] = []

    def add(self, nid, geom, cls, parent="root", t=(0, 0, 0), yaw=0.0, s=(1, 1, 1),
            tags=(), sockets=(), open_vocab=(), material=None):
        self.iid += 1
        self.nodes.append(Node(
            id=nid, parent=parent, transform=Transform(t=tuple(float(v) for v in t),
                                                       r_quat=tuple(quat_from_yaw(yaw)), s=tuple(s)),
            geometry=geom, semantic=Semantic(cls=cls, instance_id=self.iid, open_vocab=list(open_vocab)),
            tags=list(tags), sockets=[Socket(**sk) for sk in sockets], material=material))
        return nid

    def box(self, nid, cx, cy, cz, sx, sy, sz, cls, parent="root", **kw):
        return self.add(nid, PrimitiveGeom(shape="box", size=(sx, sy, sz)), cls, parent=parent,
                        t=(cx, cy, cz), **kw)

    def wall_line(self, wid, a, b, z0, z1, parent, openings=()):
        """Segmented wall: piers + lintels; openings recorded with swing sectors."""
        a = np.array(a, float); b = np.array(b, float)
        L = float(np.linalg.norm(b - a))
        u = (b - a) / L
        horiz = abs(u[0]) > abs(u[1])
        ops = sorted(openings, key=lambda o: o[0])
        cuts = []
        cur = 0.0
        for c, w, h, swing in ops:
            cuts.append((cur, c - w / 2, z0, z1))
            cuts.append((c - w / 2, c + w / 2, z0 + h, z1))   # lintel
            self.openings.append(Opening(wall_id=wid, center=tuple(a + u * c), width_m=w,
                                         height_m=h, swing_poly=swing))
            cur = c + w / 2
        cuts.append((cur, L, z0, z1))
        refs = []
        for i, (s0, s1, zz0, zz1) in enumerate(cuts):
            if s1 - s0 < 1e-6 or zz1 - zz0 < 1e-6:
                continue
            mid = a + u * (s0 + s1) / 2
            sx = (s1 - s0) if horiz else self.cfg["wall_t"]
            sy = self.cfg["wall_t"] if horiz else (s1 - s0)
            refs.append(self.box(f"{wid}_seg{i}", mid[0], mid[1], (zz0 + zz1) / 2,
                                 sx, sy, zz1 - zz0, "wall", parent=parent))
        self.wall_lines.append({"wall_id": wid, "a": tuple(a), "b": tuple(b), "node_refs": refs})
        return refs

    def partition(self, storey_id, z0, kinds_top, kinds_bottom):
        W, D = self.cfg["width"], self.cfg["depth"]
        hw = self.cfg["hallway_w"]
        cy = D / 2
        hall = [(0, cy - hw / 2), (W, cy - hw / 2), (W, cy + hw / 2), (0, cy + hw / 2)]
        self.rooms.append(Room(room_id=f"{storey_id}_hallway", kind="hallway", floor_id=storey_id,
                               polygon=hall, z_floor=z0, z_ceil=z0 + self.cfg["ceil_h"]))
        bands = [(cy + hw / 2, D, kinds_top), (0, cy - hw / 2, kinds_bottom)]
        for y0, y1, kinds in bands:
            n = len(kinds)
            for i, kind in enumerate(kinds):
                x0, x1 = W * i / n, W * (i + 1) / n
                rid = f"{storey_id}_{kind}{i}"
                self.rooms.append(Room(room_id=rid, kind=kind, floor_id=storey_id,
                                       polygon=[(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
                                       z_floor=z0, z_ceil=z0 + self.cfg["ceil_h"]))
        return cy

    def build_storey(self, storey_id, z0, kinds_top, kinds_bottom):
        cfg = self.cfg
        W, D, wt = cfg["width"], cfg["depth"], cfg["wall_t"]
        z1 = z0 + cfg["ceil_h"]
        self.storeys.append(Storey(storey_id=storey_id, z_floor=z0, z_ceil=z1,
                                   rooms=[r.room_id for r in self.rooms if r.floor_id == storey_id]))
        self.add(storey_id, None, "wall", tags=["storey"])
        cy = self.partition(storey_id, z0, kinds_top, kinds_bottom)
        # exterior walls (entry door on south at hallway center)
        self.wall_line(f"{storey_id}_ext_s", (0, 0), (W, 0), z0, z1, storey_id,
                       openings=[(W / 2, cfg["door_w"], cfg["door_h"],
                                  [(W / 2 - cfg["door_w"] / 2, 0), (W / 2 + cfg["door_w"] / 2, 0),
                                   (W / 2 + cfg["door_w"] / 2, cfg["door_w"]), (W / 2 - cfg["door_w"] / 2, cfg["door_w"])])])
        self.wall_line(f"{storey_id}_ext_n", (0, D), (W, D), z0, z1, storey_id)
        self.wall_line(f"{storey_id}_ext_w", (0, 0), (0, D), z0, z1, storey_id)
        self.wall_line(f"{storey_id}_ext_e", (W, 0), (W, D), z0, z1, storey_id)
        # hallway walls with a door per adjacent room (connection graph room<->hallway)
        rooms = [r for r in self.rooms if r.floor_id == storey_id and r.kind != "hallway"]
        for side, wy in (("s", cy - cfg["hallway_w"] / 2), ("n", cy + cfg["hallway_w"] / 2)):
            band = [r for r in rooms if (r.polygon[0][1] >= wy - 1e-9 if side == "n" else r.polygon[0][1] <= wy + 1e-9 and r.polygon[2][1] <= wy + 1e-9)]
            band = [r for r in rooms if (min(p[1] for p in r.polygon) >= wy - 1e-9 if side == "n"
                                         else max(p[1] for p in r.polygon) <= wy + 1e-9)]
            ops = []
            for r in band:
                cx = (r.polygon[0][0] + r.polygon[1][0]) / 2
                into = -1 if side == "s" else 1   # swing into room side (s: rooms below, n: above)
                swing = [(cx - cfg["door_w"] / 2, wy), (cx + cfg["door_w"] / 2, wy),
                         (cx + cfg["door_w"] / 2, wy + into * cfg["door_w"]),
                         (cx - cfg["door_w"] / 2, wy + into * cfg["door_w"])]
                ops.append((cx, cfg["door_w"], cfg["door_h"], swing))
            self.wall_line(f"{storey_id}_hall_{side}", (0, wy), (W, wy), z0, z1, storey_id, openings=ops)
        # interior side walls between adjacent rooms in same band
        for y0, y1, kinds in ((cy + cfg["hallway_w"] / 2, D, kinds_top), (0, cy - cfg["hallway_w"] / 2, kinds_bottom)):
            for i in range(1, len(kinds)):
                x = W * i / len(kinds)
                self.wall_line(f"{storey_id}_part_{int(round(y0 * 10))}_{i}", (x, y0), (x, y1), z0, z1, storey_id)
        # floors / ceilings / lights per room
        for r in [r for r in self.rooms if r.floor_id == storey_id]:
            xs = [p[0] for p in r.polygon]; ys = [p[1] for p in r.polygon]
            cx, cyr = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
            sx, sy = max(xs) - min(xs), max(ys) - min(ys)
            self.add(r.room_id, None, "wall", parent=storey_id, tags=["room", r.kind])
            self.box(f"{r.room_id}_floor", cx, cyr, z0 - 0.05, sx, sy, 0.1, "floor", parent=r.room_id)
            self.box(f"{r.room_id}_ceil", cx, cyr, z1 + 0.05, sx, sy, 0.1, "ceiling",
                     parent=r.room_id, tags=["ceiling"])
            self.lights.append(Light(id=f"{r.room_id}_light", kind="point", t=(cx, cyr, z1 - 0.25),
                                     energy=80.0, color=(1.0, 0.95, 0.85)))
        self.fill_furniture(storey_id, z0)

    def _bind_node(self, slot_cls, parent, t, yaw, prefix, open_vocab=(), host_scale=(1, 1, 1), binding=None):
        if binding is None:
            slot = SemanticSlot(slot_id=f"{prefix}_{slot_cls}", semantic_class=slot_cls,
                                open_vocab=list(open_vocab) or [slot_cls],
                                size_range_m=SLOT_SIZES.get(slot_cls, {}))
            binding = self.binder.bind_ref(slot, self.rng)
        b, ref = binding
        self.refs.append(ref)
        dims = ref.dimensions_m or (tuple(ref.fallback.size) if ref.fallback else (1.0, 1.0, 1.0))
        s = tuple((b.scale or (1.0, 1.0, 1.0))[i] / host_scale[i] for i in range(3))
        geom = {"kind": "asset", "asset_id": ref.asset_id} if b.kind == "asset" else ref.fallback
        hz = dims[2] * (b.scale or (1, 1, 1))[2]
        sem_cls = ONTOLOGY_ALIAS.get(slot_cls, slot_cls)
        nid = self.add(f"{prefix}_{slot_cls}", geom, sem_cls, parent=parent,
                       t=(t[0], t[1], t[2] + hz / 2 / host_scale[2]), yaw=yaw, s=s,
                       open_vocab=list(open_vocab) or [slot_cls],
                       sockets=[{"name": "top_surface", "t": (0, 0, dims[2] / 2), "kind": "support",
                                 "polygon": [[-dims[0] / 2, -dims[1] / 2],
                                             [dims[0] / 2, -dims[1] / 2],
                                             [dims[0] / 2, dims[1] / 2],
                                             [-dims[0] / 2, dims[1] / 2]]}])
        return nid, dims, s

    def fill_furniture(self, storey_id, z0):
        cfg = self.cfg
        wt = cfg["wall_t"]
        for r in [r for r in self.rooms if r.floor_id == storey_id]:
            xs = [p[0] for p in r.polygon]; ys = [p[1] for p in r.polygon]
            inner = [(min(xs) + wt, min(ys) + wt), (max(xs) - wt, min(ys) + wt),
                     (max(xs) - wt, max(ys) - wt), (min(xs) + wt, max(ys) - wt)]
            swings = [o.swing_poly for o in self.openings
                      if o.swing_poly and Polygon(o.swing_poly).intersects(Polygon(r.polygon))]
            if r.kind == "hallway":
                # keep door approach corridors on the hallway side free of furniture
                for o in self.openings:
                    if o.wall_id not in (f"{storey_id}_hall_s", f"{storey_id}_hall_n"):
                        continue
                    cx, wy = o.center
                    hw = o.width_m / 2 + 0.3
                    if o.wall_id.endswith("_s"):
                        swings.append([(cx - hw, wy), (cx + hw, wy), (cx + hw, wy + 0.7), (cx - hw, wy + 0.7)])
                    else:
                        swings.append([(cx - hw, wy - 0.7), (cx + hw, wy - 0.7), (cx + hw, wy), (cx - hw, wy)])
            surf = SupportSurface(polygon=inner, z=z0, forbidden=swings)
            slots = ROOM_SLOTS.get(r.kind, [])
            reqs, meta = [], []
            for cls, mode in slots:
                if mode.startswith("on:"):
                    continue
                binding = None
                if cls == "workstation":
                    fp = (1.3, 1.7)
                else:
                    slot = SemanticSlot(slot_id=f"{r.room_id}_{cls}_{cls}", semantic_class=cls,
                                        size_range_m=SLOT_SIZES.get(cls, {}))
                    binding = self.binder.bind_ref(slot, self.rng)
                    b, ref = binding
                    if b.kind == "proxy":
                        fp = tuple(b.proxy_size[:2])
                    else:
                        d = ref.dimensions_m or (1, 1, 1)
                        sc = b.scale or (1, 1, 1)
                        fp = (d[0] * sc[0], d[1] * sc[1])
                cons = ([{"kind": "against_edge", "parallel": True}] if mode == "edge_parallel"
                        else [{"kind": "against_edge"}] if mode == "edge" else [])
                reqs.append(PlaceRequest(f"{r.room_id}_{cls}", fp, cons))
                meta.append((cls, mode, binding))
            if not reqs:
                continue
            try:
                sol = LayoutSolver(surf, random.Random(derived_seed("layout", r.room_id))).solve(reqs)
            except RuntimeError:
                sol = []
            placed = {}
            for pl, (cls, mode, binding) in zip(sol, meta):
                if cls == "workstation":
                    nodes, att = instantiate(WORKSTATION, pl.req_id, parent=r.room_id,
                                             t=(pl.x, pl.y, z0), yaw=pl.yaw, instance_base=self.iid)
                    self.iid += len(nodes)
                    self.nodes.extend(nodes)
                    placed["table"] = f"{pl.req_id}_desk"
                    for a in att:
                        hs = next(n for n in self.nodes if n.id == a["attach_node"]).transform.s
                        nid, d, s = self._bind_node(a["semantic_class"], a["attach_node"],
                                                    self._socket_local(a["attach_node"], a["socket"], a["offset"]),
                                                    0.0, a["slot_id"], a["open_vocab"], host_scale=hs)
                    continue
                nid, d, s = self._bind_node(cls, r.room_id, (pl.x, pl.y, z0), pl.yaw, pl.req_id,
                                            binding=binding)
                placed[cls] = nid
            for cls, mode in slots:
                if not mode.startswith("on:"):
                    continue
                host = placed.get(mode[3:])
                if host is None:
                    continue
                off = (0.2, 0.0, 0.0)
                hs = next(n for n in self.nodes if n.id == host).transform.s
                nid, d, s = self._bind_node(cls, host, self._socket_local(host, "top_surface", off),
                                            self.rng.uniform(0, 6.28), f"{host}_{cls}",
                                            open_vocab=[cls, "small_object"], host_scale=hs)

    def _socket_local(self, node_id, socket_name, offset):
        """Socket pose in the HOST's local frame (child node t is parent-relative)."""
        n = next(n for n in self.nodes if n.id == node_id)
        sk = next(s for s in n.sockets if s.name == socket_name)
        return (sk.t[0] + offset[0], sk.t[1] + offset[1], sk.t[2] + offset[2])

    def _socket_t(self, node_id, socket_name, offset):
        n = next(n for n in self.nodes if n.id == node_id)
        sk = next(s for s in n.sockets if s.name == socket_name)
        return (n.transform.t[0] + sk.t[0] + offset[0],
                n.transform.t[1] + sk.t[1] + offset[1],
                n.transform.t[2] + sk.t[2] + offset[2])


def generate(config: dict, seed: int, world_id: str = "indoor", catalog: dict | None = None):
    cfg = {**DEFAULTS, **config}
    if catalog is None:
        import json
        from pathlib import Path
        cp = Path("catalog/catalog.json")
        catalog = json.loads(cp.read_text("utf-8")) if cp.is_file() else {"assets": []}
    b = _IndoorBuilder(cfg, seed, catalog)
    storeys = int(cfg["storeys"])
    kinds = cfg["room_kinds"]
    for k in range(storeys):
        z0 = k * (cfg["ceil_h"] + 0.2)
        kt, kb = kinds[k % len(kinds)]
        b.build_storey(f"storey_{k}", z0, list(kt), list(kb))
    if storeys > 1:
        # stair portal in hallway: steps + portal edge
        z0, z1 = 0.0, cfg["ceil_h"] + 0.2
        cx, cy = cfg["width"] - 1.2, cfg["depth"] / 2
        for i in range(8):
            b.box(f"stair_{i}", cx, cy - 0.9 + i * 0.22, z0 + (i + 1) * (z1 - z0) / 8 / 2,
                  1.0, 0.22, (i + 1) * (z1 - z0) / 8, "floor", parent="storey_0", tags=["stairs"])
        b.portals.append(Portal(from_floor="storey_0", to_floor="storey_1", x=cx, y=cy - 0.9, z=z0, kind="stairs"))
        b.portals.append(Portal(from_floor="storey_1", to_floor="storey_0", x=cx, y=cy + 0.86, z=z1, kind="stairs"))
    layout = IndoorLayout(storeys=b.storeys, rooms=b.rooms, openings=b.openings,
                          portals=b.portals, wall_lines=b.wall_lines)
    sensors = [Sensor(id="cam_front", intrinsics=CameraIntrinsics(width=1920, height=1080,
                      fx=960, fy=960, cx=960, cy=540), mount_node=b.rooms[0].room_id,
                      mount_t=(0, 0, 1.5))]
    world = WorldSpec(
        meta=Meta(id=world_id, name=f"indoor_{storeys}s_{seed}",
                  generator=GeneratorInfo(name="argus.indoor", version=__version__, seed=seed,
                                          params_hash=fingerprint(cfg))),
        ontology=default_ontology(), assets=b.refs,
        materials=[Material(id="wallmat", base_color=(0.85, 0.83, 0.78)),
                   Material(id="floormat", base_color=(0.6, 0.5, 0.4))],
        nodes=b.nodes, sensors=sensors, environment=Environment(lights=b.lights, ambient=0.35),
        extensions={"indoor_layout": layout.model_dump(mode="json")})
    return world, {}, {"config": cfg, "bindings": b.binder.provenance()}
