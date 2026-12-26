"""Recompute M5 observables from world geometry and published artifacts, never generator counters."""
from __future__ import annotations

from collections import Counter
import json
import math
from pathlib import Path

import numpy as np
from shapely.geometry import LineString, Point, Polygon

from ..ir.georef import GeoRef
from ..ir.geometry import (heightfield_grid, lane_boundaries, load_obj_mesh, node_footprint,
                           node_z_range, resample_polyline, sample_heightfield)
from ..pcg.causal_types import HybridGraph, SitePlan, VignetteAnchor, ZoneType
from ..pcg.hybrid_road import validate_hybrid_graph
from ..pcg.spline_road import catmull_rom_chain
from ..utils import quat_to_matrix


def measure_causal(world) -> dict:
    plan = SitePlan.model_validate(world.extensions["site_plan"])
    graph = HybridGraph.model_validate(world.extensions["hybrid_graph"])
    anchors = [VignetteAnchor.model_validate(a) for a in world.extensions["vignette_anchors"]]
    nodes = {n.id: n for n in world.nodes}
    lots = {p.parcel_id: p for p in graph.parcels}
    edges = {e.edge_id: e for e in graph.edges}
    lines = {k: LineString(catmull_rom_chain(e.control_points)) for k, e in edges.items()}
    roads = Counter()
    for key, line in lines.items():
        roads[edges[key].road_class] += line.length
    area = plan.extent_m**2
    fractions = {k.value: sum(Polygon(z.polygon).area for z in plan.zones_of(k)) / area
                 for k in ZoneType}

    def yaw(node):
        direction = quat_to_matrix(world.world_pose(node)[1])[:, 0]
        return math.atan2(direction[1], direction[0])

    # Count physical building masses once, excluding parapets and upper storeys.
    buildings = [n for n in world.nodes if "deep_foundation" in n.tags]
    supported, errors = 0, []
    for n in buildings:
        a = n.semantic.attributes
        lot = lots[a["parcel_id"]]
        if lot.zone_type != ZoneType.CORE_ORDERED:
            continue
        # Use the source street segment, not the yaw attribute copied onto the building.
        start, end = lot.fronting_edge
        line = lines[lot.fronting_road_id]
        if max(line.distance(Point(p)) for p in (start, end)) > 1e-6:
            raise ValueError(f"{n.id}: frontage does not lie on source road")
        theta = math.atan2(end[1]-start[1], end[0]-start[0])
        errors.append(abs(math.degrees(math.remainder(yaw(n)-theta, math.pi))))
        pad = nodes[a["support_id"]]
        base, top = node_z_range(world, n)
        if (set(pad.tags) & {"courtyard", "plaza", "parking"}
                and base <= node_z_range(world, pad)[1] <= top
                and node_footprint(world, pad).buffer(1e-7).covers(node_footprint(world, n))):
            supported += 1

    rough, misplaced, on_axis = Counter(), 0, 0
    for n in world.nodes:
        if "traversability_hazard" not in n.tags:
            continue
        attrs = n.semantic.attributes
        kind, key = attrs["kind"], attrs["edge_id"]
        if kind not in ("pothole", "washboard"):
            continue
        rough[kind] += 1
        on_axis += edges[key].road_class == "boulevard"
        on_road = node_footprint(world, nodes[f"road_{key}"]).covers(Point(n.transform.t[:2]))
        misplaced += not on_road or edges[key].road_class not in ("terraced_lane", "narrow_alley")
    planned = Counter(h for e in graph.edges for h in e.hazards if h in ("pothole", "washboard"))
    if planned != rough:
        raise ValueError("planned and physical road defects disagree")
    bays = {a.anchor_id: a for a in anchors if a.kind == "parking_bay"}
    deviations = []
    for n in world.nodes:
        if "parked" in n.tags:
            bay = bays[next(t[7:] for t in n.tags if t.startswith("anchor:"))]
            deviations.append(abs(math.degrees(math.remainder(yaw(n)-bay.yaw, math.tau))))
            if not node_footprint(world, nodes[bay.parent_ref]).buffer(1e-7).covers(node_footprint(world, n)):
                raise ValueError(f"{n.id}: outside parking pad")
    tags = Counter(t for n in world.nodes for t in n.tags)
    return dict(validate_hybrid_graph(graph), zone_fractions=fractions,
                road_m_by_class=dict(roads), road_m=roads.total(),
                ordered_length_fraction=(roads["boulevard"]+roads["core_street"])/roads.total(),
                buildings=len(buildings), buildings_per_km2=len(buildings)*1e6/area,
                core_buildings=len(errors), supported_core=supported,
                median_frontage_error_deg=float(np.median(errors)) if errors else None,
                max_frontage_error_deg=max(errors, default=None),
                plaza=tags["plaza"], parking=sum("parking" in n.tags and "parked" not in n.tags
                                                 for n in world.nodes),
                water=tags["water"], promenade=sum(n.tags[:1] == ["waterfront"] for n in world.nodes), municipal=tags["municipal"],
                parking_bays=len(bays), parked=len(deviations), parking_max_yaw_deg=max(deviations, default=0),
                parking_fraction=len(deviations)/len(bays) if bays else 0,
                rough_hazards=rough.total(), rough_by_kind=dict(rough), misplaced_rough=misplaced,
                boulevard_rough=on_axis, roadwork_clusters=sum(a.kind == "roadwork" for a in anchors),
                ecology_clusters=len({t for n in world.nodes if "ecology" in n.tags for t in n.tags
                                      if t.startswith("anchor:")}))


def measure_meshes(world, world_dir, preview_dir, gazebo_dir) -> dict:
    """Probe every lane L/C/R at <=0.5 m spacing and all original vertices.

    Read the actual serialized preview / physics OBJ, including their rounding,
    row orientation, origin, grid spacing and UTM rotation. Test BOTH triangle
    interpolation (SW-NE diagonal) and the bilinear Gate 1 sampler.
    """
    pts = np.vstack([p for lane in world.road_network().lanes
                     for line in (*lane_boundaries(lane), np.asarray(lane.centerline))
                     for p in (line, resample_polyline(line, .5))])
    site = world.extensions.get("palimpsest")
    if site:
        hydro = site["hydrology"]
        channels = np.vstack([resample_polyline(line, .5)
                              for line in [hydro["main"], *hydro["tributaries"]]])
        x, y, reference = np.vstack([pts, channels]).T
    else:
        x, y, reference = pts.T

    def probe(z, xmin, ymin, dx, dy):
        rows, cols = z.shape
        u, v = (x-xmin)/dx, (y-ymin)/dy
        if not (np.isfinite(z).all() and 0 <= u[:len(pts)].min() <= u[:len(pts)].max() < cols-1
                and 0 <= v[:len(pts)].min() <= v[:len(pts)].max() < rows-1):
            raise ValueError("invalid terrain or lane outside grid")
        # River mouths lie exactly on the last row/column. Evaluate the
        # containing border triangles, allowing for OBJ rounding in map XY.
        u, v = np.clip(u, 0, cols-1-1e-9), np.clip(v, 0, rows-1-1e-9)
        i, j = u.astype(int), v.astype(int)
        a, b = u-i, v-j
        triangles = ((1-np.maximum(a, b))*z[j, i] + np.minimum(a, b)*z[j+1, i+1]
                     + np.maximum(0, a-b)*z[j, i+1] + np.maximum(0, b-a)*z[j+1, i])
        bilinear = sample_heightfield(z, xmin, ymin, dx, dy, x, y)
        margins = reference - np.maximum(triangles, bilinear)
        road = margins[:len(pts)]
        result = dict(samples=len(pts), penetrations=int((road <= 0).sum()),
                      min_clearance_m=float(road.min()), shape=[rows, cols])
        if site:
            water = margins[len(pts):]
            result.update(channel_samples=len(water), dry_samples=int((water <= 0).sum()),
                          min_channel_depth_m=float(water.min()))
        return result

    hf = next(n for n in world.nodes if n.geometry and n.geometry.kind == "heightfield")
    ir = probe(*heightfield_grid(world, hf, world_dir))
    html = (Path(preview_dir)/"index.html").read_text("utf-8")
    payload = json.loads(html.split('id="payload">', 1)[1].split("</script>", 1)[0])
    h = payload["heightfield"]
    sx, sy = h["size"]
    tx, ty, tz = h["t"]
    preview = probe(np.asarray(h["data"]).reshape(h["rows"], h["cols"])[::-1]+tz,
                    tx-sx/2, ty-sy/2, sx/(h["cols"]-1), sy/(h["rows"]-1))
    obj, = Path(gazebo_dir).glob("*_physics/meshes/terrain.obj")
    vertices, faces = load_obj_mesh(obj)
    enu = vertices @ np.linalg.inv(GeoRef(world.georef).map_frame_matrix()).T
    cols = int(faces[0, 2])-1  # first triangle indices 0, 1, cols+1
    grid = enu.reshape(-1, cols, 3)
    rows = len(grid)
    indices = np.arange(len(enu)).reshape(rows, cols)[:-1, :-1].ravel()
    expected = indices[:, None] + [0, 1, cols+1, 0, cols+1, cols]
    # The exporter writes the entire lower half of the grid, then the upper half.
    if not np.array_equal(np.hstack(np.split(faces, 2)), expected):
        raise ValueError("unexpected Gazebo terrain triangulation")
    gx, gy = grid[0, :, 0], grid[:, 0, 1]
    dx, dy = (gx[-1]-gx[0])/(cols-1), (gy[-1]-gy[0])/(rows-1)
    if (np.max(abs(grid[:, :, 0]-(gx[0]+np.arange(cols)*dx))) > .0002 or
            np.max(abs(grid[:, :, 1]-(gy[0]+np.arange(rows)[:, None]*dy))) > .0002):
        raise ValueError("Gazebo terrain is not aligned with the ENU grid")
    gazebo = probe(grid[:, :, 2], gx[0], gy[0], dx, dy)
    return dict(ir=ir, preview=preview, gazebo=gazebo)


def rover_roundtrip(dataset_dir) -> float:
    """Maximum horizontal WGS84 recovery error over every published RoverControl display anchor."""
    ds = Path(dataset_dir)
    geo = json.loads((ds/"rover_display/display_map.json").read_text("utf8"))["georeference"]
    west, south, *_ = geo["bounds"]
    east_m, north_m = geo["metres_per_degree"]

    def errors(value):
        if isinstance(value, list):
            for child in value:
                yield from errors(child)
        if isinstance(value, dict):
            if "wgs84" in value:
                x, y = value["display_xy"]
                original = value["wgs84"]
                yield math.hypot((west + x/east_m - original["lon"])*east_m,
                                 (south + y/north_m - original["lat"])*north_m)
            for child in value.values():
                yield from errors(child)

    return max(errors(json.loads((ds/"sim_scenario_anchors.json").read_text("utf8"))))


def measure_relief(world, world_dir, gazebo_dir=None):
    """Recover relief from IR or map-frame physics ribbons, ignoring authored amplitudes."""
    lanes = {lane.id: np.asarray(lane.centerline) for lane in world.road_network().lanes}
    graph = (world.extensions["palimpsest"]["graph"] if "palimpsest" in world.extensions
             else world.extensions["hybrid_graph"])
    if gazebo_dir is not None:
        mesh_dir, = Path(gazebo_dir).glob("*_physics/meshes")
        to_enu = np.linalg.inv(GeoRef(world.georef).map_frame_matrix())

    def stations(points):
        return np.r_[0., np.linalg.norm(np.diff(points[:, :2], axis=0), axis=1).cumsum()]

    results = {}
    for edge in graph["edges"]:
        mods = edge.get("surface_mods", [])
        hazards = edge.get("hazards", [m["kind"] for m in mods])
        if not hazards:
            continue
        key = edge["edge_id"]
        if len(hazards) != 1:
            raise ValueError(f"{key}: expected one isolated surface feature per measured ribbon")
        base = (lanes[key+"_fwd"] + lanes[key+"_bwd"][::-1]) / 2
        if gazebo_dir is None:
            verts, _ = load_obj_mesh(Path(world_dir) / world.node("road_"+key).geometry.file)
        else:
            verts, _ = load_obj_mesh(mesh_dir / f"road_{key.lower()}.obj")
            verts = verts @ to_enu.T
        # Ribbon layout: nine surface samples per station, then two rows of side skirts.
        if len(verts) % 11 or len(verts) < 22:
            raise ValueError(f"{key}: invalid ribbon")
        top = verts[:len(verts)//11*9].reshape(-1, 9, 3)
        arc = stations(top[:, 4])
        s = stations(base)
        if not np.allclose(top[:, 4, :2], np.column_stack([np.interp(arc, s, a) for a in base[:, :2].T]),
                           rtol=0, atol=.001):
            raise ValueError(f"{key}: OBJ and both lanes disagree on centreline")
        z = top[:, :, 2]
        dz = z[:, 4] - np.interp(arc, s, base[:, 2])
        if "washboard" in hazards:
            # Sign changes verify multiple waves rather than a single ridge.
            wave = dz[abs(dz) > .005]
            results[key] = dict(kind="washboard", peak_to_peak_m=float(np.ptp(dz)),
                                reversals=int(np.count_nonzero(np.diff(np.sign(wave)))))
        if "speed_hump" in hazards:
            results[key] = dict(kind="speed_hump", height_m=float(dz.max()))
        if "pothole" in hazards:
            # The bowl is under the right wheel at -52% half width.
            # Remove linear cross-slope and drainage crown on this half of the ribbon.
            depth = .52*z[:, 0] + .48*z[:, 4] - z[:, 2]
            results[key] = dict(kind="pothole", depth_m=float(depth.max()))
        if mods:
            center = mods[0]["s_frac"] * arc[-1]
            half = mods[0]["length_m"] / 2
            active = (arc[:-1] < center+half) & (arc[1:] > center-half)
            results[key].update(max_step_m=float(np.diff(arc)[active].max()),
                                road_class=edge["road_class"])
    return results
