"""Pure-Python UE5 editor build/capture kit compiler. No unreal import here."""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import numpy as np

from ...ir.geometry import heightfield_grid, load_obj_mesh, write_obj_mesh
from ...ir.io import content_hash
from ...ir.transforms import position, rotation
from ...utils import atomic_write, quat_from_yaw
from ..base import Capabilities, EngineAdapter, negotiate
from .mesh_export import (export_heightfield_obj, export_prism_obj, normalized_obj_sha256,
                          safe_name, _merge_obj_text, write_obj_flat_normals)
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
        elif any(k in low for k in ("ambient_occlusion", "occlusion", "_ao", "ao_")) and "ao" not in out:
            out["ao"] = Path(rel).name
        elif any(k in low for k in ("displacement", "height", "depth")) and "height" not in out:
            out["height"] = Path(rel).name
        elif any(k in low for k in ("arm", "orm", "ao_rough_metal")) and "arm" not in out:
            out["arm"] = Path(rel).name
    return out


def _water_depth_texture(world, world_dir, out):
    """Sample the water triangles and the carved DTM at identical ENU vertices."""
    from PIL import Image
    from ...ir.geometry import mesh_world_vertices, rasterize_mesh_top_z

    ground = next(n for n in world.nodes if getattr(n.geometry, "kind", None) == "heightfield")
    h, x0, y0, dx, dy = heightfield_grid(world, ground, world_dir)
    x = x0 + dx * np.arange(h.shape[1])
    y = y0 + dy * np.arange(h.shape[0])
    depth = np.zeros_like(h)
    for n in world.nodes:
        if "water" in n.tags and getattr(n.geometry, "kind", None) == "mesh":
            v, f = mesh_world_vertices(world, n, world_dir)
            elevation = rasterize_mesh_top_z(v, f, x, y)
            np.fmax(depth, elevation - h, out=depth)
    k = np.clip(depth / 1.6, 0., 1.)
    rel = "attachments/biome/water_depth.png"
    Image.fromarray(np.rint(255 * k*k*(3-2*k)).astype(np.uint8)).convert("RGB").save(out / rel)
    return rel


def _surface_contract(world, world_dir, out, manifest):
    dimensions = {a.asset_id: a.dimensions_m for a in world.assets}
    for actor in manifest["actors"]:
        if actor["kind"] == "asset" and "decal" not in actor["tags"]:
            actor["asset_dimensions_m"] = dimensions[actor["geometry"]["asset_id"]]
    manifest["water_material"].update(depth_map=_water_depth_texture(world, world_dir, out),
                                      base_color=[.012, .066, .085], roughness=.13, specular=.52)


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
                if n.geometry.splatmap_file:
                    splat_src = Path(world_dir) / n.geometry.splatmap_file
                    splat_dst = out / n.geometry.splatmap_file
                    splat_dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(splat_src, splat_dst)
                    # UE imports PNG/TGA textures directly. Keep the IR
                    # float32 attachment as the source of truth and provide a
                    # lossless 8-bit visualization/weight texture for the
                    # runtime material graph.
                    try:
                        from PIL import Image
                        splat = np.load(splat_src, allow_pickle=False)
                        Image.fromarray(np.clip(np.rint(splat * 255.0), 0, 255).astype(np.uint8), mode="RGBA").save(
                            splat_dst.with_suffix(".png"))
                    except Exception as exc:
                        raise RuntimeError(f"failed to materialize terrain splatmap {splat_src}: {exc}") from exc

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
            "tags": list(node.tags),
        }
        if "facade_detail" in node.tags:
            rec["facade_owner"] = node.semantic.attributes["building_id"]
        # M13 also uses the word ``decal`` for tiny baked road-wear prisms.
        # Only ArtLibrary decal slots have channel files and should become a
        # UE Deferred DecalActor.  Keeping the geometry decals as normal
        # static meshes preserves their semantic/instance truth.
        if ("decal" in node.tags and "m11" in world.extensions
                and node.semantic.attributes.get("decal_asset_id")):
            attrs = node.semantic.attributes
            rec["decal_channels"] = attrs["decal_channels"]
            rec["decal_size_m"] = attrs["decal_size_m"]
            rec["decal_normal_ue"] = (position("ue5", attrs["decal_normal"]) / 100).tolist()
        if g.kind == "heightfield":
            h, xmin, ymin, dx, dy = heightfield_grid(world, node, world_dir)
            rel = f"meshes/{safe_name(node.id)}.obj"
            stats = export_heightfield_obj(h, xmin, ymin, dx, dy, mesh_dir / f"{safe_name(node.id)}.obj")
            rec.update(mesh_file=rel, mesh_baked_world=True, mesh_stats=stats,
                       splatmap_file=g.splatmap_file,
                       splat_channels=list(g.splat_channels))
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

    @staticmethod
    def _is_infra(rec: dict) -> bool:
        classes = {"road", "curb_border", "sidewalk", "crosswalk", "road_marking"}
        return rec.get("semantic_class") in classes or "water" in set(rec.get("tags", []))

    @staticmethod
    def _rotate_xy(vertices: np.ndarray, yaw: float) -> np.ndarray:
        """Rotate RH Z-up metre vertices around +Z."""
        c, s = float(np.cos(yaw)), float(np.sin(yaw))
        out = np.asarray(vertices, dtype=float).copy()
        out[:, 0] = c * vertices[:, 0] - s * vertices[:, 1]
        out[:, 1] = s * vertices[:, 0] + c * vertices[:, 1]
        return out

    @classmethod
    def _local_mesh_frame(cls, vertices_cm: np.ndarray, yaw: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Return local vertices, world base centre and local metre dimensions.

        Procedural OBJ vertices are exported in centimetres.  The optimizer is
        deliberately explicit about converting back to IR metres before it
        computes the local frame.  This keeps the runtime actor transform in
        the same units as the IR and prevents the historical 100x placement
        and scale error.
        """
        vertices_m = np.asarray(vertices_cm, dtype=float) * 0.01
        local = cls._rotate_xy(vertices_m, -float(yaw))
        lo, hi = local.min(axis=0), local.max(axis=0)
        center_local = np.array([(lo[0] + hi[0]) * 0.5,
                                 (lo[1] + hi[1]) * 0.5,
                                 lo[2]], dtype=float)
        center_world = cls._rotate_xy(center_local[None, :], float(yaw))[0]
        dims = np.maximum(hi - lo, 1e-6)
        return local, center_world, dims

    def _optimize_meshes(self, actors: list[dict], mesh_dir: Path,
                         world_token: str | None = None) -> tuple[dict, list[dict]]:
        """Deduplicate process meshes and batch static infrastructure.

        Baked-world meshes retain their original actor records and instance IDs.
        Batch metadata records the member mapping so the UE runtime can choose a
        single static import for background infrastructure while preserving IR
        truth for all members.
        """
        by_key: dict[tuple[str, str], list[dict]] = {}
        for rec in actors:
            if rec.get("mesh_file") and self._is_infra(rec):
                by_key.setdefault((rec.get("semantic_class", ""), rec.get("material") or ""), []).append(rec)

        # A world token is part of every generated package name.  The editor
        # project is reused across scenes, so a semantic-only batch name can
        # otherwise resolve to the previous world's StaticMesh asset.
        token = safe_name(str(world_token or "shared"))
        infra_batches: list[dict] = []
        consumed: set[Path] = set()
        for (semantic, material), members in sorted(by_key.items()):
            if len(members) < 2:
                continue
            paths = [mesh_dir / Path(m["mesh_file"]).name for m in members]
            if not all(p.is_file() for p in paths):
                continue
            batch_id = safe_name(f"infra_{token}_{semantic}_{material or 'default'}")
            out_path = mesh_dir / f"{batch_id}.obj"
            stats = _merge_obj_text(paths, out_path)
            member_ids = [m["id"] for m in members]
            infra_batches.append({
                "batch_id": batch_id,
                "semantic_class": semantic,
                "material": material,
                "mesh_path": f"meshes/{out_path.name}",
                "instance_ids": member_ids,
                "source_node_ids": member_ids,
                "mesh_stats": stats,
            })
            # Keep the first actor as the physical batch representative. Other
            # records carry the mapping but do not cause duplicate geometry.
            members[0]["mesh_file"] = f"meshes/{out_path.name}"
            members[0]["infra_batch_id"] = batch_id
            for member in members[1:]:
                old = mesh_dir / Path(member["mesh_file"]).name
                member["mesh_file"] = f"meshes/{out_path.name}"
                member["infra_batch_id"] = batch_id
                member["infra_batch_member"] = True
                consumed.add(old)
            # The merged OBJ is the only package consumed by UE. Remove the
            # representative source as well so stale world-neutral filenames
            # cannot survive a rebuild or be mistaken for a valid asset.
            consumed.add(paths[0])

        for p in consumed:
            if p.is_file():
                p.unlink()

        # M6 lot/rock/fence meshes are authored in world coordinates. Their
        # different placements and dimensions would make every OBJ hash unique
        # even when the underlying shape family is the same. Normalize the
        # opt-in M7 families to a unit template and carry placement, size and
        # heading on the Actor record. This preserves one truth Actor per node
        # while allowing UE to import a small shared mesh pool.
        groups: dict[tuple, list[dict]] = {}
        for rec in actors:
            if not rec.get("mesh_file") or rec.get("infra_batch_id"):
                continue
            tags = set(rec.get("tags", []))
            if rec.get("id", "").startswith("lot_") and "roof" in tags:
                key = ("lot", tuple(sorted(t for t in tags if t.startswith("roof_") or t in {"roof", "gable", "hip"})))
            elif "scree" in tags:
                key = ("scree",)
            elif "pebble" in tags:
                key = ("pebble",)
            elif rec.get("semantic_class") == "fence" and "swept_profile" not in tags:
                key = ("fence", rec.get("material") or "default")
            else:
                continue
            groups.setdefault(key, []).append(rec)

        normalized_keep: set[Path] = set()
        for key, members in groups.items():
            if len(members) < 2:
                continue
            source_paths = [mesh_dir / Path(m["mesh_file"]).name for m in members]
            if not all(p.is_file() for p in source_paths):
                continue
            cv_cm, cf = load_obj_mesh(source_paths[0])
            if len(cv_cm) == 0 or len(cf) == 0:
                continue
            cfoot = members[0].get("geometry", {}).get("footprint") or []
            cang = (np.arctan2(float(cfoot[1][1] - cfoot[0][1]),
                               float(cfoot[1][0] - cfoot[0][0])) if len(cfoot) > 1 else 0.0)
            cv_local, _, cdims = self._local_mesh_frame(cv_cm, cang)
            cmin, cmax = cv_local.min(axis=0), cv_local.max(axis=0)
            ccenter = np.array([(cmin[0] + cmax[0]) * .5,
                                (cmin[1] + cmax[1]) * .5, cmin[2]])
            unit = (cv_local - ccenter) / cdims
            digest = normalized_obj_sha256(source_paths[0])[:16]
            template = mesh_dir / f"template_{token}_{safe_name('_'.join(map(str, key)))}_{digest}.obj"
            # Roof templates use independent face vertices so UE5 receives
            # hard planar normals instead of a smoothed ridge. Other shared
            # families retain the legacy compact writer.
            if key[0] == "lot":
                template_text = write_obj_flat_normals(
                    unit * 100.0, cf,
                    header="# Argus UE5 normalized roof mesh (RH Z-up cm; flat normals; planar vt)"
                )
            else:
                template_text = write_obj_mesh(
                    unit * 100.0, cf,
                    header="# Argus UE5 normalized shared mesh (RH Z-up cm; planar vt)"
                )
            atomic_write(template, template_text)
            normalized_keep.add(template)
            for rec, path in zip(members, source_paths):
                v_cm, _ = load_obj_mesh(path)
                if len(v_cm) == 0:
                    continue
                foot = rec.get("geometry", {}).get("footprint") or []
                ang = (np.arctan2(float(foot[1][1] - foot[0][1]),
                                  float(foot[1][0] - foot[0][0])) if len(foot) > 1 else cang)
                _, center_m, local_dims_m = self._local_mesh_frame(v_cm, ang)
                rec["position_ue_cm"] = position("ue5", center_m).tolist()
                rec["rotation_ue_wxyz"] = rotation("ue5", quat_from_yaw(float(ang))).tolist()
                rec["scale_ir"] = local_dims_m.tolist()
                rec["mesh_file"] = f"meshes/{template.name}"
                rec["mesh_baked_world"] = False
                rec["mesh_normalized"] = True
            for path in source_paths:
                if path not in normalized_keep and path.is_file():
                    path.unlink()

        # Content-address remaining process meshes. Asset glTFs are not here and
        # therefore remain independently referenced by AssetGeom records.
        hashes: dict[str, dict] = {}
        seen: dict[str, Path] = {}
        rec_info: list[tuple[dict, Path, str]] = []
        file_hashes = {}
        for rec in actors:
            rel = rec.get("mesh_file")
            if not rel:
                continue
            path = mesh_dir / Path(rel).name
            if path.is_file():
                if path not in file_hashes:
                    file_hashes[path] = normalized_obj_sha256(path)
                rec_info.append((rec, path, file_hashes[path]))
        # Pick one content-addressed file per digest before deleting any source,
        # so every actor sharing a mesh receives a valid final path.
        for rec, path, digest in rec_info:
            if digest in seen:
                continue
            key = digest[:16]
            target = path if rec.get("infra_batch_id") else mesh_dir / f"mesh_{token}_{key}.obj"
            if target != path:
                shutil.copyfile(path, target)
            seen[digest] = target
            hashes[key] = {"path": f"meshes/{target.name}", "sha256": digest,
                           "source_node_ids": [],
                           "vertex_count": rec.get("mesh_stats", {}).get("vertices", 0),
                           "face_count": rec.get("mesh_stats", {}).get("triangles", 0)}
        for rec, path, digest in rec_info:
            target = seen[digest]
            if path != target and path.is_file():
                path.unlink()
            key = digest[:16]
            hashes[key]["source_node_ids"].append(rec["id"])
            rec["mesh_file"] = f"meshes/{target.name}"
            rec["mesh_dedup_key"] = key
        node_map = {rec["id"]: rec["mesh_dedup_key"] for rec in actors if rec.get("mesh_dedup_key")}
        return {"algorithm": "sha256-normalized-obj", "meshes": hashes,
                "node_to_mesh_key": node_map}, infra_batches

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

    @staticmethod
    def _m13_weather_contract(world) -> dict:
        """Return the small root-level weather contract consumed by UE5."""
        ext = world.extensions.get("m13") or {}
        preset = str(ext.get("weather_preset", "daylight_dry"))
        wetness = 0.78 if preset in {"overcast_wet", "rain", "wet"} else 0.0
        return {
            "weather_preset": preset,
            "wetness": wetness,
            "m13_lumen": bool(ext.get("m13_lumen", True)),
            "capture_normal": bool(ext.get("capture_normal", True)),
            "weather": {
                "preset": preset,
                "wetness": wetness,
                "cloud_coverage": 0.82 if wetness else 0.28,
                "sun_intensity": 3.2 if wetness else 5.0,
                "sky_intensity": 1.65 if wetness else 2.05,
                "fog_density": 0.0018 if wetness else 0.00035,
            },
        }

    def compile(self, world, world_dir, out_dir, bundle_assets=False):
        out = Path(out_dir) / "ue5"
        self._common(world, world_dir, out, bundle_assets)
        mesh_dir = out / "meshes"
        mesh_dir.mkdir(parents=True, exist_ok=True)
        records = self._records()
        actors = [self._export_actor(world, world_dir, n, mesh_dir)
                  for n in world.nodes if n.geometry is not None]
        if "m11" in world.extensions:
            from .vehicle import assemble_vehicle
            from .crosswalk import align_crosswalks
            align_crosswalks(world, world_dir, actors)
            # A building owns one ID and one instanced cube component per finish.
            bodies = {a["id"]: a for a in actors if "building_body" in a["tags"]}
            for a in actors:
                if "facade_owner" in a:
                    groups = bodies[a["facade_owner"]].setdefault("facade_instances", {})
                    groups.setdefault(a["material"], []).append({
                        "id": a["id"], "position": a["position_ue_cm"], "rotation": a["rotation_ue_wxyz"],
                        "scale": (np.array(a["geometry"]["size"]) * a["scale_ir"]).tolist(),
                    })
            actors = [a for a in actors if "facade_owner" not in a]
            vehicle_paths = {}
            for a in actors:
                if "photoreal_vehicle" not in a["tags"]:
                    continue
                aid = a["geometry"]["asset_id"]
                if aid not in vehicle_paths:
                    ref = records[aid]
                    root = os.environ.get(ref["root_var"]) or self._catalog_doc()["roots"][ref["root_var"]]
                    glb = assemble_vehicle(Path(root) / ref["mesh_rel_path"], out / "vehicles")
                    vehicle_paths[aid] = glb.relative_to(out).as_posix()
        m7_mode = "palimpsest" in world.extensions
        world_hash = content_hash(world)
        world_token = world_hash[:12]
        mesh_dedup, infra_batches = self._optimize_meshes(actors, mesh_dir, world_token) if m7_mode else (
            {"algorithm": "sha256-normalized-obj", "meshes": {}, "node_to_mesh_key": {}}, [])
        manifest = {
            "schema_version": "ue5_build_manifest/1.2" if m7_mode else "ue5_build_manifest/1.1",
            "world_id": world.meta.id,
            "world_hash": world_hash,
            "coordinate_contract": "positions=ir.transforms.position(ue5); rotations=ir.transforms.rotation(ue5); procedural_obj=rh_zup_cm(interchange_obj_to_ue5_lh_cm)",
            "actors": actors,
            "materials": self._materials_manifest(world, records),
            "environment": self._environment_manifest(world, records),
            "strategy": choose_strategy(world, {"asset_records": records}),
        }
        if "m11" in world.extensions:
            manifest["vehicle_files"] = vehicle_paths
        if "m12a" in world.extensions:
            manifest["m12a"] = world.extensions["m12a"]
        if "m13" in world.extensions:
            m13 = dict(world.extensions["m13"])
            manifest["m13"] = m13
            # Keep weather controls at the manifest root as well as in the
            # provenance extension.  The UE runtime consumes this small,
            # engine-facing contract before it creates any material graph.
            manifest.update(self._m13_weather_contract(world))
        if "m13_lumen" in world.extensions:
            manifest["m13_lumen"] = world.extensions["m13_lumen"]
        if m7_mode:
            manifest.update({"mesh_dedup": mesh_dedup, "infra_batches": infra_batches,
                             "water_material": {"base_color": [0.03, 0.18, 0.24], "roughness": 0.06,
                                                 "specular": 0.90, "metallic": 0.0, "uv_scale_m": 8.0}})
        terrain = next((a for a in actors if a.get("kind") == "heightfield" and a.get("splatmap_file")), None)
        if terrain:
            if "water_material" in manifest:
                _surface_contract(world, world_dir, out, manifest)
            manifest["terrain_splatmap"] = {
                "file": str(Path(terrain["splatmap_file"]).with_suffix(".png")).replace("\\", "/"),
                "channels": terrain.get("splat_channels", []),
                "source": terrain["splatmap_file"],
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
        if "m12a" in world.extensions or "m13" in world.extensions:
            converted["episode_meta"]["streams"].append("normal")
        if plan.get("spec", {}).get("kind") == "trajectory_video":
            if "m12a" not in world.extensions and "m13" not in world.extensions:
                raise ValueError("trajectory_video requires five-stream M12-A/M13 capture")
            converted["episode_meta"]["video"] = {**plan["spec"], "frame_count": len(plan["poses"])}
        atomic_write(out / "capture_plan.json", json.dumps(converted, indent=2, ensure_ascii=False))
        base["files"].append(str(out / "capture_plan.json"))
        return base
