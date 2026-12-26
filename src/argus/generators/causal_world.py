"""Compose terrain, site plan, hybrid streets, compounds and vignettes into one IR."""
from __future__ import annotations

import math

from shapely import get_parts
from shapely.geometry import Polygon
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

from ..ir.core import WorldSpec
from ..ir.extensions import RoadObject
from ..ir.geometry import lane_polygon, node_footprint
from ..pcg.causal_types import DistrictParcel, HybridGraph, SitePlan, SiteProfile, ZoneType
from ..pcg.hybrid_road import build_hybrid_graph
from ..pcg.road_assembly import sweep_network
from ..pcg.seeds import SeedTree
from ..pcg.site_grammar import GrammarConfig, generate_site_grammar
from ..pcg.site_planner import plan_site
from ..pcg.spline_road import RoadEdgeSpec, SurfaceModifier, TerrainFeature, TopographyField
from ..pcg.vignettes import VignetteConfig, generate_vignettes


DEFAULTS = dict(max_grade=.08, max_banking_deg=3.5, terrain_margin=20.,
                shoulder_m=14., carve_m=.25, georef="nwpu_changan", asset_mode="proxy")

# Per-lane width, sidewalk width, speed limit (m/s). Widths also drive intersection trims.
_SECTIONS = {
    "boulevard": (3.6, 2.8, 8.33),
    "core_street": (3.0, 2.1, 6.94),
    "arterial": (3.4, 1.8, 9.72),
    "terraced_lane": (2.7, 1.3, 5.56),
    "narrow_alley": (2.25, 1.0, 4.17),
}


def _topography(profile: SiteProfile, seed: int, terrain: dict) -> TopographyField:
    """Offsets and radii are fractions of the full site extent, not global XY."""
    cx, cy = profile.center_xy
    size = profile.extent_m
    features = []
    for f in terrain.get("features", []):
        x, y = f["offset"]
        rx, ry = f["radii"]
        features.append(TerrainFeature(f["kind"], cx + size*x, cy + size*y, f["amplitude_m"],
                                       size*rx, size*ry, math.radians(f.get("yaw_deg", 0))))
    return TopographyField(seed, terrain.get("base_amp", 3.), terrain.get("wavelength_m", size*.45),
                           features, terrain.get("slope_xy", (0., 0.)))


def _specs(graph: HybridGraph, banking: float) -> list[RoadEdgeSpec]:
    entries = {n.node_id for n in graph.nodes if n.kind == "entry"}
    specs = []
    for e in graph.edges:
        width, sidewalk, speed = _SECTIONS[e.road_class]
        spec = RoadEdgeSpec(e.edge_id, e.u, e.v, e.control_points, width, speed,
                            e.road_class, banking, sidewalk)
        for kind in e.hazards:
            if kind == "speed_hump":
                # Measured from the trimmed approach, just before the entry crosswalk.
                approach = min(.28, 8. / e.length_m)
                mod = SurfaceModifier(kind, approach if e.u in entries else 1-approach, 2., .08)
            elif kind == "pothole":
                mod = SurfaceModifier(kind, .56, 2.2, -.11, lat_offset_m=-.52*width,
                                      lat_radius_m=min(.85, .34*width))
            elif kind == "washboard":
                mod = SurfaceModifier(kind, .48, 8.4, .032)
            else:
                raise ValueError(f"Unrecognised road modifier {kind}")
            spec.surface_mods.append(mod)
        specs.append(spec)
    return specs


def _perimeter_parks(plan: SitePlan, graph: HybridGraph) -> list[DistrictParcel]:
    """Preserve low basins and ridge forests even where they extend beyond the road loop."""
    parks = []
    for kind in (ZoneType.WATERFRONT, ZoneType.WILD_RIDGE):
        zone = unary_union([Polygon(z.polygon) for z in plan.zones_of(kind)])
        inside = unary_union([Polygon(p.polygon, p.road_keepout)
                              for p in graph.parcels if p.zone_type == kind])
        for poly in get_parts(zone.difference(inside)):
            if not isinstance(poly, Polygon) or poly.area < 100:
                continue
            parks.append(DistrictParcel(
                parcel_id=f"perimeter_{len(parks)}", zone_type=kind, buildable=False,
                polygon=list(orient(poly).exterior.coords)[:-1],
                road_keepout=[list(r.coords)[:-1] for r in poly.interiors],
                fronting_yaw=plan.main_axis_yaw, area_m2=poly.area,
            ))
    return parks


def generate(config: dict, seed: int, world_id: str = "causal_world") -> tuple[WorldSpec, dict, dict]:
    cfg = {**DEFAULTS, **config}
    profile = SiteProfile.model_validate({"extent_m": 700., "grid_resolution_m": 5.,
                                          **cfg.get("profile", {})})
    seeds = SeedTree(seed)
    topology = seeds.stream("topology").derive(profile.seed_namespace)
    placement = seeds.stream("placement").derive(profile.seed_namespace)
    topo = _topography(profile, topology.derive("terrain").seed, cfg.get("terrain", {}))
    plan = plan_site(topo, profile, seed=topology.derive("site").seed)
    graph = build_hybrid_graph(plan, topo, topology.derive("graph").seed,
                               split_zones=True, **cfg.get("network", {}))
    scene = sweep_network({n.node_id: n.xy for n in graph.nodes},
                          _specs(graph, cfg["max_banking_deg"]), topo, cfg,
                          bounds=(plan.bounds_min, plan.bounds_max), refine_relief=True)

    # Protect actual lane envelopes, junction turns, elevated curbs and sidewalks.
    keepout = unary_union(
        [lane_polygon(lane) for lane in scene.lanes.values()]
        + [Polygon(j.polygon) for j in scene.junctions]
        + [Polygon(n.geometry.footprint).buffer(0) for n in scene.nodes
           if n.semantic.cls in ("sidewalk", "curb_border")]
    ).buffer(.25)
    parks = _perimeter_parks(plan, graph)
    grammar = generate_site_grammar(
        graph.parcels + parks, placement.derive("grammar").seed, terrain=scene.terrain_z,
        config=GrammarConfig(**cfg.get("grammar", {})), road_keepout=keepout,
        instance_base=len(scene.nodes),
    )
    scene.nodes.extend(grammar.nodes)
    # Read-only transform view for the shared footprint helper. finish validates the complete IR.
    draft = WorldSpec.model_construct(nodes=scene.nodes)
    hardscape = unary_union([node_footprint(draft, n) for n in grammar.hardscape_nodes])
    vignettes = generate_vignettes(
        graph, grammar.anchors, seed=placement.derive("vignettes").seed, asset_mode=cfg["asset_mode"],
        config=VignetteConfig(**cfg.get("vignettes", {})), terrain=scene.terrain_z,
        road_keepout=keepout, hardscape=hardscape, instance_base=len(scene.nodes),
    )
    scene.nodes.extend(vignettes.nodes)
    scene.obstacle_refs.extend(RoadObject(node_ref=n.id) for n in vignettes.nodes
                               if n.semantic.cls == "obstacle")
    world, attachments, provenance = scene.finish(
        cfg, seed, world_id, generator="argus.causal_world", name=f"{profile.site_id}_{seed}")
    world.assets.extend(vignettes.assets)
    world.extensions.update(
        site_plan=plan.model_dump(mode="json"), hybrid_graph=graph.model_dump(mode="json"),
        perimeter_parcels=[p.model_dump(mode="json") for p in parks],
        vignette_anchors=[a.model_dump(mode="json") for a in vignettes.anchors],
    )
    provenance.update(seed_tree=seeds.to_dict(), grammar=grammar.provenance,
                      vignettes={**vignettes.provenance, **vignettes.metrics})
    return world, attachments, provenance
