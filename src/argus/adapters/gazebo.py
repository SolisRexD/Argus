"""Gazebo Harmonic adapter: SDF 1.10 world + model package (with optional rover_sim dual worlds).

Georeferenced worlds are exported in the Autoware LocalCartesianUTM map frame
(conformal k*Rz(alpha) from ENU); spherical_coordinates/heading_deg = alpha =
UTM meridian convergence at the origin, so gz NavSat output stays aligned with
the lanelet2 map grid (review decision 2026-12-22 #2).

With ``profile="rover_sim"``, additionally emits InvincibleRover-compatible dual
worlds (``<slug>_kinematic.sdf`` + ``<slug>_lidar.sdf`` + ``<slug>_physics`` model)
ready for ``lab-09-dyy`` Gazebo Harmonic + ``product1_rover`` / ``product1_rover_lidar``.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

import numpy as np

from ..assets.vehicle import vehicle_visuals
from ..ir.georef import GeoRef
from ..ir.geometry import (chain_scale, effective_geometry, heightfield_grid,
                           mesh_world_vertices, terrain_lod, write_obj_mesh)
from ..utils import atomic_write, quat_from_yaw, quat_mul, quat_to_matrix
from .base import Capabilities, EngineAdapter, negotiate

SDF_VERSION = "1.10"

# Distinct OGRE2 visual colors per semantic class so server-side Gazebo cameras stay legible.
CLASS_RGBA = {
    "road": (0.24, 0.25, 0.27, 1.0),
    "sidewalk": (0.72, 0.70, 0.65, 1.0),
    "curb_border": (0.80, 0.76, 0.68, 1.0),
    "road_marking": (0.95, 0.95, 0.95, 1.0),
    "crosswalk": (0.95, 0.95, 0.95, 1.0),
    "grass": (0.36, 0.56, 0.30, 1.0),
    "terrain": (0.44, 0.54, 0.34, 1.0),
    "building": (0.74, 0.68, 0.58, 1.0),
    "tree": (0.22, 0.48, 0.22, 1.0),
    "vegetation": (0.26, 0.52, 0.24, 1.0),
    "obstacle": (0.85, 0.36, 0.16, 1.0),
    "traffic_sign": (0.85, 0.72, 0.15, 1.0),
    "prop": (0.58, 0.56, 0.52, 1.0),
    "bench": (0.55, 0.38, 0.22, 1.0),
    "fence": (0.45, 0.47, 0.50, 1.0),
}
VISUAL_ONLY_CLASSES = {"road_marking", "crosswalk"}

# Outward-wound unit box for visual paint; collision boxes stay analytic.
_CORNERS = .5 * np.array([[-1, -1, -1], [1, -1, -1], [1, 1, -1], [-1, 1, -1],
                          [-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1]])
_FACES = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7],
                   [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
                   [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]])


def _slug(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_]+", "_", name).strip("_").lower()
    return s or "argus_world"


def _batch_meshes(groups, directory):
    """One static mesh per surface/physics combination, without welding or decimation.

    Keep source triangle ranges so instance IDs can still be recovered. The
    full-fidelity, one-link-per-object model remains available alongside it.
    """
    index, links = {}, []
    for i, ((cls, rgba, mu, visual_only), parts) in enumerate(groups.items()):
        key = f"batch_{cls}_{i}"
        vertices, triangles = [], []
        nv = nf = 0
        for node_id, xyz, faces in parts:
            vertices.append(xyz)
            triangles.append(faces + nv)
            index[node_id] = {"mesh": key, "first_face": nf, "face_count": len(faces)}
            nv += len(xyz)
            nf += len(faces)
        data = write_obj_mesh(np.vstack(vertices), np.vstack(triangles))
        atomic_write(directory / "meshes" / f"{key}.obj", data)
        geom = f"<geometry><mesh><uri>model://{{MODEL}}/meshes/{key}.obj</uri></mesh></geometry>"
        links.append((key, "0 0 0 0 0 0", geom, None if visual_only else geom, mu, rgba))
    if index:
        atomic_write(directory / "batch_index.json", json.dumps(index, indent=2))
    return links


def _select_spawn_pose(world, m3: np.ndarray, heading_frame_deg: float) -> dict:
    """Pick a safe straight-lane spawn pose (x, y, z, yaw) in Gazebo map frame."""
    if "road_network" in world.extensions:
        rn = world.road_network()
        candidates = []
        for lane in rn.lanes:
            if lane.junction is not None or len(lane.centerline) < 3:
                continue
            pts = np.asarray(lane.centerline, float)
            seg = np.diff(pts[:, :2], axis=0)
            lens = np.linalg.norm(seg, axis=1)
            total = float(lens.sum())
            if total < 12.0:
                continue
            # Spawn ~25% along the lane so plenty of straight road lies ahead.
            acc = np.concatenate([[0.0], np.cumsum(lens)])
            target_s = min(max(6.0, total * 0.25), total - 6.0)
            idx = int(np.searchsorted(acc, target_s, side="right")) - 1
            idx = max(0, min(idx, len(pts) - 2))
            frac = (target_s - acc[idx]) / max(lens[idx], 1e-9)
            p = pts[idx] + frac * (pts[idx + 1] - pts[idx])
            d_enu = pts[idx + 1, :2] - pts[idx, :2]
            d_map = m3[:2, :2] @ d_enu
            yaw_map = float(math.atan2(d_map[1], d_map[0]))
            pm = m3 @ p
            candidates.append((1 if lane.successors else 0, total, lane.id, pm, yaw_map))
        if candidates:
            candidates.sort(key=lambda c: (-c[0], -c[1], c[2]))
            _, total, lid, pm, yaw_map = candidates[0]
            return {
                "lane_id": lid,
                "x": float(pm[0]),
                "y": float(pm[1]),
                "z": float(pm[2]) + 0.02,
                "yaw_rad": yaw_map,
                "lane_length_m": round(total, 3),
            }
    return {"lane_id": None, "x": 0.0, "y": 0.0, "z": 0.05, "yaw_rad": 0.0, "lane_length_m": 0.0}


class GazeboAdapter(EngineAdapter):
    name = "gazebo"

    def capabilities(self) -> Capabilities:
        return Capabilities("gazebo", "SDF 1.10", True, False, False,
                            "link-name semantics.json sidecar (gz has no native semantic stencil); rover_sim dual worlds supported")

    def compile(self, world, world_dir, out_dir, profile: str = "default") -> dict:
        out = Path(out_dir) / "gazebo"
        model_name = "argus_world"
        model_dir = out / model_name
        (model_dir / "meshes").mkdir(parents=True, exist_ok=True)
        notes = negotiate(world, self.capabilities())
        if world.georef is not None:
            gr = GeoRef(world.georef)
            m3 = gr.map_frame_matrix()
            heading = gr.heading_deg
            q_frame = quat_from_yaw(math.radians(gr.frame_rotation_deg))
        else:
            gr = None
            m3 = np.eye(3)
            heading = 0.0
            q_frame = np.array([1.0, 0, 0, 0])

        sem = {}
        links_template: list[tuple[str, str, str, str | None, float, tuple[float, float, float, float]]] = []
        terrain_obj_text: str | None = None
        terrain_obj_rover_text: str | None = None
        mesh_objs: dict[str, str] = {}
        # Thousands of separate forest / roof OBJ opens dominate DrvFS startup.
        compact = profile == "rover_sim" and "palimpsest" in world.extensions
        groups, batched = {}, set()
        vehicles = vehicle_visuals(world) if "m11" in world.extensions else {}
        for n in world.nodes:
            g = effective_geometry(world, n)
            if g is None or "decal" in n.tags:
                continue
            t, q = world.world_pose(n)
            s = chain_scale(world, n)
            tm = m3 @ t
            qm = quat_mul(q_frame, q)
            pose = f"{tm[0]:.6f} {tm[1]:.6f} {tm[2]:.6f} " + \
                   " ".join(f"{v:.6f}" for v in _quat_to_rpy(qm))
            cls = n.semantic.cls if n.semantic is not None else "prop"
            rgba = _node_rgba(world, n, cls)
            visual_only = cls in VISUAL_ONLY_CLASSES or (n.physics is not None and n.physics.collision == "none")
            if g.kind == "heightfield":
                h, xmin, ymin, dx, dy = heightfield_grid(world, n, world_dir)
                terrain_obj_text = _terrain_obj(h, xmin, ymin, dx, dy, m3)
                stride = max(1, (max(h.shape) - 1) // 128)
                if stride > 1:
                    h_rover = terrain_lod(world, n, world_dir, h, stride)
                    terrain_obj_rover_text = _terrain_obj(h_rover, xmin, ymin, dx * stride, dy * stride, m3)
                else:
                    terrain_obj_rover_text = terrain_obj_text
                geom = ("<geometry><mesh><uri>model://{MODEL}/meshes/terrain.obj</uri>"
                        "<scale>1 1 1</scale></mesh></geometry>")
                links_template.append((n.id, "0 0 0 0 0 0", geom, geom, n.physics.friction if n.physics else 0.9, rgba))
            elif g.kind == "mesh":
                verts_enu, faces = mesh_world_vertices(world, n, world_dir)
                verts_map = (m3 @ verts_enu.T).T
                fname = f"{_slug(n.id)}.obj"
                mesh_objs[fname] = write_obj_mesh(verts_map, faces, header=f"# Argus Gazebo mesh {n.id} (map frame)")
                if compact and cls != "road":
                    mu = n.physics.friction if n.physics else .85
                    groups.setdefault((cls, rgba, mu, visual_only), []).append((n.id, verts_map, faces))
                    batched.add(n.id)
                geom = f"<geometry><mesh><uri>model://{{MODEL}}/meshes/{fname}</uri><scale>1 1 1</scale></mesh></geometry>"
                links_template.append((n.id, "0 0 0 0 0 0", geom, None if visual_only else geom,
                                       n.physics.friction if n.physics else 0.85, rgba))
            elif g.kind == "primitive" and g.shape == "box":
                sx, sy, sz = g.size[0] * s[0], g.size[1] * s[1], g.size[2] * s[2]
                if "photoreal_vehicle" in n.tags and n.geometry.asset_id in vehicles:
                    # Keep a single analytic collision box for DART. The visual
                    # parts use the publisher's actual far-LOD triangles.
                    for idx, (color, verts, faces) in enumerate(vehicles[n.geometry.asset_id]):
                        name = f"{n.geometry.asset_id}_{idx}.obj"
                        if name not in mesh_objs:
                            mesh_objs[name] = write_obj_mesh(verts, faces)
                        part = (f"<geometry><mesh><uri>model://{{MODEL}}/meshes/{name}</uri>"
                                f"<scale>{s[0]} {s[1]} {s[2]}</scale></mesh></geometry>")
                        label = n.id if idx == 0 else f"{n.id}_part_{idx}"
                        box = f"<geometry><box><size>{sx} {sy} {sz}</size></box></geometry>"
                        tint = rgba if color == "paint" else (*color, 1.)
                        links_template.append((label, pose, part, box if idx == 0 else None, .8, tint))
                elif compact and visual_only:
                    xyz = (_CORNERS * [sx, sy, sz]) @ quat_to_matrix(qm).T + tm
                    groups.setdefault((cls, rgba, 0., True), []).append((n.id, xyz, _FACES))
                    batched.add(n.id)
                geom = f"<geometry><box><size>{sx:.4f} {sy:.4f} {sz:.4f}</size></box></geometry>"
                if "photoreal_vehicle" not in n.tags or n.geometry.asset_id not in vehicles:
                    links_template.append((n.id, pose, geom, None if visual_only else geom,
                                           n.physics.friction if n.physics else 0.8, rgba))
            elif g.kind == "primitive" and g.shape == "cylinder":
                rad = g.radius * max(s[0], s[1])
                hgt = g.height * s[2]
                geom = f"<geometry><cylinder><radius>{rad:.4f}</radius><length>{hgt:.4f}</length></cylinder></geometry>"
                links_template.append((n.id, pose, geom, None if visual_only else geom,
                                       n.physics.friction if n.physics else 0.8, rgba))
            elif g.kind == "primitive" and g.shape == "prism":
                pts = "".join(f"<point>{x * s[0]:.4f} {y * s[1]:.4f}</point>" for x, y in g.polygon)
                hgt = g.height * s[2]
                geom = f"<geometry><polyline><height>{hgt:.4f}</height>{pts}</polyline></geometry>"
                tp = tm.copy()
                tp[2] += hgt / 2
                pose_p = f"{tp[0]:.6f} {tp[1]:.6f} {tp[2]:.6f} " + \
                         " ".join(f"{v:.6f}" for v in _quat_to_rpy(qm))
                links_template.append((n.id, pose_p, geom, None if visual_only else geom,
                                       n.physics.friction if n.physics else 0.8, rgba))
            else:
                raise ValueError(f"gazebo adapter: geometry {g.kind} not supported")
            if n.semantic is not None:
                sem[n.id] = {"class": n.semantic.cls, "instance_id": n.semantic.instance_id,
                             "stencil": world.ontology.by_id()[n.semantic.cls].stencil}

        def _write_static_model(target_dir: Path, mname: str, consolidated: bool = False) -> Path:
            (target_dir / "meshes").mkdir(parents=True, exist_ok=True)
            t_obj = terrain_obj_rover_text if consolidated else terrain_obj_text
            if t_obj is not None:
                atomic_write(target_dir / "meshes" / "terrain.obj", t_obj)
            packed = {_slug(k)+".obj" for k in batched} if consolidated else set()
            for fname, obj_txt in mesh_objs.items():
                if fname not in packed:
                    atomic_write(target_dir / "meshes" / fname, obj_txt)
            if consolidated:
                # Single static link for high-RTF DART physics; omit static placeholder 'ego' box
                # because the dynamic 1:1 product1_rover model is spawned separately.
                parts = []
                for lid, pose, vg, cg, mu, rgba in links_template + _batch_meshes(groups, target_dir):
                    if lid == "ego" or lid.startswith("ego_part_") or lid in batched:
                        continue
                    r, g_, b_, a_ = rgba
                    mat_xml = (f"<material><ambient>{r:.3f} {g_:.3f} {b_:.3f} {a_:.2f}</ambient>"
                               f"<diffuse>{r:.3f} {g_:.3f} {b_:.3f} {a_:.2f}</diffuse>"
                               f"<specular>0.15 0.15 0.15 1</specular></material>")
                    v_xml = vg.replace("{MODEL}", mname)
                    parts.append(f'      <visual name="v_{lid}"><pose>{pose}</pose>{v_xml}{mat_xml}</visual>')
                    if cg is not None:
                        c_xml = cg.replace("{MODEL}", mname)
                        parts.append(
                            f'      <collision name="c_{lid}"><pose>{pose}</pose>{c_xml}'
                            f'<surface><friction><ode><mu>{mu:.3f}</mu><mu2>{mu:.3f}</mu2></ode></friction></surface>'
                            f'</collision>'
                        )
                msdf = (f'<?xml version="1.0"?>\n<sdf version="{SDF_VERSION}">\n'
                        f'  <model name="{mname}"><static>true</static>\n'
                        f'    <link name="static_world">\n'
                        + "\n".join(parts) + "\n    </link>\n  </model>\n</sdf>\n")
            else:
                links_xml = [
                    _link(lid, pose, vg.replace("{MODEL}", mname),
                          cg.replace("{MODEL}", mname) if cg is not None else None, mu, rgba)
                    for lid, pose, vg, cg, mu, rgba in links_template
                ]
                msdf = (f'<?xml version="1.0"?>\n<sdf version="{SDF_VERSION}">\n'
                        f'  <model name="{mname}"><static>true</static>\n'
                        + "\n".join(links_xml) + "\n  </model>\n</sdf>\n")
            atomic_write(target_dir / "model.sdf", msdf)
            atomic_write(target_dir / "model.config",
                         f'<?xml version="1.0"?>\n<model><name>{mname}</name>'
                         f'<sdf version="{SDF_VERSION}">model.sdf</sdf>'
                         f'<description>Argus 2.0 compiled static world ({world.meta.id})</description></model>\n')
            return target_dir / "model.sdf"

        model_sdf_path = _write_static_model(model_dir, model_name)

        if gr is not None:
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
    <plugin filename="gz-sim-imu-system" name="gz::sim::systems::Imu"/>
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
        files = [str(out / "world.sdf"), str(model_sdf_path)]

        if profile == "rover_sim":
            slug = _slug(world.meta.id)
            phys_name = f"{slug}_physics"
            phys_dir = out / phys_name
            files.append(str(_write_static_model(phys_dir, phys_name, consolidated=True)))
            spawn = _select_spawn_pose(world, m3, gr.frame_rotation_deg if gr else 0.0)
            pose_str = f"{spawn['x']:.4f} {spawn['y']:.4f} {spawn['z']:.4f} 0 0 {spawn['yaw_rad']:.6f}"
            kin_world = f"{slug}_product1_kinematic"
            lid_world = f"{slug}_product1_lidar"
            kin_sdf = f'''<?xml version="1.0" encoding="utf-8"?>
<sdf version="1.9">
  <!-- InvincibleRover kinematic world (0 GPU, DART 200 Hz) -->
  <world name="{kin_world}">
    <physics name="default_physics" type="dart">
      <max_step_size>0.005</max_step_size>
      <real_time_factor>1.0</real_time_factor>
      <real_time_update_rate>200</real_time_update_rate>
    </physics>
    <plugin filename="gz-sim-physics-system" name="gz::sim::systems::Physics"/>
    <plugin filename="gz-sim-user-commands-system" name="gz::sim::systems::UserCommands"/>
    <plugin filename="gz-sim-scene-broadcaster-system" name="gz::sim::systems::SceneBroadcaster"/>
    <plugin filename="gz-sim-imu-system" name="gz::sim::systems::Imu"/>
    <plugin filename="gz-sim-navsat-system" name="gz::sim::systems::NavSat"/>
    {sc}
    <scene><ambient>0.55 0.55 0.55 1</ambient><background>0.75 0.82 0.90 1</background><shadows>false</shadows></scene>
    <light type="directional" name="sun"><cast_shadows>false</cast_shadows>
      <pose>0 0 80 0 0.6 0.8</pose><diffuse>0.9 0.9 0.9 1</diffuse><specular>0.2 0.2 0.2 1</specular>
      <direction>-0.4 0.3 -0.8</direction></light>
    <include><uri>model://{phys_name}</uri></include>
    <include>
      <uri>model://product1_rover</uri>
      <pose>{pose_str}</pose>
    </include>
  </world>
</sdf>
'''
            lid_sdf = f'''<?xml version="1.0" encoding="utf-8"?>
<sdf version="1.9">
  <!-- InvincibleRover dual Fairy LiDAR world (ogre2, DART 200 Hz) -->
  <world name="{lid_world}">
    <physics name="default_physics" type="dart">
      <max_step_size>0.005</max_step_size>
      <real_time_factor>1.0</real_time_factor>
      <real_time_update_rate>200</real_time_update_rate>
    </physics>
    <plugin filename="gz-sim-physics-system" name="gz::sim::systems::Physics"/>
    <plugin filename="gz-sim-user-commands-system" name="gz::sim::systems::UserCommands"/>
    <plugin filename="gz-sim-scene-broadcaster-system" name="gz::sim::systems::SceneBroadcaster"/>
    <plugin filename="gz-sim-imu-system" name="gz::sim::systems::Imu"/>
    <plugin filename="gz-sim-navsat-system" name="gz::sim::systems::NavSat"/>
    <plugin filename="gz-sim-sensors-system" name="gz::sim::systems::Sensors">
      <render_engine>ogre2</render_engine>
    </plugin>
    {sc}
    <scene><ambient>0.55 0.55 0.55 1</ambient><background>0.75 0.82 0.90 1</background><shadows>false</shadows></scene>
    <light type="directional" name="sun"><cast_shadows>false</cast_shadows>
      <pose>0 0 80 0 0.6 0.8</pose><diffuse>0.9 0.9 0.9 1</diffuse><specular>0.2 0.2 0.2 1</specular>
      <direction>-0.4 0.3 -0.8</direction></light>
    <include><uri>model://{phys_name}</uri></include>
    <include>
      <uri>model://product1_rover_lidar</uri>
      <pose>{pose_str}</pose>
    </include>
  </world>
</sdf>
'''
            kin_path = out / f"{slug}_product1_kinematic.sdf"
            lid_path = out / f"{slug}_product1_lidar.sdf"
            atomic_write(kin_path, kin_sdf)
            atomic_write(lid_path, lid_sdf)
            bundle_meta = {
                "schema_version": "argus_rover_sim_gazebo/1.0",
                "world_id": world.meta.id,
                "physics_model": phys_name,
                "kinematic_world": {"name": kin_world, "sdf": kin_path.name},
                "lidar_world": {"name": lid_world, "sdf": lid_path.name},
                "spawn_pose_map": spawn,
                "spherical_coordinates": {
                    "latitude_deg": gr.lat,
                    "longitude_deg": gr.lon,
                    "elevation": gr.alt,
                    "heading_deg": heading,
                } if gr is not None else None,
            }
            meta_path = out / "rover_sim_bundle.json"
            atomic_write(meta_path, json.dumps(bundle_meta, indent=2, ensure_ascii=False))
            files.extend([str(kin_path), str(lid_path), str(meta_path)])

        atomic_write(out / "RUN.md",
                     "# Run (Gazebo Harmonic)\n\n"
                     "```bash\n"
                     f"export GZ_SIM_RESOURCE_PATH={out.as_posix()}\n"
                     f"gz sim -r {(out / 'world.sdf').as_posix()}\n```\n")
        return {"engine": "gazebo", "files": files,
                "notes": notes + [f"heading_deg={heading:.6f} (UTM convergence)", f"profile={profile}"],
                "run": f"GZ_SIM_RESOURCE_PATH={out.as_posix()} gz sim -r world.sdf"}


def _node_rgba(world, node, cls: str) -> tuple[float, float, float, float]:
    if "speed_bump" in (node.tags or []):
        return (0.92, 0.72, 0.08, 1.0)
    if "pothole" in (node.tags or []):
        return (0.14, 0.13, 0.13, 1.0)
    if node.material:
        mat = next((m for m in world.materials if m.id == node.material), None)
        if mat is not None and mat.base_color is not None:
            c = mat.base_color
            return (float(c[0]), float(c[1]), float(c[2]), 1.0)
    return CLASS_RGBA.get(cls, (0.6, 0.6, 0.6, 1.0))


def _link(name, pose, visual_geom, collision_geom, mu, rgba=(0.6, 0.6, 0.6, 1.0)):
    r, g, b, a = rgba
    mat_xml = (f"<material><ambient>{r:.3f} {g:.3f} {b:.3f} {a:.2f}</ambient>"
               f"<diffuse>{r:.3f} {g:.3f} {b:.3f} {a:.2f}</diffuse>"
               f"<specular>0.15 0.15 0.15 1</specular></material>")
    col_xml = ""
    if collision_geom is not None:
        col_xml = (f'\n      <collision name="c">{collision_geom}\n'
                   f'        <surface><friction><ode><mu>{mu:.3f}</mu><mu2>{mu:.3f}</mu2></ode></friction></surface>\n'
                   f'      </collision>')
    return (f'    <link name="{name}"><pose>{pose}</pose>\n'
            f'      <visual name="v">{visual_geom}{mat_xml}</visual>{col_xml}</link>')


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
