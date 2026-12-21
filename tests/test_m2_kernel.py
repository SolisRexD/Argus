"""M2 kernel tests: seed tree, oracles, binder, observers, episode protocol."""
import json

import numpy as np
import pytest
from shapely.geometry import Point, Polygon

from argus.catalog.binder import Binder, SemanticSlot
from argus.observers import AerialSpec, ObserverSampler, StreetViewSpec, AERIAL_PRESETS
from argus.observers.constraints import Clearance, constraint_schema
from argus.observers.episode import EpisodeWriter, validate_episode
from argus.oracles import Oracles
from argus.pcg.seeds import SeedTree


def test_seed_tree_sweeps():
    t = SeedTree(42)
    fw = list(t.sweep("freeze_world", 4))
    assert len({v.stream("topology").seed for v in fw}) == 1
    assert len({v.stream("placement").seed for v in fw}) == 1
    assert len({v.stream("observer").seed for v in fw}) == 4
    ft = list(t.sweep("freeze_task", 4))
    assert len({v.stream("observer").seed for v in ft}) == 1
    assert len({v.stream("topology").seed for v in ft}) == 4
    assert SeedTree.from_dict(t.to_dict()).to_dict() == t.to_dict()


def test_oracles_height_ray_frenet(world_pkg):
    w, wd = world_pkg
    o = Oracles(w, wd)
    h = o.height.height_at(10, -1.75)
    assert abs(h - 0.0) < 0.15  # carved road corridor
    hit = o.ray.raycast((10, -1.75, 5), (0, 0, -1))
    assert hit is not None and abs(hit.distance - 5.0) < 1e-6
    lid, s, d = o.frenet.to_frenet(20, -1.75)
    x, y, z = o.frenet.to_cartesian(lid, s, d)
    assert abs(x - 20) < 1e-6 and abs(y + 1.75) < 1e-6
    assert o.clearance.distance_to(20, -1.75, 1.0) > 3.0


def test_binder_profiles_and_proxy():
    cat = {"assets": [
        {"asset_id": "a1", "semantic_class": "tree", "license": "CC0 1.0 Universal",
         "confidence": "medium", "verified_by_human": False, "dimensions_m": [1, 1, 4], "tags": ["tree"]},
        {"asset_id": "a2", "semantic_class": "tree", "license": "CC0 1.0 Universal",
         "confidence": "low", "verified_by_human": False, "dimensions_m": [1, 1, 4], "tags": ["tree"]},
    ]}
    slot = SemanticSlot(slot_id="s1", semantic_class="tree", open_vocab=["tree"],
                        size_range_m={"x": (0.8, 2.0), "y": (0.8, 2.0), "z": (3, 6)})
    import random
    b = Binder(cat, "dev").bind(slot, random.Random(1))
    assert b.kind == "asset" and b.asset_id == "a1" and b.hit_level == "exact_class"
    assert b.scale is not None and abs(b.scale[2] - 4.5 / 4) < 1e-9
    b2 = Binder({"assets": [cat["assets"][1]]}, "dev").bind(slot, random.Random(1))
    assert b2.proxy and b2.hit_level == "proxy" and b2.proxy_size == (1.4, 1.4, 4.5)
    rel = Binder(cat, "release")
    b3 = rel.bind(slot, random.Random(1))
    assert b3.proxy  # release requires human verification
    assert rel.provenance()[0]["proxy"] is True
    with pytest.raises(Exception):
        Binder({"assets": []}, "dev", {"allow_proxy": False}).bind(slot, random.Random(1))


def test_observer_prefilter_and_determinism(world_pkg):
    w, wd = world_pkg
    s = ObserverSampler(w, Oracles(w, wd))
    t = SeedTree(42)
    r1 = s.sample(StreetViewSpec(), t.stream("observer").derive("street"), 5)
    r2 = s.sample(StreetViewSpec(), t.stream("observer").derive("street"), 5)
    assert [p.t for p in r1.poses] == [p.t for p in r2.poses]
    assert len(r1.poses) == 5
    strict = StreetViewSpec(constraints=[Clearance(min_m=500.0)])
    r3 = s.sample(strict, t.stream("observer").derive("strict"), 3, max_tries=200)
    assert len(r3.poses) == 0 and r3.stats["rejected_by_constraint"].get("clearance", 0) > 0


def test_aerial_presets_and_inset(world_pkg):
    w, wd = world_pkg
    assert AERIAL_PRESETS["survey"] == (0.80, 0.70)
    assert AERIAL_PRESETS["mask_sparse"] == (0.60, 0.50)
    s = ObserverSampler(w, Oracles(w, wd))
    r = s.sample(AerialSpec(preset="mask_sparse"), SeedTree(1).stream("observer").derive("a"), 4)
    assert len(r.poses) == 4
    for p in r.poses:
        assert p.meta["overlap"] == [0.6, 0.5]
        assert abs(p.t[0]) < 55 and abs(p.t[1]) < 55


def test_constraint_schema_json():
    sch = constraint_schema()
    assert "oneOf" in sch or "$defs" in sch


def test_episode_writer_protocol(tmp_path):
    meta = {"world_hash": "x", "depth": {"format": "npy_float32", "semantics": "z_buffer_meters",
                                        "invalid": "nan", "sky": "nan"}}
    w = EpisodeWriter(tmp_path / "ep", meta)
    w.add_frame({"frame_idx": 0, "t": (0, 0, 2), "r_quat": (1, 0, 0, 0), "sensor_id": "cam",
                 "files": {}})
    with pytest.raises(ValueError):
        w.add_frame({"frame_idx": 5, "t": (0, 0, 2), "r_quat": (1, 0, 0, 0), "sensor_id": "cam", "files": {}})
    w.abort()
    assert not (tmp_path / "ep" / "meta.json").exists()
    assert validate_episode(tmp_path / "ep")
    w2 = EpisodeWriter(tmp_path / "ep2", meta)
    w2.add_frame({"frame_idx": 0, "t": (0, 0, 2), "r_quat": (1, 0, 0, 0), "sensor_id": "cam", "files": {}})
    w2.close()
    assert validate_episode(tmp_path / "ep2") == []
