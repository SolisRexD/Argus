"""Isaac Sim / OpenUSD adapter (M2 loop B): pure-Python compile to standards USD.

Emits .usda with UsdGeom meshes/prims, UsdPhysics collision + material friction,
and SemanticsAPI class labels (+ argus:instance_id). Validated by tools/usd_validate.py
where pxr/Isaac exists (lab-09 isaac container); structural tests lock it elsewhere.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from ..ir.geometry import effective_geometry, heightfield_grid
from ..utils import atomic_write
from .base import Capabilities, EngineAdapter, negotiate


class IsaacSimAdapter(EngineAdapter):
    name = "isaacsim"

    def capabilities(self) -> Capabilities:
        return Capabilities("isaacsim", "OpenUSD (.usda)", True, True, False,
                            "SemanticsAPI class + argus:instance_id; UsdPhysicsMaterialAPI friction")

    def compile(self, world, world_dir, out_dir) -> dict:
        out = Path(out_dir) / "isaacsim"
        out.mkdir(parents=True, exist_ok=True)
        notes = negotiate(world, self.capabilities())
        hf = next((n for n in world.nodes if n.geometry is not None and n.geometry.kind == "heightfield"), None)
        lines = ['#usda 1.0', '(', '    defaultPrim = "World"', '    upAxis = "Z"',
                 '    metersPerUnit = 1', ')', '', 'def Xform "World" {']
        if hf is not None:
            h, xmin, ymin, dx, dy = heightfield_grid(world, hf, world_dir)
            step = 2
            hs = h[::step, ::step]
            ny, nx = hs.shape
            xs = xmin + np.arange(nx) * dx * step
            ys = ymin + np.arange(ny) * dy * step
            X, Y = np.meshgrid(xs, ys)
            pts = np.stack([X.ravel(), Y.ravel(), hs.ravel()], axis=1)
            idx = np.arange(nx * ny).reshape(ny, nx)
            a, b = idx[:-1, :-1].ravel(), idx[:-1, 1:].ravel()
            c = idx[1:, 1:].ravel()
            e = idx[1:, :-1].ravel()
            tris = np.concatenate([np.stack([a, b, c], 1), np.stack([a, c, e], 1)])
            lines.append('    def Mesh "terrain" (')
            lines.append('        prepend apiSchemas = ["SemanticsAPI", "PhysicsCollisionAPI", "SemanticsLabelsAPI:argus"]')
            lines.append('    ) {')
            lines.append('        string semantics:semanticType = "class"')
            lines.append('        string semantics:semanticData = "terrain"')
            lines.append('        token[] semantics:labels:argus = ["class:terrain", "instance:terrain"]')
            lines.append(f'        custom int argus:instance_id = {hf.semantic.instance_id}')
            lines.append(f'        point3f[] points = [{", ".join(f"({p[0]:.4f}, {p[1]:.4f}, {p[2]:.4f})" for p in pts)}]')
            lines.append(f'        int[] faceVertexCounts = [{", ".join(["3"] * len(tris))}]')
            lines.append(f'        int[] faceVertexIndices = [{", ".join(str(i) for i in tris.ravel())}]')
            lines.append(f'        float3[] extent = [({pts[:,0].min():.4f}, {pts[:,1].min():.4f}, {pts[:,2].min():.4f}), '
                         f'({pts[:,0].max():.4f}, {pts[:,1].max():.4f}, {pts[:,2].max():.4f})]')
            lines.append('    }')
        tf = world.extensions.get("terrain_field", {})
        mats = {"default": 0.6}
        for z in tf.get("friction_zones", []):
            mats[z["label"]] = z["mu"]
        for name, mu in mats.items():
            lines.append(f'    def Material "m_{name}" (')
            lines.append('        prepend apiSchemas = ["PhysicsMaterialAPI"]')
            lines.append('    ) {')
            lines.append(f'        float physics:staticFriction = {mu}')
            lines.append(f'        float physics:dynamicFriction = {mu * 0.9}')
            lines.append('    }')
        for n in world.nodes:
            g = effective_geometry(world, n)
            if g is None or g.kind != "primitive" or (hf is not None and n.id == hf.id):
                continue
            t, q = world.world_pose(n)
            sc = n.transform.s
            prim = "Cube" if g.shape in ("box", "prism") else "Cylinder"
            pname = "".join(c if (c.isalnum() or c == "_") else "_" for c in n.id)
            lines.append(f'    def {prim} "{pname}" (')
            schemas = ["SemanticsAPI", "PhysicsCollisionAPI", "SemanticsLabelsAPI:argus"]
            if n.material in mats:
                schemas.append("MaterialBindingAPI")
            lines.append(f'        prepend apiSchemas = [{", ".join(chr(34) + s + chr(34) for s in schemas)}]')
            lines.append('    ) {')
            if g.shape == "box":
                lines.append(f'        double size = 1')
                lines.append(f'        double3 xformOp:scale = ({g.size[0]*sc[0]:.4f}, {g.size[1]*sc[1]:.4f}, {g.size[2]*sc[2]:.4f})')
            elif g.shape == "prism":
                minx = min(p[0] for p in g.polygon); maxx = max(p[0] for p in g.polygon)
                miny = min(p[1] for p in g.polygon); maxy = max(p[1] for p in g.polygon)
                lines.append(f'        double size = 1')
                lines.append(f'        double3 xformOp:scale = ({maxx-minx:.4f}, {maxy-miny:.4f}, {g.height:.4f})')
                t = ((minx + maxx) / 2, (miny + maxy) / 2, t[2] + g.height / 2)
            else:
                lines.append(f'        double radius = {g.radius*max(sc[0],sc[1]):.4f}')
                lines.append(f'        double height = {g.height*sc[2]:.4f}')
            lines.append(f'        double3 xformOp:translate = ({t[0]:.4f}, {t[1]:.4f}, {t[2]:.4f})')
            lines.append(f'        quatd xformOp:orient = ({q[0]:.6f}, {q[1]:.6f}, {q[2]:.6f}, {q[3]:.6f})')
            if g.shape == "cylinder":
                lines.append('        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:orient"]')
            else:
                lines.append('        uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:orient", "xformOp:scale"]')
            lines.append(f'        string semantics:semanticType = "class"')
            lines.append(f'        string semantics:semanticData = "{n.semantic.cls}"')
            lines.append(f'        custom int argus:instance_id = {n.semantic.instance_id}')
            lines.append(f'        token[] semantics:labels:argus = ["class:{n.semantic.cls}", "instance:{n.semantic.instance_id}"]')
            mat = n.material if n.material in mats else "default"
            lines.append(f'        rel material:binding:physics = </World/m_{mat}>')
            lines.append('    }')
        hmax = float(h.max()) if hf is not None else 0.0
        spawns = tf.get("spawn_zones", [])
        if spawns:
            cx = sum(p[0] for p in spawns[0]) / len(spawns[0])
            cy = sum(p[1] for p in spawns[0]) / len(spawns[0])
            lines.append('    def Xform "robot_spawn" {')
            lines.append(f'        double3 xformOp:translate = ({cx:.4f}, {cy:.4f}, {hmax + 0.5:.4f})')
            lines.append('        uniform token[] xformOpOrder = ["xformOp:translate"]')
            lines.append('    }')
        lines.append('}')
        atomic_write(out / "world.usda", "\n".join(lines) + "\n")
        atomic_write(out / "RUN.md", "# Isaac Sim\n\nLoad world.usda as stage; semantics via SemanticsAPI.\n"
                                    "Validate: python tools/usd_validate.py <out>/isaacsim/world.usda (needs pxr)\n")
        return {"engine": "isaacsim", "files": [str(out / "world.usda")], "notes": notes,
                "run": "isaac-sim load stage world.usda"}
