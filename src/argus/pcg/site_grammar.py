"""L3 site grammar. Local X follows the street, local +Y points into the lot.

All outputs are ordinary ENU metre IR nodes. L4 owns vegetation and vehicles.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Literal, Mapping, Sequence

from shapely.affinity import rotate
from shapely.geometry import Point, Polygon, box
from shapely.ops import unary_union

from ..ir.core import Node, Physics, PrimitiveGeom, Semantic, Socket, Transform
from ..utils import derived_seed, quat_from_yaw
from .causal_types import DistrictParcel, VignetteAnchor, ZoneType
from .prefab import Prefab, instantiate

GrammarMode = Literal["plaza_landmark", "courtyard_quad", "terraced_cluster", "park_woodland"]


@dataclass(frozen=True)
class GrammarConfig:
    setback_m: float = 2.0
    foundation_depth_m: float = 1.5
    hardscape_thickness_m: float = 0.18
    building_min_height_m: float = 5.0
    building_max_height_m: float = 15.0
    parking_depth_m: float = 6.0
    plaza_depth_m: float = 8.0
    max_woodland_trees: int = 6


@dataclass
class GrammarResult:
    nodes: list[Node] = field(default_factory=list)
    anchors: list[VignetteAnchor] = field(default_factory=list)
    provenance: dict = field(default_factory=dict)
    hardscape_nodes: list[Node] = field(default_factory=list)
    building_nodes: list[Node] = field(default_factory=list)


def _pad(parcel, setback, road_keepout):
    """Fit a street-aligned compound *inside* the free polygon, including holes."""
    area = Polygon(parcel.polygon).buffer(0)
    if parcel.road_keepout:
        area = area.difference(unary_union([Polygon(r) for r in parcel.road_keepout]))
    if road_keepout is not None:
        area = area.difference(road_keepout)
    area = area.buffer(-setback)
    if area.is_empty:
        return None
    shape = rotate(area, -parcel.fronting_yaw, origin=(0, 0), use_radians=True)
    best = None
    for region in getattr(shape, "geoms", [shape]):
        left, front, right, back = region.bounds
        width, depth = right - left, back - front
        # Bounded local layout search. Favor the largest complete footprint.
        centers = [region.centroid, region.representative_point()]
        centers += [Point(left + i * width, front + j * depth)
                    for i in (.25, .5, .75) for j in (.25, .5, .75)]
        for pt in centers:
            w = min(2 * (pt.x - left), 2 * (right - pt.x), 104)
            d = min(2 * (pt.y - front), 2 * (back - pt.y), 84)
            for scale in (.96, .83, .70, .57, .44, .31, .20):
                sx, sy = w * scale, d * scale
                if min(sx, sy) < 8 or (best and sx * sy <= best[0]):
                    break
                if region.covers(box(pt.x - sx/2, pt.y - sy/2, pt.x + sx/2, pt.y + sy/2)):
                    best = (sx * sy, pt, sx, sy)
                    break
    if not best:
        return None
    _, pt, w, d = best
    center = rotate(pt, parcel.fronting_yaw, origin=(0, 0), use_radians=True)
    return center.x, center.y, w, d


class _Lot:
    def __init__(self, parcel, pad, mode, config, height, prefix, seed, result):
        self.parcel, self.mode, self.cfg = parcel, mode, config
        self.cx, self.cy, self.w, self.d = pad
        self.yaw = parcel.fronting_yaw
        self.c, self.s = math.cos(self.yaw), math.sin(self.yaw)
        self.side = 1
        if parcel.fronting_edge:
            x, y = parcel.fronting_edge[0]
            if (y - self.cy) * self.c - (x - self.cx) * self.s > 0:
                self.side = -1
        self.height = height or (lambda x, y: parcel.elevation_m)
        self.prefix = f"{prefix}_{parcel.parcel_id}"
        self.rng = random.Random(derived_seed(seed, parcel.parcel_id))
        self.result = result
        self.attrs = dict(parcel_id=parcel.parcel_id, grammar=mode,
                          fronting_yaw=self.yaw, zone_type=parcel.zone_type.value)

    def xy(self, x, y):
        return (self.cx + self.c*x - self.side*self.s*y,
                self.cy + self.s*x + self.side*self.c*y)

    def anchor(self, kind, name, x, y, z, dims, parent=None, yaw=None):
        self.result.anchors.append(VignetteAnchor(
            anchor_id=f"{self.prefix}_{name}", kind=kind, t=(*self.xy(x, y), z),
            yaw=self.yaw if yaw is None else yaw, zone_type=self.parcel.zone_type,
            footprint_m=dims, parent_ref=parent, tags=[self.mode, kind], provenance=self.attrs))

    def grade(self, x, y, w, d):
        # Sample interior as well as corners. The foundation spans the entire
        # relief plus the burial depth, without subtracting from occupied height.
        nx, ny = math.ceil(w / 2), math.ceil(d / 2)
        heights = [self.height(*self.xy(x + w*(i/nx - .5), y + d*(j/ny - .5)))
                   for i in range(nx + 1) for j in range(ny + 1)]
        return min(heights) - self.cfg.foundation_depth_m, max(heights) + self.cfg.hardscape_thickness_m

    def surface(self, name, tag, x, y, w, d, base, top, material="concrete", cls="sidewalk"):
        node = Node(id=f"{self.prefix}_{name}",
                    transform=Transform(t=(*self.xy(x, y), (base + top)/2),
                                        r_quat=tuple(quat_from_yaw(self.yaw))),
                    geometry=PrimitiveGeom(shape="box", size=(w, d, top - base)),
                    semantic=Semantic(cls=cls, instance_id=1, attributes=self.attrs, open_vocab=[tag]),
                    tags=[tag, self.parcel.zone_type.value, self.mode], material=material,
                    physics=Physics(collision="box", friction=.85))
        self.result.hardscape_nodes.append(node)
        return node

    def parking(self, width, depth, y, base, z):
        node = self.surface("parking", "parking", 0, y, width, depth, base, z, "asphalt")
        # Vehicle +X follows the depth of the bay. Leave room for L4 yaw jitter.
        count = int(width / 2.7)
        for i in range(count):
            self.anchor("parking_bay", f"bay_{i}", (i + .5 - count/2) * 2.7, y, z,
                        (5.2, 2.6), node.id, self.yaw + self.side * math.pi/2)

    def building(self, name, pad, x, y, w, d, height, landmark=False):
        base = pad.transform.t[2] - pad.geometry.size[2]/2
        grade = base + pad.geometry.size[2]
        height = min(self.cfg.building_max_height_m, max(self.cfg.building_min_height_m, height))
        h = grade - base + height
        parts = []

        def mass(role, dx, dy, dz, bottom, u=0, v=0):
            parts.append(dict(local_id=role, cls="building", t=(u, v, bottom + dz/2),
                              geometry=dict(shape="box", size=(dx, dy, dz)),
                              tags=[role, self.mode, self.parcel.zone_type.value]))

        mass("building", w, d, h, base)
        if landmark:
            sw, sd = .78*w, .75*d
            mass("setback", sw, sd, 2.8, base + h)
            for i, sign in enumerate((-1, 1)):
                mass(f"parapet_x{i}", sw, .18, .7, base+h+2.8, v=sign*(sd-.18)/2)
                mass(f"parapet_y{i}", .18, sd-.36, .7, base+h+2.8, u=sign*(sw-.18)/2)
        group, _ = instantiate(Prefab(prefab_id=self.mode, nodes=parts),
                               f"{self.prefix}_{name}", t=(*self.xy(x, y), 0), yaw=self.yaw)
        for node in group:
            node.material = "building"
            node.physics = Physics(collision="box", friction=.75)
            node.semantic.attributes = dict(self.attrs, support_id=pad.id)
        main = group[0]
        main.tags.append("deep_foundation")
        main.semantic.attributes.update(base_z_m=base, foundation_depth_m=self.cfg.foundation_depth_m)
        roof = group[1] if landmark else main
        rw, rd, rh = roof.geometry.size
        roof.sockets = [Socket(name="top_surface", kind="support", t=(0, 0, rh/2),
                               polygon=list(box(-rw/2, -rd/2, rw/2, rd/2).exterior.coords)[:-1])]
        self.result.building_nodes.append(main)
        self.result.nodes.extend(group)
        self.anchor("building_entry", f"entry_{name}", x, y - d/2 - .8, grade,
                    (1.4, 1.2), main.id, self.yaw - self.side * math.pi/2)

    def core(self):
        w, d = self.w, self.d
        base, z = self.grade(0, 0, w, d)
        park_depth = min(self.cfg.parking_depth_m, d * .30)
        if park_depth >= 5.2:
            self.parking(w, park_depth, -d/2 + park_depth/2, base, z)
        else:
            park_depth = 0
        front = -d/2 + park_depth
        depth = d - park_depth
        plaza_d = min(self.cfg.plaza_depth_m, .24*depth)
        plaza = self.surface("plaza", "plaza", 0, front + plaza_d/2, w, plaza_d, base, z)
        self.anchor("plaza_edge", "bench", -.4*w, front + plaza_d/2, z,
                    (2, 1), plaza.id, self.yaw - math.pi/2)
        depth -= plaza_d
        y = d/2 - depth/2
        pad = self.surface("court", "courtyard", 0, y, w, depth, base, z)
        if self.mode == "plaza_landmark":
            self.building("main", pad, 0, y, .43*w, .5*depth, self.cfg.building_max_height_m, True)
            wing_h = self.rng.uniform(7, 10)
            for i, side in enumerate((-1, 1)):
                self.building(f"wing_{i}", pad, side*.35*w, y, .19*w, .42*depth, wing_h)
        else:
            self.surface("green", "courtyard_green", 0, y-.08*depth, .38*w, .30*depth,
                         z, z+.10, "grass", "flowerbed")
            self.building("rear", pad, 0, y+.31*depth, .8*w, .21*depth, self.rng.uniform(8, 13))
            for i, side in enumerate((-1, 1)):
                self.building(f"side_{i}", pad, side*.32*w, y-.12*depth, .16*w, .49*depth,
                              self.rng.uniform(6, 10))

    def terraces(self):
        w, d = self.w, self.d
        count = max(1, min(4, int(w / 10)))
        width, depth = min(18, w/count*.90), min(20, d*.52)
        for i in range(count):
            x = (i + .5 - count/2) * w/count
            y = (-1)**i * .13*d
            base, z = self.grade(x, y, width, depth)
            pad = self.surface(f"terrace_{i}", "terrace", x, y, width, depth, base, z)
            self.building(f"unit_{i}", pad, x, y+.10*depth, .78*width, .57*depth,
                          self.rng.uniform(5, 9))

    def park(self):
        w, d = self.w, self.d
        if self.parcel.zone_type == ZoneType.WATERFRONT:
            # Separate promenade and pond footprints also work in engines
            # without support for polygon holes.
            width, depth = .74*w, .54*d
            base, z = self.grade(0, 0, width, depth)
            lake = self.surface("pond", "water", 0, 0, width, depth, base, z, "water", "prop")
            lake.geometry = PrimitiveGeom(shape="prism", height=z-base, polygon=[
                (width/2 * math.cos(a*math.tau/32), depth/2 * math.sin(a*math.tau/32))
                for a in range(32)])
            lake.transform.t = (self.cx, self.cy, base)
            walk_d = min(3, .19*d)
            y = -(depth + walk_d)/2
            low, high = self.grade(0, y, width, walk_d)
            walk = self.surface("walk", "waterfront", 0, y, width, walk_d,
                                min(base, low), max(z+.12, high))
            self.anchor("plaza_edge", "walk_seat", 0, y, max(z+.12, high),
                        (2, 1), walk.id, self.yaw - math.pi/2)
        # Keep the hillside DTM intact. Only mark safe dry sites for L4.
        count = min(self.cfg.max_woodland_trees, max(1, int(w*d / 400)))
        for i in range(count):
            x = self.rng.uniform(-w/2+3, w/2-3)
            y = self.rng.uniform(-d/2+3, d/2-3)
            if self.parcel.zone_type == ZoneType.WATERFRONT:
                if .23*d < 6:
                    break
                y = self.rng.uniform(.27*d + 3, d/2 - 3)
            self.anchor("slope_woodland", f"grove_{i}", x, y, self.height(*self.xy(x, y)), (6, 6))


class SiteGrammar:
    def __init__(self, seed=0, prefix="grammar", terrain=None, config: GrammarConfig | None = None):
        self.seed, self.prefix = seed, prefix
        self.height = getattr(terrain, "eval_scalar", getattr(terrain, "height_at", terrain))
        self.config = config or GrammarConfig()

    def generate(self, parcels: Sequence[DistrictParcel], *, road_keepout=None, instance_base=0,
                 mode: GrammarMode | None = None,
                 mode_by_zone: Mapping[ZoneType, GrammarMode] | None = None) -> GrammarResult:
        """Apply setbacks to both parcel keepouts and the actual swept road union."""
        result = GrammarResult(provenance={"seed": self.seed, "modes": {}, "skipped": []})
        lots = []
        for p in sorted(parcels, key=lambda p: p.parcel_id):
            pad = _pad(p, self.config.setback_m, road_keepout)
            if pad is None:
                result.provenance["skipped"].append(p.parcel_id)
            else:
                lots.append((p, pad))
        # Prefer the largest usable boulevard frontage, independent of input order.
        landmark = max(((p.on_main_axis, pad[2]*pad[3], p.parcel_id) for p, pad in lots
                        if p.buildable and p.zone_type == ZoneType.CORE_ORDERED), default=(False, 0, None))[2]
        for p, pad in lots:
            grammar = mode or (mode_by_zone or {}).get(p.zone_type)
            if not p.buildable or p.zone_type in (ZoneType.WATERFRONT, ZoneType.WILD_RIDGE):
                grammar = "park_woodland"
            elif not grammar:
                grammar = ("terraced_cluster" if p.zone_type == ZoneType.TERRACED_SLOPE else
                           "plaza_landmark" if p.parcel_id == landmark else "courtyard_quad")
            result.provenance["modes"][p.parcel_id] = grammar
            lot = _Lot(p, pad, grammar, self.config, self.height, self.prefix, self.seed, result)
            if grammar == "park_woodland":
                lot.park()
            elif grammar == "terraced_cluster":
                lot.terraces()
            elif grammar in ("plaza_landmark", "courtyard_quad"):
                lot.core()
            else:
                raise ValueError(f"Unknown site grammar mode {grammar}")
        result.nodes = result.hardscape_nodes + result.nodes
        for i, node in enumerate(result.nodes, instance_base + 1):
            node.semantic.instance_id = i
        return result


def generate_site_grammar(parcels: Sequence[DistrictParcel], seed: int = 0, *, terrain=None,
                          prefix="grammar", config: GrammarConfig | None = None, road_keepout=None,
                          instance_base=0, mode: GrammarMode | None = None,
                          mode_by_zone: Mapping[ZoneType, GrammarMode] | None = None) -> GrammarResult:
    return SiteGrammar(seed, prefix, terrain, config).generate(
        parcels, road_keepout=road_keepout, instance_base=instance_base, mode=mode, mode_by_zone=mode_by_zone)
