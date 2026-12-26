"""Engine-free L4 vignettes. All positions are world ENU metres, +X forward."""
from __future__ import annotations

import math
import random
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Literal, Sequence

from shapely.geometry import LineString, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.prepared import prep

from ..assets import load_catalog
from ..catalog.binder import Binder, SemanticSlot
from ..ir.core import AssetGeom, AssetRef, Node, Physics, PrimitiveGeom, Semantic, Transform
from ..utils import quat_from_yaw
from .causal_types import HybridGraph, VignetteAnchor, ZoneType
from .layout import _rect_fp
from .prefab import Prefab, instantiate
from .spline_road import catmull_rom_chain


@dataclass
class VignetteConfig:
    asset_mode: Literal["proxy", "catalog"] = "proxy"
    municipal_spacing_m: float = 24.0
    tree_spacing_m: float = 18.0
    street_offset_m: float = 5.0
    roadwork_clearance_m: float = 3.0
    parking_occupancy_min: float = .60
    parking_occupancy_max: float = .80
    min_clearance_m: float = .08
    max_attempts: int = 24


@dataclass
class VignetteResult:
    nodes: list[Node] = field(default_factory=list)
    assets: list[AssetRef] = field(default_factory=list)
    anchors: list[VignetteAnchor] = field(default_factory=list)
    provenance: dict = field(default_factory=dict)
    metrics: dict = field(default_factory=dict)


def check_clearance(candidate: Polygon, occupied=(), keepouts=(), min_clearance_m=0.0):
    """Both touching and penetrating the exclusion envelope are forbidden."""
    test = candidate.buffer(min_clearance_m) if min_clearance_m else candidate
    return all(p.disjoint(test) for p in keepouts) and all(p.disjoint(test) for p in occupied)


def _cells(fp, margin=0.):
    """Index every overlapped 6 m bucket, including across negative axes."""
    x0, y0, x1, y1 = fp.bounds
    for x in range(math.floor((x0-margin)/6), math.floor((x1+margin)/6)+1):
        for y in range(math.floor((y0-margin)/6), math.floor((y1+margin)/6)+1):
            yield x, y


def _catalog_binder(catalog):
    if catalog is None:
        path = Path("catalog/catalog.json")
        catalog = load_catalog(path) if path.is_file() else {}
    meshes = []
    for asset in catalog.get("assets", []):
        dims = asset.get("dimensions_m") or ()
        if (asset.get("license_tier") == "cc0"
                and Path(asset.get("mesh_rel_path") or "").suffix.lower() in (".gltf", ".glb")
                and len(dims) == 3 and all(math.isfinite(d) and d > 0 for d in dims)):
            meshes.append(asset)
    return Binder({"assets": meshes}, profile="dev")


def _edge_pose(line, distance, side, offset):
    p = line.interpolate(distance)
    a, b = line.interpolate(distance - .25), line.interpolate(distance + .25)
    yaw = math.atan2(b.y-a.y, b.x-a.x)
    return (p.x - side*offset*math.sin(yaw), p.y + side*offset*math.cos(yaw)), yaw


# A fixed shoulder formation in the local tangent frame, projected onto terrain
# per component. Preflight the entire formation before adding any node or asset.
_WORK = Prefab(prefab_id="roadwork", nodes=[
    dict(local_id="barrier", cls="obstacle", t=(-2, 0, .5),
         geometry=dict(shape="box", size=(2., .5, 1.)), open_vocab=["barrier"]),
    *[dict(local_id=f"cone_{i}", cls="prop", t=(i*.95-.4, 0, .325),
           geometry=dict(shape="cylinder", radius=.225, height=.65), open_vocab=["cone"])
      for i in range(3)],
    dict(local_id="warning_sign", cls="traffic_sign", t=(2.6, 0, .7),
         geometry=dict(shape="box", size=(.55, .18, 1.4)), open_vocab=["warning_sign"]),
])


class _Placer:
    def __init__(self, graph, anchors, seed, config, catalog, terrain, road_keepout, hardscape, instance_base):
        self.graph, self.anchors, self.config = graph, anchors, config
        self.rng = random.Random(seed)
        self.asset_rng = random.Random(f"vignettes:{seed}")
        self.terrain = terrain
        self.nodes: list[Node] = []
        self.assets: dict[str, AssetRef] = {}
        self.generated_anchors = list(anchors)
        self.buckets = defaultdict(list)
        self.instance_base = instance_base
        self.binder = _catalog_binder(catalog) if config.asset_mode == "catalog" else None
        self.lines = {e.edge_id: LineString(catmull_rom_chain(e.control_points)) for e in graph.edges}
        # The caller's actual swept and buffered lane/junction mask takes precedence.
        if road_keepout is None:
            from shapely.ops import unary_union
            road_keepout = unary_union([line.buffer(3.6) for line in self.lines.values()])
        self.keepouts = [prep(road_keepout)]
        self.keepouts.extend(prep(Polygon(r)) for p in graph.parcels for r in p.road_keepout)
        self.hardscape = prep(hardscape) if hardscape is not None else None
        self.metrics = dict(rejected_candidates=0, municipal=0, roadwork_clusters=0,
                            parking_total=0, parking_occupied=0, ecology_clusters=0)

    def _bind(self, node, dims, ground):
        # Avoid generic "prop" matches (e.g. a toolbox in a cone slot).
        role = node.semantic.open_vocab[0]
        slot = SemanticSlot(slot_id=node.id, semantic_class=role,
                            open_vocab=node.semantic.open_vocab,
                            size_range_m={k: (.7*d, d) for k, d in zip("xyz", dims)})
        binding, ref = self.binder.bind_ref(slot, self.asset_rng)
        if binding.proxy:
            return
        # Binder scores sizes but its mean scale can overflow a narrow slot.
        scale = min(d/a for d, a in zip(dims, ref.dimensions_m))
        binding.scale = (scale,)*3
        node.transform.s = binding.scale
        node.transform.t = (*node.transform.t[:2], ground + scale*ref.dimensions_m[2]/2)
        node.geometry = AssetGeom(asset_id=ref.asset_id)
        self.assets[ref.asset_id] = ref

    def _place(self, group, *, support=None, default_z=0.):
        pending = []
        margin = self.config.min_clearance_m
        for node in group:
            x, y, _ = node.transform.t
            q = node.transform.r_quat
            yaw = 2*math.atan2(q[3], q[0])
            g = node.geometry
            dims = g.size or (2*g.radius, 2*g.radius, g.height)
            fp = _rect_fp(x, y, yaw, *dims[:2], 0)
            nearby = (other for key in _cells(fp, margin) for other in self.buckets.get(key, ()))
            blocked = not check_clearance(fp, nearby, self.keepouts, margin)
            if support is None:
                blocked |= self.hardscape is not None and self.hardscape.intersects(fp)
            else:
                # L3 parking yaw is the vehicle axis, bench yaw is the facing normal.
                # Only the named anchor's oriented slot may overlap L3.
                if support.footprint_m != (1., 1.):
                    axis = support.yaw + (math.pi/2 if support.kind == "plaza_edge" else 0)
                    slot = _rect_fp(*support.t[:2], axis, *support.footprint_m, 1e-8)
                    blocked |= not slot.covers(fp)
                blocked |= self.hardscape is not None and not self.hardscape.covers(fp)
            if blocked or any(fp.distance(other) <= margin for _, other, _ in pending):
                self.metrics["rejected_candidates"] += 1
                return False
            pending.append((node, fp, dims))
        for node, fp, dims in pending:
            xy = node.transform.t[:2]
            ground = (support.t[2] if support is not None else
                      float(self.terrain(*xy)) if self.terrain else default_z)
            node.transform.t = (*xy, ground + dims[2]/2)
            node.semantic.instance_id = self.instance_base + len(self.nodes) + 1
            if self.binder:
                self._bind(node, dims, ground)
            node.physics = Physics()
            self.nodes.append(node)
            for key in _cells(fp):
                self.buckets[key].append(fp)
        return True

    def _add(self, nid, cls, xy, yaw, size, tags, vocab, *, support=None, default_z=0.):
        if cls in ("tree", "lamp", "bush"):
            geom = PrimitiveGeom(shape="cylinder", radius=size[0]/2, height=size[2])
        else:
            geom = PrimitiveGeom(shape="box", size=size)
        node = Node(id=nid, transform=Transform(t=(*xy, 0.), r_quat=tuple(quat_from_yaw(yaw))),
                    geometry=geom, tags=tags,
                    semantic=Semantic(cls=cls, instance_id=1, open_vocab=vocab))
        return self._place([node], support=support, default_z=default_z)

    def municipal(self):
        cfg = self.config
        for edge in self.graph.edges:
            if edge.road_class not in ("boulevard", "core_street"):
                continue
            line = self.lines[edge.edge_id]
            if line.length < 12:
                continue
            for cls, spacing, offset, size in (
                ("lamp", cfg.municipal_spacing_m, cfg.street_offset_m, (.16, .16, 4.)),
                ("tree", cfg.tree_spacing_m, cfg.street_offset_m+2.4, (1.8, 1.8, 5.)),
            ):
                n = max(1, 1 + math.floor((line.length-20)/spacing))
                for i in range(n):
                    d = line.length/2 + (i-(n-1)/2)*spacing
                    for side, label in ((-1, "right"), (1, "left")):
                        nid = f"street_{cls}_{edge.edge_id}_{label}_{i}"
                        for extra in (0., 1.5, 3.):
                            xy, yaw = _edge_pose(line, d, side, offset+extra)
                            if self._add(nid, cls, xy, yaw-side*math.pi/2, size,
                                         ["municipal", "ordered", f"street_{cls}"], [cls, f"street_{cls}"]):
                                self.metrics["municipal"] += 1
                                break
        for a in self.anchors:
            if a.kind == "plaza_edge":
                self.metrics["municipal"] += self._add(
                    f"bench_{a.anchor_id}", "bench", a.t[:2], a.yaw+math.pi/2, (1.8, .55, .8),
                    ["municipal", "ordered", "plaza_bench", f"anchor:{a.anchor_id}"], ["bench"], support=a)

    def roadwork(self):
        for edge in self.graph.edges:
            if edge.road_class not in ("terraced_lane", "narrow_alley"):
                continue
            line = self.lines[edge.edge_id]
            if line.length < 16:
                continue
            side = self.rng.choice((-1, 1))
            offset = self.config.street_offset_m + self.config.roadwork_clearance_m
            cluster = f"roadwork_{edge.edge_id}"
            for fraction, sign in ((.55, side), (.55, -side), (.35, side), (.65, -side)):
                xy, yaw = _edge_pose(line, line.length*fraction, sign, offset)
                group, _ = instantiate(_WORK, cluster, t=(*xy, 0), yaw=yaw)
                for node in group:
                    node.tags = ["roadwork", "cluster", cluster, node.semantic.open_vocab[0]]
                if self._place(group):
                    self.metrics["roadwork_clusters"] += 1
                    z = float(self.terrain(*xy)) if self.terrain else 0.
                    zone = ZoneType.TERRACED_SLOPE if edge.road_class == "terraced_lane" else ZoneType.WILD_RIDGE
                    self.generated_anchors.append(VignetteAnchor(
                        anchor_id=cluster, kind="roadwork", t=(*xy, z), yaw=yaw, zone_type=zone,
                        parent_ref=edge.edge_id, tags=["roadwork", "secondary_only"]))
                    break

    def parking(self):
        bays = [a for a in self.anchors if a.kind == "parking_bay"]
        n = self.metrics["parking_total"] = len(bays)
        lo = math.ceil(n*self.config.parking_occupancy_min)
        hi = math.floor(n*self.config.parking_occupancy_max)
        target = self.rng.randint(lo, max(lo, hi))
        self.rng.shuffle(bays)
        for a in bays:
            if self.metrics["parking_occupied"] >= target:
                break
            yaw = a.yaw + math.radians(self.rng.uniform(-3, 3))
            self.metrics["parking_occupied"] += self._add(
                f"parked_vehicle_{a.anchor_id}", "vehicle", a.t[:2], yaw, (4.5, 1.9, 1.5),
                ["parking", "parked", f"anchor:{a.anchor_id}"], ["vehicle", "car"], support=a)

    def ecology(self):
        roles = [("big_tree", "tree", (2.5, 2.5, 8.), (0, .65)),
                 ("mid_tree", "tree", (1.6, 1.6, 5.), (3.1, 4.4)),
                 ("shrub", "bush", (1.2, 1.2, 1.8), (2.4, 4.)),
                 ("rock_a", "prop", (1., .8, .6), (2., 4.8)),
                 ("rock_b", "prop", (.7, 1.1, .5), (2., 4.8))]
        for a in self.anchors:
            if a.kind not in ("slope_woodland", "ecology_cluster"):
                continue
            start = len(self.nodes)
            for role, cls, dims, band in roles:
                label = "rock" if cls == "prop" else "shrub" if cls == "bush" else "tree"
                for _ in range(self.config.max_attempts):
                    ang, r = self.rng.uniform(0, math.tau), self.rng.uniform(*band)
                    xy = a.t[0]+r*math.cos(ang), a.t[1]+r*math.sin(ang)
                    tags = ["ecology", "cluster", role, f"anchor:{a.anchor_id}"]
                    if label != role:
                        tags.append(label)
                    if self._add(f"{a.anchor_id}_{role}", cls, xy, self.rng.uniform(-math.pi, math.pi),
                                 dims, tags, [label, role], default_z=a.t[2]):
                        break
            self.metrics["ecology_clusters"] += len(self.nodes) > start

    def generate(self):
        self.parking()
        self.municipal()
        self.roadwork()
        self.ecology()
        return VignetteResult(self.nodes, list(self.assets.values()), self.generated_anchors,
                              dict(asset_mode=self.config.asset_mode,
                                   binder=self.binder.provenance() if self.binder else [],
                                   clearance_policy_m=self.config.min_clearance_m), self.metrics)


def generate_vignettes(graph: HybridGraph, anchors: Sequence[VignetteAnchor] = (), *,
                       seed: int = 0, asset_mode: Literal["proxy", "catalog"] | None = None,
                       catalog: dict | None = None, config: VignetteConfig | None = None,
                       terrain: Callable[[float, float], float] | None = None,
                       road_keepout: BaseGeometry | None = None, hardscape: BaseGeometry | None = None,
                       instance_base: int = 0) -> VignetteResult:
    """Reserve complete proxy envelopes before binding. Ground heights come from
    the swept terrain except at parking/bench anchors, whose t.z is the slab top.
    The first emitted instance id is instance_base + 1.
    """
    cfg = config or VignetteConfig()
    if asset_mode is not None:
        cfg = replace(cfg, asset_mode=asset_mode)
    if cfg.asset_mode not in ("proxy", "catalog"):
        raise ValueError("asset_mode must be proxy or catalog")
    return _Placer(HybridGraph.model_validate(graph), [VignetteAnchor.model_validate(a) for a in anchors],
                   seed, cfg, catalog, terrain, road_keepout, hardscape, instance_base).generate()
