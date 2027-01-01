"""R5/R6: furnish swept streets, then colonise the remaining land.

Distances in metres, ENU. Niche selection uses the *original* biome grid;
roots and support slabs use the *finished* terrain. No engine assets required.
"""
from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
from itertools import cycle
import math
import random

import numpy as np
from shapely import STRtree, points
from shapely.geometry import Point, Polygon, box

from ..ir.core import Material, WorldSpec
from ..ir.geometry import lane_polygon, node_footprint, node_z_range
from .causal_types import HydrologyField, LotParcel, TensorGraph
from .layout import _rect_fp
from .road_assembly import RoadScene
from .seeds import SeedTree
from .spline_road import _frame_and_curvature


_PAINT = {
    "paint_pearl": (224, 222, 212), "paint_silver": (157, 164, 168),
    "paint_graphite": (60, 63, 67), "paint_wine": (129, 48, 45),
    "paint_slate": (62, 87, 106), "paint_sage": (105, 114, 95),
}
_CARS = {"sedan": (4.45, 1.79, 1.45), "suv": (4.78, 1.93, 1.78), "van": (5.08, 1.97, 2.06)}
_FOLIAGE = {
    "riparian": [(102, 157, 79), (127, 172, 80), (81, 148, 91)],
    "broadleaf": [(93, 137, 68), (65, 111, 53), (128, 147, 64), (73, 125, 74)],
    "conifer": [(34, 80, 61), (37, 89, 65), (48, 98, 72)],
}
_DETAILS = {
    "kerb_steel": (70, 77, 79), "lamp_glass": (255, 224, 152),
    "bay_asphalt": (92, 95, 94), "car_glass": (46, 58, 65),
    "work_orange": (222, 89, 32), "work_yellow": (233, 177, 57),
    "scree": (119, 111, 101), "pebble": (170, 164, 149),
    "bench_wood": (144, 98, 62), "planter": (95, 139, 79),
}


class _Space:
    """Separate public sidewalk space from unpaved ground and protected sightlines."""

    def __init__(self, scene, field, graph, lots):
        self.bounds = box(*field.grid.origin, *field.grid.bounds[1])
        self.junctions = STRtree([Point(p) for p in graph.nodes.values()])
        self.crossings = STRtree([Polygon(m.polyline) for m in scene.markings if m.kind == "crosswalk"])
        solid = [field.water, *(Polygon(lot.polygon) for lot in lots)]
        solid.extend(lane_polygon(lane) for lane in scene.lanes.values())
        self.plazas = []
        walks = []
        # Use the very same transformed footprints as gate2, before finish() adds the ego.
        world = WorldSpec.model_construct(nodes=scene.nodes)
        for node in scene.nodes:
            if not node.geometry or node.geometry.kind == "heightfield" or "water" in node.tags:
                continue
            if node.semantic.cls in ("road_marking", "crosswalk"):
                continue
            fp = node_footprint(world, node)
            if "plaza" in node.tags:
                self.plazas.append((node.id, fp, node_z_range(world, node)[1]))
            elif node.semantic.cls == "sidewalk":
                walks.append(fp)
            else:
                solid.append(fp)
        self.solid = STRtree(solid)
        self.public = STRtree([*walks, *(fp for _, fp, _ in self.plazas)])
        self.reserved = []

    def clear(self, shape, *, private=True, lamp=False):
        return (self.bounds.covers(shape)
                and not self.junctions.query(shape, "dwithin", distance=12 if lamp else 10).size
                and not self.crossings.query(shape, "dwithin", distance=5).size
                and not self.solid.query(shape, "intersects").size
                and not (private and self.public.query(shape, "intersects").size))

    def reserve(self, shape, **kwargs):
        if not self.clear(shape, **kwargs) or any(shape.intersects(p) for p in self.reserved):
            return False
        self.reserved.append(shape)
        return True

    def commit(self):
        self.solid = STRtree([*self.solid.geometries, *self.reserved])
        self.reserved.clear()


class _Ribbon:
    """Station and side offsets in the actual trimmed & banked street frame."""

    def __init__(self, scene, edge):
        self.edge = edge
        self.pts, self.width = scene.edge_geoms[edge.edge_id]
        self.arc, _, self.normal, _ = _frame_and_curvature(self.pts[:, :2])
        self.length = float(self.arc[-1])

    def at(self, station, side, setback):
        p = np.array([np.interp(station, self.arc, a) for a in self.pts.T])
        n = np.array([np.interp(station, self.arc, a) for a in self.normal.T])
        n /= np.linalg.norm(n)
        d = np.interp(station, self.arc, self.width) + self.edge.curb_width_m + setback
        return p[:2] + side*d*n, p[2] + self.edge.curb_height_m, math.atan2(-n[0], n[1])


def _work_zones(scene, space, ribbons):
    for road in ribbons:
        e = road.edge
        if e.road_class not in ("street", "narrow_lane"):
            continue
        for k, mod in enumerate(e.surface_mods):
            if mod.kind not in ("pothole", "washboard"):
                continue
            s = mod.s_frac * road.length
            side = -1 if mod.lat_offset_m <= 0 else 1
            # Leave a 1.5 m through strip. On a narrow lane, take the verge
            # beyond the path instead of squeezing people into the road.
            verge = e.sidewalk_width_m < 2.30
            setback = e.sidewalk_width_m + .65 if verge else .50
            xy, z, yaw = road.at(s, side, setback)
            if not space.reserve(_rect_fp(*xy, yaw, 6.0, .56, .06), private=verge):
                continue
            base = f"work_{e.edge_id}_{k}"
            tangent = np.array([math.cos(yaw), math.sin(yaw)])

            def support(offset):
                pt = xy + offset*tangent
                top = scene.terrain_z(*pt) if verge else road.at(s+offset, side, setback)[1]
                return pt, top

            first = len(scene.nodes)
            pt, z = support(-1.95)
            scene.add_box(base + "_barrier", *pt, z+.85, 1.8, .50, .99,
                          "obstacle", yaw=yaw, mat="work_orange", tags=["barrier"])
            for i in range(3):
                pt, z = support(i-.48)
                scene.add_cyl(f"{base}_cone_{i}", *pt, z-.035,
                              .20, .68, "prop", mat="work_orange")
                scene.nodes[-1].tags = ["cone"]
            pt, z = support(2.55)
            scene.add_box(base + "_sign", *pt, z+1.42, .12, .52, 1.49,
                          "traffic_sign", yaw=yaw, mat="work_yellow", tags=["warning_sign"])
            for node in scene.nodes[first:]:
                node.tags.append("roadwork")
                node.semantic.attributes.update(edge_id=e.edge_id, station_m=s, hazard=mod.kind,
                                                side=side, setback_m=setback)
    space.commit()


def _park(scene, road, xy, yaw, n, locations, rng, number, paints, sizes):
    """A level recessed court with perpendicular bays. One 'parked' tag per vehicle."""
    along = np.array([math.cos(yaw), math.sin(yaw)])
    across = np.array([-along[1], along[0]])
    base = f"parking_{number}"
    top = max(locations) + .09
    scene.add_box(base, *xy, top, 2.8*n, 6.1, top-min(locations)+.35, "prop",
                  yaw=yaw, mat="bay_asphalt", tags=["parking"])
    scene.nodes[-1].semantic.attributes.update(edge_id=road.edge.edge_id, slots=n, bay_yaw=yaw+math.pi/2)
    for j in range(1, n):
        scene.add_box(f"{base}_line_{j}", *(xy+(j-n/2)*2.8*along), top+.012,
                      .07, 5.75, .01, "road_marking", yaw=yaw, mat="marking")
    occupied = rng.randint(math.ceil(.60*n), math.floor(.80*n))
    for j in rng.sample(range(n), occupied):
        paint, size = next(paints), next(sizes)
        dx, dy, dz = _CARS[size]
        shift = rng.uniform(-.25, .25)
        center = xy + (j+.5-n/2)*2.8*along + shift*across
        angle = yaw + math.pi/2 + math.radians(rng.uniform(-3.5, 3.5))
        car_id = f"{base}_car_{j}"
        scene.add_box(car_id, *center, top+.62*dz, dx, dy, .62*dz, "vehicle",
                      yaw=angle, mat=paint, tags=["parked", size, paint])
        scene.nodes[-1].semantic.attributes.update(size_class=size, parking_id=base, slot=j,
                                                   longitudinal_m=shift, dimensions_m=(dx, dy, dz))
        cabin = .84 if size == "van" else .65 if size == "suv" else .54
        scene.add_box(car_id+"_glass", *center, top+.94*dz, cabin*dx, .90*dy, .32*dz,
                      "vehicle", yaw=angle, mat="car_glass", tags=["car_glass"])
        scene.add_box(car_id+"_roof", *center, top+dz, cabin*dx, .90*dy, .06*dz,
                      "vehicle", yaw=angle, mat=paint, tags=["car_roof", paint])


def _parking(scene, space, ribbons, graph, lots, theme, rng):
    # Prefer streets with destinations near the settlement. Do not park on arterials.
    frontage = {lot.edge_id for lot in lots}
    roads = sorted((r for r in ribbons if r.edge.road_class in ("street", "narrow_lane", "boulevard")),
                   key=lambda r: (r.edge.road_class != "street", r.edge.edge_id not in frontage,
                                  math.dist(r.pts[len(r.pts)//2, :2], graph.core)))
    paints = cycle(rng.sample(list(_PAINT), len(_PAINT)))
    sizes = cycle(rng.sample(list(_CARS), len(_CARS)))
    target = 2 if theme == "village" else 4
    count = slots = 0
    for n in (5, 3):
        for road in roads:
            if count >= target and slots >= 10:
                break
            stations = np.arange(8, road.length-7, 5)
            for s in sorted(stations, key=lambda v: abs(road.length/2-v)):
                for side in (1, -1):
                    xy, _, yaw = road.at(s, side, road.edge.sidewalk_width_m+3.95)
                    pad = _rect_fp(*xy, yaw, n*2.8, 6.1, .15)
                    if not space.clear(pad):
                        continue
                    # Sample the entire pad, not just its centre, on the carved DTM.
                    pts = np.asarray(pad.exterior.coords[:4])
                    u, v = np.meshgrid(np.linspace(0, 1, 12), np.linspace(0, 1, 6))
                    xy_grid = pts[0] + u[..., None]*(pts[1]-pts[0]) + v[..., None]*(pts[3]-pts[0])
                    z = [scene.terrain_z(*p) for p in xy_grid.reshape(-1, 2)]
                    if max(z)-min(z) > 1.35 or not space.reserve(pad):
                        continue
                    _park(scene, road, xy, yaw, n, z, rng, count, paints, sizes)
                    count += 1
                    slots += n
                    break
                else:
                    continue
                break
        if count >= target:
            break
    space.commit()


def _plaza_life(scene, space, rng):
    """Open the view to the plaza, with a planted backrest and a bin at one end."""
    for pid, fp, top in space.plazas:
        if fp.geom_type != "Polygon":
            continue
        ring = list(fp.exterior.coords)
        for a, b in sorted(zip(ring, ring[1:]), key=lambda ab: -math.dist(*ab)):
            if math.dist(a, b) < 4.0:
                continue
            along = np.subtract(b, a) / math.dist(a, b)
            inward = np.array([-along[1], along[0]]) * (1 if fp.exterior.is_ccw else -1)
            xy = .5*np.add(a, b) + 1.25*inward
            yaw = math.atan2(inward[1], inward[0])
            zone = _rect_fp(*xy, yaw, 1.9, 3.7, .05)
            if not fp.covers(zone) or not space.reserve(zone, private=False):
                continue
            scene.add_box(f"seat_{pid}", *xy, top+.48, .62, 2.2, .48, "bench",
                          yaw=yaw, mat="bench_wood", tags=["municipal", "plaza_bench"])
            scene.add_box(f"planter_{pid}", *(xy-.65*inward), top+.88, .55, 2.5, .88,
                          "flowerbed", yaw=yaw, mat="planter", tags=["municipal", "planter"])
            scene.add_cyl(f"bin_{pid}", *(xy+1.45*along), top, .23, .87, "prop", mat="kerb_steel")
            scene.nodes[-1].tags = ["municipal", "bin"]
            shade = xy - 4.6*along + 1.6*inward
            canopy = Point(shade).buffer(2.62)
            if fp.covers(canopy) and space.reserve(canopy, private=False):
                _plant(scene, shade, top, "broadleaf", "plaza_tree", 8., 2.55, rng,
                       street=dict(plaza_id=pid))
            break
    space.commit()


# Normalised radial silhouette (height, radius). Even a three-tier conifer is a
# single watertight ~70-triangle trunk + crown, not a hierarchy of cylinders.
_PROFILES = {
    "conifer": ((-.06, .07), (.19, .07), (.20, 1), (.45, .39),
                (.44, .81), (.67, .27), (.66, .58)),
    "broadleaf": ((-.07, .06), (.34, .06), (.46, .79), (.66, 1), (.90, .61)),
    "riparian": ((-.08, .06), (.34, .06), (.24, .88), (.57, 1), (.85, .78)),
    "shrub": ((-.30, .68), (.38, 1), (.79, .69)),
    "rock": ((-.45, .75), (.34, 1), (.89, .53)),
}


@lru_cache(maxsize=None)
def _solid(profile):
    rings = _PROFILES[profile]
    sides = 6
    a = np.arange(sides)*math.tau/sides
    unit = np.column_stack((np.cos(a), np.sin(a)))
    vertices = [(0, 0, rings[0][0])]
    for h, r in rings:
        vertices.extend((r*x, r*y, h) for x, y in unit)
    apex = len(vertices)
    vertices.append((0, 0, 1))
    faces = []
    for i in range(sides):
        a, b = i+1, (i+1) % sides+1
        faces.append((0, b, a))
        for _ in range(len(rings)-1):
            faces.extend(((a, b, b+sides), (a, b+sides, a+sides)))
            a, b = a+sides, b+sides
        faces.append((a, b, apex))
    return np.array(vertices), np.array(faces), unit


def _plant(scene, xy, z, biome, role, height, radius, rng, *, street=None, parent=None):
    rock = biome == "rock"
    profile = "shrub" if role == "shrub" else biome
    unit, faces, hull = _solid(profile)
    a = rng.uniform(0, math.tau)
    rot = radius*np.array([[math.cos(a), math.sin(a)], [-math.sin(a), math.cos(a)]])
    verts = np.column_stack((unit[:, :2] @ rot + xy, unit[:, 2]*height + z))
    fp = (hull @ rot + xy).tolist()
    if rock:
        cls, mat, tags = "prop", role, ["ecology", "rock", role]
    else:
        cls = "bush" if role == "shrub" else "tree"
        mat = f"{biome}_{rng.randrange(len(_FOLIAGE[biome]))}"
        tags = ["municipal" if street else "ecology", "vegetation", biome, role, mat]
    nid = f"{role}_{len(scene.nodes)}"
    scene.add_mesh_node(nid, verts, faces, cls, mat, fp_pts=fp, tags=tags)
    attrs = scene.nodes[-1].semantic.attributes
    attrs.update(xy=tuple(map(float, xy)), height_m=height, radius_m=radius)
    if street:
        attrs.update(street)
    if parent:
        attrs["parent_tree"] = parent
    return nid


def _avenues(scene, space, ribbons, theme, rng):
    for road in ribbons:
        e = road.edge
        if e.road_class not in ("arterial", "boulevard", "street") or road.length < 16:
            continue
        # Interleaved 30 m lamps and 10 m tree pits on the trimmed spline.
        # A pole lives 0.40 m from the kerb; never take the last 1.50 m of walk.
        urban = theme != "village" and e.road_class in ("street", "boulevard")
        for side in (-1, 1):
            for s in np.arange(8, road.length-7, 30):
                outboard = e.sidewalk_width_m < 2.
                setback = e.sidewalk_width_m+.55 if outboard else .40
                xy, z, yaw = road.at(s, side, setback)
                if not space.reserve(Point(xy).buffer(.25), private=outboard, lamp=True):
                    continue
                if outboard:
                    z = scene.terrain_z(*xy)
                yaw -= side*math.pi/2
                name = f"lamp_{len(scene.nodes)}"
                scene.add_box(name, *xy, z+6.4, .18, .18, 6.53, "lamp",
                              yaw=yaw, mat="kerb_steel", tags=["municipal", "street_lamp"])
                scene.nodes[-1].semantic.attributes.update(edge_id=e.edge_id, station_m=s, side=side,
                                                           setback_m=setback)
                tip = xy + .23*np.array([math.cos(yaw), math.sin(yaw)])
                scene.add_box(name+"_head", *tip, z+6.56, .62, .27, .16, "lamp",
                              yaw=yaw, mat="lamp_glass", tags=["municipal", "lamp_head"])
            if not urban or e.sidewalk_width_m < 2.2:
                continue
            for s in np.arange(13, road.length-7, 10):
                xy, z, _ = road.at(s, side, .70)
                if not space.reserve(Point(xy).buffer(.68), private=False):
                    continue
                _plant(scene, xy, z, "broadleaf", "street_tree", rng.uniform(5.4, 7.3), .63, rng,
                       street=dict(edge_id=e.edge_id, station_m=s, side=side, setback_m=.70))
        space.commit()


def _stochastic_street_details(scene, space, ribbons, stream, *, density=.65,
                               decal_rate=.35):
    """M13 clustered clutter and road wear using addressable point processes."""
    from .stochastic import beta, inhomogeneous_poisson, lognormal, neyman_scott, zipf_choice

    density = max(0., min(1., float(density)))
    clutter_points, decal_points = [], []
    for road in ribbons:
        e = road.edge
        if e.road_class not in ("street", "narrow_lane", "boulevard"):
            continue
        local_seed = stream.derive(f"edge:{e.edge_id}").seed
        points = neyman_scott(.018 * max(density, .05), 2.4 + 3.0 * density, .85,
                              (7., max(7.1, road.length - 7.), -1.0, 1.0),
                              seed=local_seed, hard_core=.08)
        for child_index, (station, lateral) in enumerate(points):
            side = -1 if lateral < 0 else 1
            setback = e.sidewalk_width_m + .35 + min(1.25, abs(float(lateral)))
            xy, z, yaw = road.at(float(station), side, setback)
            radius = float(np.clip(lognormal(math.log(.72), .23, seed=local_seed + child_index), .42, 1.35))
            if not space.reserve(Point(xy).buffer(radius), private=False):
                continue
            role = zipf_choice(("bin", "crate", "planter", "weed_clump"),
                               exponent=1.15, seed=local_seed + child_index)
            if role == "weed_clump":
                height = float(np.clip(lognormal(-.7, .22, seed=local_seed + child_index + 3), .22, .62))
                scene.add_cyl(f"clutter_{e.edge_id}_{child_index}", *xy, z,
                              radius*.45, height, "bush", mat="planter",
                              tags=["stochastic_clutter", "cluster", "weed_clump",
                                    "vegetation", "grass"])
            elif role == "bin":
                height = float(np.clip(lognormal(-.2, .14, seed=local_seed + child_index + 5), .65, .9))
                scene.add_cyl(f"clutter_{e.edge_id}_{child_index}", *xy, z,
                              radius*.35, height, "prop", mat="kerb_steel")
            else:
                scene.add_box(f"clutter_{e.edge_id}_{child_index}", *xy, z + .24,
                              radius, radius*.72, .48, "prop", yaw=yaw,
                              mat="planter" if role == "planter" else "scree",
                              tags=["stochastic_clutter", "cluster", role])
            node = scene.nodes[-1]
            node.semantic.attributes.update(edge_id=e.edge_id, station_m=float(station),
                                           cluster_radius_m=radius,
                                           wear_factor=float(beta(2.0, 7.0, seed=local_seed + child_index + 9)),
                                           sampling="neyman_scott_rayleigh")
            node.tags.extend(["m13", "street_detail"])
            clutter_points.append(tuple(xy))
        if road.length <= 18:
            continue
        wear_points = inhomogeneous_poisson(
            lambda x, y: .012 * float(decal_rate) * (1.0 + .6 * np.asarray(y)),
            (6., road.length - 6., -.8, .8), seed=local_seed + 101,
            max_intensity=.024)
        for decal_index, (station, lateral) in enumerate(wear_points[:4]):
            side = -1 if lateral < 0 else 1
            xy, z, yaw = road.at(float(station), side, 0.)
            rng = random.Random(local_seed + 1000 + decal_index)
            scene.add_box(f"road_wear_{e.edge_id}_{decal_index}", *xy, z + .006,
                          rng.uniform(.45, 1.2), rng.uniform(.25, .62), .006,
                          "road_marking", yaw=yaw, mat="bay_asphalt",
                          tags=["decal", "road_decal", "stochastic_clutter", "m13"])
            node = scene.nodes[-1]
            node.physics.collision = "none"
            node.semantic.attributes.update(edge_id=e.edge_id, station_m=float(station),
                                           decal_kind=rng.choice(("oil_stain", "crack", "manhole")),
                                           decal_normal=(0., 0., 1.),
                                           sampling="inhomogeneous_poisson_thinning")
            decal_points.append(tuple(xy))
    scene._m13_stochastic_points = {"clutter": clutter_points, "decals": decal_points}
    space.commit()


class _Forest:
    """Marked Poisson disks: adult crowns and dry soil suppress nearby recruits."""

    def __init__(self, scene, space, rng):
        self.scene, self.space, self.rng = scene, space, rng
        self.cells = defaultdict(list)

    def grow(self, xy, biome, role, moisture, parent=None):
        rng = self.rng
        if biome == "rock":
            height = rng.uniform(.4, 1.5) if role == "scree" else rng.uniform(.22, .55)
            radius = height*rng.uniform(.65, 1.35)
        elif role == "shrub":
            height, radius = rng.uniform(.8, 1.8), rng.uniform(.55, 1.45)
        elif biome == "riparian":
            height, radius = rng.uniform(7, 11), rng.uniform(2.3, 3.2)
        elif biome == "conifer":
            height, radius = rng.uniform(7, 13), rng.uniform(1.85, 2.6)
        elif role == "sapling":
            height, radius = rng.uniform(3, 6), rng.uniform(1.6, 2.45)
        else:
            height, radius = rng.uniform(6, 10), rng.uniform(2.5, 4)

        # Interaction distance never exceeds 8 m, so a 3x3 neighbourhood suffices.
        disk = max(radius, 2.25 + .65*(1-moisture)) if biome == "conifer" else radius
        i, j = (math.floor(v/8) for v in xy)
        for x in range(i-1, i+2):
            for y in range(j-1, j+2):
                if any(math.dist(xy, p) < disk+r for p, r in self.cells.get((x, y), ())):
                    return None
        if not self.space.clear(Point(xy).buffer(radius+.06, quad_segs=8)):
            return None
        self.cells[i, j].append((xy, disk))
        return _plant(self.scene, xy, self.scene.terrain_z(*xy), biome, role,
                      height, radius, rng, parent=parent)


def _woodland(scene, space, field, theme, stream, *, dense=False):
    # Jittered seed rain. Sample every environmental value at the actual root,
    # not the nearest cell: QA can reconstruct each niche from the published maps.
    rng = np.random.default_rng(stream.seed)
    forest = _Forest(scene, space, stream.derive("competition").rng())
    grid = field.grid
    lo, hi = grid.bounds
    area = math.prod(np.subtract(hi, lo))
    xy = rng.uniform(lo, hi, size=(int(area/5), 2))
    z, slope, dist, wet = (grid.sample(k, *xy.T) for k in ("elevation", "slope", "water_dist", "moisture"))
    high = np.quantile(grid.elevation, .65)
    dz = (z-grid.elevation.min())/max(float(np.ptp(grid.elevation)), 1.)
    upland = (dist > 18) & (slope <= .65)
    # Weight seed fitness first. Random priority within each habitat avoids a
    # regular lattice, local dispersal then fills stands until crowns compete.
    masks = {
        "riparian": (dist > 1) & (dist <= 18) & (wet >= .55) & (slope <= .65),
        "broadleaf": upland & (slope >= .04) & (slope <= .28) & (z < high),
        "conifer": upland & (slope >= .22) & (z >= high),
        "scree": (dist > 1) & (slope > .65),
        "pebble": (dist > .45) & (dist < 5),
    }
    fitness = {
        "riparian": wet**2,
        "broadleaf": (.18+wet)*(1-dz),
        "conifer": (.1+dz)**2*(1.1-wet),
    }
    village = theme == "village"
    planted = sum("vegetation" in node.tags for node in scene.nodes)
    budget = min(max(600, 1200-planted), round(area*(.0019 if village else .00148)))
    shore = round(.18*budget)
    pine = round((.53 if village else .40)*budget)
    targets = dict(riparian=shore, broadleaf=budget-shore-pine, conifer=pine,
                   scree=budget//24, pebble=budget//32)
    if dense:
        targets["conifer"] += round(.32*budget)
        targets["broadleaf"] += round(.12*budget)
    for kind, mask in masks.items():
        ids = np.flatnonzero(mask)
        if not ids.size:
            continue
        tree = STRtree(points(xy[ids]))
        priority = rng.exponential(size=len(ids))
        if kind in fitness:
            priority /= np.maximum(.01, fitness[kind][ids])
        left = targets[kind]
        for i in np.argsort(priority):
            if left <= 0:
                break
            index = ids[i]
            biome = kind if kind in fitness else "rock"
            role = {"riparian": "willow", "broadleaf": "mother", "conifer": "pine"}.get(kind, kind)
            parent = forest.grow(xy[index], biome, role, wet[index])
            if not parent:
                continue
            left -= 1
            if not left:
                break
            if kind == "broadleaf":
                recruits = ["sapling"]*int(rng.integers(2, 6)) + ["shrub"]*2
                reach = 9.5
            elif kind == "riparian":
                recruits, reach = ["shrub"]*int(rng.integers(2, 5)), 9
            elif kind == "conifer":
                recruits, reach = ["pine"]*int(rng.integers(10, 23)), 24
            else:
                recruits, reach = [role]*3, 7
            nearby = tree.query(tree.geometries[i], "dwithin", distance=reach)
            # Sort before permutation so GEOS traversal order cannot affect the seed.
            for j in rng.permutation(np.sort(nearby)):
                idx = ids[j]
                if forest.grow(xy[idx], biome, recruits[0], wet[idx], parent):
                    left -= 1
                    recruits.pop(0)
                    if not left or not recruits:
                        break


def populate_ecology(scene: RoadScene, field: HydrologyField, graph: TensorGraph,
                     lots: list[LotParcel], cfg: dict, seed: int) -> None:
    """Append R5 public space and R6 wild stands to the constructed RoadScene."""
    theme = cfg["theme"]
    stream = SeedTree(seed).stream("placement").derive("streetscape")
    palette = {**_PAINT, **_DETAILS}
    for biome, shades in _FOLIAGE.items():
        palette.update({f"{biome}_{i}": rgb for i, rgb in enumerate(shades)})
    for name, rgb in palette.items():
        scene.extra_materials[name] = Material(id=name, base_color=tuple(v/255 for v in rgb))
    space = _Space(scene, field, graph, lots)
    roads = [_Ribbon(scene, e) for e in graph.edges]
    _work_zones(scene, space, roads)
    _plaza_life(scene, space, stream.derive("plaza").rng())
    _parking(scene, space, roads, graph, lots, theme, stream.derive("parking").rng())
    _avenues(scene, space, roads, theme, stream.derive("avenues").rng())
    if cfg.get("m13", False):
        # Keep the historical avenue graph byte-compatible.  The explicit
        # tree-pit contract is an M13-only annotation consumed by grounding QA.
        for node in scene.nodes:
            if "street_tree" in node.tags:
                node.tags.append("tree_pit")
    if cfg.get("m13_stochastic", False) or cfg.get("m13", False):
        _stochastic_street_details(scene, space, roads, stream.derive("m13_clutter"),
                                   density=cfg.get("clutter_density", .65),
                                   decal_rate=cfg.get("road_decal_rate", .35))
    _woodland(scene, space, field, theme, stream.derive("ecology"), dense=cfg.get("m12a", False))
    # M7 is opt-in.  Keeping this hook after the deterministic M6 placement
    # preserves proxy-mode geometry and hashes exactly.
    if cfg.get("asset_mode", "proxy") == "catalog":
        from .palimpsest_assets import upgrade_ecology_assets
        upgrade_ecology_assets(scene, cfg, seed)
