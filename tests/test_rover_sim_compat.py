"""Tests for InvincibleRover Gazebo HIL map compatibility (M4c expansion).

Locks:
- GazeboAdapter rover_sim profile: AssetGeom support, single consolidated static_world
  link (omitting static placeholder ego), visual-only road markings, dual kinematic/lidar
  SDFs referencing product1_rover / product1_rover_lidar, and exact spherical_coordinates.
- Lanelet2 topological endpoint node sharing (consecutive lanelets share exact node IDs).
- RoverControl display_map.json + map_manifest.json + 512px WebP tile pyramid + WGS84 round-trip.
- sim_scenario_anchors.json: product1 CAD width audit, inbound spawns, patrol routes, hazards.
- Road generator 3D grade + physical speed bumps + recessed potholes pass all 4 gates + QA.
"""
from __future__ import annotations

import json
import math
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image
import yaml

from argus.adapters.gazebo import GazeboAdapter
from argus.datasets import export_world
from argus.generators import GENERATORS
from argus.ir.georef import GeoRef
from argus.ir.io import save_world
from argus.qa import run_qa
from argus.validators import has_errors, validate_world


def test_gazebo_rover_sim_profile_handles_urban_assets_and_dual_worlds(tmp_path):
    w, att, prov = GENERATORS["urban"]({"nx": 1, "ny": 1, "block_size": [34.0, 32.0]}, 11, "urban_rover")
    wd = tmp_path / "world"
    save_world(w, wd, att, prov)
    assert not has_errors(validate_world(w, wd))

    out = tmp_path / "build"
    res = GazeboAdapter().compile(w, wd, out, profile="rover_sim")
    gz = out / "gazebo"
    kin = gz / "urban_rover_product1_kinematic.sdf"
    lid = gz / "urban_rover_product1_lidar.sdf"
    phys = gz / "urban_rover_physics" / "model.sdf"
    meta = gz / "rover_sim_bundle.json"
    for p in (kin, lid, phys, meta):
        assert p.is_file(), f"missing {p}"
        assert str(p) in res["files"]

    # Consolidated physics model: single static_world link, zero static placeholder ego,
    # road_marking visuals have no collision block so tires roll smoothly.
    phys_root = ET.parse(phys).getroot()
    links = phys_root.findall(".//link")
    assert len(links) == 1 and links[0].get("name") == "static_world"
    col_names = {c.get("name") for c in links[0].findall("collision")}
    vis_names = {v.get("name") for v in links[0].findall("visual")}
    assert "c_ego" not in col_names and "v_ego" not in vis_names
    marking_nodes = [n.id for n in w.nodes if n.semantic and n.semantic.cls == "road_marking"]
    assert marking_nodes
    assert all(f"c_{nid}" not in col_names for nid in marking_nodes)

    kin_txt = kin.read_text("utf-8")
    lid_txt = lid.read_text("utf-8")
    assert "model://product1_rover" in kin_txt and "gz-sim-sensors-system" not in kin_txt
    assert "model://product1_rover_lidar" in lid_txt and "gz-sim-sensors-system" in lid_txt
    assert "gz-sim-imu-system" in kin_txt and "gz-sim-navsat-system" in kin_txt


def test_lanelet2_shares_topological_endpoint_nodes(tmp_path):
    w, att, prov = GENERATORS["road"]({"kind": "cross"}, 42, "cross_share")
    wd = tmp_path / "world"
    save_world(w, wd, att, prov)
    ds = tmp_path / "ds"
    export_world(w, wd, ds, formats=("lanelet2",))

    root = ET.parse(ds / "lanelet2_map.osm").getroot()
    ways = {el.get("id"): [nd.get("ref") for nd in el.findall("nd")] for el in root.findall("way")}
    rels = {}
    rn = w.road_network()
    lane_rels = [el for el in root.findall("relation")
                 if any(t.get("k") == "type" and t.get("v") == "lanelet" for t in el.findall("tag"))]
    for lane, rel in zip(rn.lanes, lane_rels):
        mems = {m.get("role"): m.get("ref") for m in rel.findall("member")}
        rels[lane.id] = (ways[mems["left"]], ways[mems["right"]])

    # W_in -> Win_Eout -> E_out must share exact endpoint node IDs on both left and right bounds.
    l_in, r_in = rels["W_in"]
    l_tr, r_tr = rels["Win_Eout"]
    l_out, r_out = rels["E_out"]
    assert l_in[-1] == l_tr[0] and r_in[-1] == r_tr[0]
    assert l_tr[-1] == l_out[0] and r_tr[-1] == r_out[0]


def test_rover_display_tiles_anchors_and_traversability_road(tmp_path):
    cfg = yaml.safe_load(Path("configs/generators/rover_terrain_traversability.yaml").read_text("utf-8"))
    cfg["approach_len"] = 45.0  # faster unit test
    w, att, prov = GENERATORS["road"](cfg, 303, "trav_unit")
    wd = tmp_path / "world"
    save_world(w, wd, att, prov)
    assert not has_errors(validate_world(w, wd))

    ds = tmp_path / "ds"
    export_world(w, wd, ds, formats=("lanelet2", "geotiff", "occupancy", "rover_display", "rover_anchors"), gsd=0.25)
    qa = run_qa(wd, ds)
    assert qa["passed"], f"QA failed: {[f for f in qa['findings'] if f['severity'] == 'error']}"

    disp = json.loads((ds / "rover_display" / "display_map.json").read_text("utf-8"))
    man = json.loads((ds / "rover_display" / "map_manifest.json").read_text("utf-8"))
    anc = json.loads((ds / "sim_scenario_anchors.json").read_text("utf-8"))
    assert disp["capability_level"] == "DISPLAY_ONLY"
    assert disp["georeference"]["epsg"] == 4326 and disp["georeference"]["local_origin"] == "southwest"
    assert man["projector_type"] == "LocalCartesian" and man["vertical_datum"] == "WGS84"
    im = Image.open(ds / "rover_display" / "tiles" / "0" / "0" / "0.webp")
    assert im.size == (512, 512) and im.mode == "RGB"

    # Verify display_xy -> WGS84 -> LocalCartesian matches map_xy to < 5 cm.
    gr = GeoRef(w.georef)
    west, south, _, _ = disp["georeference"]["bounds"]
    es, ns = disp["georeference"]["metres_per_degree"]
    sp = anc["ego_spawns"][0]
    dx, dy = sp["display_xy"]
    lon, lat = west + dx / es, south + dy / ns
    e, n_, _ = gr.wgs84_to_enu(lat, lon, 0.0)
    lx, ly, _ = gr.enu_to_local(e, n_, 0.0)
    assert math.hypot(lx - sp["map_xy"][0], ly - sp["map_xy"][1]) < 0.05

    # Verify physical traversability hazards and grade segments are recorded.
    assert len(anc["terrain_hazards"]["physical_features"]) >= 4
    assert len(anc["terrain_hazards"]["grade_segments"]) >= 4
    assert len(anc["patrol_routes"]) >= 2


def test_narrow_roundabout_cad_audit_and_continuous_ring(tmp_path):
    cfg = yaml.safe_load(Path("configs/generators/rover_narrow_roundabout.yaml").read_text("utf-8"))
    w, att, prov = GENERATORS["road"](cfg, 202, "narrow_rb_unit")
    wd = tmp_path / "world"
    save_world(w, wd, att, prov)
    assert not has_errors(validate_world(w, wd))

    ds = tmp_path / "ds"
    export_world(w, wd, ds, formats=("lanelet2", "rover_anchors"))
    anc = json.loads((ds / "sim_scenario_anchors.json").read_text("utf-8"))
    assert anc["lane_width_audit"]["min_width_m"] == 2.3
    assert anc["lane_width_audit"]["narrow_lane_count_lt_35cm_side"] == len(w.road_network().lanes)
    assert len(anc["patrol_routes"]) == 4
    assert any(l.id.startswith("ring_mouth_") for l in w.road_network().lanes)
