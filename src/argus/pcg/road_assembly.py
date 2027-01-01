"""Shared 3D road assembly. Topology and scenery policies live outside the sweep."""
from __future__ import annotations

import math

import numpy as np
from shapely.geometry import LineString, MultiPoint, Point, Polygon
from shapely.ops import unary_union

from .. import __version__
from ..ir.core import (CameraIntrinsics, Environment, GeneratorInfo, Georef, HeightfieldGeom,
                       Material, MeshGeom, Meta, Node, Physics, PrimitiveGeom, Semantic, Sensor,
                       Transform, Trajectory, Waypoint, WGS84Point, WorldSpec)
from ..ir.extensions import Junction, Lane, Lanelet2Info, Marking, RoadNetwork, RoadObject
from ..ir.georef import PRESETS
from ..ir.geometry import quadratic_bezier, sample_heightfield, resample_polyline, write_obj_mesh
from ..ontology import default_ontology
from ..utils import fingerprint, quat_from_yaw, quat_mul
from .causal_types import BridgeSpan, HydrologyField
from .spline_road import (RoadEdgeSpec, TopographyField, _frame_and_curvature,
                          apply_cut_and_fill_dtm, build_flat_polygon_mesh, catmull_rom_chain,
                          drape_and_smooth_z, eval_width_profile, sweep_flank_strip,
                          sweep_road_ribbon, trim_polyline_ends)


def _quat_yaw_pitch(yaw: float, pitch: float) -> tuple[float, float, float, float]:
    q = quat_from_yaw(yaw)
    if abs(pitch) > 1e-9:
        qp = np.array([math.cos(pitch / 2), 0.0, math.sin(pitch / 2), 0.0])
        q = quat_mul(q, qp)
    return tuple(float(v) for v in q)


def circular_fillet(center_xy, arm_a, arm_b, radius: float, step: float = 0.5) -> np.ndarray:
    """Return a tangent circular return between two road arms.

    ``arm_a`` and ``arm_b`` point from the junction centre toward the two arm
    mouths.  The returned points run from the first tangent point to the
    second and are sampled by arc length, so narrow or wide returns never
    acquire a visible polygonal corner.
    """
    p = np.asarray(center_xy, float)[:2]
    a = np.asarray(arm_a, float)[:2]
    b = np.asarray(arm_b, float)[:2]
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na < 1e-9 or nb < 1e-9 or radius <= 0:
        return np.vstack([p + a, p + b])
    a, b = a / na, b / nb
    dot = float(np.clip(np.dot(a, b), -1.0, 1.0))
    theta = float(np.arccos(dot))
    if theta < 1e-3 or abs(np.pi - theta) < 1e-3:
        return np.vstack([p + a * radius, p + b * radius])
    tangent = radius / np.tan(theta / 2.0)
    bis = a + b
    bis /= max(float(np.linalg.norm(bis)), 1e-9)
    circle = p + bis * radius / np.sin(theta / 2.0)
    q0, q1 = p + a * tangent, p + b * tangent
    ang0, ang1 = np.arctan2(q0[1] - circle[1], q0[0] - circle[0]), np.arctan2(q1[1] - circle[1], q1[0] - circle[0])
    # The interior return follows the shorter turn. For a left turn this is
    # clockwise around the circle, and for a right turn counter-clockwise.
    turn = float(a[0] * b[1] - a[1] * b[0])
    direction = -1.0 if turn >= 0 else 1.0
    delta = (ang1 - ang0) % (2 * np.pi) if direction > 0 else -((ang0 - ang1) % (2 * np.pi))
    n = max(3, int(np.ceil(abs(delta) * radius / max(step, 0.05))))
    ang = ang0 + np.linspace(0.0, delta, n + 1)
    return circle + radius * np.column_stack([np.cos(ang), np.sin(ang)])


def _line_intersection(p0, d0, p1, d1):
    """Intersection of two non-parallel infinite edge lines."""
    p0, p1 = np.asarray(p0, float)[:2], np.asarray(p1, float)[:2]
    d0, d1 = np.asarray(d0, float)[:2], np.asarray(d1, float)[:2]
    cross = float(d0[0] * d1[1] - d0[1] * d1[0])
    if abs(cross) < 1e-8:
        return None
    t = float(((p1 - p0)[0] * d1[1] - (p1 - p0)[1] * d1[0]) / cross)
    return p0 + t * d0


def _return_path(a, b, ua, ub, radius):
    """Left edge of A to right edge of B, walking CCW around the asphalt."""
    corner = _line_intersection(a, ua, b, ub)
    if corner is not None:
        run = min(np.dot(a - corner, ua), np.dot(b - corner, ub))
        theta = math.acos(np.clip(ua @ ub, -1., 1.))
        if run > 0.05 and 0.05 < theta < math.pi - .05:
            r = min(radius, .95 * run * math.tan(theta / 2))
            arc = circular_fillet(corner, ua, ub, r, step=.20)
            return np.vstack((a, arc, b))
    # No finite forward intersection on a through arm or a reflex corner.
    # Transition between the two offsets with the measured endpoint tangents.
    length = np.linalg.norm(a - b)
    t = np.linspace(0., 1., max(6, math.ceil(length / .3)))[:, None]
    return ((1-t)**3*a + 3*t*(1-t)**2*(a-ua*length/3)
            + 3*(1-t)*t**2*(b-ub*length/3) + t**3*b)


def _apron(nid, center, incident, edge_geoms):
    arms = []
    for e in incident:
        pts, widths = edge_geoms[e.edge_id]
        idx = 0 if e.u == nid else -1
        p = pts[idx, :2]
        # Match sweep_flank_strip's second-order endpoint tangent exactly.
        u = _frame_and_curvature(pts[:, :2])[1][idx] * (1 if idx == 0 else -1)
        n = np.array([-u[1], u[0]]) * widths[idx]
        arms.append((math.atan2(*(p-center)[::-1]), p-n, p+n, u, e))
    arms.sort(key=lambda a: a[0])
    ring, bands = [], []
    for (_, right, a, ua, ea), (_, b, _, ub, eb) in zip(arms, arms[1:] + arms[:1]):
        if len(arms) == 1:
            path = np.array([a, a-ua*ea.lane_width_m, b-ua*ea.lane_width_m, b])
        else:
            path = _return_path(a, b, ua, ub, 1.9 * min(ea.lane_width_m, eb.lane_width_m))
        ring.extend(path)
        line = LineString(path)
        # The exterior lies to the right of this oriented edge. Offset curves
        # share endpoints with the arm strips, including transitions in width.
        delta = np.diff(path, axis=0)
        tangent = delta / np.maximum(np.linalg.norm(delta, axis=1, keepdims=True), 1e-10)
        tangent = np.vstack((-ua, tangent[:-1]+tangent[1:], ub))
        normal = np.column_stack((tangent[:, 1], -tangent[:, 0]))
        normal /= np.maximum(np.linalg.norm(normal, axis=1, keepdims=True), 1e-10)
        f = np.r_[0., np.cumsum(np.linalg.norm(delta, axis=1))] / line.length
        curb = ea.curb_width_m*(1-f) + eb.curb_width_m*f
        walk = ea.sidewalk_width_m*(1-f) + eb.sidewalk_width_m*f
        inner = path + normal * curb[:, None]
        outer = path + normal * (curb+walk)[:, None]
        lip = Polygon(np.vstack((path, inner[::-1]))).buffer(0)
        pavement = Polygon(np.vstack((inner, outer[::-1]))).buffer(0)
        bands.append((lip, pavement, ea.curb_height_m))
    return Polygon(ring).buffer(0), bands


class RoadScene:
    """Intermediate IR with the actual swept geometry and carved terrain for subsequent PCG."""

    def __init__(self):
        self.nodes: list[Node] = []
        self.extra_materials: dict[str, Material] = {}
        self.attachments = {}
        self.paved_meshes = []
        self.road_meshes = []
        self.obstacle_refs: list[RoadObject] = []

    def terrain_z(self, x: float, y: float) -> float:
        return float(sample_heightfield(self.heightfield, self.xmin, self.ymin, self.dx, self.dx, x, y))

    def add_mesh_node(self, nid: str, verts: np.ndarray, faces: np.ndarray, cls: str, mat: str,
                      fp_pts: list[tuple[float, float]] | None = None, friction: float = 0.85,
                      tags: list[str] | None = None):
        rel = f"attachments/{nid}.obj"
        self.attachments[rel] = write_obj_mesh(verts, faces, header=f"# Argus organic mesh {nid}")
        bmin = tuple(float(v) for v in verts.min(axis=0))
        bmax = tuple(float(v) for v in verts.max(axis=0))
        self.nodes.append(Node(
            id=nid,
            transform=Transform(),
            geometry=MeshGeom(file=rel, bounds_min=bmin, bounds_max=bmax, footprint=fp_pts),
            semantic=Semantic(cls=cls, instance_id=len(self.nodes) + 1),
            physics=Physics(friction=friction),
            material=mat,
            tags=list(tags or []),
        ))
        if cls in ("road", "sidewalk", "curb_border"):
            self.paved_meshes.append((verts, faces))
        if cls == "road":
            self.road_meshes.append((verts, faces))
        return nid

    def add_box(self, nid: str, cx: float, cy: float, top_z: float, sx: float, sy: float, sz: float,
                cls: str, yaw: float = 0.0, pitch: float = 0.0, mat: str | None = None,
                friction: float = 0.8, tags: list[str] | None = None):
        self.nodes.append(Node(
            id=nid,
            transform=Transform(t=(float(cx), float(cy), float(top_z - sz / 2)), r_quat=_quat_yaw_pitch(yaw, pitch)),
            geometry=PrimitiveGeom(shape="box", size=(float(sx), float(sy), float(sz))),
            semantic=Semantic(cls=cls, instance_id=len(self.nodes) + 1),
            physics=Physics(friction=friction),
            material=mat,
            tags=list(tags or []),
        ))
        return nid

    def add_cyl(self, nid: str, cx: float, cy: float, base_z: float, r: float, h: float, cls: str,
                mat: str | None = None, friction: float = 0.7, tags: list[str] | None = None):
        self.nodes.append(Node(
            id=nid,
            transform=Transform(t=(float(cx), float(cy), float(base_z + h / 2))),
            geometry=PrimitiveGeom(shape="cylinder", radius=float(r), height=float(h)),
            semantic=Semantic(cls=cls, instance_id=len(self.nodes) + 1),
            physics=Physics(friction=friction),
            material=mat,
            tags=list(tags or []),
        ))
        return nid

    def finish(self, cfg: dict, seed: int, world_id: str, *, generator: str, name: str):
        """Publish WorldSpec and the hazard provenance of the physical ribbons."""
        lanes, junctions = self.lanes, self.junctions
        edge_specs, h_final = self.edge_specs, self.heightfield
        markings, curb_ids, sidewalk_ids = self.markings, self.curb_ids, self.sidewalk_ids
        obstacle_refs, ir_nodes = self.obstacle_refs, self.nodes
        # 6. Ego preview vehicle & reference trajectory along first edge
        first_lane = lanes[f"{edge_specs[0].edge_id}_fwd"]
        pts_tr = np.asarray(first_lane.centerline, float)
        d_seg = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts_tr, axis=0), axis=1))])
        wps = []
        for i, p in enumerate(pts_tr):
            tvec = pts_tr[min(i + 1, len(pts_tr) - 1)] - pts_tr[max(i - 1, 0)]
            wps.append(Waypoint(t_s=float(d_seg[i] / max(first_lane.speed_limit_mps, 1.0)),
                                t=(float(p[0]), float(p[1]), float(p[2])),
                                r_quat=tuple(quat_from_yaw(math.atan2(tvec[1], tvec[0]))),
                                speed_mps=first_lane.speed_limit_mps))
        ego_yaw = math.atan2((pts_tr[1] - pts_tr[0])[1], (pts_tr[1] - pts_tr[0])[0])
        self.add_box("ego", pts_tr[0, 0], pts_tr[0, 1], pts_tr[0, 2] + 1.5, 2.92, 1.81, 1.5, "vehicle", yaw=ego_yaw, mat="vehicle")
        sensors = [Sensor(id="cam_front", intrinsics=CameraIntrinsics(width=1920, height=1080, fx=960, fy=960,
                          cx=960, cy=540), mount_node="ego", mount_t=(1.2, 0.0, 1.2))]

        # 7. Georef, materials, and WorldSpec assembly
        gcfg = cfg["georef"]
        if isinstance(gcfg, str):
            g = PRESETS[gcfg]
            georef = Georef(origin_wgs84=WGS84Point(lat=g["lat"], lon=g["lon"], alt_m=g["alt_m"]),
                            utm_zone=g["utm_zone"], utm_north=g["utm_north"], epsg=g["epsg"])
        else:
            georef = Georef.model_validate(gcfg)

        materials = [
            Material(id="asphalt", base_color=(0.21, 0.22, 0.24)),
            Material(id="concrete", base_color=(0.68, 0.66, 0.62)),
            Material(id="marking", base_color=(0.94, 0.94, 0.92)),
            Material(id="grass", base_color=(0.36, 0.54, 0.30)),
            Material(id="building", base_color=(0.72, 0.66, 0.58)),
            Material(id="tree", base_color=(0.18, 0.42, 0.20)),
            Material(id="obstacle", base_color=(0.82, 0.38, 0.14)),
            Material(id="water", base_color=(0.18, 0.46, 0.64)),
            Material(id="vehicle", base_color=(0.16, 0.36, 0.72)),
        ]
        if cfg.get("m13"):
            materials.extend([
                Material(id="sidewalk", base_color=(0.62, 0.59, 0.54)),
                Material(id="curb", base_color=(0.48, 0.47, 0.44)),
            ])
        rn = RoadNetwork(
            lanes=list(lanes.values()), junctions=junctions, curbs=curb_ids,
            sidewalks=sidewalk_ids, markings=markings, signs_lights=[],
            obstacles=obstacle_refs, lanelet2=Lanelet2Info(projector=georef.projector),
        )
        world = WorldSpec(
            meta=Meta(id=world_id, name=name,
                      generator=GeneratorInfo(name=generator, version=__version__,
                                              seed=seed, params_hash=fingerprint(cfg))),
            georef=georef, ontology=default_ontology(), materials=materials, nodes=ir_nodes,
            sensors=sensors, trajectories=[Trajectory(id="route_main", waypoints=wps)],
            environment=Environment(sky=(0.55, 0.72, 0.90), ambient=0.5, sun_azimuth_deg=135.0, sun_elevation_deg=42.0),
            extensions={"road_network": rn.model_dump(mode="json")},
        )
        provenance = {
            "config": cfg,
            "edges": len(edge_specs),
            "junctions": len(junctions),
            "hazards": self.hazards,
            "elevation_range_m": [round(float(h_final.min()), 2), round(float(h_final.max()), 2)],
        }
        return world, self.attachments, provenance


def _refine_surface(points, widths, arc, modifiers):
    """Only densify affected asphalt strips. A 1.5 m lane step aliases the 1.4 m washboard."""
    steps = np.ones(len(arc)-1, dtype=int)
    for mod in modifiers:
        start = arc[-1] * mod.s_frac - mod.length_m / 2
        mask = (arc[:-1] < start + mod.length_m) & (arc[1:] > start)
        steps[mask] = np.ceil(np.diff(arc)[mask] / .14).astype(int)
    origins = np.repeat(arc[:-1], steps)
    indices = np.arange(steps.sum()) - np.repeat(np.cumsum(steps)-steps, steps)
    samples = np.r_[origins + indices * np.repeat(np.diff(arc) / steps, steps), arc[-1]]
    return (np.column_stack([np.interp(samples, arc, col) for col in points.T]),
            np.interp(samples, arc, widths))


_GRADE = {"arterial": .08, "boulevard": .05, "street": .07, "narrow_lane": .095}


def _graded_profile(xy, z, arc, normal, width, grade, spans):
    """Bound both lane grades, including the shorter inside lane on a bend.

    Replace the submerged drape with a shallow arch.  Propagate minimum
    elevations along both approaches using the available grade budget.
    """
    offset = normal * width[:, None] / 2
    runs = [np.linalg.norm(np.diff(line, axis=0), axis=1) for line in (xy, xy-offset, xy+offset)]
    budget = np.r_[0., np.cumsum(grade * np.minimum.reduce(runs))]
    ends = z[[0, -1]].copy()
    for span in spans:
        station = LineString(xy).project(Point(span.center))
        u = (arc - station) / (span.length_m / 2)
        deck = span.water_z + span.clearance_m + .16 * (1 - u*u)
        z = np.maximum(z, deck)
    # Minimal grade-limited majorant of the target profile. Clip at the
    # cones of the two pinned junctions to preserve exact lane continuity.
    rising = np.maximum.accumulate(z + budget) - budget
    falling = np.maximum.accumulate((z - budget)[::-1])[::-1] + budget
    ceiling = np.minimum(ends[0] + budget, ends[1] + budget[-1] - budget)
    if abs(ends[1] - ends[0]) > budget[-1] + 1e-8:
        raise ValueError("insufficient approach run for junction elevation difference")
    return np.minimum(np.maximum(rising, falling), ceiling)


def _bridge_rails(scene, edge, points, widths, arc, spans, *, detailed=False):
    """Two swept parapets, measured from the finished sidewalk, not the bed."""
    for i, span in enumerate(spans):
        station = LineString(points[:, :2]).project(Point(span.center))
        start = max(0, np.searchsorted(arc, station - span.length_m/2) - 1)
        stop = min(len(arc), np.searchsorted(arc, station + span.length_m/2) + 1)
        outer = widths[start:stop] + edge.curb_width_m + edge.sidewalk_width_m
        for side, name in ((1, "L"), (-1, "R")):
            verts, faces, fp = sweep_flank_strip(
                points[start:stop], outer - .16, outer, side,
                edge.curb_height_m + .95, skirt_m=-edge.curb_height_m)
            scene.add_mesh_node(f"rail_{edge.edge_id}_{i}_{name}", verts, faces, "fence",
                                "concrete", fp_pts=fp, tags=["bridge_rail"])
            scene.nodes[-1].semantic.attributes = {"edge_id": edge.edge_id, "height_m": .95}
            if detailed:
                # Preserve the curved profile on each bank. The coping and
                # joints use the exact same stations and normals as the wall.
                scene.nodes[-1].tags.append("swept_profile")
                scene.extra_materials["rail_steel"] = Material(
                    id="rail_steel", base_color=(.095, .115, .135), roughness=.31, metallic=.72)
                key = f"rail_{edge.edge_id}_{i}_{name}"
                cap, triangles, outline = sweep_flank_strip(
                    points[start:stop], outer - .19, outer + .03, side,
                    edge.curb_height_m + 1.015, skirt_m=-edge.curb_height_m-.95)
                scene.add_mesh_node(key+"_cap", cap, triangles, "fence", "rail_steel",
                                    fp_pts=outline, tags=["rail_cap", "swept_profile"])
                spine = .5 * (verts[:len(outer)] + verts[len(outer):2*len(outer)])
                for j in range(0, len(spine), 2):
                    x, y, z = spine[j]
                    dx, dy = spine[min(j+1,len(spine)-1), :2] - spine[max(0,j-1), :2]
                    scene.add_box(f"{key}_post_{j}", x, y, z+.09, .16, .24, 1.05,
                                  "fence", yaw=math.atan2(dy, dx), mat="rail_steel", tags=["rail_post"])


def _bridge_structure(scene, edge, points, widths, arc, spans, *, m11=False):
    """Emit an engineered bridge assembly for every wet span.

    The road ribbon remains the driving surface. These explicit structural
    nodes give downstream physics and rendering adapters a deck, banked
    abutments/wing walls, and piers that continue below the water bed.
    """
    for i, span in enumerate(spans):
        line = LineString(points[:, :2])
        station = line.project(Point(span.center))
        s0, s1 = max(0.0, station - span.length_m / 2), min(float(arc[-1]), station + span.length_m / 2)
        p0 = np.asarray(line.interpolate(s0).coords[0], float)
        p1 = np.asarray(line.interpolate(s1).coords[0], float)
        tangent = p1 - p0
        length = float(np.linalg.norm(tangent))
        if length < 1e-3:
            continue
        tangent /= length
        yaw = float(np.arctan2(tangent[1], tangent[0]))
        mid = 0.5 * (p0 + p1)
        # Deck thickness is structural and sits directly under the asphalt.
        iz = int(np.clip(np.searchsorted(arc, station), 0, len(points) - 1))
        deck_z = float(points[iz, 2] - 0.10)
        deck_w = float(widths[iz] * 2 + edge.curb_width_m * 2 + edge.sidewalk_width_m * 2)
        thickness = .42
        if m11:
            # add_box takes a TOP elevation. Bound the entire rectangular deck
            # and the wing walls by the lowest skirt on the curved approach.
            vertices = scene.road_meshes[-1][0]
            along = (vertices[:, :2] - mid) @ tangent
            road_bottom = vertices[np.abs(along) <= span.length_m / 2 + 5., 2].min()
            deck_z = min(deck_z, float(road_bottom) + thickness - .05)
        scene.add_box(f"bridge_deck_{edge.edge_id}_{i}", mid[0], mid[1], deck_z,
                      max(length, span.length_m), deck_w, thickness, "bridge", yaw=yaw,
                      mat="concrete", tags=["bridge", "deck", "structural"])
        scene.nodes[-1].semantic.attributes = {"edge_id": edge.edge_id, "span_index": i,
                                               "structure": "deck", "thickness_m": thickness}
        # Abutments are embedded into the dry banks at the two span ends.
        normal = np.array([-tangent[1], tangent[0]])
        for side, end in enumerate((p0, p1)):
            # Keep bearing contact at the deck underside, with no air gap.
            support_top = deck_z - (thickness if m11 else .05)
            scene.add_box(f"bridge_abutment_{edge.edge_id}_{i}_{side}", end[0], end[1], support_top,
                          3.2, deck_w + 1.6, max(.8, support_top - float(span.water_z) + .9),
                          "bridge", yaw=yaw, mat="concrete", tags=["bridge", "abutment", "structural"])
            scene.nodes[-1].semantic.attributes = {"edge_id": edge.edge_id, "span_index": i,
                                                   "structure": "abutment", "bank_side": side}
            # Splayed wing walls retain the approach fill and close the sidewalk.
            for wing in (-1, 1):
                wp = end + tangent * (-1 if side == 0 else 1) * 1.4 + normal * wing * (deck_w * 0.52)
                scene.add_box(f"bridge_wing_{edge.edge_id}_{i}_{side}_{wing:+d}", wp[0], wp[1], support_top,
                              2.8, .38, max(.7, support_top - float(span.water_z) + .7),
                              "bridge", yaw=yaw + wing * 0.24, mat="concrete",
                              tags=["bridge", "wing_wall", "structural"])
                scene.nodes[-1].semantic.attributes = {"edge_id": edge.edge_id, "span_index": i,
                                                       "structure": "wing_wall", "bank_side": side}
        # At least one pier for long spans. Piers descend below the water
        # surface, making the support relationship explicit to collision users.
        pier_count = max(1, int(np.ceil(span.length_m / 24.0)) - 1)
        for pi in range(pier_count):
            u = (pi + 1) / (pier_count + 1)
            q = p0 * (1 - u) + p1 * u
            scene.add_cyl(f"bridge_pier_{edge.edge_id}_{i}_{pi}", q[0], q[1],
                          float(span.water_z - 2.5), 0.65, max(2.5, deck_z - float(span.water_z) + 2.5),
                          "bridge", mat="concrete")
            scene.nodes[-1].tags.extend(["bridge", "pier", "structural"])
            scene.nodes[-1].semantic.attributes = {"edge_id": edge.edge_id, "span_index": i,
                                                   "structure": "pier", "water_z": float(span.water_z)}


def sweep_network(topo_nodes: dict[str, tuple[float, float]], edge_specs: list[RoadEdgeSpec],
                  topo: TopographyField | HydrologyField, cfg: dict, *, bounds=None,
                  refine_relief=False, bridges: list[BridgeSpan] | None = None) -> RoadScene:
    """Sweep a planar graph. Optional bounds=((xmin,ymin),(xmax,ymax)) fix the DTM extent."""
    scene = RoadScene()
    m10_enabled = bool(cfg.get("m10", cfg.get("m10_3a", False)))
    m13_enabled = bool(cfg.get("m13", False))
    spans: dict[str, list[BridgeSpan]] = {}
    for span in bridges or ():
        spans.setdefault(span.edge_id, []).append(span)
    scene.edge_specs = edge_specs
    ir_nodes, attachments = scene.nodes, scene.attachments
    add_box, add_mesh_node = scene.add_box, scene.add_mesh_node
    road_meshes, paved_meshes = scene.road_meshes, scene.paved_meshes
    # 1. Compute junction elevations & junction clearance radii (proportional to max incident road width)
    inc_edges: dict[str, list[RoadEdgeSpec]] = {k: [] for k in topo_nodes}
    for e in edge_specs:
        inc_edges[e.u].append(e)
        inc_edges[e.v].append(e)

    node_z: dict[str, float] = {k: topo.eval_scalar(p[0], p[1]) for k, p in topo_nodes.items()}
    # Lightly relax adjacent junction elevations so every edge respects max_grade effortlessly
    max_grade = float(cfg["max_grade"])
    grades = {e.edge_id: min(max_grade, _GRADE[e.road_class]) if bridges is not None else max_grade
              for e in edge_specs}
    for _ in range(12):
        for e in edge_specs:
            pu, pv = np.array(topo_nodes[e.u]), np.array(topo_nodes[e.v])
            dist = float(np.linalg.norm(pv - pu))
            lim = grades[e.edge_id] * 0.65 * dist
            dz = node_z[e.v] - node_z[e.u]
            if abs(dz) > lim:
                shift = 0.5 * (abs(dz) - lim) * (1.0 if dz > 0 else -1.0)
                node_z[e.u] += shift
                node_z[e.v] -= shift

    node_r: dict[str, float] = {}
    for nid, inc in inc_edges.items():
        max_w = max((e.lane_width_m for e in inc), default=3.5)
        # Wider radius for higher-degree / oblique intersections so arm mouths never collide
        node_r[nid] = max_w * (1.95 if len(inc) >= 4 else 1.65)
        if bounds is not None and len(inc) > 1:
            # Reserve enough tangent length for both curbs at acute stitching ports.
            angles = []
            for e in inc:
                pt = e.control_pts[1 if nid == e.u else -2]
                delta = np.subtract(pt, topo_nodes[nid])
                angles.append(math.atan2(delta[1], delta[0]))
            angles.sort()
            opening = min(np.diff(angles + [angles[0] + math.tau]))
            half_width = max(e.lane_width_m + e.curb_width_m + e.sidewalk_width_m for e in inc)
            node_r[nid] = max(node_r[nid], half_width / math.tan(opening / 2) + .2)

    # 2. Sample, trim, drape, and sweep 3D road ribbons + flanking curbs & sidewalks
    curb_ids: list[str] = []
    sidewalk_ids: list[str] = []
    markings: list[Marking] = []
    lanes: dict[str, Lane] = {}
    directed_edge_lane: dict[tuple[str, str], str] = {}
    edge_geoms: dict[str, tuple[np.ndarray, np.ndarray]] = {}  # edge_id -> (pts_3d, lane_widths)
    junc_mouth_pts: dict[str, list[tuple[float, float]]] = {k: [] for k in topo_nodes}
    hazard_records: list[dict] = []

    for e in edge_specs:
        raw_2d = catmull_rom_chain(e.control_pts, step_m=1.5)
        pts_2d = trim_polyline_ends(raw_2d, node_r[e.u], node_r[e.v])
        grade = grades[e.edge_id]
        z_arr = drape_and_smooth_z(pts_2d, topo, node_z[e.u], node_z[e.v], max_grade=grade, flat_end_m=4.0)
        arc, tan, nor, _ = _frame_and_curvature(pts_2d)
        w_prof = eval_width_profile(arc, e.lane_width_m, e.pinch_mods)
        if bridges is not None:
            z_arr = _graded_profile(pts_2d, z_arr, arc, nor, w_prof, grade, spans.get(e.edge_id, ()))
        pts_3d = np.column_stack([pts_2d, z_arr])
        edge_geoms[e.edge_id] = (pts_3d, w_prof)

        # Collect mouth corners for junction apron polygons
        for end_idx, nid in ((0, e.u), (-1, e.v)):
            cx, cy = pts_2d[end_idx]
            nx, ny = nor[end_idx]
            hw = float(w_prof[end_idx])
            junc_mouth_pts[nid].append((float(cx + nx * hw), float(cy + ny * hw)))
            junc_mouth_pts[nid].append((float(cx - nx * hw), float(cy - ny * hw)))

        # Sweep 3D road ribbon mesh
        ribbon, widths = pts_3d, w_prof
        if refine_relief and e.surface_mods:
            ribbon, widths = _refine_surface(pts_3d, w_prof, arc, e.surface_mods)
        r_verts, r_faces, r_fp, e_haz = sweep_road_ribbon(
            ribbon, widths, max_banking_deg=e.max_banking_deg, surface_mods=e.surface_mods,
            taper_crown=bool(cfg.get("m11"))
        )
        add_mesh_node(f"road_{e.edge_id}", r_verts, r_faces, "road", "asphalt", fp_pts=r_fp, friction=0.9,
                      tags=[e.road_class] if refine_relief else None)
        if e.edge_id in spans:
            ir_nodes[-1].tags.append("bridge")
            if m10_enabled:
                _bridge_structure(scene, e, pts_3d, w_prof, arc, spans[e.edge_id], m11=cfg.get("m11"))
            _bridge_rails(scene, e, pts_3d, w_prof, arc, spans[e.edge_id], detailed=cfg.get("m12a"))
        for hi, hz in enumerate(e_haz):
            hazard_records.append({**hz, "edge_id": e.edge_id})
            tx, ty, tz = hz["t_enu"]
            tag_name = "speed_bump" if hz["kind"] == "speed_bump" else ("pothole" if hz["kind"] == "pothole" else "traversability_hazard")
            attrs = {}
            if refine_relief:
                tag_name = hz["kind"]
                attrs = {"edge_id": e.edge_id, "kind": tag_name, "road_class": e.road_class}
            # Lightweight visual/anchor marker (zero collision; physical shape is already in road mesh!)
            ir_nodes.append(Node(
                id=f"hazard_{e.edge_id}_{hi}",
                transform=Transform(t=(tx, ty, tz)),
                geometry=None,
                semantic=Semantic(cls="road", instance_id=len(ir_nodes) + 1, attributes=attrs),
                tags=[tag_name, "traversability_hazard"],
            ))

        # Sweep 3D flanking curbs & sidewalks on both sides
        # Refined hazard stations slightly change the local edge normals.
        # Reuse that very sampling for the flanks so their XY edges coincide.
        flank, half = (ribbon, widths) if m10_enabled else (pts_3d, w_prof)
        for side, stag in ((1, "L"), (-1, "R")):
            c_verts, c_faces, c_fp = sweep_flank_strip(
                flank, half, half + e.curb_width_m, side, e.curb_height_m
            )
            curb_ids.append(add_mesh_node(f"curb_{e.edge_id}_{stag}", c_verts, c_faces, "curb_border",
                                          "curb" if m13_enabled else "concrete", fp_pts=c_fp, friction=0.85))
            if e.sidewalk_width_m > 0.2:
                s_verts, s_faces, s_fp = sweep_flank_strip(
                    flank, half + e.curb_width_m,
                    half + e.curb_width_m + e.sidewalk_width_m,
                    side, e.curb_height_m
                )
                sidewalk_ids.append(add_mesh_node(f"sidewalk_{e.edge_id}_{stag}", s_verts, s_faces, "sidewalk",
                                                  "sidewalk" if m13_enabled else "concrete", fp_pts=s_fp, friction=0.9))

        # Derive 3D two-way lanes (right-hand driving: forward = -nor*w/2, backward = +nor*w/2)
        mean_w = float(np.min(w_prof))
        fwd_pts = [(float(pts_3d[i, 0] - nor[i, 0] * w_prof[i] * 0.5),
                    float(pts_3d[i, 1] - nor[i, 1] * w_prof[i] * 0.5),
                    float(pts_3d[i, 2])) for i in range(len(pts_3d))]
        bwd_pts = [(float(pts_3d[i, 0] + nor[i, 0] * w_prof[i] * 0.5),
                    float(pts_3d[i, 1] + nor[i, 1] * w_prof[i] * 0.5),
                    float(pts_3d[i, 2])) for i in range(len(pts_3d) - 1, -1, -1)]
        lid_f = f"{e.edge_id}_fwd"
        lid_b = f"{e.edge_id}_bwd"
        lanes[lid_f] = Lane(id=lid_f, centerline=fwd_pts, width_m=round(mean_w, 3), speed_limit_mps=e.speed_limit_mps)
        lanes[lid_b] = Lane(id=lid_b, centerline=bwd_pts, width_m=round(mean_w, 3), speed_limit_mps=e.speed_limit_mps)
        directed_edge_lane[(e.u, e.v)] = lid_f
        directed_edge_lane[(e.v, e.u)] = lid_b

        # Dashed centerline paint boxes draped along 3D road Z
        total_len = float(arc[-1])
        s_m = 4.0
        dk = 0
        while s_m + 2.6 < total_len - 4.0:
            i0 = int(np.clip(np.searchsorted(arc, s_m), 0, len(pts_3d) - 2))
            i1 = int(np.clip(np.searchsorted(arc, s_m + 2.6), i0 + 1, len(pts_3d) - 1))
            p0, p1 = pts_3d[i0], pts_3d[i1]
            dp = p1 - p0
            seg_xy = float(math.hypot(dp[0], dp[1]))
            if seg_xy > 0.5:
                mid = 0.5 * (p0 + p1)
                yaw = math.atan2(dp[1], dp[0])
                pitch = -math.atan2(dp[2], seg_xy)
                add_box(f"dash_{e.edge_id}_{dk}", mid[0], mid[1], mid[2] + 0.018, seg_xy, 0.14, 0.015,
                        "road_marking", yaw=yaw, pitch=pitch, mat="marking")
                dk += 1
            s_m += 6.0

    # 3. Build 3D junction aprons, C1 Bezier turn connectors, and crosswalks
    junctions: list[Junction] = []
    if m10_enabled:
        from shapely.strtree import STRtree
        strips = [Polygon(n.geometry.footprint).buffer(0) for n in ir_nodes
                  if n.semantic.cls in ("curb_border", "sidewalk")]
        strip_index = STRtree(strips)
        asphalt = [Polygon(n.geometry.footprint).buffer(0) for n in ir_nodes
                   if n.semantic.cls == "road" and n.geometry is not None]
        returns = {}
        for nid, center in topo_nodes.items():
            apron, bands = _apron(nid, center, inc_edges[nid], edge_geoms)
            for k in strip_index.query(apron, predicate="intersects"):
                apron = apron.difference(strips[k])
            if apron.geom_type != "Polygon" or apron.is_empty:
                raise ValueError(f"junction {nid} has disconnected asphalt")
            returns[nid] = (apron, bands)
            asphalt.append(apron)
        road_index = STRtree(asphalt)
    for nid, center_xy in topo_nodes.items():
        z_j = node_z[nid]
        mouth_pts = junc_mouth_pts[nid]
        if m10_enabled:
            hull, bands = returns[nid]
        else:
            hull = MultiPoint(mouth_pts + [center_xy]).convex_hull.buffer(0.45, join_style=2)
        apron_poly = [tuple(map(float, p)) for p in hull.exterior.coords[:-1]]
        j_verts, j_faces = build_flat_polygon_mesh(apron_poly, z_j, thickness=0.14, constrained=m10_enabled)
        add_mesh_node(f"road_junc_{nid}", j_verts, j_faces, "road", "asphalt", fp_pts=apron_poly, friction=0.9)
        neighbors = [e.v if e.u == nid else e.u for e in inc_edges[nid]]
        if m10_enabled:
            for fi, (lip, walk, height) in enumerate(bands):
                for kind, region, ids in (("curb_border", lip, curb_ids),
                                          ("sidewalk", walk.difference(lip), sidewalk_ids)):
                    # Only neighbouring asphalt can intersect a tight return.
                    nearby = road_index.query(region, predicate="intersects")
                    if len(nearby):
                        region = region.difference(unary_union([asphalt[k] for k in nearby]).buffer(1e-8))
                    for pi, piece in enumerate(getattr(region, "geoms", [region])):
                        if piece.area < 1e-6:
                            continue
                        fp = list(piece.exterior.coords)[:-1]
                        vv, ff = build_flat_polygon_mesh(fp, z_j+height, thickness=.55, constrained=True)
                        ids.append(add_mesh_node(f"{kind}_return_{nid}_{fi}_{pi}", vv, ff, kind,
                                                 "concrete", fp_pts=fp, tags=["junction_return", "fillet"]))
        jkind = "cross" if len(neighbors) >= 4 else ("tee" if len(neighbors) == 3 else "straight")
        junctions.append(Junction(id=f"J_{nid}", kind=jkind, polygon=apron_poly))

        for prev in neighbors:
            inc_lane = lanes[directed_edge_lane[(prev, nid)]]
            p0_3 = np.array(inc_lane.centerline[-1], float)
            p0_prev = np.array(inc_lane.centerline[-2], float)
            hin = p0_3[:2] - p0_prev[:2]
            hin /= max(float(np.linalg.norm(hin)), 1e-9)
            for nxt in neighbors:
                if nxt == prev:
                    continue
                out_lane = lanes[directed_edge_lane[(nid, nxt)]]
                p2_3 = np.array(out_lane.centerline[0], float)
                p2_nxt = np.array(out_lane.centerline[1], float)
                hout = p2_nxt[:2] - p2_3[:2]
                hout /= max(float(np.linalg.norm(hout)), 1e-9)
                cross_z = float(hin[0] * hout[1] - hin[1] * hout[0])
                dot_v = float(hin[0] * hout[0] + hin[1] * hout[1])
                if dot_v > 0.94:
                    pts2 = resample_polyline([p0_3[:2], p2_3[:2]], 1.0)
                    turn = "straight"
                else:
                    mat = np.column_stack([hin, -hout])
                    det = float(np.linalg.det(mat))
                    if abs(det) > 0.08:
                        ts = np.linalg.solve(mat, p2_3[:2] - p0_3[:2])
                        if 0.4 < ts[0] < node_r[nid] * 2.5 and 0.4 < ts[1] < node_r[nid] * 2.5:
                            ctrl = p0_3[:2] + ts[0] * hin
                        else:
                            ctrl = 0.5 * (p0_3[:2] + p2_3[:2]) + 0.25 * (hin - hout) * float(np.linalg.norm(p2_3[:2] - p0_3[:2]))
                    else:
                        ctrl = 0.5 * (p0_3[:2] + p2_3[:2])
                    pts2 = quadratic_bezier(p0_3[:2], ctrl, p2_3[:2], step=0.6)
                    turn = "left" if cross_z > 0 else "right"
                tid = f"turn_{prev}__{nid}__{nxt}"
                pts3 = [(float(q[0]), float(q[1]), float(z_j)) for q in pts2]
                w_turn = round(min(inc_lane.width_m, out_lane.width_m), 3)
                lanes[tid] = Lane(
                    id=tid, centerline=pts3, width_m=w_turn,
                    speed_limit_mps=min(inc_lane.speed_limit_mps, out_lane.speed_limit_mps),
                    junction=f"J_{nid}", turn_direction=turn,
                    predecessors=[inc_lane.id], successors=[out_lane.id],
                )
                inc_lane.successors.append(tid)
                out_lane.predecessors.append(tid)

        # Crosswalk near each incident arm mouth
        for ai, e in enumerate(inc_edges[nid]):
            pts_3d, w_prof = edge_geoms[e.edge_id]
            at_start = (e.u == nid)
            inset = 2 if bridges is not None else 1
            idx = inset if at_start else len(pts_3d) - 1 - inset
            p_c = pts_3d[idx]
            p_n = pts_3d[idx + 1] if at_start else pts_3d[idx - 1]
            d2 = p_n[:2] - p_c[:2]; d2 /= max(float(np.linalg.norm(d2)), 1e-9)
            r2 = np.array([d2[1], -d2[0]])
            hw = float(w_prof[idx])
            yaw = math.atan2(d2[1], d2[0])
            cpoly = [
                tuple((p_c[:2] - d2 * 0.8 - r2 * (hw - 0.2)).tolist()),
                tuple((p_c[:2] + d2 * 0.8 - r2 * (hw - 0.2)).tolist()),
                tuple((p_c[:2] + d2 * 0.8 + r2 * (hw - 0.2)).tolist()),
                tuple((p_c[:2] - d2 * 0.8 + r2 * (hw - 0.2)).tolist()),
            ]
            markings.append(Marking(kind="crosswalk", polyline=cpoly))
            if cfg.get("m12a"):
                # d2 points away from the junction. Right-hand incoming traffic
                # occupies the negative r2 half of this arm.
                mid = p_c[:2] + 1.95*d2 - .5*hw*r2
                ends = [tuple(mid + sign*(hw*.5-.20)*r2) for sign in (-1, 1)]
                bar = add_box(f"stop_{nid}_{ai}", *mid, p_c[2]+.018, .35, hw-.4, .015,
                              "road_marking", yaw=yaw, mat="marking", tags=["stop_line"])
                scene.nodes[-1].physics = Physics(collision="none")
                markings.append(Marking(kind="stop_line", polyline=ends, node_ref=bar))
            lat = -hw + 0.35
            zk = 0
            while lat + 0.4 < hw - 0.2:
                q2 = p_c[:2] + r2 * (lat + 0.2)
                add_box(f"zebra_{nid}_{ai}_{zk}", q2[0], q2[1], p_c[2] + 0.018, 1.5, 0.4, 0.015,
                        "crosswalk", yaw=yaw, mat="marking")
                lat += 0.85
                zk += 1

    # 4. Terrain-First Cut-and-Fill Heightfield (adaptive grid keeps ~1.4 m cell resolution at large scale)
    all_xy = np.vstack([v[:, :2] for v, _ in paved_meshes])
    margin = float(cfg["terrain_margin"])
    xmin, ymin = float(all_xy[:, 0].min()) - margin, float(all_xy[:, 1].min()) - margin
    xmax, ymax = float(all_xy[:, 0].max()) + margin, float(all_xy[:, 1].max()) + margin
    if bounds is not None:
        (xmin, ymin), (xmax, ymax) = bounds
        if (all_xy.min(axis=0) < bounds[0]).any() or (all_xy.max(axis=0) > bounds[1]).any():
            raise ValueError("swept network exceeds terrain bounds")
    span = max(xmax - xmin, ymax - ymin)
    cx_w, cy_w = 0.5 * (xmin + xmax), 0.5 * (ymin + ymax)
    xmin, ymin = cx_w - span / 2, cy_w - span / 2
    n_grid = 257 if span <= 320.0 else (385 if span <= 580.0 else 513)
    dx = dy = span / (n_grid - 1)
    xs = xmin + np.arange(n_grid) * dx
    ys = ymin + np.arange(n_grid) * dy
    X, Y = np.meshgrid(xs, ys)
    h_base = topo.eval(X, Y)
    carve_eff = max(float(cfg["carve_m"]), 0.24 + max(0.0, float(cfg["max_banking_deg"]) - 3.5) * 0.08)
    h_final = apply_cut_and_fill_dtm(
        h_base, xmin, ymin, dx, dy, paved_meshes,
        shoulder_m=float(cfg["shoulder_m"]), carve_m=carve_eff,
        road_meshes=road_meshes,
    )
    if bridges is not None:
        # A bridge carries its load to the abutments, never an embankment
        # across the river. Preserve all original submerged samples and the
        # surrounding interpolation stencil; blend only on the dry banks.
        distance = topo.grid.sample("water_dist", X, Y)
        blend = np.clip((distance - 1.5 * dx) / 4.5, 0., 1.)
        h_final = (h_base + (h_final - h_base) * blend**2 * (3 - 2*blend)).astype(np.float32)
    attachments["attachments/terrain.f32.npy"] = h_final
    splatmap = getattr(topo, "splatmap", None) if bool(cfg.get("m10", cfg.get("m10_3a", False))) else None
    splat_file = None
    splat_channels = ("meadow_grass", "forest_floor", "wet_bank_pebble", "steep_rock")
    if splatmap is not None:
        splatmap = np.asarray(splatmap, dtype=np.float32)
        if splatmap.ndim == 3 and splatmap.shape[-1] == 4 and splatmap.shape[:2] != h_final.shape:
            # The construction DTM may use a coarser adaptive lattice than
            # hydrology. Resample each weight channel onto the final road grid
            # so the terrain material remains co-registered with the exported
            # heightfield.
            base_origin = getattr(getattr(topo, "grid", None), "origin", (xmin, ymin))
            base_dx = float(getattr(getattr(topo, "grid", None), "dx", dx))
            splatmap = np.stack([
                sample_heightfield(splatmap[..., k], base_origin[0], base_origin[1], base_dx, base_dx, X, Y)
                for k in range(4)
            ], axis=-1).astype(np.float32)
            splatmap = np.maximum(splatmap, 1e-6)
            splatmap /= splatmap.sum(axis=-1, keepdims=True)
        if splatmap.shape[:2] == h_final.shape and splatmap.ndim == 3 and splatmap.shape[-1] == 4:
            splat_file = "attachments/biome/splatmap.f32.npy"
            attachments[splat_file] = splatmap
    ir_nodes.append(Node(
        id="terrain",
        transform=Transform(t=(cx_w, cy_w, 0.0)),
        geometry=HeightfieldGeom(file="attachments/terrain.f32.npy", size=(span, span), rows=n_grid, cols=n_grid,
                                 splatmap_file=splat_file, splat_channels=splat_channels),
        semantic=Semantic(cls="grass", instance_id=len(ir_nodes) + 1),
        physics=Physics(friction=0.9),
        material="grass",
    ))

    scene.lanes, scene.junctions = lanes, junctions
    scene.curb_ids, scene.sidewalk_ids, scene.markings = curb_ids, sidewalk_ids, markings
    scene.edge_geoms, scene.hazards = edge_geoms, hazard_records
    scene.heightfield, scene.xmin, scene.ymin = h_final, xmin, ymin
    scene.dx, scene.span = dx, span
    return scene
