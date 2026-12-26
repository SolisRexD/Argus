"""RFC-0006: audit shipped presets through real serialized IR, preview and physics files."""
from copy import deepcopy
from itertools import combinations
import json
import math
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np
import pytest
import yaml

from argus.adapters.gazebo import GazeboAdapter
from argus.generators import GENERATORS
from argus.ir.geometry import load_obj_mesh, mesh_world_vertices
from argus.ir.georef import GeoRef
from argus.ir.io import load_attachment, load_world, save_world
from argus.pcg.hydrology import build_hydrology
from argus.pcg.tensor_road import build_tensor_graph
from argus.preview import build_preview
from argus.qa.causal import measure_meshes, measure_relief
from argus.qa import palimpsest
from argus.qa.palimpsest import check_palimpsest, measure_palimpsest
from argus.validators import validate_world


PRESETS = ("river_valley_town_800m", "mountain_village_750m", "palimpsest_campus_800m")
CONFIG = Path(__file__).resolve().parents[1]/"configs"/"generators"


@pytest.fixture(scope="module", params=PRESETS)
def settlement(request, tmp_path_factory):
    name = request.param
    config = yaml.safe_load((CONFIG/f"{name}.yaml").read_text("utf8"))
    wd = tmp_path_factory.mktemp(name)/"world"
    world, assets, provenance = GENERATORS["palimpsest_world"](config, 42, name)
    save_world(world, wd, assets, provenance)
    return load_world(wd), wd, config


def test_r1_to_r6(settlement):
    world, wd, config = settlement
    metrics = measure_palimpsest(world, wd)
    checks = check_palimpsest(json.loads(json.dumps(metrics, allow_nan=False)))
    assert all(checks.values()), ([k for k, ok in checks.items() if not ok], metrics)
    assert bool(metrics["water"]["lakes"]) == config["lake"]
    # Consecutive seeds can favour neighbouring crossings. Check the span
    # of three terrains, without resweeping and decorating two more worlds.
    cores = [metrics["network"]["core_xy"]]
    for seed in (43, 44):
        cores.append(build_tensor_graph(build_hydrology(config, seed), config, seed).core)
    offsets = [math.dist(a, b) for a, b in combinations(cores, 2)]
    assert min(offsets) > 1 and max(offsets) > 38
    for group, metric, bad, gate in (
            ("water", "dry_samples", 1, "channel"), ("water", "spans_match", False, "bridge"),
            ("water", "min_clearance_m", 1.4999, "bridge"), ("network", "min_angle_deg", 41.9, "topology"),
            ("architecture", "height_std_m", 1.5, "massing"), ("architecture", "median_hw", 1.1, "human_scale"),
            ("ecology", "conifer_slope_se", -5., "forest"), ("parking", "paints", 1, "parking"),
            ("relief", "trunk_defects", 1, "relief")):
        mutated = deepcopy(metrics)
        mutated[group][metric] = bad
        assert not check_palimpsest(mutated)[gate]
    errors = [f for f in validate_world(world, wd) if f.severity == "error"]
    assert not errors


def test_flattened_ridge_not_credited_as_pitched(settlement, monkeypatch):
    world, wd, _ = settlement
    roof = next(n for n in world.nodes if "gable" in n.tags)
    vertices, faces = palimpsest.mesh_world_vertices(world, roof, wd)
    vertices[:, 2] = vertices[:, 2].min()
    monkeypatch.setattr(palimpsest, "mesh_world_vertices", lambda *_: (vertices, faces))
    with pytest.raises(ValueError, match="missing roof planes"):
        palimpsest._roof(world, wd, roof, vertices[0, 2])


def test_preview_and_physics_meshes(settlement):
    world, wd, _ = settlement
    preview = build_preview(world, wd)
    payload = (preview/"index.html").read_text("utf8").split('id="payload">')[1].split("</script>")[0]
    data = json.loads(payload)
    grid = world.extensions["palimpsest"]["hydrology"]["grid"]
    wet = load_attachment(wd, grid["layers"]["moisture"])
    assert np.allclose(data["heightfield"]["moisture"], wet[::2, ::2][::-1].ravel(), atol=.00051)
    for tag, count in (("roof", 3), ("parked", 6), ("conifer", 2), ("water", 1)):
        assert len({tuple(n["color"]) for n in data["nodes"] if tag in n["tags"]}) >= count
    build = wd.parent/"build"
    GazeboAdapter().compile(world, wd, build, profile="rover_sim")
    gz = build/"gazebo"
    # The compact DART model must retain geometry and collision semantics.
    phys = next(gz.glob("*_physics"))
    index = json.loads((phys/"batch_index.json").read_text("utf8"))
    sdf = ET.parse(phys/"model.sdf")
    collisions = {Path(uri.text).stem for uri in sdf.findall(".//collision/geometry/mesh/uri")}
    visuals = {Path(uri.text).stem for uri in sdf.findall(".//visual/geometry/mesh/uri")}
    for node in world.nodes:
        if "water" in node.tags or (node.semantic and node.semantic.cls in ("crosswalk", "road_marking")):
            assert index[node.id]["mesh"] in visuals - collisions
    for tag in ("conifer", "gable"):
        node = next(n for n in reversed(world.nodes) if tag in n.tags)
        entry = index[node.id]
        assert entry["mesh"] in visuals & collisions
        xyz, faces = mesh_world_vertices(world, node, wd)
        packed, triangles = load_obj_mesh(phys/"meshes"/(entry["mesh"]+".obj"))
        first = entry["first_face"]
        assert entry["face_count"] == len(faces)
        expected = xyz @ GeoRef(world.georef).map_frame_matrix().T
        np.testing.assert_allclose(packed[triangles[first:first+len(faces)]], expected[faces], atol=1e-5, rtol=0)
    for source, probe in measure_meshes(world, wd, preview, gz).items():
        assert probe["samples"] > 0 and probe["penetrations"] == 0, (source, probe)
        assert probe["dry_samples"] == 0, (source, probe)
    relief = measure_relief(world, wd, gz)
    for kind, field, least in (("pothole", "depth_m", 6), ("washboard", "peak_to_peak_m", 2)):
        group = [f for f in relief.values() if f["kind"] == kind]
        assert len(group) >= least
        for item in group:
            assert item["road_class"] in ("street", "narrow_lane")
            if kind == "pothole":
                assert .08 <= item[field] <= .12
            else:
                assert item[field] >= .05 and item["reversals"] >= 5 and item["max_step_m"] <= .14
