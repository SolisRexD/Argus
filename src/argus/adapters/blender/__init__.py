"""Blender adapter: emits a self-contained bpy build kit (compile is pure Python)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from ...utils import atomic_write
from ..base import Capabilities, EngineAdapter, negotiate


class BlenderAdapter(EngineAdapter):
    name = "blender"

    def capabilities(self) -> Capabilities:
        return Capabilities("blender", ".blend (bpy build kit)", True, True, False,
                            "object.pass_index = instance_id + Cycles object-index AOV")

    def compile(self, world, world_dir, out_dir) -> dict:
        out = Path(out_dir) / "blender"
        out.mkdir(parents=True, exist_ok=True)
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
