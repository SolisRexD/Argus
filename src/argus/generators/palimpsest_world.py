"""Assemble a hydrology-first settlement from the shared PCG kernels."""
from __future__ import annotations

from ..ir.core import WorldSpec
from ..ir.extensions import RoadObject
from ..pcg.ecology_streetscape import populate_ecology
from ..pcg.hydrology import add_water, build_hydrology
from ..pcg.parcel_architecture import build_architecture
from ..pcg.road_assembly import sweep_network
from ..pcg.tensor_road import build_tensor_graph


DEFAULTS = dict(theme="town", extent_m=800, river_width_m=18, relief_m=36,
                tributaries=1, lake=False, georef="nwpu_changan",
                max_grade=.095, max_banking_deg=3.5, terrain_margin=0.,
                shoulder_m=16., carve_m=.30)


def generate(config: dict, seed: int, world_id: str = "palimpsest_world") -> tuple[WorldSpec, dict, dict]:
    cfg = {**DEFAULTS, **config}
    if cfg.get("m12a"):
        if cfg.get("asset_mode") != "catalog":
            raise ValueError("M12-A requires catalog assets")
        cfg["m11"] = True
    if cfg.get("m11"):
        cfg["m10"] = True
    field = build_hydrology(cfg, seed)
    graph = build_tensor_graph(field, cfg, seed)
    scene = sweep_network(graph.nodes, graph.edges, field, cfg, bounds=field.grid.bounds,
                          refine_relief=True, bridges=graph.bridges)
    add_water(scene, field)
    lots = build_architecture(scene, field, graph, cfg, seed)
    populate_ecology(scene, field, graph, lots, cfg, seed)
    scene.obstacle_refs.extend(RoadObject(node_ref=n.id) for n in scene.nodes
                               if n.semantic.cls == "obstacle")
    world, attachments, provenance = scene.finish(
        cfg, seed, world_id, generator="argus.palimpsest_world", name=f"{cfg['theme']}_{seed}")
    world.materials.extend(scene.extra_materials.values())
    world.extensions["palimpsest"] = {
        "theme": cfg["theme"], "hydrology": field.publish(attachments),
        "graph": graph.publish(), "lots": [lot.model_dump(mode="json") for lot in lots],
    }
    if bool(cfg.get("m10", cfg.get("m10_3a", False))):
        world.extensions["m10"] = {
            "schema_version": "m10_foundation/1.0",
            "terrain": {"splat_channels": ["meadow_grass", "forest_floor",
                                              "wet_bank_pebble", "steep_rock"],
                         "erosion": "stream_power_plus_thermal"},
            "road": {"junction_returns": "circular_fillet", "bridge_structure": True},
            "grounding": {"contract": "pivot_at_bottom", "max_positive_error_m": 0.06},
        }
    if bool(cfg.get("m11", False)):
        world.extensions["m11"] = {
            "schema_version": "m11_facade_vehicle_decal/1.0",
            "profile": "structured_facade_catalog",
            "contracts": ["facade_openings", "photoreal_vehicles", "deferred_decals",
                          "junction_gapless", "vegetation_building_clearance"],
            "facade_grammar": "cga_v1",
            "openings": {"window_recess_m": .17, "door_recess_m": .18, "plinth_height_m": .72,
                         "eaves_overhang_m": 0.36},
            "sockets": {"kind": "attach", "support": "wall_attachment"},
        }
    if cfg.get("asset_mode", "proxy") == "catalog":
        from ..pcg.palimpsest_assets import attach_catalog_to_world
        attach_catalog_to_world(world, scene, cfg)
        world.extensions["palimpsest"]["asset_mode"] = "catalog"
        provenance["catalog_assets"] = {
            "asset_mode": "catalog",
            "asset_geom_count": int(getattr(scene, "_m7_catalog_geom_count", 0)),
            "asset_ref_count": len(getattr(scene, "_m7_catalog_refs", {})),
            "asset_category_counts": dict(getattr(scene, "_m9_catalog_category_counts", {})),
            "asset_ids": list(getattr(scene, "_m9_catalog_asset_ids", [])),
            "license_policy": "license_tier==cc0",
        }
    if cfg.get("m13"):
        from ..qa.statistics import m13_world_statistics
        world.extensions["m13"] = {
            "schema_version": "m13_stochastic_materials/1.0",
            "material_seed": cfg.get("material_seed"),
            "weather_preset": cfg.get("weather_preset", "daylight_dry"),
            "m13_lumen": bool(cfg.get("m13_lumen", True)),
            "capture_normal": bool(cfg.get("capture_normal", True)),
            "statistics": m13_world_statistics(world),
            "sampling_contract": ["dirichlet_multinomial", "zipf", "beta", "lognormal"],
        }
    if cfg.get("m12a"):
        glass = next(m for m in world.materials if m.id == "window_glass")
        glass.base_color = (.012, .016, .021)
        glass.roughness, glass.metallic = .06, .12
        world.environment.sun_elevation_deg = 30.
        world.extensions["m12a"] = {
            "schema_version": "m12a/1.0", "landform": cfg.get("landform", "river_valley"),
            "glass_specular": .8, "normal_space": "world_enu",
            "min_facade_clearance_m": 4.,
        }
    return world, attachments, provenance
