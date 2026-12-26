"""UE5 capability negotiation and render-truth channel planning (offline)."""
from __future__ import annotations
from ..base import UnsupportedWorld

DEFAULT_CAPS = {"custom_stencil": True, "instance_rgb24": True, "depth_exr": True,
                "interchange": True, "directx_normal": True, "world_partition": True,
                "mesh_dedup": True, "infra_batches": True}


def _normal_flip(record):
    names = [f.get("path", "").lower() for f in (record or {}).get("files", [])]
    if any("normal_dx" in n or "nor_dx" in n or "normaldirectx" in n for n in names): return False
    if any("normal_gl" in n or "nor_gl" in n or "normalopengl" in n for n in names): return True
    # glTF 2.0 tangent-space normal maps are OpenGL +Y by specification.
    return True if (record or {}).get("mesh_rel_path") else None


def choose_strategy(world, caps=None):
    c = {**DEFAULT_CAPS, **(caps or {})}
    required = ("custom_stencil", "instance_rgb24", "depth_exr", "interchange")
    missing = [k for k in required if not c.get(k)]
    if missing: raise UnsupportedWorld(f"UE5 capabilities missing: {missing}")
    records = c.get("asset_records", {})
    semantic = {"encoding": "custom_stencil_uint8", "background": 0, "unknown": 250,
                "range": [1, 249], "runtime_fallback": "unknown",
                "classes": [{"id": x.id, "stencil": x.stencil, "color": list(x.color)} for x in world.ontology.classes]}
    instance = {"encoding": "primitive_data_rgb24", "background": 0, "unknown": 250,
                "id_to_rgb": "r=id&255;g=(id>>8)&255;b=(id>>16)&255"}
    assets = []
    for ref in world.assets:
        rec = records.get(ref.asset_id)
        assets.append({"asset_id": ref.asset_id, "rel_path": ref.rel_path, "mesh_rel_path": ref.mesh_rel_path,
                       "import": "Interchange", "normal_green_flip": _normal_flip(rec),
                       "normal_convention": "DirectX -Y after optional OpenGL +Y green inversion",
                       "license_tier": (rec or {}).get("license_tier")})
    return {"schema_version": "ue5_capture_strategy/1.0", "semantic": semantic, "instance": instance,
            "depth": {"format": "exr_float32", "semantics": "z_buffer_meters", "invalid": "nan", "sky": "nan",
                      "render_target": "R32f", "units": "metres"},
            "render_targets": {"rgb": {"format": "RGBA8", "srgb": True}, "semantic": {"format": "RGBA8", "srgb": False},
                               "instance": {"format": "RGBA8", "srgb": False}, "depth": {"format": "R32f", "srgb": False}},
            "assets": assets, "mesh_policy": {"dedup": bool(c.get("mesh_dedup", True)),
                                                "infrastructure_batches": bool(c.get("infra_batches", True)),
                                                "truth": "per_actor_instance_id"},
            "world_partition": {"enabled": c.get("world_partition", True), "warmup_required": True},
            "capabilities": {k: v for k, v in c.items() if k != "asset_records"}}
