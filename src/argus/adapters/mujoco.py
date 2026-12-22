"""MuJoCo adapter (M2 loop B): MJCF with hfield + feature geoms + friction materials.

hfield normalization: content in [0,1], size=(rx, ry, elevation_range, -hmin) so
surface z = hmin + content*range. Grid orientation is locked by the mj_ray probe
(tools/mujoco_smoke.py) against HeightFieldOracle (Y-flip / half-cell traps).
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from ..ir.geometry import effective_geometry, heightfield_grid
from ..utils import atomic_write
from .base import Capabilities, EngineAdapter, negotiate


class MuJoCoAdapter(EngineAdapter):
    name = "mujoco"

    def capabilities(self) -> Capabilities:
        return Capabilities("mujoco", "MJCF", True, False, True,
                            "geom-name semantics sidecar + material friction")

    def compile(self, world, world_dir, out_dir) -> dict:
        out = Path(out_dir) / "mujoco"
        out.mkdir(parents=True, exist_ok=True)
        notes = negotiate(world, self.capabilities())
        hf = next((n for n in world.nodes if n.geometry is not None and n.geometry.kind == "heightfield"), None)
        mats = {"ground": 0.8, "rock": 0.8, "gravel": 0.45, "smooth": 0.18}
        tf = world.extensions.get("terrain_field", {})
        for z in tf.get("friction_zones", []):
            mats[z["label"]] = z["mu"]
        asset = []
        geoms = []
        sem = {}
        if hf is not None:
            h, xmin, ymin, dx, dy = heightfield_grid(world, hf, world_dir)
            ny, nx = h.shape
            hmin, hmax = float(h.min()), float(h.max())
            hmin_pad = min(hmin, -0.01)      # surface z = geom_pos_z + content*elev
            rng = max(hmax - hmin_pad, 1e-6)
            content = ((h - hmin_pad) / rng).ravel()  # rows=y (nrow=ny); mj_ray probe-locked
            # MuJoCo >=3.2/4.x raw hfield file: int32 (nrow, ncol) header + float32 data
            with (out / "terrain.hfield.bin").open("wb") as f:
                np.array([ny, nx], dtype=np.int32).tofile(f)
                content.astype(np.float32).tofile(f)
            asset.append(f'<hfield name="terrain" size="{hf.geometry.size[0]/2} {hf.geometry.size[1]/2} '
                         f'{rng} 0.01" content_type="raw" file="terrain.hfield.bin"/>')
            geoms.append(f'<geom name="terrain" type="hfield" hfield="terrain" material="m_ground" pos="0 0 {hmin_pad}"/>')
            sem["terrain"] = {"class": "terrain", "instance_id": hf.semantic.instance_id}
        if hf is None:
            hmax = 0.0
        for name, mu in mats.items():
            asset.append(f'<material name="m_{name}" rgba="0.6 0.6 0.6 1"/>')
        for n in world.nodes:
            g = effective_geometry(world, n)
            if g is None or g.kind != "primitive" or (hf is not None and n.id == hf.id):
                continue
            t, q = world.world_pose(n)
            sc = n.transform.s
            mat = n.material or "rock"
            mu = mats.get(mat, 0.8)
            if g.shape == "box":
                geoms.append(f'<geom name="{n.id}" type="box" size="{g.size[0]/2*sc[0]} {g.size[1]/2*sc[1]} {g.size[2]/2*sc[2]}" '
                             f'pos="{t[0]} {t[1]} {t[2]}" quat="{q[0]} {q[1]} {q[2]} {q[3]}" material="m_{mat}" friction="{mu} 0.005 0.0001"/>')
            elif g.shape == "cylinder":
                geoms.append(f'<geom name="{n.id}" type="cylinder" size="{g.radius*max(sc[0],sc[1])} {g.height/2*sc[2]}" '
                             f'pos="{t[0]} {t[1]} {t[2]}" quat="{q[0]} {q[1]} {q[2]} {q[3]}" material="m_{mat}" friction="{mu} 0.005 0.0001"/>')
            elif g.shape == "prism":
                # zone overlays: thin box covering polygon bbox at surface height
                minx = min(p[0] for p in g.polygon); maxx = max(p[0] for p in g.polygon)
                miny = min(p[1] for p in g.polygon); maxy = max(p[1] for p in g.polygon)
                geoms.append(f'<geom name="{n.id}" type="box" size="{(maxx-minx)/2} {(maxy-miny)/2} {g.height/2}" '
                             f'pos="{(minx+maxx)/2} {(miny+maxy)/2} {t[2]+g.height/2}" quat="{q[0]} {q[1]} {q[2]} {q[3]}" material="m_{mat}" '
                             f'friction="{mu} 0.005 0.0001"/>')
            if n.semantic is not None:
                sem[n.id] = {"class": n.semantic.cls, "instance_id": n.semantic.instance_id}
        spawn = tf.get("spawn_zones", [[(-2, -2), (2, -2), (2, 2), (-2, 2)]])[0]
        cx = sum(p[0] for p in spawn) / len(spawn); cy = sum(p[1] for p in spawn) / len(spawn)
        robot = (f'<body name="robot" pos="{cx} {cy} {hmax + 0.6}">'
                 f'<freejoint/><geom name="robot_body" type="box" size="0.25 0.15 0.08" mass="5" '
                 f'friction="0.9 0.005 0.0001" rgba="0.2 0.4 0.9 1"/></body>')
        xml = ('<mujoco model="argus_terrain">\n<compiler angle="radian"/>\n'
               '<option timestep="0.002" gravity="0 0 -9.81"/>\n'
               '<asset>\n' + "\n".join(asset) + '\n</asset>\n'
               '<worldbody>\n<light pos="0 0 10"/>\n' + "\n".join(geoms) + "\n" + robot +
               '\n</worldbody>\n</mujoco>\n')
        atomic_write(out / "world.xml", xml)
        import json
        atomic_write(out / "semantics.json", json.dumps(sem, indent=2))
        atomic_write(out / "RUN.md", "# MuJoCo\n\npython -c \"import mujoco; m=mujoco.MjModel.from_xml_path('world.xml')\"\n"
                                    "Probe: python tools/mujoco_smoke.py <world_dir> <out_dir>\n")
        return {"engine": "mujoco", "files": [str(out / "world.xml")], "notes": notes,
                "run": "mujoco smoke via tools/mujoco_smoke.py"}
