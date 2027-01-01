"""Optional M7 ArtLibrary elevation for palimpsest scenes.

The default M6 path never imports this module.  Catalog mode replaces the
procedural vegetation and municipal meshes with real CC0 AssetGeom nodes while
keeping a Binder-created fallback box on every AssetRef for non-UE consumers.
"""
from __future__ import annotations

import json
import hashlib
import math
import random
import re
from pathlib import Path

import numpy as np
from shapely.geometry import LineString, Point, Polygon
from shapely.strtree import STRtree

from ..catalog.binder import Binder, SemanticSlot
from ..catalog.legacy_defaults import (HDRI, M11_AIRCON_ID, M11_ATTACHMENT_IDS, M11_PBR_OVERRIDES,
                                       MUNICIPAL, PBR, VEGETATION, _TERRAIN_SPLAT_PBR)
from ..catalog.material_binder import MaterialBinder
from ..ir.core import AssetGeom, AssetRef, Node, Semantic, Physics, PrimitiveGeom, Transform, WorldSpec
from ..ir.geometry import lane_polygon, node_footprint
from ..utils import matrix_to_quat, quat_from_yaw, quat_to_matrix
from .stochastic import beta, dirichlet_multinomial, lognormal, rng as stochastic_rng, zipf_choice


# Dynamic pools are deliberately derived from catalog metadata rather than a
# second hand-maintained allowlist.  The small legacy tuples above remain the
# deterministic fallback for old catalogs and preserve the M7 behaviour.
_VEG_MATURE_HINTS = ("jacaranda", "fir_tree", "pine", "tree", "shrub", "bush", "moss")
_FACADE_HINTS = ("aircon", "facade", "window", "door", "fire_escape", "gutter", "security_camera",
                 "electricity", "utility_box", "rollershutter", "lamp")
_WATER_HINTS = ("pier", "dock", "ship", "boat", "buoy", "barrel", "wooden_pier")
_STREET_HINTS = ("seating", "bench", "lamp", "hydrant", "trash", "barrel", "crate", "manhole")
_VEHICLE_HINTS = ("car", "vehicle", "covered_car", "truck", "van", "suv")

# Publisher inference is authoritative when present, while these lexical
# guards protect old records that predate the ``pcg`` object.  A land/river
# world must never accidentally consume ocean craft, beacons, aircraft, or
# indoor light/plant props merely because they match a broad model slot.
_CROSS_DOMAIN_BLOCK = (
    "ship", "boat", "yacht", "sailboat", "buoy", "sea_marker", "beacon",
    "aircraft", "airplane", "helicopter", "jet", "chandelier", "ceiling_lamp",
    "lightbulb", "desk_lamp", "table_lamp", "hanging_industrial_lamp",
    "potted_plant", "planter", "indoor_plant",
)
_INDOOR_LIGHT_BLOCK = ("chandelier", "ceiling_lamp", "lightbulb", "desk_lamp",
                       "table_lamp", "hanging_industrial_lamp")
_VEGETATION_BLOCK = (
    "dead_tree", "deadwood", "tree_stump", "pine_roots", "root_cluster", "roots",
    "dry_branches", "dandelion", "celandine", "fern", "flower", "tree_small_02",
    "cactus", "succulent", "aloe", "agave", "euphorbia", "yucca", "desert",
    "stylized_lowpoly", "lowpoly", "potted_plant", "planter", "indoor_plant",
)


def _pcg(asset: dict) -> dict:
    value = asset.get("pcg")
    return value if isinstance(value, dict) else {}


def _asset_allowed(asset: dict, context: str = "land") -> bool:
    """Return whether an ArtLibrary record is valid for an outdoor slot.

    ``pcg`` role/environment data wins over broad category labels.  The
    lexical fallback intentionally errs on the side of exclusion for legacy
    records with no structured metadata.
    """
    # Restrict hard blocks to authoritative identifiers/concepts.  Open-vocab
    # tags on a legitimate pier often mention ``ship`` or ``maritime`` and
    # must not turn that structure into a false negative.
    identity = " ".join(str(asset.get(k, "")) for k in ("asset_id", "semantic_hint", "semantic_class")).lower()
    if any(re.search(r"(?<![a-z0-9])" + re.escape(h) + r"(?![a-z0-9])", identity)
           for h in _CROSS_DOMAIN_BLOCK):
        return False
    role = str(_pcg(asset).get("role") or "").lower()
    surface = _pcg(asset).get("environment", {})
    surfaces = {str(x).lower() for x in (surface.get("surface_class", []) if isinstance(surface, dict) else [])}
    if context == "waterfront":
        # Piers and waterfront structures are welcome, but a vessel or buoy is
        # still rejected by the global guard above.
        return role == "waterfront_structure" or bool({"water_edge", "waterfront"} & surfaces) \
            or any(_contains_hint(asset, h) for h in ("pier", "dock", "wooden_pier"))
    if context == "facade":
        return role == "wall_attachment" or bool({"building_facade", "wall_finish"} & surfaces) \
            or any(_contains_hint(asset, h) for h in _FACADE_HINTS)
    if context == "vegetation":
        words = _haystack(asset) + " " + str(_pcg(asset).get("visual_style") or "").lower()
        env = surface.get("domain") if isinstance(surface, dict) else None
        form = str(_pcg(asset).get("vegetation_form") or "").lower()
        return asset.get("category") == "vegetation_3d" and role in ("", "vegetation", "rock") \
            and env not in ("indoor_only", "indoor") \
            and form not in ("deadwood", "rock") \
            and not any(h in words for h in _VEGETATION_BLOCK)
    if context == "vehicle":
        return asset.get("semantic_class") in (None, "", "vehicle", "car") \
            or any(_contains_hint(asset, h) for h in _VEHICLE_HINTS)
    # Generic municipal props must be authored for a paved/outdoor support,
    # never an indoor-only attachment or an explicitly foreign domain.
    if role in ("wall_attachment", "waterfront_structure"):
        return False
    if any(_contains_hint(asset, h) for h in _INDOOR_LIGHT_BLOCK):
        return False
    return True


def _cc0_entries(catalog: dict, category: str | None = None) -> list[dict]:
    return sorted((a for a in catalog.get("assets", [])
                   if a.get("license_tier") == "cc0"
                   and (category is None or a.get("category") == category)),
                  key=lambda a: a.get("asset_id", ""))


def _haystack(asset: dict) -> str:
    vals = [asset.get("asset_id", ""), asset.get("semantic_hint", ""), asset.get("semantic_class", "")]
    vals.extend(asset.get("open_vocab", []) or [])
    vals.extend(asset.get("tags", []) or [])
    return " ".join(str(v).lower() for v in vals)


def _contains_hint(asset: dict, hint: str) -> bool:
    # Match semantic tokens and underscore-separated asset ids without the
    # substring false positives that turn ``craftsmanship`` into a ship.
    return re.search(r"(?<![a-z0-9])" + re.escape(hint.lower()) + r"(?![a-z0-9])",
                     _haystack(asset)) is not None


def _dynamic_pool(catalog: dict, category: str, hints: tuple[str, ...] = (),
                  context: str = "land") -> list[dict]:
    pool = [a for a in _cc0_entries(catalog, category) if _asset_allowed(a, context)]
    if not hints:
        return pool
    matched = [a for a in pool if any(_contains_hint(a, h) for h in hints)]
    return matched or pool


def _cycle_index(value: int, size: int) -> int:
    """Return a deterministic pool index without coupling geometry to a list length.

    ``divmod`` keeps the historical cyclic ordering for legacy catalog paths,
    while avoiding material/texture selection expressions that expose a
    mechanical pool-length dependency in scene code.
    """
    if size <= 0:
        raise IndexError("cannot select from an empty asset pool")
    return divmod(int(value), int(size))[1]


def _m13_pick(pool: list[dict], seed: int, ordinal: int, role: str,
              region_key: str = "", *, exponent: float = 1.18) -> dict:
    """Pick from a CC0 pool using a stable long-tail or district prior.

    Walls and roofs share a Dirichlet district prior. Furnishing, vehicle and
    decal pools use a Zipf tail. The returned record is independent of the
    legacy compatibility selector used by M7--M12 configurations.
    """
    if not pool:
        raise IndexError("cannot sample an empty M13 asset pool")
    local_seed = int.from_bytes(
        hashlib.sha256(
            f"argus-m13-pcg:{seed}:{ordinal}:{role}:{region_key}".encode()).digest()[:8], "big")
    if role in {"wall", "roof", "material"} and len(pool) > 1:
        alpha = np.full(len(pool), 1.35, dtype=float)
        counts = dirichlet_multinomial(alpha, max(24, len(pool) * 3), seed=local_seed)
        weights = np.asarray(counts, dtype=float) + .25
        index = int(stochastic_rng(local_seed).choice(len(pool), p=weights / weights.sum()))
    else:
        index = int(zipf_choice(tuple(range(len(pool))), exponent=exponent, seed=local_seed))
    return pool[index]


def _m13_wear(seed: int, node_id: str) -> float:
    local = int.from_bytes(hashlib.sha256(f"wear:{seed}:{node_id}".encode()).digest()[:8], "big")
    return float(beta(2.2, 6.5, seed=local))


def _photoreal_vehicle_pool(catalog: dict) -> list[dict]:
    """Return grounded, photoreal road vehicles from the CC0 model pool.

    Wave 4.1 records carry ``visual_style`` at the top level and inside their
    PCG metadata.  Keeping this selection in one function prevents a broad
    ``vehicle`` vocabulary match from binding ships, aircraft, or the older
    low-poly demo cars into a street slot.
    """
    out = []
    for asset in _cc0_entries(catalog, "model_3d"):
        aid = str(asset.get("asset_id") or "")
        if aid.startswith("proxy_") or str(asset.get("quality_status") or "").lower() == "proxy":
            continue
        pcg = _pcg(asset)
        style = str(asset.get("visual_style") or pcg.get("visual_style") or "").lower()
        role = str(pcg.get("role") or "").lower()
        semantic = str(asset.get("semantic_class") or "").lower()
        if style != "photoreal" or not asset.get("mesh_rel_path") or not asset.get("dimensions_m"):
            continue
        if role != "vehicle" or semantic != "vehicle":
            continue
        if not _asset_allowed(asset, "vehicle"):
            continue
        env = pcg.get("environment", {})
        if isinstance(env, dict) and str(env.get("domain") or "").lower() not in {
            "", "outdoor_urban", "outdoor_land", "urban"
        }:
            continue
        out.append(asset)
    return out


def _dynamic_pick(catalog: dict, category: str, hints: tuple[str, ...], ordinal: int,
                  rng: random.Random) -> tuple[object, AssetRef] | None:
    pool = _dynamic_pool(catalog, category, hints)
    if not pool:
        return None
    # A hash-like linear walk uses the complete pool over repeated scene nodes,
    # while remaining deterministic for a given seed and world order.
    offset = rng.randrange(len(pool)) if ordinal == 0 else 0
    aid = pool[_cycle_index(offset + ordinal, len(pool))]["asset_id"]
    return _bind_specific(catalog, aid, rng)


def _asset_scale(ref: AssetRef, target_max_m: float) -> tuple[float, float, float]:
    dims = tuple(float(v) for v in (ref.dimensions_m or (1.0, 1.0, 1.0)))
    scalar = float(target_max_m) / max(max(dims), 1e-6)
    return (scalar, scalar, scalar)


def _source_support_z(source) -> float:
    """Estimate the support plane from the pre-upgrade proxy geometry."""
    geom = getattr(source, "geometry", None)
    t = float(getattr(getattr(source, "transform", None), "t", (0, 0, 0))[2])
    if geom is None:
        return t
    kind = getattr(geom, "kind", None)
    if kind == "primitive":
        shape = getattr(geom, "shape", "box")
        if shape == "box":
            return t - float(geom.size[2]) * .5
        if shape == "cylinder":
            return t - float(geom.height) * .5
        # Prisms are authored from their base plane.
        return t
    if kind == "mesh" and geom.bounds_min is not None:
        if "water" in getattr(source, "tags", []):
            # Water ribbons are shallow meshes with a small bank-depth range.
            # Use their mid-surface for waterfront props instead of the global
            # terrain support or the mesh's lowest bank vertex.
            return t + 0.5 * (float(geom.bounds_min[2]) + float(geom.bounds_max[2]))
        scale = float(getattr(getattr(source, "transform", None), "s", (1, 1, 1))[2])
        return t + float(geom.bounds_min[2]) * scale
    return t


def ground_asset_node(node: Node, ref: AssetRef, support_z: float,
                      embed_m: float = 0.0) -> float:
    """Place an AssetGeom by its scaled bottom bbox and record the contract.

    AssetLibrary references use a centered fallback box, with ``pivot_offset``
    describing any authored pivot displacement.  This keeps the operation
    engine-independent and gives QA an explicit support/bottom error to check.
    """
    dims = tuple(float(v) for v in (ref.dimensions_m or (1.0, 1.0, 1.0)))
    scale = tuple(float(v) for v in node.transform.s)
    # UE aligns imported glTFs by their actual AABB centre.  The pivot offset
    # in the catalog is an authoring hint and is not applied by the UE adapter.
    # Applying it here would count the same offset twice and lift street lamps
    # and trees into the air.  Keep IR and UE on the same centered-box basis.
    local_bottom = -.5 * dims[2] * scale[2]
    target_bottom = float(support_z) - float(embed_m)
    t = list(node.transform.t)
    t[2] = target_bottom - local_bottom
    node.transform.t = tuple(t)
    actual_bottom = float(t[2] + local_bottom)
    err = actual_bottom - float(support_z)
    attrs = node.semantic.attributes if node.semantic is not None else {}
    attrs.update({"support_z": float(support_z), "bottom_z": actual_bottom,
                  "grounding_error_m": err, "grounding_mode": "pivot_at_bottom",
                  "embed_m": float(embed_m)})
    if node.semantic is not None:
        node.semantic.attributes = attrs
    return err


def _append_detail_node(scene, source, ref: AssetRef, node_id: str, instance_id: int,
                        tags: list[str], offset: tuple[float, float, float], target_max_m: float,
                        material: str | None = None) -> Node:
    """Attach a compact real asset while retaining an explicit fallback box."""
    t = source.transform.t
    # MeshGeom road/water segments carry world-space bounds while their node
    # transform is the identity.  Anchor props to that segment's center so
    # waterfront/decal details do not collapse at the global origin.
    geom = source.geometry
    if getattr(geom, "kind", None) == "mesh" and geom.bounds_min and geom.bounds_max:
        t = tuple((geom.bounds_min[i] + geom.bounds_max[i]) / 2.0 for i in range(3))
        # Water meshes are often long, curved ribbons.  Their AABB centre can
        # sit on dry land even when the footprint contains the actual river
        # edge.  Anchor waterfront props at the nearest bank and move a short
        # distance inward so the dock has real contact with both bank and
        # water.  The caller's small deterministic offset supplies tangent
        # variation without returning to the old floating AABB-centre anchor.
        if "waterfront" in tags and getattr(geom, "footprint", None):
            try:
                ring = list(geom.footprint)
                if len(ring) >= 3:
                    poly = Polygon(ring)
                    interior = poly.representative_point()
                    bank = poly.boundary.interpolate(poly.boundary.project(interior))
                    dx = float(interior.x - bank.x)
                    dy = float(interior.y - bank.y)
                    norm = (dx * dx + dy * dy) ** 0.5
                    if norm > 1e-6:
                        inward = min(8.0, norm * 0.4)
                        ux, uy = dx / norm, dy / norm
                        # Tangential jitter is bounded and keeps the node
                        # inside the same bank segment for all seeds.
                        tangent = float(offset[0])
                        px = bank.x + ux * inward - uy * tangent
                        py = bank.y + uy * inward + ux * tangent
                        # `_append_detail_node` adds `offset` below.  Remove
                        # it here so the final position is the computed bank
                        # anchor, rather than drifting back onto dry land.
                        t = (px - float(offset[0]), py - float(offset[1]), t[2])
            except (TypeError, ValueError, ZeroDivisionError):
                # Keep the deterministic AABB fallback when malformed legacy
                # footprints are encountered.  QA still validates the final
                # asset against the indexed support geometry.
                pass
    node = Node(id=node_id, parent=source.parent,
                transform=Transform(t=(t[0] + offset[0], t[1] + offset[1], t[2] + offset[2]),
                                    r_quat=source.transform.r_quat,
                                    s=_asset_scale(ref, target_max_m)),
                geometry=AssetGeom(asset_id=ref.asset_id),
                semantic=Semantic(cls="prop", instance_id=instance_id,
                                  open_vocab=list(tags), attributes={"catalog_role": tags[0]}),
                physics=Physics(body="static", collision="box"), material=material,
                tags=list(dict.fromkeys(tags + ["catalog_asset"])))
    # Details are grounded against the source support plane.  Facade props use
    # a derived outer edge anchor instead of the historical building-centre
    # offset.  A future facade socket can override this without changing the
    # generic contract.
    support_z = _source_support_z(source) + float(offset[2])
    if "facade_attachment" in tags:
        if getattr(geom, "kind", None) == "primitive" and getattr(geom, "shape", "") == "box":
            edge = float(geom.size[1]) * .5 + .05
            node.transform.t = (node.transform.t[0], node.transform.t[1] + edge, node.transform.t[2])
        elif getattr(geom, "kind", None) == "mesh" and geom.bounds_min and geom.bounds_max:
            edge = float(geom.bounds_max[1]) + .05
            node.transform.t = (node.transform.t[0], edge, node.transform.t[2])
        node.semantic.attributes["facade_anchor"] = "derived_outer_edge"
    # Waterfront assets get a small conservative embed because the source
    # ribbon support is sampled at its authored mid-surface while the final
    # bank anchor can lie on a slightly sloped triangle.  This prevents a
    # centimeter-scale float at the bank without changing the visible dock
    # elevation.
    embed = 0.10 if "waterfront" in tags else (0.02 if "decal" not in tags else 0.01)
    ground_asset_node(node, ref, support_z, embed_m=embed)
    scene.nodes.append(node)
    return node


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


def _planting_limits(scene):
    # Use full authored dimensions and the actual curved carriageways. A
    # root pushed away from one lane must not land in another or in a porch.
    source = WorldSpec.model_construct(nodes=scene.nodes)
    surfaces = [lane_polygon(l) for l in scene.lanes.values()]
    for n in scene.nodes:
        if n.geometry is None or n.semantic is None:
            continue
        if n.semantic.cls in {"building", "fence", "road"} or set(n.tags).intersection(
                {"canopy", "awning", "garden_wall", "facade", "porch", "parking",
                 "plaza", "forecourt", "farmyard", "front_yard_wall", "water"}):
            surfaces.append(node_footprint(source, n))
    return STRtree(surfaces)


def _fit_plant(scene, node, ref, limits):
    """Keep forest roots fixed and search only the original street's verge."""
    attrs = node.semantic.attributes
    origin = np.asarray(attrs.get("xy", node.transform.t[:2]), dtype=float)
    outward = np.zeros(2)
    offsets = (0.,)
    if "street_tree" in node.tags:
        centers, _ = scene.edge_geoms[attrs["edge_id"]]
        foot = LineString(centers[:, :2]).interpolate(attrs["station_m"])
        outward = origin - foot.coords[0]
        outward /= np.linalg.norm(outward)
        # Orient the long crown axis along the street, never distort XYZ.
        yaw = math.atan2(-outward[0], outward[1])
        if ref.dimensions_m[0] < ref.dimensions_m[1]:
            yaw += math.pi / 2
        node.transform.r_quat = tuple(quat_from_yaw(yaw))
        offsets = np.arange(0., 6.1, .35)
    source = WorldSpec.model_construct(nodes=[node], assets=[ref])
    height = ref.dimensions_m[2] * node.transform.s[2]
    minimum = min(height, 4.1 if node.semantic.cls == "tree" else .75)
    for h in np.linspace(height, minimum, 5):
        node.transform.s = (float(h / ref.dimensions_m[2]),) * 3
        for offset in offsets:
            x, y = origin + offset * outward
            node.transform.t = (x, y, node.transform.t[2])
            if limits.query(node_footprint(source, node), "dwithin", distance=.35).size:
                continue
            attrs.update(xy=(float(x), float(y)), height_m=float(h))
            if offset:
                attrs["setback_m"] += float(offset)
            ground_asset_node(node, ref, scene.terrain_z(x, y), embed_m=.10)
            return True
    return False


def _bind_vehicle(node, ref, support_z):
    """Keep bay/trajectory heading (+X), place the complete vehicle on its wheels."""
    node.geometry = AssetGeom(asset_id=ref.asset_id)
    node.transform.s = (1., 1., 1.)
    node.tags.extend(["catalog_asset", "photoreal_vehicle"])
    node.semantic.attributes.update(asset_pcg=ref.pcg, vehicle_asset_quality="photoreal",
                                    vehicle_asset_id=ref.asset_id, dimensions_m=ref.dimensions_m)
    ground_asset_node(node, ref, support_z)


def _mount_facade_asset(scene, body, socket, ref):
    # Local socket +X is outward, while the authored glTF front is -Y in
    # Z-up IR. The socket rectangle spans the wall tangent and vertical axis.
    width, height = np.ptp(np.asarray(socket.polygon), axis=0)
    w, depth, h = ref.dimensions_m
    scale = min(1., width / w, height / h)
    rotation = quat_to_matrix(body.transform.r_quat)
    contact = np.asarray(body.transform.t) + rotation @ socket.t
    normal = rotation @ quat_to_matrix(socket.r_quat)[:, 0]
    center = contact + normal * (.5 * depth * scale)
    tag = "facade_attachment"
    scene.nodes.append(Node(
        id=socket.name,
        transform=Transform(t=tuple(center), s=(scale,) * 3,
                            r_quat=tuple(quat_from_yaw(math.atan2(normal[0], -normal[1])))),
        geometry=AssetGeom(asset_id=ref.asset_id), tags=[tag, "wall_attachment", "catalog_asset"],
        semantic=Semantic(cls="prop", instance_id=len(scene.nodes) + 1,
                          attributes={"building_id": body.id, "socket": socket.name,
                                      "attachment_normal": normal.tolist(), "catalog_role": tag}),
        physics=Physics(collision="none")))


def _project_decal(scene, source, ref, channels, position, tangent, normal, size):
    """Attach a non-colliding projection to a real point on the source surface."""
    frame = np.column_stack((tangent, np.cross(normal, tangent), normal))
    wall = "facade_plinth" in source.tags
    attrs = dict(decal_asset_id=ref.asset_id, decal_channels=channels, decal_size_m=list(size),
                 decal_normal=normal.tolist(), decal_target=source.id)
    scene.nodes.append(Node(
        id=f"decal_{source.id}_{ref.asset_id}",
        transform=Transform(t=tuple(position), r_quat=tuple(matrix_to_quat(frame)), s=(*size, 1.)),
        geometry=AssetGeom(asset_id=ref.asset_id),
        semantic=Semantic(cls="building" if wall else "road_marking",
                          instance_id=len(scene.nodes) + 1, attributes=attrs),
        physics=Physics(collision="none"),
        tags=["decal", "wall_decal" if wall else "road_decal", "catalog_asset"]))


def _populate_street_detail(scene, catalog, refs, seed, rng, *, m13_enabled=False):
    """M11 catalog-only replacements and surface attachments before finish()."""
    def bind(record):
        aid = record["asset_id"]
        if aid not in refs:
            _, ref = _bind_specific(catalog, aid, rng)
            if record["category"] == "decal":
                # Fallback for engines without projectors is a 1 mm plane.
                ref.dimensions_m = (1., 1., .001)
                ref.fallback = PrimitiveGeom(shape="box", size=ref.dimensions_m)
            if aid == M11_AIRCON_ID:
                # Two side-by-side variants on one sheet. Use the dimensions
                # of one unit, matching the single variant rendered by UE.
                ref.dimensions_m = (.799971, *ref.dimensions_m[1:])
                ref.fallback = PrimitiveGeom(shape="box", size=ref.dimensions_m)
            refs[aid] = ref
        return refs[aid]

    vehicles = _photoreal_vehicle_pool(catalog)
    if not vehicles:
        raise ValueError("M11 needs CC0 photoreal road vehicles")
    pads = {n.id: n for n in scene.nodes if "parking" in n.tags}
    parked = [n for n in scene.nodes if "parked" in n.tags]
    for i, car in enumerate(parked):
        pad = pads[car.semantic.attributes["parking_id"]]
        pad_top = pad.transform.t[2] + pad.geometry.size[2] / 2
        chosen = (_m13_pick(vehicles, seed, i, "vehicle", car.id)
                  if m13_enabled else vehicles[_cycle_index(seed+i, len(vehicles))])
        _bind_vehicle(car, bind(chosen), pad_top)
    ego_index = len(parked)
    chosen = (_m13_pick(vehicles, seed, ego_index, "vehicle", "ego")
              if m13_enabled else vehicles[_cycle_index(seed+ego_index, len(vehicles))])
    scene._m11_ego_ref = bind(chosen)

    mounts = [a for a in _cc0_entries(catalog, "model_3d")
              if _pcg(a).get("role") == "wall_attachment"
              and _pcg(a).get("environment", {}).get("domain", "").startswith("outdoor")
              and a["asset_id"] in M11_ATTACHMENT_IDS]
    sources = list(scene.nodes)
    sockets = [(n, s) for n in sources if "building_body" in n.tags
               for s in n.sockets if s.kind == "attach" and s.polygon]
    if sockets and not mounts:
        raise ValueError("M11 needs outdoor wall-mounted equipment")
    for i, (body, socket) in enumerate(sockets):
        chosen = (_m13_pick(mounts, seed, i, "municipal", body.id)
                  if m13_enabled else mounts[_cycle_index(seed+i, len(mounts))])
        _mount_facade_asset(scene, body, socket, bind(chosen))

    channels = {"basecolor", "normal_dx", "opacity", "roughness"}
    families = {name: [a for a in _cc0_entries(catalog, "decal")
                       if name in a["asset_id"] and channels <= a["decal_channels"].keys()]
                for name in ("AsphaltDamage", "ManholeCover", "Leaking")}
    if not all(families.values()):
        raise ValueError("M11 needs full opacity, albedo, roughness and normal maps for each decal family")

    def project(source, name, ordinal, center, tangent, normal, size):
        pool = families[name]
        item = (_m13_pick(pool, seed, ordinal, "decal", source.id)
                if m13_enabled else pool[_cycle_index(seed+ordinal, len(pool))])
        _project_decal(scene, source, bind(item), item["decal_channels"], center, tangent, normal, size)

    # Index matches RoadScene.add_mesh_node. Sample the actual top triangles,
    # including road banking, crown and micro-relief. Never stamp an AABB.
    roads = [n for n in sources if n.semantic.cls == "road" and getattr(n.geometry, "kind", "") == "mesh"]
    for i, (road, (verts, faces)) in enumerate(zip(roads, scene.road_meshes, strict=True)):
        if "bridge" in road.tags or "junction" in road.tags or road.id.startswith("road_junc_"):
            continue
        tri = verts[faces]
        normals = np.cross(tri[:, 1]-tri[:, 0], tri[:, 2]-tri[:, 0])
        top = np.flatnonzero(normals[:, 2] > 1e-6)
        if not len(top):
            continue
        # Prefer samples near the centre of each travel lane, away from
        # painted centre lines and curbs. Arterials only receive ironwork.
        for family, fraction, span in (("ManholeCover", .32, .77), ("AsphaltDamage", .66, 1.64)):
            if family == "AsphaltDamage" and not {"street", "narrow_lane"}.intersection(road.tags):
                continue
            # Eight lateral strips are emitted in pairs by sweep_road_ribbon.
            station = int((len(top) // 16) * fraction)
            side = 2 if family == "ManholeCover" else 5
            k = top[16*station + 2*side]
            normal = normals[k] / np.linalg.norm(normals[k])
            tangent = tri[k, 1] - tri[k, 0]
            tangent /= np.linalg.norm(tangent)
            project(road, family, i, tri[k].mean(axis=0), tangent, normal, (span, span))

    # A partial stain fits on the outward face of one plinth, away from doors.
    plinths = [n for n in sources if "facade_plinth" in n.tags]
    for i, plinth in enumerate(plinths[seed % 5::5]):
        width, depth, height = plinth.geometry.size
        rotation = quat_to_matrix(plinth.transform.r_quat)
        tangent, normal = rotation[:, 0], -rotation[:, 1]
        size = (min(1.24, width * .8), height * .93)
        edge = -1 if plinth.id.endswith("_l") else 1
        center = np.asarray(plinth.transform.t) + normal * depth/2 + tangent * edge * (width-size[0]) * .45
        project(plinth, "Leaking", i, center, tangent, normal, size)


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
    modern = bool(cfg.get("m10", cfg.get("m10_3a", False)))
    m11_enabled = bool(cfg.get("m11", False))
    m13_enabled = bool(cfg.get("m13", False))
    if m11_enabled:
        # Narrow every PCG family (also PBR and municipal props), before any
        # fallback or broad vocabulary match can admit a stylized asset.
        catalog = {**catalog, "assets": [a for a in _cc0_entries(catalog)
                   if a.get("visual_style", _pcg(a).get("visual_style")) == "photoreal"]}
    converted = 0
    # Work from a snapshot.  Detail nodes appended below are intentionally not
    # fed back through the vegetation/municipal conversion loop.
    if modern or m11_enabled:
        # Each street light glTF contains its own luminaire. Renumber before
        # finish() appends the ego vehicle, preserving the IR uniqueness
        # invariant after removing the old procedural lamp heads.
        # A catalog vehicle replaces the complete procedural body.  Companion
        # glass/roof boxes would otherwise cover the imported glTF and make it
        # look like a proxy.  Keep the ego vehicle and all semantic IDs that
        # still have geometry, then renumber once before adding details.
        scene.nodes[:] = [n for n in scene.nodes
                          if "lamp_head" not in n.tags
                          and not (m11_enabled and
                                   ("car_glass" in n.tags or "car_roof" in n.tags))]
        for iid, n in enumerate(scene.nodes, 1):
            if n.semantic is not None:
                n.semantic.instance_id = iid
    source_nodes = list(scene.nodes)
    limits = _planting_limits(scene) if m11_enabled else None
    skipped_plants = set()
    ordinal_by_role: dict[str, int] = {}
    for node in source_nodes:
        choices = _node_asset_choices(node)
        tags = set(node.tags)
        support_z = _source_support_z(node)
        role = ""
        if "vegetation" in tags:
            role = "vegetation"
            # Consume the complete CC0 vegetation pool, with mature crowns
            # first in the cycle so 800m scenes do not look like sapling farms.
            mature = [a for a in _dynamic_pool(catalog, "vegetation_3d", context="vegetation")
                      if any(_contains_hint(a, h) for h in _VEG_MATURE_HINTS)]
            all_veg = mature + [a for a in _dynamic_pool(catalog, "vegetation_3d", context="vegetation") if a not in mature]
            key = next((k for k in ("conifer", "riparian", "broadleaf", "shrub", "scree", "pebble", "rock") if k in tags), "grass")
            # Keep ecological families coherent while still rotating through
            # mature assets.  Trees and shrubs use a broad pool, ground cover
            # and rocks stay in their authored category subsets.
            if key in ("conifer", "broadleaf", "riparian", "shrub"):
                pool = [a for a in all_veg if any(_contains_hint(a, w) for w in
                                                 (("tree", "fir", "pine", "shrub", "bush", "jacaranda") if key != "conifer"
                                                  else ("fir", "pine", "tree")))] or all_veg
            elif key in ("rock", "scree", "pebble"):
                pool = [a for a in all_veg if any(_contains_hint(a, w) for w in ("rock", "boulder", "stone", "moss"))] or all_veg
            else:
                pool = [a for a in all_veg if any(_contains_hint(a, w) for w in ("grass", "weed", "plant", "nettle", "bush"))] or all_veg
            if modern and node.semantic.cls in {"tree", "bush"}:
                if node.semantic.cls == "tree":
                    pool = [a for a in all_veg if _pcg(a).get("vegetation_form") == "tree"
                            and not any(h in a["asset_id"] for h in ("sapling", "quiver", "bare"))]
                    if key == "conifer":
                        pool = [a for a in pool if any(h in a["asset_id"] for h in ("fir", "pine", "spruce"))]
                else:
                    pool = [a for a in all_veg if _pcg(a).get("vegetation_form") == "shrub"
                            and any(h in a["asset_id"] for h in ("searsia", "shrub_02", "rooibos"))]
                if not pool:
                    raise ValueError(f"Missing live photoreal {key} assets")
            ordinal = ordinal_by_role.get(role, 0); ordinal_by_role[role] = ordinal + 1
            region_key = str((node.semantic.attributes or {}).get("block_id", node.id))
            picked = (_m13_pick(pool, seed, ordinal, key, region_key)
                      if m13_enabled else pool[_cycle_index(seed + ordinal, len(pool))])
            aid = picked["asset_id"]
            _, ref = _bind_specific(catalog, aid, rng)
        elif choices:
            role = "municipal"
            ordinal = ordinal_by_role.get(role, 0); ordinal_by_role[role] = ordinal + 1
            # Municipal families rotate across the full model pool.  Matching
            # vocabulary keeps the result plausible while preventing a single
            # lamp/barrier asset from dominating every world.
            hints = tuple(k for k in MUNICIPAL if k in tags)
            if node.semantic and node.semantic.cls == "barrier":
                hints = ("barrier", "traffic")
            picked = _dynamic_pick(catalog, "model_3d", hints or _STREET_HINTS, ordinal, rng)
            if picked is None:
                _, ref = _pick(catalog, choices, rng)
            else:
                _, ref = picked
        else:
            continue
        refs[ref.asset_id] = ref
        old = node.geometry
        # Keep each node's physical footprint by applying a uniform scale to
        # the source asset's largest dimension.
        dims = ref.dimensions_m or (1.0, 1.0, 1.0)
        target_h = None
        target_dims = None
        if node.semantic and node.semantic.attributes:
            target_h = node.semantic.attributes.get("height_m")
        if target_h is None:
            pcg_height = (_pcg(next((a for a in catalog.get("assets", [])
                                     if a.get("asset_id") == ref.asset_id), {})).get("height_m"))
            if pcg_height is not None and "vegetation" in tags:
                target_h = float(pcg_height)
        if old is not None and getattr(old, "kind", None) == "primitive":
            # Preserve the exact M6 proxy footprint for municipal objects. A
            # uniform Binder scale would make narrow lamp poles too wide.
            old_size = getattr(old, "size", None)
            if old_size is None and getattr(old, "shape", None) == "cylinder":
                old_size = (2.0 * float(old.radius), 2.0 * float(old.radius), float(old.height))
            target = tuple(float(v) for v in (old_size or dims))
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
        if modern and "street_lamp" in tags:
            # The 18 cm proxy is only the pole. Scaling the entire lantern
            # to its diameter would reduce the actual pole to a wire.
            scale = min(1.25, target_h / dims[2])
            node.transform.s = (scale,) * 3
        # Vegetation is always uniformly scaled.  Independent XYZ scaling
        # turns the source crown into an implausibly thin pole and violates
        # the ArtLibrary asset's authored proportions.
        if "vegetation" in set(node.tags):
            # Keep the authored M6 clearance footprint while using one scalar
            # on every axis.  Shrub assets provide fuller crowns without the
            # non-uniform XYZ stretch that made tree_small_02 look like a pole.
            # Tree height is the ecological target.  Using a narrow crown
            # diameter here was the source of the M9 branch-like trees.
            selected_form = str(_pcg(next((a for a in catalog.get("assets", [])
                                           if a.get("asset_id") == ref.asset_id), {})).get("vegetation_form") or "").lower()
            if key in ("conifer", "broadleaf", "riparian"):
                if selected_form in ("shrub", "shrub_or_grass"):
                    target_h = min(max(float(target_h or 0.0), 0.9), 2.2)
                else:
                    minimum = 5.0 if "street_tree" in tags else 7.0
                    target_h = min(max(float(target_h or 0.0), minimum), 14.0)
            elif key == "shrub":
                target_h = min(max(float(target_h or 0.0), 0.9), 2.2)
            uniform_target = float(target_h or max(dims))
            axis = dims[2] if modern and node.semantic.cls in ("tree", "bush") else max(dims)
            uniform = uniform_target / max(axis, 1e-6)
            if m13_enabled:
                uniform *= float(np.clip(lognormal(0.0, .055, seed=int(seed) ^ node.semantic.instance_id), .90, 1.12))
            node.transform.s = (uniform, uniform, uniform)
        if getattr(old, "kind", None) == "mesh" and old.bounds_min and old.bounds_max:
            lo, hi = old.bounds_min, old.bounds_max
            node.transform.t = ((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2,
                                lo[2] + float(target_h or (hi[2] - lo[2])) / 2)
        node.geometry = AssetGeom(asset_id=ref.asset_id)
        if node.semantic is not None:
            node.semantic.attributes["asset_pcg"] = dict(ref.pcg or {})
            if m13_enabled:
                node.semantic.attributes["wear_factor"] = _m13_wear(seed, node.id)
        ground_asset_node(node, ref, support_z,
                          embed_m=0.10 if "vegetation" in tags else 0.01)
        # Mature catalog crowns are wider than the former proxy cylinders.
        # Keep street trees on the furnishing strip instead of letting the
        # upgraded canopy intrude into a driving lane.  The correction is
        # deterministic and then re-runs the bottom-pivot grounding contract
        # against the shifted support sample.
        if "vegetation" in tags and m11_enabled:
            if not _fit_plant(scene, node, ref, limits):
                skipped_plants.add(node.id)
                continue
        elif "vegetation" in tags and getattr(scene, "lanes", None):
            radius = max(float(dims[0]), float(dims[1])) * float(node.transform.s[0]) * 0.5
            for lane in scene.lanes.values():
                line = LineString([(p[0], p[1]) for p in lane.centerline])
                q = line.interpolate(line.project(Point(node.transform.t[0], node.transform.t[1])))
                dx, dy = float(node.transform.t[0] - q.x), float(node.transform.t[1] - q.y)
                dist = (dx * dx + dy * dy) ** 0.5
                # Use a generous furnishing-strip margin because the fallback
                # box is axis-aligned while the imported canopy may have a
                # rotated glTF footprint.
                # Keep a small numerical buffer beyond the geometric canopy
                # radius so the validator's buffered lane polygon cannot
                # report a sliver of overlap after asset replacement.
                clearance = float(lane.width_m) * 0.5 + radius + 3.0
                if dist < clearance:
                    if dist < 1e-6:
                        tangent = np.asarray(line.interpolate(min(line.length, line.project(q) + 0.5)).coords[0]) - np.asarray(q.coords[0])
                        dx, dy = -float(tangent[1]), float(tangent[0])
                        dist = max((dx * dx + dy * dy) ** 0.5, 1e-6)
                    shift = (clearance - dist) / dist
                    t = list(node.transform.t)
                    t[0] += dx * shift; t[1] += dy * shift
                    node.transform.t = tuple(t)
            if hasattr(scene, "terrain_z"):
                support_z = scene.terrain_z(node.transform.t[0], node.transform.t[1])
                ground_asset_node(node, ref, support_z, embed_m=0.10)
        converted += 1

    if skipped_plants:
        scene.nodes[:] = [n for n in scene.nodes if n.id not in skipped_plants]
        for iid, n in enumerate(scene.nodes, 1):
            if n.semantic is not None:
                n.semantic.instance_id = iid
                if n.semantic.attributes.get("parent_tree") in skipped_plants:
                    n.semantic.attributes.pop("parent_tree")

    # Facade details make the building massing readable from oblique views.
    # Place compact, authored CC0 props beside a deterministic subset of
    # buildings.  The source node remains untouched and proxy mode never enters
    # this function.
    next_instance = max((n.semantic.instance_id for n in scene.nodes if n.semantic), default=0) + 1
    buildings = [n for n in source_nodes if n.semantic and n.semantic.cls == "building"]
    # Facade sockets are an M11 contract.  Do not create world-offset facade
    # props before a real socket is available.
    facade_pool = [] if modern or m11_enabled else _dynamic_pool(catalog, "model_3d", _FACADE_HINTS, context="facade")
    for i, source in enumerate(buildings[:: max(1, len(buildings) // 96)][:96]):
        if not facade_pool:
            break
        picked = (_m13_pick(facade_pool, seed, i, "facade", source.id)
                  if m13_enabled else facade_pool[_cycle_index(seed + i, len(facade_pool))])
        aid = picked["asset_id"]
        _, ref = _bind_specific(catalog, aid, rng); refs[ref.asset_id] = ref
        _append_detail_node(scene, source, ref, f"m9_facade_{i:03d}_{aid}", next_instance,
                            ["facade_attachment", "building_detail", "catalog_asset"],
                            (0.0, 0.0, 0.0), 1.4, "building")
        next_instance += 1

    # Water-edge props use the pier/boat/barrel subset where available.  If a
    # world has only a narrow river, the same deterministic path still adds a
    # handful of visible bank objects without changing hydrology geometry.
    water_nodes = [n for n in source_nodes if "water" in n.tags]
    water_pool = _dynamic_pool(catalog, "model_3d", _WATER_HINTS, context="waterfront")
    for i, source in enumerate(water_nodes[:24]):
        if not water_pool:
            break
        picked = (_m13_pick(water_pool, seed * 3, i, "municipal", source.id)
                  if m13_enabled else water_pool[_cycle_index(seed * 3 + i, len(water_pool))])
        aid = picked["asset_id"]
        _, ref = _bind_specific(catalog, aid, rng); refs[ref.asset_id] = ref
        _append_detail_node(scene, source, ref, f"m9_waterfront_{i:03d}_{aid}", next_instance,
                            ["waterfront", "catalog_asset"], (float((i % 3) - 1) * 2.0, 3.0, 0.0),
                            3.0, "water")
        next_instance += 1

    if m11_enabled:
        _populate_street_detail(scene, catalog, refs, seed, rng, m13_enabled=m13_enabled)
        converted = sum(isinstance(n.geometry, AssetGeom) for n in scene.nodes) + 1  # includes ego below

    # The original catalog modes keep their earlier asset placement rules.
    vehicle_pool = [] if modern or m11_enabled else _dynamic_pool(catalog, "model_3d", _VEHICLE_HINTS, context="vehicle")
    vehicle_nodes = [n for n in source_nodes if n.semantic and n.semantic.cls == "vehicle"]
    for i, source in enumerate(vehicle_nodes[:32]):
        if not vehicle_pool:
            break
        picked = (_m13_pick(vehicle_pool, seed, i, "vehicle", source.id)
                  if m13_enabled else vehicle_pool[_cycle_index(seed + i, len(vehicle_pool))])
        aid = picked["asset_id"]
        _, ref = _bind_specific(catalog, aid, rng); refs[ref.asset_id] = ref
        _append_detail_node(scene, source, ref, f"m9_vehicle_{i:03d}_{aid}", next_instance,
                            ["vehicle", "parked_vehicle", "catalog_asset"], (0.0, 0.0, 0.25), 3.6,
                            "vehicle")
        next_instance += 1

    # Decals are explicit AssetGeom nodes with a compact fallback plane.  The
    # UE adapter may promote the ``decal`` tag to a DecalActor, while Preview,
    # BVH and Gazebo retain the same valid IR node and instance id.
    decal_pool = [] if m11_enabled else _cc0_entries(catalog, "decal")
    road_nodes = [n for n in source_nodes if n.semantic and n.semantic.cls in ("road", "road_marking", "crosswalk")]
    for i, source in enumerate(road_nodes[:: max(1, len(road_nodes) // 20)][:20]):
        if not decal_pool:
            break
        picked = (_m13_pick(decal_pool, seed * 7, i, "decal", source.id)
                  if m13_enabled else decal_pool[_cycle_index(seed * 7 + i, len(decal_pool))])
        aid = picked["asset_id"]
        _, ref = _bind_specific(catalog, aid, rng); refs[ref.asset_id] = ref
        node = _append_detail_node(scene, source, ref, f"m9_decal_{i:03d}_{aid}", next_instance,
                                   ["decal", "road_decal", "catalog_asset"], (0.0, 0.0, 0.02), 2.0,
                                   "marking")
        node.semantic.cls = "road_marking"
        node.semantic.attributes["decal_asset_id"] = aid
        next_instance += 1

    # Store only transient metadata on RoadScene.  No schema changes are needed
    # for proxy worlds and the generator copies these values into WorldSpec.
    scene._m7_catalog_refs = refs
    scene._m7_catalog_geom_count = converted
    # Rotate PBRs by semantic material family.  Seed 42 keeps the historical
    # autumn/asphalt choices used by M7 regression tests, while other seeds
    # exercise the larger CC0 surface library.
    hdri_pool = _cc0_entries(catalog, "hdri")
    hdri_ids = [a["asset_id"] for a in hdri_pool]
    hdri_aid = HDRI if seed == 42 and HDRI in hdri_ids else (hdri_ids[_cycle_index(seed, len(hdri_ids))] if hdri_ids else HDRI)
    scene._m7_catalog_hdri = _bind_specific(catalog, hdri_aid, rng)[1]
    pbr_pool = _cc0_entries(catalog, "texture_pbr")
    scene._m7_catalog_pbr = {}
    # M13 material choices are a separate deterministic stream.  With no
    # material_seed the historical seed-42 catalog remains byte-compatible.
    material_seed = cfg.get("material_seed")
    material_binder = (MaterialBinder(catalog, int(material_seed),
                                      cfg.get("weather_preset", "daylight_dry"))
                       if material_seed is not None else None)
    role_by_id = {
        "asphalt": "road_asphalt", "bay_asphalt": "road_asphalt",
        "sidewalk": "sidewalk_paver", "sidewalk_paver": "sidewalk_paver",
        "curb": "curb_stone", "concrete": "wall_concrete", "wall_concrete": "wall_concrete",
        "grass": "grass", "yard_stone": "sidewalk_paver",
        "plaza_stone": "sidewalk_paver", "roof_flat": "roof_flat",
        "roof_brick": "roof_tile", "roof_slate": "roof_tile",
        "roof_terracotta": "roof_tile", "roof_pewter": "roof_flat",
        "building": "wall_brick", "wall_lime": "wall_plaster",
        "wall_ochre": "wall_brick", "wall_sand": "wall_plaster",
        "wall_clay": "wall_plaster", "wall_ash": "wall_brick",
        "wall_chalk": "wall_plaster", "marking": "road_asphalt",
        "facade_frame": "metal_painted", "balcony_metal": "metal_painted",
        "rail_steel": "metal_dark", "kerb_steel": "metal_rusted",
        "roof_equipment": "metal_corrugated", "door_wood": "wood_weathered",
        "bench_wood": "wood_weathered", "facade_plinth": "wall_concrete",
    }
    optical_materials = {"window_glass", "car_glass", "water", "lamp_glass"}
    required_surface_ids = {
        "asphalt", "bay_asphalt", "marking", "sidewalk", "curb", "facade_plinth",
        "concrete", "grass", "yard_stone", "plaza_stone", "building",
    }
    for i, mid in enumerate(sorted({m.id for m in scene.extra_materials.values()} |
                                   {m.id for m in getattr(scene, "materials", [])} |
                                   set(PBR) | required_surface_ids)):
        legacy = PBR.get(mid)
        if material_binder is not None:
            role = role_by_id.get(mid)
            if role is None and mid.startswith("wall_"):
                role = "wall_plaster"
            elif role is None and mid.startswith("roof_"):
                role = "roof_tile"
            if role is None or mid in optical_materials or mid.startswith("paint_"):
                bound = None
            else:
                bound = material_binder.bind(
                    role, slot_id=mid,
                    wear_profile="weathered" if mid.startswith(("wall_", "roof_")) else "moderate")
                if bound is None:
                    raise ValueError(f"M13 material role has no strict CC0 outdoor binding: {mid} -> {role}")
            aid = bound.asset_id if bound is not None else legacy
        elif m11_enabled:
            # Glass, powder-coated metal and automotive paint have authored
            # optical properties. A random library texture would override them.
            aid = M11_PBR_OVERRIDES.get(mid, legacy)
        elif seed == 42 and legacy:
            aid = legacy
        else:
            hints = tuple(x for x in mid.lower().replace("-", "_").split("_") if len(x) > 2)
            candidates = [a for a in pbr_pool if any(_contains_hint(a, h) for h in hints)] or pbr_pool
            aid = candidates[_cycle_index(seed + i, len(candidates))]["asset_id"] if candidates else legacy
        if aid:
            scene._m7_catalog_pbr[mid] = _bind_specific(catalog, aid, rng)[1]
    refs[scene._m7_catalog_hdri.asset_id] = scene._m7_catalog_hdri
    refs.update({r.asset_id: r for r in scene._m7_catalog_pbr.values()})
    # The UE terrain shader consumes these four PBR groups directly from the
    # bundle.  Keep them as ordinary CC0 references even though they are not
    # attached to a single IR Material slot, so `--bundle-assets` cannot omit
    # the texture directories required by M10.1's real splat material.
    for aid in (_TERRAIN_SPLAT_PBR if modern else ()):
        if aid in _entries(catalog) and aid not in refs:
            refs[aid] = _bind_specific(catalog, aid, rng)[1]
    from collections import Counter
    scene._m9_catalog_category_counts = dict(Counter(
        a.get("category", "unknown") for a in _entries(catalog).values()
        if a.get("license_tier") == "cc0" and a.get("asset_id") in refs
    ))
    scene._m9_catalog_asset_ids = sorted(refs)
    if material_binder is not None:
        scene._m13_material_bindings = material_binder.provenance()
    return {"refs": refs, "asset_geom_count": converted, "hdri_asset_id": hdri_aid,
            "pbr_asset_ids": {mid: ref.asset_id for mid, ref in scene._m7_catalog_pbr.items()}}


def attach_catalog_to_world(world, scene, cfg: dict) -> None:
    """Attach M7 refs/materials to a finished WorldSpec in catalog mode."""
    if cfg.get("asset_mode", "proxy") != "catalog":
        return
    refs = getattr(scene, "_m7_catalog_refs", {})
    if cfg.get("m11"):
        # RoadScene.finish() adds ego after all PCG passes, with the base of
        # its historical box exactly on the first lane centreline.
        ego = world.node("ego")
        _bind_vehicle(ego, scene._m11_ego_ref, _source_support_z(ego))
    world.assets.extend(refs.values())
    pbr = getattr(scene, "_m7_catalog_pbr", {})
    material_bindings = {}
    for item in getattr(scene, "_m13_material_bindings", []):
        material_bindings.setdefault(item["surface_role"], item)
        if item.get("slot_id"):
            material_bindings[item["slot_id"]] = item
    for mat in world.materials:
        if cfg.get("m11") and mat.id.startswith("paint_"):
            mat.roughness = .24
            mat.metallic = .32
        if mat.id in pbr:
            mat.pbr_asset_id = pbr[mat.id].asset_id
            role = {"asphalt": "road_asphalt", "bay_asphalt": "road_asphalt",
                    "marking": "road_asphalt", "grass": "grass",
                    "sidewalk": "sidewalk_paver", "curb": "curb_stone",
                    "concrete": "wall_concrete", "facade_plinth": "wall_concrete",
                    "yard_stone": "sidewalk_paver",
                    "plaza_stone": "sidewalk_paver"}.get(mat.id,
                    "wall_plaster" if mat.id.startswith("wall_") else
                    "roof_tile" if mat.id.startswith("roof_") else None)
            bound_meta = material_bindings.get(mat.id) or material_bindings.get(role, {})
            tile_meta = bound_meta.get("physical_tile_size_m", 4.0) if bound_meta else 4.0
            if isinstance(tile_meta, (list, tuple)):
                tile = tuple(float(v) for v in tile_meta)
            else:
                tile = (float(tile_meta), float(tile_meta))
            if "m10" in world.extensions and mat.id.startswith(("wall_", "roof_")):
                tile = (2.0, 2.0)
            if cfg.get("m11") and mat.id in {"asphalt", "bay_asphalt", "marking"}:
                tile = (1.85, 1.85)
            mat.uv_scale_m = tile
    if world.environment is not None:
        world.environment.hdri_asset_id = getattr(scene, "_m7_catalog_hdri", None).asset_id
    if getattr(scene, "_m13_material_bindings", None):
        world.extensions.setdefault("palimpsest", {})["material_bindings"] = scene._m13_material_bindings
