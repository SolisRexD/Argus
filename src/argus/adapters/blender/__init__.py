"""Blender adapter: emits a self-contained bpy build kit (compile is pure Python)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from ...ir.io import content_hash
from ...utils import atomic_write
from ..base import Capabilities, EngineAdapter, negotiate


class BlenderAdapter(EngineAdapter):
    name = "blender"

    def capabilities(self) -> Capabilities:
        return Capabilities("blender", ".blend (bpy build kit)", True, True, False,
                            "object.pass_index = instance_id + Cycles object-index AOV")

    def compile(self, world, world_dir, out_dir, bundle_assets: bool = False) -> dict:
        out = Path(out_dir) / "blender"
        out.mkdir(parents=True, exist_ok=True)
        if bundle_assets:
            self._bundle(world, out)
        notes = negotiate(world, self.capabilities())
        atomic_write(out / "world_spec.json",
                     json.dumps(world.model_dump(mode="json", by_alias=True), ensure_ascii=False, indent=2))
        for n in world.nodes:
            if n.geometry is not None and n.geometry.kind == "heightfield":
                dst = out / n.geometry.file
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(Path(world_dir) / n.geometry.file, dst)
        tpl = Path(__file__).parent / "build_blender_template.py"
        shutil.copyfile(tpl, out / "build_blender.py")
        atomic_write(out / "RUN.md",
                     "# Run (Blender 4.x)\n\n"
                     "```bash\nblender --background --python build_blender.py\n"
                     "# or with the bpy wheel:  python build_blender.py\n```\n"
                     "Semantic truth: pass_index == instance_id; material name == sem_<class>.\n")
        return {"engine": "blender", "files": [str(out / "build_blender.py"), str(out / "world_spec.json")],
                "notes": notes, "run": "blender --background --python build_blender.py"}

    def compile_capture(self, world, world_dir, out_dir, plan: dict, bundle_assets: bool = False) -> dict:
        """Emit a multi-frame capture kit consuming an ObserverSampler plan."""
        import json
        import shutil
        out = Path(out_dir) / "blender_capture"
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
        here = Path(__file__).parent
        shutil.copyfile(here / "build_blender_template.py", out / "build_blender.py")
        shutil.copyfile(here / "capture_template.py", out / "capture.py")
        sensor = next(s for s in world.sensors if s.id == plan["poses"][0]["sensor_id"])
        full = dict(plan)
        full["intrinsics"] = sensor.intrinsics.model_dump()
        full.setdefault("samples", 16)
        full["episode_meta"] = {
            "schema_version": "argus_episode/1.0",
            "world_hash": content_hash(world),
            "world_id": world.meta.id,
            "seed": world.meta.generator.seed,
            "spec": plan.get("spec", {}),
            "sampler_stats": plan.get("stats", {}),
            "sensors": {sensor.id: sensor.intrinsics.model_dump()},
            "depth": {"format": "npy_float32", "semantics": "z_buffer_meters",
                      "invalid": "nan", "sky": "nan"},
            "streams": ["rgb", "semantic", "instance", "depth"],
        }
        atomic_write(out / "plan.json", json.dumps(full, ensure_ascii=False, indent=2))
        return {"engine": "blender", "files": [str(out / "capture.py"), str(out / "plan.json")],
                "notes": ["capture kit: blender --background --python capture.py"],
                "run": "blender --background --python capture.py"}

    def _bundle(self, world, out: Path):
        """Copy ONLY asset dirs referenced by this world (never the source library)."""
        import json
        import os
        import shutil
        roots = {}
        cat = Path("catalog/catalog.json")
        if cat.is_file():
            roots = json.loads(cat.read_text("utf-8")).get("roots", {})
        ids = {n.geometry.asset_id for n in world.nodes
               if n.geometry is not None and n.geometry.kind == "asset"}
        ids |= {m.pbr_asset_id for m in world.materials if m.pbr_asset_id}
        if world.environment and world.environment.hdri_asset_id:
            ids.add(world.environment.hdri_asset_id)
        managed = out / "assets"
        if managed.is_dir():
            for old in managed.iterdir():
                if old.is_dir() and old.name not in ids:
                    shutil.rmtree(old)  # adapter-owned bundle only; never source library
        for aid in sorted(ids):
            ref = next((a for a in world.assets if a.asset_id == aid), None)
            if ref is None or not ref.rel_path:
                raise ValueError(f"missing portable AssetRef for bundled asset {aid}")
            root = os.environ.get(ref.root_var or "") or roots.get(ref.root_var or "")
            if not root:
                raise ValueError(f"cannot resolve root for {ref.root_var}; set env or catalog roots")
            src = Path(root) / ref.rel_path
            dst = out / "assets" / ref.asset_id
            if src.is_dir():
                shutil.copytree(src, dst, dirs_exist_ok=True)
