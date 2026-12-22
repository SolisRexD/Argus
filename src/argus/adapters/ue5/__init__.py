"""Pure-Python UE5 editor build/capture kit compiler. No unreal import here."""
from __future__ import annotations
import json
import os
import shutil
from pathlib import Path
import numpy as np
from ...ir.io import content_hash
from ...ir.transforms import position, rotation
from ...utils import atomic_write
from ..base import Capabilities, EngineAdapter, negotiate
from .strategy import choose_strategy


def _world_scale(world, node):
    s = np.array(node.transform.s, float); cur = node
    while cur.parent != "root":
        cur = world.node(cur.parent); s *= np.array(cur.transform.s, float)
    return s


def _actor(world, node):
    t, q = world.world_pose(node)
    return {"id": node.id, "kind": node.geometry.kind,
            "geometry": node.geometry.model_dump(mode="json"),
            "position_ue_cm": position("ue5", t).tolist(),
            "rotation_ue_wxyz": rotation("ue5", q).tolist(),
            "scale_ir": _world_scale(world, node).tolist(),
            "semantic_class": node.semantic.cls, "stencil": world.ontology.by_id()[node.semantic.cls].stencil,
            "instance_id": node.semantic.instance_id, "material": node.material}


class UE5Adapter(EngineAdapter):
    name = "ue5"
    def capabilities(self):
        return Capabilities("ue5", "UE5 editor Python build kit", True, True, False,
                            "CustomStencil semantic + RGB24 instance + R32f depth")
    def _records(self):
        p = Path("catalog/catalog.json")
        return {a["asset_id"]: a for a in json.loads(p.read_text("utf8")).get("assets", [])} if p.is_file() else {}
    def _bundle(self, world, out):
        roots = json.loads(Path("catalog/catalog.json").read_text("utf8")).get("roots", {}) if Path("catalog/catalog.json").is_file() else {}
        managed = out / "assets"; wanted = {r.asset_id for r in world.assets if r.rel_path}
        if managed.is_dir():
            for old in managed.iterdir():
                if old.is_dir() and old.name not in wanted: shutil.rmtree(old)
        for ref in world.assets:
            if not ref.rel_path: continue
            root = os.environ.get(ref.root_var or "") or roots.get(ref.root_var or "")
            if not root: raise ValueError(f"cannot resolve {ref.root_var} for {ref.asset_id}")
            src = Path(root) / ref.rel_path; dst = out / "assets" / ref.asset_id
            if src.is_dir(): shutil.copytree(src, dst, dirs_exist_ok=True)
    def _common(self, world, world_dir, out, bundle_assets):
        out.mkdir(parents=True, exist_ok=True)
        if bundle_assets: self._bundle(world, out)
        atomic_write(out / "world_spec.json", json.dumps(world.model_dump(mode="json", by_alias=True), ensure_ascii=False, indent=2))
        for n in world.nodes:
            if n.geometry is not None and n.geometry.kind == "heightfield":
                dst = out / n.geometry.file; dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(Path(world_dir) / n.geometry.file, dst)
    def compile(self, world, world_dir, out_dir, bundle_assets=False):
        out = Path(out_dir) / "ue5"; self._common(world, world_dir, out, bundle_assets)
        manifest = {"schema_version": "ue5_build_manifest/1.0", "world_id": world.meta.id,
                    "world_hash": content_hash(world), "coordinate_contract": "positions=ir.transforms.position(ue5); rotations=ir.transforms.rotation(ue5)",
                    "actors": [_actor(world, n) for n in world.nodes if n.geometry is not None],
                    "strategy": choose_strategy(world, {"asset_records": self._records()})}
        atomic_write(out / "ue_manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        here = Path(__file__).parent
        shutil.copyfile(here / "build_ue_scene.py", out / "build_ue_scene.py")
        shutil.copyfile(here / "capture_ue_episode.py", out / "capture_ue_episode.py")
        atomic_write(out / "RUN_UE5.md", "# UE5 M4b run\n\nOpen a UE5 project with Python Editor Script Plugin enabled, then run `build_ue_scene.py` in the editor. For capture, run `capture_ue_episode.py` after a capture plan has been compiled. M4a never launches UE.\n")
        return {"engine": "ue5", "files": [str(out / x) for x in ("ue_manifest.json", "build_ue_scene.py", "capture_ue_episode.py", "RUN_UE5.md")],
                "notes": negotiate(world, self.capabilities()), "run": "UE5 editor > Python Console > execfile(build_ue_scene.py)"}
    def compile_capture(self, world, world_dir, out_dir, plan, bundle_assets=False):
        base = self.compile(world, world_dir, out_dir, bundle_assets); out = Path(out_dir) / "ue5"
        converted = dict(plan)
        converted["poses"] = [{**p, "t_ir": p["t"], "r_quat_ir": p["r_quat"],
                               "t": position("ue5", p["t"]).tolist(), "r_quat": rotation("ue5", p["r_quat"]).tolist()}
                              for p in plan.get("poses", [])]
        sensor = next(s for s in world.sensors if s.id == plan["poses"][0]["sensor_id"])
        converted["intrinsics"] = sensor.intrinsics.model_dump()
        converted["episode_meta"] = {"schema_version": "argus_episode/1.0", "world_hash": content_hash(world),
            "world_id": world.meta.id, "seed": world.meta.generator.seed, "sensors": {sensor.id: sensor.intrinsics.model_dump()},
            "depth": {"format": "exr_float32", "semantics": "z_buffer_meters", "invalid": "nan", "sky": "nan"},
            "streams": ["rgb", "semantic", "instance", "depth"], "orthophoto_interface": "argus.datasets.orthophoto.publish_photographic_ortho"}
        atomic_write(out / "capture_plan.json", json.dumps(converted, indent=2, ensure_ascii=False))
        base["files"].append(str(out / "capture_plan.json")); return base
