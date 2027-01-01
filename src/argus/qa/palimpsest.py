"""Independent R1–R6 probes on a serialized Palimpsest world (RFC-0006).

The planner supplies associations, not scores: recover sections from lane
pairs, roof form from triangles, and root habitats from the pre-road rasters.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations
import math

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon, shape

from ..ir.geometry import (chain_scale, effective_geometry, heightfield_grid, mesh_world_vertices,
                           node_footprint, node_z_range)
from ..ir.io import load_attachment
from ..pcg.causal_types import BiomeGrid, LotParcel
from ..pcg.spline_road import catmull_rom_chain
from ..utils import quat_to_matrix
from .causal import measure_relief
from .water import measure_water


# Minimum relief, minimum curved length fraction, median H/W interval.
_LIMITS = {"town": (20, .60, .625, 1.), "village": (35, .85, .25, .50),
           "campus": (18, .40, 1/2.2, 1/1.2)}


def _hydrology(world, wd, hydro, graph):
    spec = hydro["grid"]
    grid = BiomeGrid(spec["origin"], spec["dx"],
                     **{k: load_attachment(wd, spec["layers"][k]) for k in BiomeGrid.layers})
    terrain = next(n for n in world.nodes if n.geometry and n.geometry.kind == "heightfield")
    z, xmin, ymin, dx, dy = heightfield_grid(world, terrain, wd)
    if z.shape != grid.elevation.shape or not np.allclose(
            (xmin, ymin, dx, dy), (*grid.origin, grid.dx, grid.dx)):
        raise ValueError("biome maps and finished DTM use different lattices")
    if not np.allclose(np.hypot(*np.gradient(grid.elevation, dx)), grid.slope, atol=1e-5):
        raise ValueError("slope map inconsistent with pre-construction terrain")
    log_area = np.log(grid.catchment)
    moisture = np.clip(np.exp(-grid.water_dist/45) + .35*log_area/log_area.max(), 0, 1)
    if not np.allclose(moisture, grid.moisture, atol=1e-6):
        raise ValueError("moisture map inconsistent with water distance and catchment")
    wet = shape(hydro["water"])
    main = LineString(hydro["main"])
    links = [LineString(p) for p in hydro["tributaries"]]
    lakes = [Polygon(p) for p in hydro["lakes"]]
    (west, _), (east, _) = grid.bounds
    through = (main.coords[0][0] == west and main.coords[-1][0] == east
               and wet.geom_type == "Polygon" and wet.is_valid
               and all(main.intersects(g) for g in links+lakes)
               and all(wet.covers(g) for g in [main, *links])
               and all(lake.difference(wet).area < 1e-5 for lake in lakes))
    skin = shapely.union_all([node_footprint(world, n) for n in world.nodes if "water" in n.tags])
    width = hydro["width_m"]
    rails = Counter()
    for n in world.nodes:
        if "bridge_rail" in n.tags:
            vertices, _ = mesh_world_vertices(world, n, wd)
            top, base = np.split(vertices, 2)
            if np.allclose(top[:, 2] - base[:, 2], .95, atol=2e-5):
                rails[n.semantic.attributes["edge_id"]] += 1
    spans = Counter(s["edge_id"] for s in graph["bridges"])
    metrics = measure_water(world, wd)
    metrics.update(through=through, tributaries=len(links), lakes=len(lakes),
                   shoreline_error_m2=skin.symmetric_difference(wet).area,
                   sinuosity=main.length/math.dist(main.coords[0][:2], main.coords[-1][:2]),
                   wavelength_widths=hydro["wavelength_m"]/width,
                   floodplain_widths=hydro["floodplain_m"]/width,
                   bridges=len(graph["bridges"]), rails_match=rails == spans + spans,
                   elevation_range_m=float(np.ptp(grid.elevation)), dtm_range_m=float(np.ptp(z)))
    return grid, metrics


def _trunk_depression(vertices, section):
    """Scan even *unmarked* trunks. Humps raise every sample on a section;
    neither a wheel-track bowl nor a negative centre residual is permitted.
    """
    top = vertices[:len(vertices)//11*9].reshape(-1, 9, 3)
    z = top[:, :, 2]
    tracks = .52*z[:, [0, 8]] + .48*z[:, 4:5] - z[:, [2, 6]]

    def arc(path):
        return np.r_[0., np.linalg.norm(np.diff(path[:, :2], axis=0), axis=1).cumsum()]

    center = np.interp(arc(top[:, 4]), arc(section), section[:, 2]) - z[:, 4]
    return float(max(tracks.max(), center.max()))


def _network(world, wd, graph, hydro, grid, nodes):
    lanes = {l.id: np.asarray(l.centerline) for l in world.road_network().lanes}
    positions = graph["nodes"]
    adj = {k: set() for k in positions}
    rays = defaultdict(list)
    paths, dry, sections = [], [], {}
    sources, grades = Counter(), Counter()
    depressions = []
    curved = 0.
    for e in graph["edges"]:
        key, u, v = e["edge_id"], e["u"], e["v"]
        path = catmull_rom_chain(e["control_pts"])
        if (key in sections or u == v or v in adj[u] or
                not np.allclose(path[[0, -1]], [positions[u], positions[v]], atol=1e-7, rtol=0)):
            raise ValueError(f"{key}: duplicate edge or unsnapped junction")
        path[0], path[-1] = positions[u], positions[v]
        adj[u].add(v)
        adj[v].add(u)
        for node, pts in ((u, path), (v, path[::-1])):
            rays[node].append([math.atan2(dy, dx) for dx, dy in pts[[1, -1]] - pts[0]])
        line = LineString(path)
        paths.append(line)
        chord = LineString(path[[0, -1]])
        if shapely.distance(shapely.points(path), chord).max() >= .5:
            curved += line.length
        if not e["is_bridge"]:
            dry.append(line)
        sources[e["source"]] += line.length
        fwd, bwd = lanes[key+"_fwd"], lanes[key+"_bwd"][::-1]
        section = (fwd + bwd)/2
        if (e["road_class"] not in nodes["road_"+key].tags or
                shapely.distance(shapely.points(section[:, :2]), line).max() > .001):
            raise ValueError(f"{key}: graph and swept road disagree")
        sections[key] = LineString(section[:, :2])
        if e["road_class"] in ("arterial", "boulevard"):
            verts, _ = mesh_world_vertices(world, nodes["road_"+key], wd)
            depressions.append(_trunk_depression(verts, section))
        for lane in (fwd, bwd):
            delta = np.diff(lane, axis=0)
            grade = abs(delta[:, 2])/np.linalg.norm(delta[:, :2], axis=1)
            cls = e["road_class"]
            grades[cls] = max(grades[cls], float(grade.max()))

    seen, todo = set(), [next(iter(positions))]
    while todo:
        p = todo.pop()
        seen.add(p)
        todo.extend(adj[p]-seen)
    min_angle = min((abs(math.degrees(math.remainder(x-y, math.tau)))
                     for fan in rays.values() for a, b in combinations(fan, 2)
                     for x, y in zip(a, b)), default=0.)
    center = np.mean(grid.bounds, axis=0)
    river = shape(hydro["water"])
    bank_dist = min(line.distance(river) for line in dry)
    lakes = [min(line.distance(Polygon(p)) for line in dry) for p in hydro["lakes"]]
    core = graph["core"]
    gateways = {tuple(p) for p in graph["gateways"]}
    # MultiLineString.is_simple permits touching at mutual endpoints only.
    network = dict(junctions=len(positions), edges=len(paths), blocks=len(graph["blocks"]),
                   connected=len(seen) == len(adj), min_degree=min(map(len, adj.values())),
                   planar=shapely.MultiLineString(paths).is_simple,
                   min_length_m=min(p.length for p in paths), min_angle_deg=min_angle,
                   road_m=sources.total(), curved_fraction=curved/sources.total(),
                   length_by_source_m=dict(sources), max_grade_by_class=dict(grades),
                   max_trunk_depression_m=max(depressions),
                   core_xy=list(core), core_offset_m=math.dist(center, core),
                   core_on_graph=core in positions.values(),
                   gateways=sum(tuple(p) in gateways for p in positions.values()),
                   bank_distance_m=bank_dist, lake_distances_m=lakes)
    return sections, network


def _yaw(world, node):
    x, y, _ = quat_to_matrix(world.world_pose(node)[1])[:, 0]
    return math.atan2(y, x)


def _roof(world, wd, roof, eaves):
    if roof.geometry.kind == "mesh":
        verts, faces = mesh_world_vertices(world, roof, wd)
        tri = verts[faces]
        n = np.cross(tri[:, 1]-tri[:, 0], tri[:, 2]-tri[:, 0])
        # Two pitched planes for a gable, four for a hip; exclude end walls.
        slopes = n[(n[:, 2] > .001) & (np.linalg.norm(n[:, :2], axis=1) > .001)]
        # Cluster by normal, not rounded bins: OBJ quantisation can put two
        # triangles of one plane just either side of a decimal boundary.
        directions = []
        for vec in slopes[:, :2]/slopes[:, 2:]:
            if all(math.dist(vec, d) > 1e-4 for d in directions):
                directions.append(vec)
        if len(directions) in (2, 4) and abs(verts[:, 2].min()-eaves) < .001:
            return ("gable" if len(directions) == 2 else "hip"), float(verts[:, 2].max())
    elif "parapet" in roof.tags:
        return "stepped", float(node_z_range(world, roof)[1])
    raise ValueError(f"{roof.id}: missing roof planes or parapet")


def _architecture(world, wd, site, sections, nodes, colors):
    bodies = {n.id for n in world.nodes if "building_body" in n.tags}
    courts = {n.semantic.attributes["lot_id"]: n for n in world.nodes
              if {"farmyard", "forecourt"}.intersection(n.tags)}
    front_piers = {}
    for n in world.nodes:
        if "facade_pier" in n.tags:
            front_piers.setdefault(n.semantic.attributes["building_id"], []).append(n)
    lots = [LotParcel.model_validate(v) for v in site["lots"]]
    if not lots or len(bodies) != len(lots) or bodies != {p.building_id for p in lots}:
        raise ValueError("principal volumes and parcels must be one-to-one")
    blocks = {k: Polygon(v) for k, v in site["graph"]["blocks"].items()}
    angles, heights, enclosure, widths, burial = [], [], [], [], []
    roofs, paints, tiles, built = Counter(), set(), set(), set()
    parcels = []
    for p in lots:
        body = nodes[p.building_id]
        roof = nodes[body.semantic.attributes["roof_id"]]
        lot = Polygon(p.polygon)
        wall = node_footprint(world, body)
        if not blocks[p.block_id].covers(lot) or not lot.covers(wall):
            raise ValueError(f"{p.lot_id}: off parcel or wrong block")
        built.add(p.block_id)
        parcels.append(lot)
        paints.add(colors[body.material])
        tiles.add(colors[roof.material])
        # Project the lot's front midpoint onto the actual paired lanes. Width
        # is twice the center-to-facade normal distance including both setbacks.
        widths.append(math.dist(*p.polygon[:2]))
        line = sections[p.edge_id]
        station = line.project(Point(np.mean(p.polygon[:2], axis=0)))
        a = line.interpolate(max(0, station-.8))
        b = line.interpolate(station+.8)
        theta = math.atan2(b.y-a.y, b.x-a.x)
        angles.append(abs(math.degrees(math.remainder(_yaw(world, body)-theta, math.pi))))
        # The recessed backing mass is behind the actual street elevation.
        if body.id in front_piers:
            wall = shapely.union_all([node_footprint(world, n) for n in front_piers[body.id]]).convex_hull
        street_width = 2 * line.interpolate(station).distance(wall)
        base, eaves = node_z_range(world, body)
        grade = node_z_range(world, courts[p.lot_id])[1]
        form, peak = _roof(world, wd, roof, eaves)
        if (form != p.roof or peak <= eaves or street_width <= 0
                or abs(street_width-p.street_width_m) > .10):
            raise ValueError(f"{p.lot_id}: inconsistent roof or street section")
        roofs[form] += 1
        heights.append(peak-grade)
        enclosure.append((peak-grade)/street_width)
        burial.append(grade-base)
    plazas = [min(n.geometry.size[:2]) for n in world.nodes if "plaza" in n.tags]
    return dict(buildings=len(bodies), built_blocks=len(built), mean_per_block=len(bodies)/len(built),
                independent=shapely.MultiPolygon(parcels).is_valid,
                frontage_range_m=[min(widths), max(widths)], foundation_min_m=float(min(burial)),
                median_frontage_error_deg=float(np.median(angles)),
                height_std_m=float(np.std(heights)), median_hw=float(np.median(enclosure)),
                roof_counts=dict(roofs), wall_colors=len(paints), roof_colors=len(tiles),
                plaza_short_sides_m=plazas)

def _ecology(world, wd, grid):
    roots = defaultdict(list)
    total = 0
    for n in world.nodes:
        if "vegetation" not in n.tags:
            continue
        total += 1
        if "ecology" not in n.tags:
            continue  # Street and plaza plantings are not natural recruits.
        biomes = set(n.tags).intersection(("riparian", "broadleaf", "conifer"))
        # Rocks and M13 ground-cover recruits may carry the generic ecology
        # tag without belonging to one of the three statistical tree habitats.
        # They still count toward total vegetation, while habitat tests use
        # only authored biome roots.
        if len(biomes) != 1:
            continue
        biome = next(iter(biomes))
        if n.geometry.kind == "asset":
            # Catalog-mode vegetation keeps the deterministic M6 root in the
            # semantic attributes while replacing the proxy mesh with a real
            # AssetGeom. The fallback box is sufficient for engines, but the
            # ecological QA should validate the authored root directly.
            root = np.asarray(n.semantic.attributes["xy"], dtype=float)
        else:
            verts, _ = mesh_world_vertices(world, n, wd)
            root = verts[verts[:, 2].argmin(), :2]
        if math.dist(root, n.semantic.attributes["xy"]) > .001:
            raise ValueError(f"{n.id}: misplaced root")
        roots[biome].append(root)

    stats, populations = {}, {}
    for kind in ("riparian", "broadleaf", "conifer"):
        if not roots[kind]:
            raise ValueError(f"missing {kind} habitat")
        xy = np.asarray(roots[kind])
        z, slope, distance, wet = (grid.sample(k, *xy.T) for k in BiomeGrid.layers[:4])
        stats[kind] = dict(count=len(xy), mean_distance_m=float(distance.mean()),
                           max_distance_m=float(distance.max()), mean_z_m=float(z.mean()),
                           mean_slope=float(slope.mean()), mean_moisture=float(wet.mean()))
        populations[kind] = z, slope, distance

    def separation(high, low):
        # Difference in means expressed in standard errors. Population moments
        # describe the actual world; this is not an IID biological experiment.
        se = math.sqrt(high.var()/len(high) + low.var()/len(low))
        return float((high.mean()-low.mean()) / max(se, 1e-9))

    pz, ps, pd = populations["conifer"]
    bz, bs, bd = populations["broadleaf"]
    rd = populations["riparian"][2]
    return dict(vegetation=total, natural=sum(map(len, roots.values())), habitats=stats,
                shore_distance_se=min(separation(pd, rd), separation(bd, rd)),
                conifer_z_se=separation(pz, bz), conifer_slope_se=separation(ps, bs))


def _parking(world, colors):
    pads = {n.id: n for n in world.nodes if "parking" in n.tags}
    slots, paints, sizes, yaw = set(), set(), set(), []
    for n in world.nodes:
        if "parked" not in n.tags:
            continue
        a = n.semantic.attributes
        pad = pads[a["parking_id"]]
        slot = pad.id, a["slot"]
        if (slot in slots or not 0 <= a["slot"] < pad.semantic.attributes["slots"]
                or not node_footprint(world, pad).covers(node_footprint(world, n))):
            raise ValueError(f"{n.id}: parking footprint or bay conflict")
        slots.add(slot)
        sizes.add(tuple(np.asarray(effective_geometry(world, n).size) * chain_scale(world, n)))
        paints.add(colors[n.material])
        angle = _yaw(world, n) - _yaw(world, pad) - math.pi/2
        yaw.append(abs(math.degrees(math.remainder(angle, math.tau))))
    capacity = sum(n.semantic.attributes["slots"] for n in pads.values())
    return dict(parked=len(slots), capacity=capacity, occupancy=len(slots)/max(capacity, 1),
                max_yaw_deg=max(yaw, default=0.), sizes=len(sizes), paints=len(paints))


def _relief(world, wd, nodes):
    features = measure_relief(world, wd)
    observed = Counter()
    for n in world.nodes:
        if "traversability_hazard" in n.tags:
            a = n.semantic.attributes
            kind = "speed_hump" if a["kind"] == "speed_bump" else a["kind"]
            key = a["edge_id"]
            observed[key, kind] += 1
            if not node_footprint(world, nodes["road_"+key]).covers(Point(n.transform.t[:2])):
                raise ValueError(f"{key}: misplaced surface hazard")
    if observed != Counter((k, v["kind"]) for k, v in features.items()):
        raise ValueError("surface modifiers and physical hazard anchors disagree")
    defects = [f for f in features.values() if f["kind"] in ("washboard", "pothole")]
    defects_on_trunks = sum(f["road_class"] not in ("street", "narrow_lane") for f in defects)
    return dict(features=features, trunk_defects=defects_on_trunks,
                potholes=sum(f["kind"] == "pothole" for f in defects),
                washboards=sum(f["kind"] == "washboard" for f in defects))


def measure_palimpsest(world, world_dir) -> dict:
    """Re-read M6 road, water, parcel and biome evidence, with JSON-native values."""
    site = world.extensions["palimpsest"]
    graph, hydro = site["graph"], site["hydrology"]
    nodes = {n.id: n for n in world.nodes}
    colors = {m.id: tuple(m.base_color) for m in world.materials}
    grid, water = _hydrology(world, world_dir, hydro, graph)
    sections, network = _network(world, world_dir, graph, hydro, grid, nodes)
    return dict(theme=site["theme"], water=water, network=network,
                architecture=_architecture(world, world_dir, site, sections, nodes, colors),
                ecology=_ecology(world, world_dir, grid), parking=_parking(world, colors),
                relief=_relief(world, world_dir, nodes))


def check_palimpsest(metrics: dict) -> dict[str, bool]:
    """Per-gate decisions; external preview/physics artifacts use causal.measure_meshes."""
    theme = metrics["theme"]
    relief, fraction, low, high = _LIMITS[theme]
    w, r, a = metrics["water"], metrics["network"], metrics["architecture"]
    e, p, d = metrics["ecology"], metrics["parking"], metrics["relief"]
    features = d["features"].values()
    grades = {"narrow_lane": .095, "street": .07, "arterial": .08, "boulevard": .05}
    return {
        "channel": (w["through"] and 1 <= w["tributaries"] <= 3 and w["dry_samples"] == 0
                    and w["shoreline_error_m2"] < .10 and 1.15 <= w["sinuosity"] <= 1.45
                    and 10 <= w["wavelength_widths"] <= 14 and 3 <= w["floodplain_widths"] <= 6),
        "terrain": min(w["elevation_range_m"], w["dtm_range_m"]) >= relief,
        "waterfront": (0 < r["bank_distance_m"] <= 25 and
                       all(12 <= dist <= 20 for dist in r["lake_distances_m"])),
        "bridge": (w["spans_match"] and w["rails_match"] and w["min_clearance_m"] >= 1.5),
        "topology": (r["connected"] and r["min_degree"] >= 2 and r["planar"]
                     and r["min_length_m"] >= 38 and r["min_angle_deg"] >= 42
                     and r["blocks"] == r["edges"] - r["junctions"] + 1),
        "alignment": (r["curved_fraction"] >= fraction and r["core_offset_m"] > 1
                      and r["core_on_graph"] and 3 <= r["gateways"] <= 5),
        "grade": all(v <= grades[k]+1e-8 for k, v in r["max_grade_by_class"].items()),
        "subdivision": (a["independent"] and (theme == "village" or a["mean_per_block"] >= 3)
                        and a["foundation_min_m"] >= 2.2 and a["median_frontage_error_deg"] < 4
                        and (theme == "campus" or (a["frontage_range_m"][0] >= 10-1e-7
                             and a["frontage_range_m"][1] <= 22+1e-7))),
        "massing": (a["height_std_m"] > 1.5 and "stepped" in a["roof_counts"]
                    and bool({"gable", "hip"}.intersection(a["roof_counts"]))
                    and a["wall_colors"] >= 2 and a["roof_colors"] >= 2),
        "human_scale": (low <= a["median_hw"] <= high and bool(a["plaza_short_sides_m"])
                        and all(18 <= s <= 45 for s in a["plaza_short_sides_m"])),
        "relief": (r["max_trunk_depression_m"] < .001 and not d["trunk_defects"]
                   and d["potholes"] >= 6 and d["washboards"] >= 2
                   and all(.08 <= f["depth_m"] <= .12 for f in features if f["kind"] == "pothole")
                   and all(f["peak_to_peak_m"] >= .05 and f["reversals"] >= 5
                           and f["max_step_m"] <= .14 for f in features if f["kind"] == "washboard")),
        "forest": (e["vegetation"] >= 450 and e["natural"] >= 450
                   and e["habitats"]["riparian"]["max_distance_m"] <= 18
                   and min(e["shore_distance_se"], e["conifer_z_se"], e["conifer_slope_se"]) > 3),
        "parking": (p["sizes"] >= 3 and p["paints"] >= 6 and p["max_yaw_deg"] <= 3.5
                    and .60 <= p["occupancy"] <= .80),
    }
