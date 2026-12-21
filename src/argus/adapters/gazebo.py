"""Gazebo Harmonic adapter: SDF 1.10 world + model package.

Georeferenced worlds are exported in the Autoware LocalCartesianUTM map frame
(conformal k*Rz(alpha) from ENU); spherical_coordinates/heading_deg = alpha =
UTM meridian convergence at the origin, so gz NavSat output stays aligned with
the lanelet2 map grid (review decision 2026-12-22 #2).
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

from ..ir.georef import GeoRef
from ..ir.geometry import heightfield_grid
from ..utils import atomic_write, quat_from_yaw, quat_mul, quat_to_matrix
from .base import Capabilities, EngineAdapter, negotiate

SDF_VERSION = "1.10"


class GazeboAdapter(EngineAdapter):
    name = "gazebo"

    def capabilities(self) -> Capabilities:
        return Capabilities("gazebo", "SDF 1.10", True, False, False,
                            "link-name semantics.json sidecar (gz has no native semantic stencil)")

    def compile(self, world, world_dir, out_dir) -> dict:
        out = Path(out_dir) / "gazebo"
        model_dir = out / "argus_world"
        (model_dir / "meshes").mkdir(parents=True, exist_ok=True)
        notes = negotiate(world, self.capabilities())
        if world.georef is not None:
            gr = GeoRef(world.georef)
            m3 = gr.map_frame_matrix()
            heading = gr.heading_deg
            q_frame = quat_from_yaw(math.radians(gr.frame_rotation_deg))
        else:
            m3 = np.eye(3)
            heading = 0.0
            q_frame = np.array([1.0, 0, 0, 0])
        sem = {}
        links = []
        for n in world.nodes:
            g = n.geometry
            if g is None:
                continue
            t, q = world.world_pose(n)
            tm = m3 @ t
            qm = quat_mul(q_frame, q)
            pose = f"{tm[0]:.6f} {tm[1]:.6f} {tm[2]:.6f} " + \
                   " ".join(f"{v:.6f}" for v in _quat_to_rpy(qm))
            if g.kind == "heightfield":
                h, xmin, ymin, dx, dy = heightfield_grid(world, n, world_dir)
                obj = _terrain_obj(h, xmin, ymin, dx, dy, m3)
                atomic_write(model_dir / "meshes" / "terrain.obj", obj)
                geom = ("<geometry><mesh><uri>model://argus_world/meshes/terrain.obj</uri>"
                        "<scale>1 1 1</scale></mesh></geometry>")
                pose = "0 0 0 0 0 0"
                links.append(_link(n.id, pose, geom, geom, n.physics.friction if n.physics else 0.9))
            elif g.kind == "primitive" and g.shape == "box":
                geom = f"<geometry><box><size>{g.size[0]:.4f} {g.size[1]:.4f} {g.size[2]:.4f}</size></box></geometry>"
                links.append(_link(n.id, pose, geom, geom, n.physics.friction if n.physics else 0.8))
            elif g.kind == "primitive" and g.shape == "cylinder":
                geom = (f"<geometry><cylinder><radius>{g.radius:.4f}</radius>"
                        f"<length>{g.height:.4f}</length></cylinder></geometry>")
                links.append(_link(n.id, pose, geom, geom, n.physics.friction if n.physics else 0.8))
            elif g.kind == "primitive" and g.shape == "prism":
                # SDF polyline has no holes; curb-ring holes are filled here, which is
                # geometrically identical to the union with the sidewalk slab below.
                pts = "".join(f"<point>{x:.4f} {y:.4f}</point>" for x, y in g.polygon)
                geom = f"<geometry><polyline><height>{g.height:.4f}</height>{pts}</polyline></geometry>"
                tp = tm.copy(); tp[2] += g.height / 2  # polyline extrusion is centred
                pose_p = f"{tp[0]:.6f} {tp[1]:.6f} {tp[2]:.6f} " + \
                         " ".join(f"{v:.6f}" for v in _quat_to_rpy(qm))
                links.append(_link(n.id, pose_p, geom, geom, n.physics.friction if n.physics else 0.8))
            else:
                raise ValueError(f"gazebo adapter: geometry {g.kind} not supported in M1")
            if n.semantic is not None:
                sem[n.id] = {"class": n.semantic.cls, "instance_id": n.semantic.instance_id,
                             "stencil": world.ontology.by_id()[n.semantic.cls].stencil}
        model_sdf = (f'<?xml version="1.0"?>\n<sdf version="{SDF_VERSION}">\n'
                     f'  <model name="argus_world"><static>true</static>\n'
                     + "\n".join(links) + "\n  </model>\n</sdf>\n")
        atomic_write(model_dir / "model.sdf", model_sdf)
        atomic_write(model_dir / "model.config",
                     '<?xml version="1.0"?>\n<model><name>argus_world</name>'
                     f'<sdf version="{SDF_VERSION}">model.sdf</sdf>'
                     '<description>Argus 2.0 compiled world</description></model>\n')
        if world.georef is not None:
            sc = (f"<spherical_coordinates>\n"
                  f"  <surface_model>EARTH_WGS84</surface_model>\n"
                  f"  <world_frame_orientation>ENU</world_frame_orientation>\n"
                  f"  <latitude_deg>{gr.lat:.10f}</latitude_deg>\n"
                  f"  <longitude_deg>{gr.lon:.10f}</longitude_deg>\n"
                  f"  <elevation>{gr.alt:.3f}</elevation>\n"
                  f"  <!-- heading_deg = frame rotation (true East -> world +X) = -PROJ convergence; grid-aligned world -->\n"
                  f"  <heading_deg>{heading:.6f}</heading_deg>\n"
                  f"</spherical_coordinates>")
        else:
            sc = ""
        world_sdf = f'''<?xml version="1.0"?>
<sdf version="{SDF_VERSION}">
  <world name="argus_world">
    <physics name="1ms" type="ignored"><max_step_size>0.001</max_step_size><real_time_factor>1.0</real_time_factor></physics>
    <plugin filename="gz-sim-physics-system" name="gz::sim::systems::Physics"/>
    <plugin filename="gz-sim-sensors-system" name="gz::sim::systems::Sensors"><render_engine>ogre2</render_engine></plugin>
    <plugin filename="gz-sim-user-commands-system" name="gz::sim::systems::UserCommands"/>
    <plugin filename="gz-sim-scene-broadcaster-system" name="gz::sim::systems::SceneBroadcaster"/>
    <plugin filename="gz-sim-navsat-system" name="gz::sim::systems::NavSat"/>
    <scene><ambient>0.6 0.6 0.6 1</ambient><background>0.5 0.7 0.9 1</background><shadows>true</shadows></scene>
    <light type="directional" name="sun"><cast_shadows>true</cast_shadows>
      <pose>0 0 50 0 0.6 0.8</pose><diffuse>0.9 0.9 0.9 1</diffuse><specular>0.2 0.2 0.2 1</specular>
      <direction>-0.4 0.3 -0.8</direction></light>
    {sc}
    <include><uri>model://argus_world</uri></include>
  </world>
</sdf>
'''
        atomic_write(out / "world.sdf", world_sdf)
        atomic_write(out / "semantics.json", json.dumps(sem, indent=2, ensure_ascii=False))
        atomic_write(out / "RUN.md",
                     "# Run (Gazebo Harmonic)\n\n"
                     "```bash\n"
                     f"export GZ_SIM_RESOURCE_PATH={out.as_posix()}\n"
                     f"gz sim -r {(out / 'world.sdf').as_posix()}\n```\n")
        return {"engine": "gazebo", "files": [str(out / "world.sdf"), str(model_dir / "model.sdf")],
                "notes": notes + [f"heading_deg={heading:.6f} (UTM convergence)"],
                "run": f"GZ_SIM_RESOURCE_PATH={out.as_posix()} gz sim -r world.sdf"}


def _link(name, pose, visual_geom, collision_geom, mu):
    return (f'    <link name="{name}"><pose>{pose}</pose>\n'
            f'      <visual name="v">{visual_geom}</visual>\n'
            f'      <collision name="c">{collision_geom}\n'
            f'        <surface><friction><ode><mu>{mu:.3f}</mu><mu2>{mu:.3f}</mu2></ode></friction></surface>\n'
            f'      </collision></link>')


def _quat_to_rpy(q):
    m = quat_to_matrix(q)
    pitch = math.asin(max(-1.0, min(1.0, -m[2, 0])))
    roll = math.atan2(m[2, 1], m[2, 2])
    yaw = math.atan2(m[1, 0], m[0, 0])
    return roll, pitch, yaw


def _terrain_obj(h, xmin, ymin, dx, dy, m3):
    """Triangle mesh WITH per-vertex normals: DART/assimp drops submeshes whose
    normal count mismatches vertices, which then aborts ODE trimesh build."""
    rows, cols = h.shape
    xs = xmin + np.arange(cols) * dx
    ys = ymin + np.arange(rows) * dy
    X, Y = np.meshgrid(xs, ys)
    VX = m3[0, 0] * X + m3[0, 1] * Y
    VY = m3[1, 0] * X + m3[1, 1] * Y
    gy, gx = np.gradient(h, dy, dx)
    nz = np.ones_like(h)
    nn = np.sqrt(gx * gx + gy * gy + 1.0)
    NX, NY, NZ = -gx / nn, -gy / nn, nz / nn
    lines = ["# Argus terrain (map frame), triangles + normals"]
    verts = np.stack([VX.ravel(), VY.ravel(), h.ravel()], axis=1)
    lines.extend(f"v {x:.4f} {y:.4f} {z:.4f}" for x, y, z in verts)
    norms = np.stack([NX.ravel(), NY.ravel(), NZ.ravel()], axis=1)
    lines.extend(f"vn {x:.4f} {y:.4f} {z:.4f}" for x, y, z in norms)
    idx = np.arange(1, rows * cols + 1).reshape(rows, cols)
    a = idx[:-1, :-1].ravel(); b = idx[:-1, 1:].ravel()
    c = idx[1:, 1:].ravel(); d = idx[1:, :-1].ravel()
    lines.extend(f"f {i}//{i} {j}//{j} {k}//{k}" for i, j, k in zip(a, b, c))
    lines.extend(f"f {i}//{i} {k}//{k} {d}//{d}" for i, k, d in zip(a, c, d))
    return "\n".join(lines) + "\n"
