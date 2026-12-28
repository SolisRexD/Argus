from __future__ import annotations

import json
import math
import random

import numpy as np
import pytest

from argus.assets import import_artlibrary
from argus.ir.core import PrimitiveGeom, Socket, WorldSpec
from argus.pcg import palimpsest_assets as pa
from argus.pcg.road_assembly import RoadScene
from argus.pcg.spline_road import sweep_road_ribbon
from argus.qa.foundation import gate_vehicle_real_assets
from argus.qa.palimpsest import _parking
from argus.utils import quat_from_yaw, quat_to_matrix


def test_importer_preserves_wave41_visual_style_and_primary_path(tmp_path):
    """Merged and legacy indexes retain the metadata used by slot filters."""
    root = tmp_path / "library"
    (root / "_catalog").mkdir(parents=True)
    payload = {
        "schema_version": "artlibrary_catalog/2.1",
        "assets": [{
            "asset_id": "mcfletch_evsedan24",
            "relative_path": "packs/wave41/models/evsedan24",
            "primary_file": "evsedan24.glb",
            "category": "model_3d",
            "semantic_class": "vehicle",
            "license": "CC0 1.0 Universal",
            "license_tier": "cc0",
            "visual_style": "photoreal",
            "dimensions_m_xyz": [4.26, 2.04, 1.50],
            "files": [{"path": "evsedan24.glb", "size": 7, "sha256": "abc"}],
            "pcg": {"role": "vehicle", "environment": {"biome": "urban"}},
        }],
    }
    (root / "_catalog" / "MERGED_CATALOG_INDEX.json").write_text(json.dumps(payload), encoding="utf-8")
    out = import_artlibrary(root, tmp_path / "catalog.json")
    asset = out["assets"][0]
    assert asset["visual_style"] == "photoreal"
    assert asset["pcg"]["visual_style"] == "photoreal"
    assert asset["biome"] == "urban"
    assert asset["primary_file_rel_path"] == "packs/wave41/models/evsedan24/evsedan24.glb"


def test_wave41_pool_contains_only_real_cc0_road_vehicles():
    catalog = pa.load_catalog()
    pool = pa._photoreal_vehicle_pool(catalog)
    ids = {a["asset_id"] for a in pool}
    expected = {
        "mcfletch_evsedan24", "mcfletch_suv90", "mcfletch_cargovan75",
        "mcfletch_hatch79", "mcfletch_coupe72", "mcfletch_wagon79",
        "mcfletch_fullvan75", "mcfletch_compact84",
    }
    assert expected <= ids
    assert all(a.get("license_tier") == "cc0" for a in pool)
    assert all(pa._asset_allowed(a, "vehicle") for a in pool)


@pytest.mark.parametrize("change", [{"visual_style": "stylized_lowpoly"}, {"asset_id": "proxy_car"},
                                    {"mesh_rel_path": None}, {"license_tier": "gpl_isolated"}])
def test_vehicle_pool_requires_photoreal_cc0_mesh(change):
    vehicle = pa._photoreal_vehicle_pool(pa.load_catalog())[0]
    assert not pa._photoreal_vehicle_pool({"assets": [{**vehicle, **change}]})


def test_vehicle_gate_checks_real_parking_plane_and_rejects_forged_support(tmp_path):
    scene = RoadScene()
    scene.add_box("pad", 6., 4., 2.2, 3., 6., .4, "prop", tags=["parking"])
    scene.nodes[-1].semantic.attributes.update(slots=1)
    scene.add_box("car", 6., 4., 2.9, 4., 2., .7, "vehicle", yaw=math.pi/2,
                  tags=["parked"], mat="paint")
    car = scene.nodes[-1]
    car.semantic.attributes.update(parking_id="pad", slot=0)
    refs = {}
    pa._populate_street_detail(scene, pa.load_catalog(), refs, 42, random.Random(42))
    world = WorldSpec.model_construct(nodes=scene.nodes, assets=list(refs.values()), extensions={"m11": {}})
    assert _parking(world, {"paint": (1., 0., 0.)})["parked"] == 1
    findings, metrics = gate_vehicle_real_assets(world, tmp_path)
    assert not [f for f in findings if f.severity == "error"]
    assert metrics["photoreal_count"] == metrics["grounded_count"] == 1
    assert metrics["max_contact_error_m"] < 1e-8
    x, y, z = car.transform.t
    car.transform.t = (x, y, z + .15)  # Keep the old grounding attributes.
    assert any(f.severity == "error" for f in gate_vehicle_real_assets(world, tmp_path)[0])
    car.transform.t = (x, y, z)
    car.geometry = PrimitiveGeom(shape="box", size=(4., 2., .7))
    assert any(f.severity == "error" for f in gate_vehicle_real_assets(world, tmp_path)[0])


def test_decal_channels_orientation_and_wall_mount_on_rotated_facade():
    scene = RoadScene()
    road = np.array([[0., 0., 0.], [10., 0., .4], [20., 0., .8]])
    v, f, fp, _ = sweep_road_ribbon(road, np.full(3, 3.2))
    scene.add_mesh_node("road_1", v, f, "road", "asphalt", fp_pts=fp, tags=["street"])
    scene.add_box("wall", 8., 9., 5., 8., 4., 5., "building", yaw=.6, tags=["building_body"])
    body = scene.nodes[-1]
    socket = Socket(name="unit", t=(2., -2., -.4), r_quat=tuple(quat_from_yaw(-math.pi/2)),
                    polygon=[(-.6, -.4), (.6, -.4), (.6, .4), (-.6, .4)])
    body.sockets.append(socket)
    scene.add_box("plinth_l", 8., 9., .72, 1.8, .3, .72, "building", yaw=.6, tags=["facade_plinth"])
    base = scene.nodes[-1]
    refs = {}
    pa._populate_street_detail(scene, pa.load_catalog(), refs, 0, random.Random(0))
    mount = next(n for n in scene.nodes if "facade_attachment" in n.tags)
    ref = refs[mount.geometry.asset_id]
    assert ref.pcg["role"] == "wall_attachment"
    rot = quat_to_matrix(body.transform.r_quat)
    tangent, outward = rot[:, 0], -rot[:, 1]
    center = np.asarray(body.transform.t) + rot @ socket.t
    np.testing.assert_allclose(mount.transform.t - center, outward * ref.dimensions_m[1] * mount.transform.s[1]/2)
    assert ref.dimensions_m[2] * mount.transform.s[2] <= .8
    decals = [n for n in scene.nodes if "decal" in n.tags]
    assert len(decals) == 3
    for decal in decals:
        a = decal.semantic.attributes
        assert {"basecolor", "opacity", "normal_dx", "roughness"} <= a["decal_channels"].keys()
        assert decal.physics.collision == "none"
        np.testing.assert_allclose(quat_to_matrix(decal.transform.r_quat)[:, 2], a["decal_normal"], atol=1e-9)
        if "wall_decal" in decal.tags:
            assert "Leaking" in decal.geometry.asset_id
            delta = np.subtract(decal.transform.t, base.transform.t)
            assert delta @ outward == pytest.approx(.15)
            assert abs(delta @ tangent) + a["decal_size_m"][0]/2 <= .9
        else:
            assert a["decal_target"] == "road_1"
            assert a["decal_normal"][2] > .99
            assert decal.transform.t[2] != 0.
