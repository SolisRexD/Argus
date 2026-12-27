"""Optional M7 ArtLibrary elevation for palimpsest scenes.

The default M6 path never imports this module.  Catalog mode replaces the
procedural vegetation and municipal meshes with real CC0 AssetGeom nodes while
keeping a Binder-created fallback box on every AssetRef for non-UE consumers.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

from ..catalog.binder import Binder, SemanticSlot
from ..ir.core import AssetGeom, AssetRef


VEGETATION = {
    "conifer": ("polyhaven_fir_sapling", "polyhaven_fir_sapling_medium", "polyhaven_pine_sapling_small"),
    # Dense shrub crowns dominate the broadleaf/riparian mix.  The sparse
    # tree_small_02 asset remains a minority fallback for height variation.
    "broadleaf": ("polyhaven_shrub_01", "polyhaven_shrub_02", "polyhaven_shrub_03",
                  "polyhaven_shrub_04", "polyhaven_tree_small_02"),
    "riparian": ("polyhaven_shrub_01", "polyhaven_shrub_02", "polyhaven_shrub_03",
                 "polyhaven_shrub_04", "polyhaven_tree_small_02"),
    "shrub": ("polyhaven_shrub_01", "polyhaven_shrub_02", "polyhaven_shrub_03", "polyhaven_shrub_04"),
    "grass": ("polyhaven_grass_medium_01", "polyhaven_grass_bermuda_01"),
    "rock": ("polyhaven_boulder_01", "polyhaven_namaqualand_boulder_06", "polyhaven_rock_07"),
    "scree": ("polyhaven_rock_07", "polyhaven_boulder_01"),
    "pebble": ("polyhaven_rock_07",),
    "stump": ("polyhaven_tree_stump_01", "polyhaven_tree_stump_02"),
}
MUNICIPAL = {
    "street_lamp": ("polyhaven_street_lamp_01", "polyhaven_street_lamp_02"),
    "barrier": ("polyhaven_concrete_road_barrier", "polyhaven_concrete_road_barrier_02"),
    "hydrant": ("polyhaven_fire_hydrant",),
    "bench": ("polyhaven_wooden_picnic_table",),
    "table": ("polyhaven_outdoor_table_chair_set_01",),
    "barrel": ("polyhaven_barrel_02",),
}
PBR = {
    "asphalt": "polyhaven_asphalt_01",
    "concrete": "polyhaven_brushed_concrete_03",
    "building": "polyhaven_brick_wall_001",
    "grass": "polyhaven_leafy_grass",
    "wall_lime": "polyhaven_blue_plaster_weathered",
    "wall_ochre": "polyhaven_brick_wall_001",
    "wall_sand": "polyhaven_painted_plaster_wall",
    "wall_clay": "polyhaven_clay_plaster",
    "wall_ash": "polyhaven_brick_wall_003",
    "wall_chalk": "polyhaven_white_plaster_02",
    "roof_brick": "polyhaven_brick_floor_003",
    "roof_slate": "polyhaven_brick_floor_04",
    "roof_terracotta": "polyhaven_brick_floor_02",
    "roof_pewter": "polyhaven_brushed_concrete_03",
    "roof_flat": "polyhaven_brushed_concrete_03",
    "yard_stone": "polyhaven_brick_pavement",
    "plaza_stone": "polyhaven_brick_pavement_02",
}
HDRI = "polyhaven_autumn_road"


def load_catalog(path: str | Path = "catalog/catalog.json") -> dict:
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"catalog mode requires a real catalog: {p}")
    return json.loads(p.read_text("utf-8"))


def _entries(catalog: dict) -> dict[str, dict]:
    out = {a["asset_id"]: a for a in catalog.get("assets", [])}
    return out


def _bind_specific(catalog: dict, aid: str, rng: random.Random) -> tuple[object, AssetRef]:
    """Resolve one named asset through Binder's license gate."""
    entries = _entries(catalog)
    a = entries.get(aid)
    if a is None:
        raise ValueError(f"catalog asset_id does not exist: {aid}")
    if a.get("license_tier") != "cc0":
        raise ValueError(f"catalog asset is not CC0: {aid} ({a.get('license_tier')})")
    # A one-entry Binder keeps the explicit asset choice deterministic while
    # still exercising the same strict license and fallback construction path.
    binder = Binder({"assets": [a]}, profile="dev", overrides={"min_confidence": "low"})
    slot = SemanticSlot(slot_id=f"m7_{aid}", semantic_class=a.get("semantic_class", "prop"),
                        open_vocab=list(a.get("open_vocab", [])), size_range_m={})
    binding, ref = binder.bind_ref(slot, rng)
    if binding.kind != "asset" or ref.asset_id != aid:
        raise ValueError(f"Binder failed to bind requested CC0 asset: {aid}")
    return binding, ref


def _pick(catalog: dict, choices: tuple[str, ...], rng: random.Random) -> tuple[object, AssetRef]:
    entries = _entries(catalog)
    valid = [aid for aid in choices if aid in entries and entries[aid].get("license_tier") == "cc0"]
    if not valid:
        raise ValueError(f"none of the requested CC0 assets exist: {choices}")
    return _bind_specific(catalog, valid[rng.randrange(len(valid))], rng)


def _node_asset_choices(node) -> tuple[str, ...] | None:
    tags = set(node.tags)
    if "vegetation" in tags:
        for key in ("conifer", "riparian", "broadleaf", "shrub", "scree", "pebble", "rock"):
            if key in tags:
                return VEGETATION[key]
        return VEGETATION["grass"]
    for key, choices in MUNICIPAL.items():
        if key in tags or (key == "barrier" and node.semantic and node.semantic.cls == "barrier"):
            return choices
    return None


def upgrade_ecology_assets(scene, cfg: dict, seed: int) -> dict:
    """Replace eligible M6 scene nodes and return catalog metadata.

    This function mutates only the in-memory RoadScene.  The generator attaches
    returned refs/materials to WorldSpec after `scene.finish()` so proxy mode is
    byte-for-byte untouched.
    """
    if cfg.get("asset_mode", "proxy") != "catalog":
        return {"refs": {}, "asset_geom_count": 0, "hdri_asset_id": None}
    catalog = load_catalog(cfg.get("catalog_path", "catalog/catalog.json"))
    rng = random.Random(seed ^ 0xA57A11)
    refs: dict[str, AssetRef] = {}
    converted = 0
    for node in scene.nodes:
        choices = _node_asset_choices(node)
        if not choices:
            continue
        _, ref = _pick(catalog, choices, rng)
        refs[ref.asset_id] = ref
        old = node.geometry
        # Keep each node's physical footprint by applying a uniform scale to
        # the source asset's largest dimension.
        dims = ref.dimensions_m or (1.0, 1.0, 1.0)
        target_h = None
        target_dims = None
        if node.semantic and node.semantic.attributes:
            target_h = node.semantic.attributes.get("height_m")
        if old is not None and getattr(old, "kind", None) == "primitive":
            # Preserve the exact M6 proxy footprint for municipal objects. A
            # uniform Binder scale would make narrow lamp poles too wide.
            target = tuple(float(v) for v in getattr(old, "size", dims))
            target_dims = target
            node.transform.s = tuple(target[i] / max(float(dims[i]), 1e-6) for i in range(3))
            target_h = target[2]
        elif old is not None and getattr(old, "kind", None) == "mesh" and old.bounds_min and old.bounds_max:
            target = tuple(float(old.bounds_max[i] - old.bounds_min[i]) for i in range(3))
            target_dims = target
            node.transform.s = tuple(target[i] / max(float(dims[i]), 1e-6) for i in range(3))
            target_h = target[2]
        else:
            scale = float(target_h or max(dims)) / max(max(dims), 1e-6)
            node.transform.s = (scale, scale, scale)
        # Vegetation is always uniformly scaled.  Independent XYZ scaling
        # turns the source crown into an implausibly thin pole and violates
        # the ArtLibrary asset's authored proportions.
        if "vegetation" in set(node.tags):
            # Keep the authored M6 clearance footprint while using one scalar
            # on every axis.  Shrub assets provide fuller crowns without the
            # non-uniform XYZ stretch that made tree_small_02 look like a pole.
            uniform_target = float(max(target_dims[:2]) if target_dims else (target_h or max(dims)))
            uniform = uniform_target / max(max(dims), 1e-6)
            node.transform.s = (uniform, uniform, uniform)
        if getattr(old, "kind", None) == "mesh" and old.bounds_min and old.bounds_max:
            lo, hi = old.bounds_min, old.bounds_max
            node.transform.t = ((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2,
                                lo[2] + float(target_h or (hi[2] - lo[2])) / 2)
        node.geometry = AssetGeom(asset_id=ref.asset_id)
        converted += 1

    # Store only transient metadata on RoadScene.  No schema changes are needed
    # for proxy worlds and the generator copies these values into WorldSpec.
    scene._m7_catalog_refs = refs
    scene._m7_catalog_geom_count = converted
    scene._m7_catalog_hdri = _bind_specific(catalog, HDRI, rng)[1]
    scene._m7_catalog_pbr = {mid: _bind_specific(catalog, aid, rng)[1]
                             for mid, aid in PBR.items()}
    refs[scene._m7_catalog_hdri.asset_id] = scene._m7_catalog_hdri
    refs.update({r.asset_id: r for r in scene._m7_catalog_pbr.values()})
    return {"refs": refs, "asset_geom_count": converted, "hdri_asset_id": HDRI,
            "pbr_asset_ids": dict(PBR)}


def attach_catalog_to_world(world, scene, cfg: dict) -> None:
    """Attach M7 refs/materials to a finished WorldSpec in catalog mode."""
    if cfg.get("asset_mode", "proxy") != "catalog":
        return
    refs = getattr(scene, "_m7_catalog_refs", {})
    world.assets.extend(refs.values())
    pbr = getattr(scene, "_m7_catalog_pbr", {})
    for mat in world.materials:
        if mat.id in pbr:
            mat.pbr_asset_id = pbr[mat.id].asset_id
            mat.uv_scale_m = (4.0, 4.0)
    if world.environment is not None:
        world.environment.hdri_asset_id = getattr(scene, "_m7_catalog_hdri", None).asset_id

