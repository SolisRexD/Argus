"""R4: subdivide *swept* street frontages, then build on the deeded land.

ENU metres. In a lot frame +X is the street tangent, +Y points into the
block. The origin is the kerb + sidewalk red line, NOT the spline centre.
One lot = one principal wall. Roofs, wings and outbuildings are not lots.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import random

import numpy as np
from shapely import STRtree
from shapely.geometry import LineString, Point, Polygon, box

from ..ir.core import Material, Socket
from ..ir.geometry import lane_polygon
from ..utils import derived_seed, quat_to_matrix
from .causal_types import HydrologyField, LotParcel, TensorEdge, TensorGraph
from .road_assembly import RoadScene


_WALL = {
    "wall_lime": (.88, .83, .72), "wall_ochre": (.76, .62, .47),
    "wall_sand": (.83, .74, .60), "wall_clay": (.73, .48, .39),
    "wall_ash": (.67, .64, .59), "wall_chalk": (.90, .87, .81),
}
_TILE = {
    "roof_brick": (.62, .25, .16), "roof_slate": (.29, .36, .40),
    "roof_terracotta": (.72, .36, .22), "roof_pewter": (.43, .42, .40),
}
_PAVING = {"roof_flat": (.65, .64, .59), "yard_stone": (.69, .62, .53),
           "plaza_stone": (.78, .72, .64)}

# M11 facade materials are deliberately separate from the historical wall and
# roof palette.  The opt-in grammar can therefore add physically readable
# openings without changing any proxy-mode material table or node ordering.
_M11_FACADE_MATERIALS = {
    "facade_plinth": ((.42, .38, .32), .78),
    "facade_frame": ((.24, .22, .19), .46),
    "window_glass": ((.025, .085, .12), .10),
    "door_wood": ((.20, .10, .055), .55),
    "balcony_metal": ((.15, .16, .17), .32),
    "roof_equipment": ((.24, .25, .24), .64),
}


def _divide(start, length, low, high, rng):
    """Recursive edge-parallel subdivision. Both children must remain splittable."""
    count = max(math.ceil(length / high), round(length / ((low + high) * .5)))
    count = min(count, math.floor(length / low))
    if count <= 0:
        return
    length = min(length, count * high)

    def cut(x, span, n):
        if n == 1:
            yield x + span / 2, span
            return
        a, b = n // 2, (n + 1) // 2
        split = rng.uniform(max(a * low, span - b * high), min(a * high, span - b * low))
        yield from cut(x, split, a)
        yield from cut(x + split, span - split, b)

    yield from cut(start, length, count)


@dataclass
class _Site:
    block: str
    edge: TensorEdge
    origin: np.ndarray
    axis: np.ndarray
    half_street: float
    width: float
    depth: float
    inset: float
    polygon: Polygon
    base: float
    grade: float

    @property
    def yaw(self):
        return math.atan2(self.axis[1], self.axis[0])

    def xy(self, x, y):
        a, b = self.axis
        return self.origin + (a * x - b * y, b * x + a * y)


def _raster_window(data, origin, dx, polygon):
    """All grid vertices incident on the rotated plot, including the rim.

    Bounding the bilinear interpolant by the actual cell vertices avoids
    missing a hill between sample points or a protrusion under paving.
    """
    xmin, ymin, xmax, ymax = polygon.bounds
    ox, oy = origin
    i, j = max(0, math.floor((xmin - ox) / dx)), max(0, math.floor((ymin - oy) / dx))
    part = data[j:math.ceil((ymax - oy) / dx) + 1, i:math.ceil((xmax - ox) / dx) + 1]
    y, x = np.indices(part.shape)
    x, y = ox + (i + x) * dx, oy + (j + y) * dx
    corners = np.asarray(polygon.exterior.coords)[:4]
    cx, cy = corners.mean(axis=0)
    keep = np.ones_like(part, dtype=bool)
    # Expand each face by the projection of a full grid cell: this covers
    # interpolation neighbours *and* the half-cell Gate 1 raster convention.
    for u, v in corners[[1, 3]] - corners[0]:
        keep &= np.abs((x - cx) * u + (y - cy) * v) <= (u*u + v*v)/2 + dx*(abs(u) + abs(v))
    return part[keep]


class _Survey:
    """Reserve complete OBBs (including forecourt), not just wall centres."""

    def __init__(self, scene, field, graph):
        self.scene, self.grid = scene, field.grid
        self.domain = box(*self.grid.bounds[0], *self.grid.bounds[1])
        self.ids = sorted(graph.blocks)
        self.blocks = STRtree([Polygon(graph.blocks[k]).buffer(0) for k in self.ids])
        self.reserved = {k: [] for k in self.ids}
        self.lines = {}
        keepout = [field.water.buffer(1.5)]
        for edge in graph.edges:
            pts, widths = scene.edge_geoms[edge.edge_id]
            line = LineString(pts[:, :2])
            arc = np.r_[0., np.cumsum(np.linalg.norm(np.diff(pts[:, :2], axis=0), axis=1))]
            self.lines[edge.edge_id] = line, arc, widths
            keepout.append(line.buffer(min(widths) + edge.curb_width_m + edge.sidewalk_width_m))
        keepout.extend(lane_polygon(lane) for lane in scene.lanes.values())
        for node in scene.nodes:
            if node.semantic.cls in ("road", "curb_border", "sidewalk") and node.geometry:
                if node.geometry.kind == "mesh" and node.geometry.footprint:
                    keepout.append(Polygon(node.geometry.footprint).buffer(0))
        self.keepout = STRtree(keepout)

    def reserve(self, edge, s, side, sizes):
        line, arc, widths = self.lines[edge.edge_id]
        # Local tangent measured on the SAME trimmed curve as the two lanes.
        t = np.array(line.interpolate(s + .8).coords[0]) - line.interpolate(s - .8).coords[0]
        t *= side / np.linalg.norm(t)
        n = np.array([-t[1], t[0]])
        half = float(np.interp(s, arc, widths) + edge.curb_width_m + edge.sidewalk_width_m)
        origin = line.interpolate(s).coords[0] + half * n
        for w, d, inset in sizes:
            front = origin + inset * n
            left, right = front - w/2*t, front + w/2*t
            plot = Polygon([left, right, right + d*n, left + d*n])
            if not self.domain.covers(plot) or self.keepout.query(plot, predicate="intersects").size:
                continue
            hits = self.blocks.query(plot, predicate="within")
            if not hits.size:
                continue
            block = self.ids[min(hits)]
            if any(plot.intersects(p) for p in self.reserved[block]):
                continue
            slope = _raster_window(self.grid.slope, self.grid.origin, self.grid.dx, plot)
            if slope.max() >= .14:
                continue
            sc = self.scene
            z = _raster_window(sc.heightfield, (sc.xmin, sc.ymin), sc.dx, plot)
            if np.ptp(z) > 3.2:
                continue
            self.reserved[block].append(plot)
            return _Site(block, edge, origin, t, half, w, d, inset, plot,
                         float(z.min()) - 2.25, float(z.max()) + .10)
        return None


def _plazas(scene, survey, graph, theme):
    """Claim bridgeheads and arterial junctions before splitting private lots."""
    endpoints = []
    for edge in graph.edges:
        line = survey.lines[edge.edge_id][0]
        for start, nid in ((True, edge.u), (False, edge.v)):
            distance = math.dist(graph.core, graph.nodes[nid])
            priority = 0 if edge.is_bridge else 1 if edge.road_class in ("arterial", "boulevard") else 2
            endpoints.append((priority, distance, edge.edge_id, start, edge, line))
    centers = []
    for _, _, _, start, edge, line in sorted(endpoints):
        target = {"town": 2, "campus": 3, "village": 1}[theme]
        if len(centers) == target:
            break
        station = min(line.length/2, 14.)
        s = station if start else line.length - station
        if any(line.interpolate(s).distance(p) < 85 for p in centers):
            continue
        for side in (1, -1):
            p = survey.reserve(edge, s, side, [(25, 22, .7), (20, 18, 1.3), (18, 18, 2.)])
            if p:
                xy = p.xy(0, p.inset + p.depth/2)
                scene.add_box(f"plaza_{len(centers)}", *xy, p.grade, p.width, p.depth,
                              p.grade - p.base, "sidewalk", yaw=p.yaw, mat="plaza_stone", tags=["plaza"])
                centers.append(Point(xy))
                break
    return centers


def _subdivide(survey, graph, theme, seed):
    """Larger teaching parcels first. Remaining frontages get smaller urban infill."""
    result = []
    for large in ([True, False] if theme == "campus" else [False]):
        for edge in sorted(graph.edges, key=lambda e: (
                e.road_class not in ("boulevard", "street"), e.edge_id)):
            line = survey.lines[edge.edge_id][0]
            if large and (line.distance(Point(graph.core)) > 230 or edge.road_class == "narrow_lane"):
                continue
            for side in (1, -1):
                rng = random.Random(derived_seed(seed, "frontage", edge.edge_id, side, large))
                lo, hi = (35, 60) if large else {"town": (10, 18), "village": (12, 22),
                                                "campus": (15, 22)}[theme]
                for s, span in _divide(1., line.length - 2, lo + .6, hi + .6, rng):
                    if theme == "village":
                        # Farmsteads thin out along the road away from the village.
                        dist = line.interpolate(s).distance(Point(graph.core))
                        if rng.random() > .30 + .48 * math.exp(-dist/110):
                            continue
                    w = max(lo, span - .6)
                    d = rng.uniform(29, 37) if large else rng.uniform(18, 25)
                    min_d = 25 if large else 16
                    site = survey.reserve(edge, s, side, [
                        (w, d, .35), (max(lo, w*.88), max(min_d, d*.85), .65), (lo, min_d, 1.15)])
                    if site:
                        result.append(site)
    return result


def _pitched_roof(scene, site, nid, y, w, d, eaves, top, kind, material):
    """Closed ridge solid. End triangles are vertical for gables; hips rake in."""
    corners = [site.xy(x, yy) for x, yy in
               [(-w/2, y), (w/2, y), (w/2, y+d), (-w/2, y+d)]]
    run = w/2 if kind == "gable" else w*.24
    vertices = [(*p, eaves) for p in corners] + [(*site.xy(x, y + d/2), top) for x in (-run, run)]
    triangles = [(0, 2, 1), (0, 3, 2), (0, 1, 5), (0, 5, 4),
                 (1, 2, 5), (2, 3, 4), (2, 4, 5), (3, 0, 4)]
    scene.add_mesh_node(nid, np.asarray(vertices), np.asarray(triangles), "building", material,
                        fp_pts=[tuple(p) for p in corners], tags=["roof", kind, material])


_FACADE_DEPTH = .26


def _add_m11_facade(scene, site, body, width, depth, setback, eaves, roof, top, rng):
    """Split the 26 cm front envelope into solid piers, spandrels and openings.

    x is tangent to the street, y increases into the house, z starts at grade.
    All solids share the unit-box mesh. Local ranges below explicitly describe
    the reveal, so previews, physics and renderers see the same relief.
    """
    lot = body.semantic.attributes["lot_id"]
    wall = body.material
    back = _FACADE_DEPTH

    def box(name, x0, x1, y0, y1, z0, z1, material, *tags):
        xy = site.xy((x0+x1)/2, setback + (y0+y1)/2)
        scene.add_box(f"{lot}_{name}", *xy, site.grade+z1, x1-x0, y1-y0, z1-z0,
                      "building", yaw=site.yaw, mat=material, tags=["facade_detail", *tags])
        piece = scene.nodes[-1]
        piece.semantic.attributes.update(lot_id=lot, building_id=body.id)
        # The main mass provides the collision hull. No per-mullion DART bodies.
        piece.physics.collision = "none"

    h = eaves - site.grade
    floors = max(1, round(h / 3.25))
    storey = h / floors
    # The final pier has an extra metre for services. This guarantees a clear
    # 1.2 x .8 m patch, including on a two-bay rural house.
    half = width / 2
    bays = max(2, round((width - 1.) / 3.35))
    spacing = (width - 1.) / bays
    entrance = (bays-1) // 2
    frame = "facade_frame"
    for floor in range(floors):
        base = floor * storey
        bottom = base + (.72 if floor == 0 else .85)
        head = base + min(storey - .25, 2.75 if floor == 0 else 2.48)
        if floor:
            box(f"apron_{floor}", -half, half, 0, back, base, bottom, wall, "spandrel")
            box(f"course_{floor}", -half, half, -.09, 0, base-.08, base+.06,
                "facade_plinth", "stringcourse")
        box(f"lintel_{floor}", -half, half, 0, back, head, base+storey, wall, "spandrel")
        left = -half
        for col in range(bays):
            tag = f"{floor}_{col}"
            door = floor == 0 and col == entrance
            x = -half + (col + .5) * spacing
            span = min(spacing - 1.15, 1.6 if door else 2.36 if not floor else 1.85)
            a, b = x-span/2, x+span/2
            box(f"pier_{tag}", left, a, 0, back, bottom, head, wall, "facade_pier")
            left = b
            low = .16 if door else bottom
            # Glass is backed by the recessed body. Jambs and head project
            # towards the street but stay inside the carved opening.
            for side, edge in (("l", a), ("r", b-.08)):
                box(f"jamb_{tag}_{side}", edge, edge+.08, .075, back, low, head,
                    frame, "facade_frame", "jamb")
            box(f"header_{tag}", a+.08, b-.08, .075, back, head-.09, head,
                frame, "facade_frame", "header")
            if door:
                for side, l, r in (("l", -half, a), ("r", b, half)):
                    box(f"plinth_{side}", l, r, -.04, back, 0, .72,
                        "facade_plinth", "facade_plinth")
                box("door", a+.08, b-.08, .18, back, low, head-.09,
                    "door_wood", "facade_door", "opening")
                box("door_handle", b-.25, b-.20, .10, .18, 1., 1.38, "balcony_metal", "handle")
                reach = min(1.3, setback - site.inset)
                box("step", a-.18, b+.18, -reach*.72, -.30*reach, 0, .08,
                    "yard_stone", "step")
                box("threshold", a-.12, b+.12, -.30*reach, back, 0, .16,
                    "yard_stone", "step")
                box("canopy", a-.32, b+.32, -reach, 0, head+.02, head+.14,
                    "roof_flat", "canopy")
            else:
                box(f"glass_{tag}", a+.08, b-.08, .17, back, low+.09, head-.09,
                    "window_glass", "facade_window", "window_glass", "opening")
                box(f"sill_{tag}", a-.08, b+.08, -.16, back, low, low+.09,
                    frame, "facade_frame", "sill")
                box(f"mullion_{tag}", x-.035, x+.035, .065, .17, low+.09,
                    head-.09, frame, "facade_frame", "mullion")
                if floor == 1 and col == entrance and rng.random() < .46:
                    reach = min(1.2, setback - site.inset)
                    box("balcony", a-.28, b+.28, -reach, 0, base-.12, base+.06,
                        "facade_plinth", "balcony")
                    for k in range(8):
                        post = a-.24 + (b-a+.48)*k/7
                        box(f"baluster_{k}", post-.025, post+.025, -reach, .05-reach,
                            base+.06, base+1.1, "balcony_metal", "balcony", "rail")
                    box("handrail", a-.28, b+.28, -reach, .075-reach, base+1.1, base+1.17,
                        "balcony_metal", "balcony", "rail")
        box(f"pier_{floor}_end", left, half, 0, back, bottom, head, wall, "facade_pier")

    if roof == "stepped":
        # Coping follows the four edges of the actual recessed parapet,
        # leaving its deck and equipment visible from above.
        x, y = width*.36, depth*.15
        z = top-site.grade
        for side, start in (("front", y), ("back", depth-y-.20)):
            box(f"coping_{side}", -x-.05, x+.05, start-.05, start+.25,
                z, z+.09, "facade_plinth", "coping")
        for side, start in (("l", -x), ("r", x-.2)):
            box(f"coping_{side}", start-.05, start+.25, y+.25, depth-y-.25,
                z, z+.09, "facade_plinth", "coping")
        box("roof_plant", -.95, .95, depth/2-.6, depth/2+.6, z-.42, z+.62,
            "roof_equipment", "roof_equipment")
        box("plant_cap", -1., 1., depth/2-.65, depth/2+.65, z+.62, z+.70,
            "balcony_metal", "roof_equipment")
    else:
        box("eaves", -half-.36, half+.36, -.36, depth+.36, h-.15, h,
            "facade_plinth", "eaves_overhang")

    # Socket +X points out of the wall, polygon coordinates are tangent/height.
    body.sockets.append(Socket(
        name=f"{lot}_facade_attachment", kind="attach",
        t=(half-.74, -body.geometry.size[1]/2-back,
           site.grade+min(1.83, storey-.75)-body.transform.t[2]),
        r_quat=(math.sqrt(.5), 0, 0, -math.sqrt(.5)),
        polygon=[(-.60, -.40), (.60, -.40), (.60, .40), (-.60, .40)]))


def _building(scene, p, index, kind, roof, wall, height, setback, rng, *, m11=False):
    """CGA-style local splits: plinth / occupied mass / crown + forecourt."""
    lot_id = f"lot_{index}"
    body, crown = lot_id + "_body", lot_id + "_roof"
    pad = setback - p.inset
    width = p.width * (rng.uniform(.84, .94) if kind == "streetwall" else .76)
    available = p.depth - pad - .45
    quad = kind == "courtyard" or (kind == "landmark" and p.width >= 35)
    depth = available * (.46 if quad else .72 if kind == "homestead" else .86)
    if roof == "stepped":
        rise = 2.65 if height >= 10 else 1.35
    else:
        # Farmhouses share a local tile pitch regardless of storey count.
        rise = min(1.25, depth*.15) if kind == "homestead" else min(height*.26, width*.17, 2.45)
    top = p.grade + height
    eaves = top - rise

    def part(role, x, y, w, d, low, high, mat, cls="building", tags=()):
        scene.add_box(f"{lot_id}_{role}", *p.xy(x, y + d/2), high, w, d, high - low,
                      cls, yaw=p.yaw, mat=mat, tags=[role, *tags])
        scene.nodes[-1].semantic.attributes.update(lot_id=lot_id, building_id=body)

    part("court", 0., p.inset, p.width - .16, pad, p.base, p.grade, "yard_stone", "sidewalk",
         ["farmyard" if kind == "homestead" else "forecourt"])
    skin = _FACADE_DEPTH if m11 else 0.
    part("body", 0., setback+skin, width, depth-skin, p.base, eaves, wall,
         tags=["building_body", kind, wall])
    scene.nodes[-1].semantic.attributes.update(
        block_id=p.block, edge_id=p.edge.edge_id, grade_z_m=p.grade, roof_id=crown,
        foundation_z_m=p.base, height_m=height, fronting_yaw=p.yaw)
    if m11:
        _add_m11_facade(scene, p, scene.nodes[-1], width, depth, setback, eaves, roof, top, rng)
    if roof == "stepped":
        # Recessed upper floor, parapet around an open flat deck, entrance canopy.
        rw, rd, y = width*.72, depth*.70, setback + depth*.15
        part("recess", 0, y, rw, rd, eaves, top-.42, wall)
        part("roof", 0, y, rw, .20, top-.42, top, "roof_flat", tags=["stepped", "parapet"])
        part("parapet_back", 0, y+rd-.20, rw, .20, top-.42, top, "roof_flat")
        for sign in (-1, 1):
            part(f"parapet_{sign}", sign*(rw/2-.10), y+.20, .20, rd-.40, top-.42, top, "roof_flat")
        if not m11:
            shade = min(pad*.9, 2.4)
            part("canopy", 0, setback-shade, width*.42, shade, p.grade+2.7, p.grade+2.95, "roof_flat")
    else:
        extension = .36 if m11 else 0.
        _pitched_roof(scene, p, crown, setback-extension, width+2*extension,
                      depth+2*extension, eaves, top, roof, rng.choice(list(_TILE)))
        scene.nodes[-1].semantic.attributes.update(lot_id=lot_id, building_id=body)
        if not m11:
            porch = min(1.65, pad*.95)
            part("porch", 0, setback-porch, width*.45, porch, p.grade, p.grade+.24, "yard_stone")
    if quad:
        for sign in (-1, 1):
            part(f"wing_{sign}", sign*width*.37, setback+depth, width*.26, available-depth,
                 p.base, eaves-1.2, wall)
        part("atrium", 0, setback+depth, width*.48, available-depth,
             p.base, p.grade, "yard_stone", "sidewalk", ["courtyard"])
    if kind == "homestead":
        part("annex", width*.32, setback+depth, width*.36, available-depth, p.base,
             p.grade+2.65, wall)
        part("garden_wall", -.47*p.width, p.inset, .18, pad + depth, p.base, p.grade+1., wall, "fence")
    return LotParcel(lot_id=lot_id, block_id=p.block, edge_id=p.edge.edge_id,
                     polygon=list(p.polygon.exterior.coords)[:-1], fronting_yaw=p.yaw,
                     frontage_m=p.width, depth_m=p.depth, setback_m=setback,
                     street_width_m=2*(p.half_street + setback), building_id=body,
                     height_m=height, roof=roof, kind=kind)


def _secondary_facades(scene, sites):
    """Build on the actual massing after all neighbours have been placed.

    Coordinates in each elevation are tangent, outward and height above
    grade. Each row has solid spandrels above and below the window openings.
    A 19 cm envelope fits behind the 36 cm eave of a pitched roof.
    """
    masses, polygons = [], []
    for n in scene.nodes:
        if {"building_body", "wing_-1", "wing_1", "annex", "recess"}.isdisjoint(n.tags):
            continue
        origin = np.asarray(n.transform.t[:2])
        axes = quat_to_matrix(n.transform.r_quat)[:2, :2]
        w, d, h = n.geometry.size
        corners = np.array([[-w, -d], [w, -d], [w, d], [-w, d]]) / 2
        polygons.append(Polygon(origin + corners @ axes.T))
        masses.append((n, origin, axes))
    neighbours = STRtree(polygons)
    scene_quads = {n.semantic.attributes["lot_id"] for n, _, _ in masses if "wing_1" in n.tags}
    for n, origin, axes in masses:
        lot = n.semantic.attributes["lot_id"]
        owner = n.semantic.attributes["building_id"]
        site = sites[lot]
        w, d, h = n.geometry.size
        principal = "building_body" in n.tags
        elevated = "recess" in n.tags
        grade = n.transform.t[2] - h/2 if elevated else site.grade
        high = n.transform.t[2] + h/2 - grade
        floors = max(1, round(high / 3.25))
        storey = high / floors
        # Trace only exterior faces. Wing roots abut the main hall. Its
        # available rear span is the central 48% facing the courtyard.
        faces = [("east", axes[:, 0], w/2, d),
                 ("west", -axes[:, 0], w/2, d),
                 ("rear", axes[:, 1], d/2, w)]
        if elevated:
            faces.append(("front", -axes[:, 1], d/2, w))
        for side, normal, offset, length in faces:
            tangent = np.array([-normal[1], normal[0]])
            center = origin + offset*normal
            if principal and side == "rear":
                if lot in scene_quads:
                    length *= .48
                elif "homestead" in n.tags:
                    center -= axes[:, 0] * (.18*w)
                    length *= .64
            if side in ("east", "west"):
                front = _FACADE_DEPTH if principal else 0.
                end = 0. if principal and lot in scene_quads else .21
                center += (end-front)/2 * axes[:, 1]
                length += front+end
            label = f"{n.id}_{side}"
            yaw = math.atan2(tangent[1], tangent[0])

            def panel(role, x0, x1, y0, y1, z0, z1, mat):
                pos = center + tangent*((x0+x1)/2) + normal*((y0+y1)/2)
                scene.add_box(f"{label}_{role}_{len(scene.nodes)}", *pos, grade+z1,
                              x1-x0, y1-y0, z1-z0, "building", yaw=yaw, mat=mat,
                              tags=["facade_detail", f"secondary_{role}"])
                node = scene.nodes[-1]
                node.physics.collision = "none"
                node.semantic.attributes.update(building_id=owner, lot_id=lot, elevation=label)

            half = length/2
            base = .14 if elevated else .72
            footing = 0. if elevated else n.transform.t[2] - h/2 - grade
            panel("plinth", -half, half, 0., .21, footing, base, "facade_plinth")
            bays = max(1, round(length/4.55))
            spacing = length/bays
            openings = []
            for col in range(bays):
                mid = (col+.5)*spacing - half
                r = min(1.04, spacing*.26)
                a, b = center + tangent*(mid-r), center + tangent*(mid+r)
                # Reserve 4 m of air outside the reveal, including the
                # neighbour's own envelope and the sill on this elevation.
                view = Polygon([a+.01*normal, b+.01*normal, b+4.50*normal, a+4.50*normal])
                obstacles = neighbours.query(view, predicate="intersects")
                if not any(masses[k][0].semantic.attributes["building_id"] != owner
                           for k in obstacles):
                    openings.append((mid-r, mid+r))
            if not openings:
                # A blind party wall still has its plinth and belt courses.
                for j in range(1, floors):
                    panel("course", -half, half, 0, .07, storey*j-.08, storey*j+.04,
                          "facade_plinth")
                continue
            # Continuous vertical piers and jambs serve every floor. Each
            # bay alternates individual panes and opaque infill between them.
            # This keeps even the five-storey campus in the 16-bit ID budget.
            left = -half
            for a, b in openings:
                panel("pier", left, a, 0, .19, base, high, n.material)
                for edge in (a, b-.085):
                    panel("jamb", edge, edge+.085, 0, .11, base, high, "facade_frame")
                for j in range(floors):
                    low = j*storey+.85 if j else base
                    head = j*storey + min(storey-.20, .76 if elevated else 2.46)
                    end = (j+1)*storey+.85 if j+1 < floors else high
                    panel("glass", a+.085, b-.085, 0, .025, low, head, "window_glass")
                    panel("apron", a+.085, b-.085, 0, .19, head, end, n.material)
                left = b
            panel("pier", left, half, 0, .19, base, high, n.material)
            for j in range(floors):
                low = j*storey+.85 if j else base
                if j:
                    panel("course", -half, half, .19, .25, j*storey, j*storey+.12,
                          "facade_plinth")
                panel("sill", -half, half, .19 if j else .21, .27, low-.09, low, "facade_frame")
            if side == "east" and principal:
                panel("downpipe", -half+.30, -half+.41, .27, .37, base, high, "balcony_metal")
                for z in (base+.30, high-.40):
                    panel("bracket", -half+.28, -half+.43, .19, .27, z, z+.05, "balcony_metal")


def build_architecture(scene: RoadScene, field: HydrologyField, graph: TensorGraph,
                       cfg: dict, seed: int) -> list[LotParcel]:
    """Populate legal plots only; unbuildable blocks remain available for ecology."""
    theme = cfg["theme"]
    m11_facade = bool(cfg.get("m11"))
    survey = _Survey(scene, field, graph)
    centers = _plazas(scene, survey, graph, theme)
    sites = _subdivide(survey, graph, theme, seed)
    if not sites and not centers:
        return []
    for key, color in (_WALL | _TILE | _PAVING).items():
        scene.extra_materials[key] = Material(id=key, base_color=color)
    if m11_facade:
        for key, (color, roughness) in _M11_FACADE_MATERIALS.items():
            scene.extra_materials[key] = Material(
                id=key, base_color=color, roughness=roughness,
                metallic=.18 if key == "balcony_metal" else 0.0)
    focus = centers[0] if centers else Point(graph.core)
    landmark = min(sites, key=lambda p: p.polygon.distance(focus), default=None)
    # One real building line per street on BOTH banks. Even with staggered
    # frontages, measuring across the section gives exactly 2*(ROW/2 + setback).
    limits = {"town": (1., 1.9), "village": (4.05, 5.15), "campus": (3.5, 5.65)}
    setbacks = {e.edge_id: random.Random(derived_seed(seed, "setback", e.edge_id)).uniform(*limits[theme])
                for e in graph.edges}
    for p in sites:
        setbacks[p.edge.edge_id] = max(setbacks[p.edge.edge_id], p.inset + .48)
    # Stratify the rural one/two-storey mix even for small settlements.
    # Put lower cottages preferentially on narrow lanes.
    if theme == "village":
        order = random.Random(derived_seed(seed, "homesteads"))
        homes = [i for i, p in enumerate(sites) if p is not landmark]
        homes.sort(key=lambda i: sites[i].half_street + order.uniform(-1., 1.))
        cottages = set(homes[:round(len(homes)*.41)])
    lots = []
    last_row = {}
    for i, p in enumerate(sites):
        rng = random.Random(derived_seed(seed, "massing", p.block, p.edge.edge_id, p.origin.tolist()))
        wall = rng.choice(list(_WALL))
        roof = rng.choice(["gable", "hip"])
        setback = setbacks[p.edge.edge_id]
        if theme == "town":
            kind = "streetwall" if p.edge.road_class != "narrow_lane" else "townhouse"
            # Neighbouring occupied floors step up/down, not a white-noise skyline.
            key = p.block, p.edge.edge_id
            previous, paint = last_row.get(key, (None, None))
            choices = [h for h in (6.5, 8.55, 10.8, 12.95)
                       if previous is None or 1.5 <= abs(h - previous) <= 4.5]
            # Prefer a storey count appropriate to this street's actual width.
            target = .76 * 2 * (p.half_street + setback)
            height = rng.choices(choices, weights=[1/(1 + ((h-target)/2.2)**2) for h in choices])[0]
            if wall == paint:
                wall = rng.choice([m for m in _WALL if m != paint])
            if kind == "streetwall" and height >= 10 and rng.random() < .25:
                roof = "stepped"
            last_row[key] = height, wall
        elif theme == "village":
            kind = "homestead"
            height = rng.uniform(4., 4.12) if i in cottages else rng.uniform(7.32, 7.5)
        else:
            kind = "courtyard" if p.width >= 35 else "residence"
            if kind == "courtyard":
                height = rng.choice([12., 15., 18., 21.])
                roof = "stepped"
            else:
                height = rng.choice([11., 13.5, 16.4]) if p.half_street > 5 else rng.choice([11., 13.5])
                if p.edge.road_class == "boulevard":
                    roof = "stepped"
        if p is landmark:
            kind, roof = "landmark", "stepped"
            height = {"town": 13., "campus": 22., "village": 7.5}[theme]
        lots.append(_building(scene, p, i, kind, roof, wall, height, setback, rng,
                              m11=m11_facade))
    if cfg.get("m12a"):
        _secondary_facades(scene, {lot.lot_id: p for lot, p in zip(lots, sites)})
        # A short rear boundary is entirely inside an already reserved plot.
        # Skip wings, deep annexes and narrow gardens. Leave the street and
        # both access paths open. The stone footing extends into the soil.
        for i, (lot, p) in enumerate(zip(lots, sites)):
            if i % 3 or lot.kind not in ("streetwall", "townhouse", "residence"):
                continue
            y = p.inset+p.depth-.45
            span = min(6., p.width*.56)
            points = [p.xy(x, y) for x in np.linspace(-span/2, span/2, 7)]
            z = [scene.terrain_z(*xy) for xy in points]
            if np.ptp(z) <= .32:
                scene.add_box(f"{lot.lot_id}_stone_boundary", *points[3], max(z)+.68,
                              span, .20, np.ptp(z)+.88, "fence", yaw=p.yaw,
                              mat="facade_plinth", tags=["stone_boundary"])
    return lots
