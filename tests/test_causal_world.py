"""Offline M5 acceptance across three sites, using only temporary artifacts."""
import json
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np
import pytest
import yaml

from argus.adapters.gazebo import GazeboAdapter
from argus.adapters.ue5 import UE5Adapter
from argus.datasets import export_world
from argus.generators import GENERATORS
from argus.ir.io import content_hash, load_world, save_world
from argus.pcg.causal_types import HybridGraph, SitePlan, VignetteAnchor, ZoneType
from argus.pcg.hybrid_road import validate_hybrid_graph
from argus.preview import build_preview
from argus.qa import run_qa
from argus.qa.causal import measure_causal, measure_meshes, measure_relief, rover_roundtrip


PRESETS = ("causal_campus_800m", "causal_hilltown_700m", "causal_proving_ground_600m")
CONFIG_DIR = Path(__file__).resolve().parents[1] / "configs" / "generators"


def _reproducible_world(name, wd):
    config = yaml.safe_load((CONFIG_DIR / f"{name}.yaml").read_text("utf-8"))
    generate = GENERATORS["causal_world"]
    world, attachments, provenance = generate(config, 42, name)
    repeat, repeated, _ = generate(config, 42, name)
    assert content_hash(world) == content_hash(repeat), name
    # WorldSpec references, but does not hash, the OBJ ribbons and DTM payload.
    assert attachments.keys() == repeated.keys()
    for path, data in attachments.items():
        if isinstance(data, (str, bytes)):
            assert data == repeated[path], path
        else:
            np.testing.assert_array_equal(data, repeated[path], err_msg=path)
    save_world(world, wd, attachments, provenance)
    return load_world(wd)


def _check_order(world):
    ext = world.extensions
    site = SitePlan.model_validate(ext["site_plan"])
    graph = HybridGraph.model_validate(ext["hybrid_graph"])
    validate_hybrid_graph(graph)  # 45 m, 45 degrees, degree >= 2, planar splines
    assert site.entrance_anchors and graph.main_axis_edge_ids and graph.parcels
    assert {e.road_class for e in graph.edges} == {
        "boulevard", "core_street", "arterial", "terraced_lane", "narrow_alley",
    }
    assert {h for e in graph.edges for h in e.hazards} == {"speed_hump", "pothole", "washboard"}
    kinds = {VignetteAnchor.model_validate(a).kind for a in ext["vignette_anchors"]}
    assert {"building_entry", "plaza_edge", "parking_bay"} <= kinds

    m = measure_causal(world)
    fractions = m["zone_fractions"]
    assert set(fractions) == {z.value for z in ZoneType}
    assert sum(fractions.values()) == pytest.approx(1.0, abs=1e-5)
    assert 0 < m["ordered_length_fraction"] < 1
    assert m["buildings_per_km2"] > 0
    assert m["water"] > 0 and m["promenade"] > 0 and m["municipal"] > 0
    mass = [n for n in world.nodes if "deep_foundation" in n.tags]
    assert {n.semantic.attributes["grammar"] for n in mass} == {
        "plaza_landmark", "courtyard_quad", "terraced_cluster"}
    assert any(n.semantic.attributes["parcel_id"] in {p.parcel_id for p in graph.parcels if p.on_main_axis}
               for n in mass if "plaza_landmark" in n.tags)
    assert m["plaza"] > 0 and m["parking"] > 0
    assert m["supported_core"] == m["core_buildings"] > 0
    assert 0 <= m["median_frontage_error_deg"] < 5
    assert m["rough_hazards"] > 0
    assert m["misplaced_rough"] == m["boulevard_rough"] == 0
    assert .60 <= m["parking_fraction"] <= .80
    assert 0 < m["parking_max_yaw_deg"] <= 3
    assert m["roadwork_clusters"] > 0 and m["ecology_clusters"] > 0
    return m


def _check_exports(world, wd, dataset, build):
    relief = measure_relief(world, wd)
    assert {x["kind"] for x in relief.values()} == {"pothole", "speed_hump", "washboard"}
    for feature in relief.values():
        if feature["kind"] == "pothole":
            assert .10 < feature["depth_m"] < .12
        elif feature["kind"] == "washboard":
            assert feature["reversals"] >= 5 and feature["peak_to_peak_m"] > .05
        else:
            assert .07 < feature["height_m"] < .09
    export_world(world, wd, dataset, gsd=.5,
                 formats=("lanelet2", "geotiff", "occupancy", "rover_display", "rover_anchors"))
    # run_qa reopens the package and runs validate_world; require all four gates to have run.
    qa = run_qa(wd, dataset)
    assert qa["passed"], [f for f in qa["findings"] if f["severity"] == "error"]
    assert {"gate1.dtm", "gate2.clearance", "gate3.centerline", "gate4.topology",
            "qa.lanelet.count", "qa.raster.align", "qa.occupancy.paths"} <= {
        f["code"] for f in qa["findings"] if f["severity"] == "info"
    }
    anchors = json.loads((dataset / "sim_scenario_anchors.json").read_text("utf-8"))
    assert len(anchors["patrol_routes"]) == 4
    assert rover_roundtrip(dataset) < .001

    preview = build_preview(world, wd)
    app = (preview / "app.js").read_text("utf-8")
    assert "toggle('Non-road obstacle envelopes', groups.obstacles, false)" in app
    GazeboAdapter().compile(world, wd, build, profile="rover_sim")
    gz = build / "gazebo"
    bundle = json.loads((gz / "rover_sim_bundle.json").read_text("utf-8"))
    sdf = ET.parse(gz / bundle["kinematic_world"]["sdf"])
    assert sdf.find("world/physics").get("type") == "dart"
    assert "model://product1_rover" in {uri.text for uri in sdf.findall("world/include/uri")}

    meshes = measure_meshes(world, wd, preview, gz)
    assert set(meshes) == {"ir", "preview", "gazebo"}
    assert len({r["samples"] for r in meshes.values()}) == 1
    for key, result in meshes.items():
        assert result["samples"] >= 3 * len(world.road_network().lanes)
        assert result["penetrations"] == 0 and result["min_clearance_m"] > 0, (key, result)

    UE5Adapter().compile(world, wd, build)
    ue = build / "ue5"
    manifest = json.loads((ue / "ue_manifest.json").read_text("utf-8"))
    assert manifest["world_hash"] == content_hash(world)
    actors = {a["id"]: a for a in manifest["actors"]}
    assert set(actors) == {n.id for n in world.nodes if n.geometry}
    for actor in actors.values():
        if actor["kind"] in ("heightfield", "mesh"):
            assert (ue / actor["mesh_file"]).stat().st_size > 0


def test_causal_presets_end_to_end(tmp_path):
    metrics = []
    for name in PRESETS:
        wd = tmp_path / "worlds" / name
        world = _reproducible_world(name, wd)
        metrics.append(_check_order(world))
        _check_exports(world, wd, tmp_path / "datasets" / name, tmp_path / "build" / name)

    # Differences must survive rounding, not just be floating-point noise.
    zones = {tuple(round(m["zone_fractions"][z.value], 3) for z in ZoneType) for m in metrics}
    assert len(zones) == len(PRESETS)
    for key in ("ordered_length_fraction", "buildings_per_km2"):
        assert len({round(m[key], 3) for m in metrics}) == len(PRESETS), key
