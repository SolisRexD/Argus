"""Verify the opaque glazing actually referenced by M12-A geometry."""
from __future__ import annotations

from ..validators import Finding


def gate_glass_material_physical(world, world_dir=None) -> tuple[list[Finding], dict]:
    """Check linear albedo, specular finish and bindings independently of QA metadata."""
    code = "gate_glass_material_physical"
    errors = []
    glass = [m for m in world.materials if m.id == "window_glass"]
    specular = world.extensions.get("m12a", {}).get("glass_specular")
    metrics = {"specular": specular}
    if len(glass) != 1:
        errors.append("expected a single window_glass material")
    else:
        mat = glass[0]
        rgb = mat.base_color
        metrics.update(linear_rgb=list(rgb), roughness=mat.roughness, metallic=mat.metallic)
        if not all(0. <= x <= .04 for x in rgb) or max(rgb)-min(rgb) > .02:
            errors.append("glazing must be dark and weakly tinted")
        if mat.pbr_asset_id or mat.textures:
            errors.append("texture override on calibrated glass")
        if not .04 <= mat.roughness <= .08 or not 0. <= mat.metallic <= .2:
            errors.append("glazing must be glossy with low metallic response")
    if type(specular) not in (int, float) or not .7 <= specular <= 1.:
        errors.append("missing or invalid specular reflectance")

    buildings = {n.id for n in world.nodes if "building_body" in n.tags}
    glazed, invalid = set(), []
    panes = cars = 0
    for node in world.nodes:
        if "window_glass" in node.tags or "secondary_glass" in node.tags:
            panes += 1
            owner = node.semantic.attributes.get("building_id") if node.semantic else None
            if (owner not in buildings or node.material != "window_glass" or
                    node.geometry is None or node.semantic.cls != "building"):
                invalid.append(node.id)
            else:
                glazed.add(owner)
        if node.semantic and node.semantic.cls == "vehicle":
            # This exact tag selects the imported glass-slot override in UE.
            if "photoreal_vehicle" not in node.tags or getattr(node.geometry, "kind", None) != "asset":
                invalid.append(node.id)
            else:
                cars += 1
    if not glazed or buildings != glazed:
        errors.append("missing architectural glazing")
    if invalid:
        errors.append("incorrect building or vehicle glass bindings")
    metrics.update(buildings=len(buildings), glazed_buildings=len(glazed), panes=panes,
                   vehicle_override_targets=cars, invalid_nodes=invalid[:12])
    summary = ", ".join(errors) if errors else f"calibrated glass for {panes} panes and {cars} vehicles"
    return [Finding(code, "error" if errors else "info", summary, metrics)], metrics
