"""Tests for universal MeshGeom support, spline_road PCG kernel, and organic_road generator."""
from __future__ import annotations

import json
from pathlib import Path
import yaml
import numpy as np

from argus.adapters.gazebo import GazeboAdapter
from argus.adapters.ue5 import UE5Adapter
from argus.datasets import export_world
from argus.generators import GENERATORS
from argus.ir.geometry import (
    downsample_heightfield_carve_safe,
    heightfield_grid,
    lane_boundaries,
    load_obj_mesh,
    paved_heightfield_mask,
    rasterize_mesh_top_z,
    sample_heightfield,
    write_obj_mesh,
)
from argus.ir.io import content_hash, load_world, save_world
from argus.pcg.spline_road import (
    PinchModifier,
    SurfaceModifier,
    TerrainFeature,
    TopographyField,
    catmull_rom_chain,
    drape_and_smooth_z,
    eval_width_profile,
    sweep_road_ribbon,
    voronoi_road_graph,
)
from argus.preview import build_preview
from argus.qa import run_qa
from argus.validators import validate_world


def test_topography_and_spline_road_kernel(tmp_path):
    topo = TopographyField(
        seed=17,
        base_amp=3.5,
        wavelength_m=80.0,
        features=[TerrainFeature("hill", 10.0, 5.0, 4.0, 25.0, 20.0)],
        slope_xy=(0.01, -0.01),
    )
    xs = np.linspace(-30, 30, 13)
    ys = np.linspace(-30, 30, 13)
    X, Y = np.meshgrid(xs, ys)
    Z = topo.eval(X, Y)
    assert Z.shape == (13, 13)
    assert float(Z.max() - Z.min()) > 3.0
    assert abs(topo.eval_scalar(10.0, 5.0) - float(topo.eval(np.array([10.0]), np.array([5.0]))[0])) < 1e-6

    pts2 = catmull_rom_chain([(0.0, 0.0), (20.0, 12.0), (45.0, -5.0), (70.0, 10.0)], step_m=1.5)
    assert len(pts2) > 35
    z_arr = drape_and_smooth_z(pts2, topo, topo.eval_scalar(0.0, 0.0), topo.eval_scalar(70.0, 10.0), max_grade=0.09)
    ds = np.linalg.norm(np.diff(pts2, axis=0), axis=1)
    assert float(np.max(np.abs(np.diff(z_arr)) / np.maximum(ds, 1e-6))) <= 0.11

    arc = np.concatenate([[0.0], np.cumsum(ds)])
    w_prof = eval_width_profile(arc, 3.4, [PinchModifier(0.5, 16.0, -1.0)])
    assert float(w_prof.min()) < 2.55 and float(w_prof.max()) <= 3.41

    pts3 = np.column_stack([pts2, z_arr])
    mods = [
        SurfaceModifier("speed_hump", 0.35, 1.6, 0.085),
        SurfaceModifier("pothole", 0.65, 2.0, -0.10, lat_offset_m=1.0, lat_radius_m=0.8),
    ]
    verts, faces, fp, hazards = sweep_road_ribbon(pts3, w_prof, max_banking_deg=4.0, surface_mods=mods)
    assert verts.ndim == 2 and verts.shape[1] == 3
    assert faces.ndim == 2 and faces.shape[1] == 3
    assert len(fp) >= 6 and len(hazards) == 2

    # OBJ roundtrip + rasterize_mesh_top_z
    obj_path = tmp_path / "ribbon.obj"
    obj_path.write_text(write_obj_mesh(verts, faces), encoding="utf-8")
    v2, f2 = load_obj_mesh(obj_path)
    assert v2.shape == verts.shape and f2.shape == faces.shape
    gx = np.linspace(float(verts[:, 0].min()), float(verts[:, 0].max()), 32)
    gy = np.linspace(float(verts[:, 1].min()), float(verts[:, 1].max()), 32)
    z_top = rasterize_mesh_top_z(v2, f2, gx, gy)
    assert np.isfinite(z_top).sum() > 20


def test_organic_campus_and_mountain_presets_full_pipeline(tmp_path):
    root = Path(__file__).resolve().parents[1]
    presets = [
        ("organic_campus_hills", root / "configs/generators/organic_campus_hills.yaml", 404, True),
        ("organic_mountain_pass", root / "configs/generators/organic_mountain_pass.yaml", 505, False),
    ]
    for name, cfg_path, seed, expect_pond in presets:
        cfg = yaml.safe_load(cfg_path.read_text("utf-8"))
        w, att, prov = GENERATORS["organic_road"](cfg, seed)
        assert prov["topology_mode"] == cfg["topology_mode"]
        # Determinism check
        w_dup, _, _ = GENERATORS["organic_road"](cfg, seed)
        assert content_hash(w) == content_hash(w_dup)

        # Must contain genuine 3D topography, MeshGeom roads, and non-orthogonal lanes
        mesh_nodes = [n for n in w.nodes if n.geometry and n.geometry.kind == "mesh"]
        assert len(mesh_nodes) >= 15
        if expect_pond:
            assert any("pond" in n.tags for n in w.nodes)
        rn = w.road_network()
        z_vals = [p[2] for l in rn.lanes for p in l.centerline]
        assert max(z_vals) - min(z_vals) > 2.0, f"{name} should have true 3D road elevation relief"

        wd = tmp_path / "worlds" / name
        save_world(w, wd, att)
        w2 = load_world(wd)
        findings = validate_world(w2, wd)
        errs = [f for f in findings if f.severity == "error"]
        assert not errs, f"{name} validate failed: {errs}"

        ds = tmp_path / "datasets" / name
        export_world(w2, wd, ds, formats=("lanelet2", "geotiff", "occupancy", "rover_display", "rover_anchors"), gsd=0.4)

        qres = run_qa(wd, ds)
        assert qres["passed"], f"{name} QA failed: {qres['findings']}"
        anc = json.loads((ds / "sim_scenario_anchors.json").read_text("utf-8"))
        assert len(anc["patrol_routes"]) >= 2

        # Preview with MeshGeom + natural colors
        pout = build_preview(w2, wd)
        html = (pout / "index.html").read_text("utf-8")
        payload = json.loads(html.split('id="payload">')[1].split("</script>")[0])
        assert any(n["geom"]["shape"] == "mesh" for n in payload["nodes"])

        # Gazebo rover_sim + UE5 offline MeshGeom compile
        gz_out = tmp_path / "build" / name
        GazeboAdapter().compile(w2, wd, gz_out, profile="rover_sim")
        assert len(list((gz_out / "gazebo").glob("*_product1_kinematic.sdf"))) == 1
        assert len(list((gz_out / "gazebo").glob("*_physics/meshes/*.obj"))) >= 15

        ue_out = tmp_path / "build_ue" / name
        UE5Adapter().compile(w2, wd, ue_out)
        assert len(list((ue_out / "ue5" / "meshes").glob("*.obj"))) >= 15


def test_voronoi_district_scalable_generator(tmp_path):
    import random
    nodes, edges, parcels = voronoi_road_graph(extent_m=420.0, cell_size_m=140.0, rng=random.Random(99))
    assert len(nodes) >= 8 and len(edges) >= 10 and len(parcels) >= 3
    roles = {e[3] for e in edges}
    assert "arterial" in roles

    cfg = {
        "topology_mode": "voronoi_district",
        "scale_m": 200.0,
        "cell_size_m": 135.0,
        "min_edge_m": 48.0,
        "terrain_amp": 5.5,
        "shoulder_m": 12.0,
        "buildings_count": 14,
        "max_trees": 80,
        "obstacles_count": 6,
    }
    w, att, prov = GENERATORS["organic_road"](cfg, 909, world_id="voronoi_test")
    assert prov["junctions"] >= 8
    rn = w.road_network()
    assert len(rn.lanes) >= 50
    wd = tmp_path / "worlds" / "voronoi_test"
    save_world(w, wd, att)
    w2 = load_world(wd)
    errs = [f for f in validate_world(w2, wd) if f.severity == "error"]
    assert not errs, f"voronoi_district validate failed: {errs}"
    ds = tmp_path / "datasets" / "voronoi_test"
    export_world(w2, wd, ds, formats=("lanelet2", "geotiff", "occupancy", "rover_anchors"), gsd=0.5)
    qres = run_qa(wd, ds)
    assert qres["passed"], f"voronoi_district QA failed: {qres['findings']}"

    # Regression lock: zero interpolated terrain poke-through on both IR and carve-safe downsampled grids
    hf_node = next(n for n in w2.nodes if n.geometry and n.geometry.kind == "heightfield")
    h, xmin, ymin, dx, dy = heightfield_grid(w2, hf_node, wd)
    pmask = paved_heightfield_mask(w2, hf_node, wd)
    pts = np.vstack([x for l in rn.lanes for x in (*lane_boundaries(l), np.asarray(l.centerline, float))])
    for stride in (1, 2):
        hs = downsample_heightfield_carve_safe(h, stride, pmask) if stride > 1 else h
        zt = sample_heightfield(hs, xmin, ymin, dx * stride, dy * stride, pts[:, 0], pts[:, 1])
        assert float((zt - pts[:, 2]).max()) < 0.0, f"terrain pokes through road at stride={stride}"

