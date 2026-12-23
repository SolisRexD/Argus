"""Pure-Python UE5 editor build/capture kit compiler. No unreal import here."""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import numpy as np

from ...ir.geometry import heightfield_grid
from ...ir.io import content_hash
from ...ir.transforms import position, rotation
from ...utils import atomic_write
from ..base import Capabilities, EngineAdapter, negotiate
from .mesh_export import export_heightfield_obj, export_prism_obj, safe_name
from .strategy import _normal_flip, choose_strategy


def _world_scale(world, node):
    s = np.array(node.transform.s, float)
    cur = node
    while cur.parent != "root":
        cur = world.node(cur.parent)
        s *= np.array(cur.transform.s, float)
    return s


def _pbr_channels(record: dict | None) -> dict[str, str]:
    """Extract relative texture filenames for diffuse / roughness / metallic / normal."""
    if not record:
        return {}
    out: dict[str, str] = {}
    for f in record.get("files", []):
        rel = f.get("path", "")
        low = Path(rel).name.lower()
        if not low.endswith((".png", ".jpg", ".jpeg", ".exr", ".tga")):
            continue
        if any(k in low for k in ("diff", "albedo", "basecolor", "color")) and "base_color" not in out:
            out["base_color"] = Path(rel).name
        elif any(k in low for k in ("rough",)) and "roughness" not in out:
            out["roughness"] = Path(rel).name
        elif any(k in low for k in ("nor_dx", "normal_dx", "nor_gl", "normal_gl", "normal")) and "normal" not in out:
            out["normal"] = Path(rel).name
        elif any(k in low for k in ("arm", "orm", "ao_rough_metal")) and "arm" not in out:
            out["arm"] = Path(rel).name
    return out


class UE5Adapter(EngineAdapter):
    name = "ue5"

    def capabilities(self):
        return Capabilities("ue5", "UE5 editor Python build kit", True, True, False,
                            "CustomStencil semantic + RGB24 instance + R32f depth")

    def _catalog_doc(self) -> dict:
        p = Path("catalog/catalog.json")
        return json.loads(p.read_text("utf8")) if p.is_file() else {}

    def _records(self):
        return {a["asset_id"]: a for a in self._catalog_doc().get("assets", [])}

    def _referenced_asset_ids(self, world) -> set[str]:
        wanted = {r.asset_id for r in world.assets if r.rel_path}
        for m in world.materials:
            if m.pbr_asset_id:
                wanted.add(m.pbr_asset_id)
        if world.environment and world.environment.hdri_asset_id:
            wanted.add(world.environment.hdri_asset_id)
        return wanted

    def _bundle(self, world, out):
        doc = self._catalog_doc()
        roots = doc.get("roots", {})
        records = {a["asset_id"]: a for a in doc.get("assets", [])}
        managed = out / "assets"
        wanted = self._referenced_asset_ids(world)
        if managed.is_dir():
            for old in managed.iterdir():
                if old.is_dir() and old.name not in wanted:
                    shutil.rmtree(old)
        ref_map = {r.asset_id: r for r in world.assets}
        for aid in sorted(wanted):
            ref = ref_map.get(aid)
            rec = records.get(aid)
            rel_path = (ref.rel_path if ref and ref.rel_path else (rec or {}).get("rel_path"))
            root_var = (ref.root_var if ref and ref.root_var else (rec or {}).get("root_var"))
            if not rel_path:
                continue
            root = os.environ.get(root_var or "") or roots.get(root_var or "")
            if not root:
                raise ValueError(f"cannot resolve {root_var} for {aid}")
            src = Path(root) / rel_path
            dst = out / "assets" / aid
            if src.is_dir():
                shutil.copytree(src, dst, dirs_exist_ok=True)

    def _common(self, world, world_dir, out, bundle_assets):
        out.mkdir(parents=True, exist_ok=True)
        if bundle_assets:
            self._bundle(world, out)
        atomic_write(out / "world_spec.json",
                     json.dumps(world.model_dump(mode="json", by_alias=True), ensure_ascii=False, indent=2))
        for n in world.nodes:
            if n.geometry is not None and n.geometry.kind == "heightfield":
                dst = out / n.geometry.file
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(Path(world_dir) / n.geometry.file, dst)

    def _export_actor(self, world, world_dir, node, mesh_dir: Path) -> dict:
        t, q = world.world_pose(node)
        sc = _world_scale(world, node)
        g = node.geometry
        rec = {
            "id": node.id,
            "kind": g.kind,
            "geometry": g.model_dump(mode="json"),
            "position_ue_cm": position("ue5", t).tolist(),
            "rotation_ue_wxyz": rotation("ue5", q).tolist(),
            "scale_ir": sc.tolist(),
            "semantic_class": node.semantic.cls,
            "stencil": world.ontology.by_id()[node.semantic.cls].stencil,
            "instance_id": node.semantic.instance_id,
            "material": node.material,
        }
        if g.kind == "heightfield":
            h, xmin, ymin, dx, dy = heightfield_grid(world, node, world_dir)
            rel = f"meshes/{safe_name(node.id)}.obj"
            stats = export_heightfield_obj(h, xmin, ymin, dx, dy, mesh_dir / f"{safe_name(node.id)}.obj")
            rec.update(mesh_file=rel, mesh_baked_world=True, mesh_stats=stats)
        elif g.kind == "primitive" and g.shape == "prism":
            rel = f"meshes/{safe_name(node.id)}.obj"
            stats = export_prism_obj(g.polygon, g.holes, g.height, t, q, sc,
                                     mesh_dir / f"{safe_name(node.id)}.obj")
            rec.update(mesh_file=rel, mesh_baked_world=True, mesh_stats=stats)
        elif g.kind == "mesh":
            from ...ir.geometry import mesh_world_vertices, write_obj_mesh
            verts_m, faces = mesh_world_vertices(world, node, world_dir)
            rel = f"meshes/{safe_name(node.id)}.obj"
            # Export RH Z-up cm OBJ so UE 5.8 InterchangeOBJTranslator converts to UE5 LH-cm.
            atomic_write(mesh_dir / f"{safe_name(node.id)}.obj",
                         write_obj_mesh(verts_m * 100.0, faces, header=f"# Argus UE5 MeshGeom {node.id} (RH Z-up cm)"))
            rec.update(mesh_file=rel, mesh_baked_world=True,
                       mesh_stats={"vertices": int(len(verts_m)), "triangles": int(len(faces))})
        return rec

    def _materials_manifest(self, world, records: dict) -> list[dict]:
        out = []
        for m in world.materials:
            rec = records.get(m.pbr_asset_id) if m.pbr_asset_id else None
            out.append({
                "id": m.id,
                "base_color": list(m.base_color),
                "roughness": m.roughness,
                "metallic": m.metallic,
                "uv_scale_m": list(m.uv_scale_m),
                "pbr_asset_id": m.pbr_asset_id,
                "pbr_channels": _pbr_channels(rec),
                "normal_green_flip": _normal_flip(rec),
            })
        return out

    def _environment_manifest(self, world, records: dict) -> dict:
        env = world.environment
        if env is None:
            return {"sky": {}, "ambient": 0.6, "lights": []}
        sky: dict = {
            "color": list(env.sky) if env.sky is not None else None,
            "hdri_asset_id": env.hdri_asset_id,
            "sun_azimuth_deg": env.sun_azimuth_deg,
            "sun_elevation_deg": env.sun_elevation_deg,
        }
        hdri_id = env.hdri_asset_id
        if hdri_id and hdri_id in records:
            rec = records[hdri_id]
            hdr_file = rec.get("primary_file")
            if not hdr_file:
                hdr_file = next((Path(f["path"]).name for f in rec.get("files", [])
                                 if f["path"].lower().endswith((".hdr", ".exr"))), None)
            if hdr_file:
                sky["hdri_file"] = Path(hdr_file).name
        lights = []
        for li in env.lights:
            lights.append({
                "id": li.id,
                "kind": li.kind,
                "position_ue_cm": position("ue5", li.t).tolist(),
                "rotation_ue_wxyz": rotation("ue5", li.r_quat).tolist(),
                "color": list(li.color),
                "energy": li.energy,
                "size_cm": li.size * 100.0 if li.size else None,
            })
        return {"sky": sky, "ambient": env.ambient, "lights": lights}

    def compile(self, world, world_dir, out_dir, bundle_assets=False):
        out = Path(out_dir) / "ue5"
        self._common(world, world_dir, out, bundle_assets)
        mesh_dir = out / "meshes"
        mesh_dir.mkdir(parents=True, exist_ok=True)
        records = self._records()
        actors = [self._export_actor(world, world_dir, n, mesh_dir)
                  for n in world.nodes if n.geometry is not None]
        manifest = {
            "schema_version": "ue5_build_manifest/1.1",
            "world_id": world.meta.id,
            "world_hash": content_hash(world),
            "coordinate_contract": "positions=ir.transforms.position(ue5); rotations=ir.transforms.rotation(ue5); procedural_obj=rh_zup_cm(interchange_obj_to_ue5_lh_cm)",
            "actors": actors,
            "materials": self._materials_manifest(world, records),
            "environment": self._environment_manifest(world, records),
            "strategy": choose_strategy(world, {"asset_records": records}),
        }
        atomic_write(out / "ue_manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        here = Path(__file__).parent
        shutil.copyfile(here / "build_ue_scene.py", out / "build_ue_scene.py")
        shutil.copyfile(here / "capture_ue_episode.py", out / "capture_ue_episode.py")
        atomic_write(
            out / "RUN_UE5.md",
            "# UE5 M4b run\n\n"
            "1. Open UE5 (5.4 / 5.8) project with Python Editor Script Plugin enabled.\n"
            "2. Run `build_ue_scene.py` (imports glTF assets + procedural OBJ terrain/roads/prims + PBR/HDRI + 3 post-process truth materials).\n"
            "3. Wait for shader compile & World Partition warm-up, then run `capture_ue_episode.py`.\n"
            "4. Validate externally with `argus qa <world_dir> <dataset_dir> --episode <out>/episode`.\n",
        )
        return {
            "engine": "ue5",
            "files": [str(out / x) for x in ("ue_manifest.json", "build_ue_scene.py", "capture_ue_episode.py", "RUN_UE5.md")],
            "notes": negotiate(world, self.capabilities()),
            "run": "UE5 editor > Python Console > execfile(build_ue_scene.py)",
        }

    def compile_capture(self, world, world_dir, out_dir, plan, bundle_assets=False):
        base = self.compile(world, world_dir, out_dir, bundle_assets)
        out = Path(out_dir) / "ue5"
        converted = dict(plan)
        converted["poses"] = [
            {**p, "t_ir": p["t"], "r_quat_ir": p["r_quat"],
             "t": position("ue5", p["t"]).tolist(), "r_quat": rotation("ue5", p["r_quat"]).tolist()}
            for p in plan.get("poses", [])
        ]
        sensor = next(s for s in world.sensors if s.id == plan["poses"][0]["sensor_id"])
        converted["intrinsics"] = sensor.intrinsics.model_dump()
        converted["episode_meta"] = {
            "schema_version": "argus_episode/1.0",
            "world_hash": content_hash(world),
            "world_id": world.meta.id,
            "seed": world.meta.generator.seed,
            "sensors": {sensor.id: sensor.intrinsics.model_dump()},
            "depth": {"format": "exr_float32", "semantics": "z_buffer_meters", "invalid": "nan", "sky": "nan"},
            "streams": ["rgb", "semantic", "instance", "depth"],
            "orthophoto_interface": "argus.datasets.orthophoto.publish_photographic_ortho",
        }
        atomic_write(out / "capture_plan.json", json.dumps(converted, indent=2, ensure_ascii=False))
        base["files"].append(str(out / "capture_plan.json"))
        return base
