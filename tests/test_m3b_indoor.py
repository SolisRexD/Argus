"""M3b: 2.5D navmesh (cross-floor + dirty refresh), indoor gates, OVON, preview overlays."""
import random

import numpy as np
import pytest
from shapely.geometry import Polygon

from argus.generators.indoor import generate
from argus.ir.io import load_world, save_world
from argus.observers.ovon import OVONEpisodeSpec, sample_ovon
from argus.oracles import Oracles
from argus.pcg.seeds import SeedTree
from argus.preview import build_preview
from argus.qa.indoor import qa_indoor


@pytest.fixture(scope="module")
def indoor_pkg(tmp_path_factory):
    d = tmp_path_factory.mktemp("indoor")
    w, a, p = generate({"storeys": 2}, 11, "duplex_test")
    save_world(w, d / "world", a, p)
    return w, d / "world"


def test_multifloor_path_and_dirty_refresh(indoor_pkg):
    w, wd = indoor_pkg
    nav = Oracles(w, wd).navmesh
    assert nav.floors() == ["storey_0", "storey_1"]
    rng = random.Random(2)
    a = nav.sample_free(rng, floor_id="storey_0")
    b = nav.sample_free(rng, floor_id="storey_1")
    p = nav.path(a, b)
    assert p is not None and max(q[2] for q in p) > 2.0
    # block the stair landing region on storey_0 -> cross-floor path must break
    po = nav.portals()[0]
    bbox = (po["x"] - 0.6, 2.4, po["x"] + 0.6, 5.0)   # whole stair zone: both portal landings
    nav.invalidate_region("storey_0", bbox, walkable_fn=lambda x, y: False)
    assert nav.path(a, b) is None
    nav.invalidate_region("storey_0", bbox, walkable_fn=lambda x, y: True)
    assert nav.path(a, b) is not None


def test_indoor_gates_pass_and_negative(indoor_pkg, tmp_path):
    import json
    w, wd = indoor_pkg
    prov = json.loads((wd / "provenance.json").read_text("utf8"))
    assert not [b for b in prov["bindings"] if b["slot_id"] == "probe"]  # layout reuses final binding
    assert not [f for f in qa_indoor(wd) if f["severity"] == "error"]
    w2 = w.model_copy(deep=True)
    furn = next(n for n in w2.nodes if n.semantic and n.semantic.cls == "sofa")
    wall = next(n for n in w2.nodes if n.semantic and n.semantic.cls == "wall" and n.geometry)
    furn.transform.t = wall.transform.t
    d2 = tmp_path / "bad"
    save_world(w2, d2, {}, {})
    errs = [f for f in qa_indoor(d2) if f["severity"] == "error"]
    assert any(f["code"] == "indoor.penetration" for f in errs)


def test_ovon_determinism_and_geodesic(indoor_pkg):
    w, wd = indoor_pkg
    o = Oracles(w, wd)
    spec = OVONEpisodeSpec(n_episodes=3)
    e1, p1, s1 = sample_ovon(w, o, spec, SeedTree(5).stream("observer").derive("ovon"), 3)
    e2, p2, s2 = sample_ovon(w, o, spec, SeedTree(5).stream("observer").derive("ovon"), 3)
    assert [e["task_id"] for e in e1] == [e["task_id"] for e in e2]
    assert [p.t for p in p1] == [p.t for p in p2]
    assert len(e1) == 3
    for e in e1:
        assert spec.min_geo_m <= e["geodesic_m"] <= spec.max_geo_m
        assert e["path"] and e["goal_viewpoint"]


def test_preview_indoor_overlay(indoor_pkg):
    import json
    w, wd = indoor_pkg
    out = build_preview(w, wd)
    payload = json.loads((out / "index.html").read_text("utf-8").split('id="payload">')[1].split("</script>")[0])
    assert payload["indoor"] and len(payload["indoor"]["rooms"]) == 8
    assert len(payload["indoor"]["portals"]) == 2
    app = (out / "app.js").read_text("utf-8")
    assert "Ceilings" in app
