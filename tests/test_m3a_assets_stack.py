"""M3a: BVH near-plane clipping, AssetGeom across oracles/preview/adapters, bundling."""
import json
import os

import numpy as np
import pytest

from argus.adapters import get_adapter
from argus.ir.core import (AssetRef, GeneratorInfo, Meta, Node, PrimitiveGeom, Semantic,
                           Transform, WorldSpec, Light, Environment)
from argus.ontology import default_ontology
from argus.oracles import Oracles
from argus.preview import build_preview


def _meta():
    return Meta(id="t", name="t", generator=GeneratorInfo(name="t", version="0", seed=1, params_hash="x"))


def test_pixel_fraction_near_plane_clip(tmp_path):
    w = WorldSpec(meta=_meta(), ontology=default_ontology(), nodes=[
        Node(id="big", transform=Transform(t=(0.5, 0, 1)),
             geometry=PrimitiveGeom(shape="box", size=(4, 2, 2)),
             semantic=Semantic(cls="building", instance_id=1))])
    d = tmp_path / "w"
    from argus.ir.io import save_world
    save_world(w, d, {}, {})
    o = Oracles(w, d)
    intr = w.sensors[0].intrinsics if w.sensors else None
    from argus.ir.core import CameraIntrinsics
    intr = CameraIntrinsics(width=1920, height=1080, fx=960, fy=960, cx=960, cy=540)
    q = (1, 0, 0, 0)
    frac = o.ray.pixel_fraction(w.node("big"), (0, 0, 1), q, intr)
    assert frac > 0.05, f"straddling object must project in-front portion, got {frac}"
    behind = WorldSpec(meta=_meta(), ontology=default_ontology(), nodes=[
        Node(id="back", transform=Transform(t=(-5, 0, 1)),
             geometry=PrimitiveGeom(shape="box", size=(2, 2, 2)),
             semantic=Semantic(cls="building", instance_id=1))])
    save_world(behind, tmp_path / "w2", {}, {})
    o2 = Oracles(behind, tmp_path / "w2")
    assert o2.ray.pixel_fraction(behind.node("back"), (0, 0, 1), q, intr) == 0.0


def test_asset_geom_ray_and_adapters(tmp_path):
    w = WorldSpec(meta=_meta(), ontology=default_ontology(),
                  assets=[AssetRef(asset_id="a1", fallback=PrimitiveGeom(shape="box", size=(2, 2, 2)))],
                  nodes=[Node(id="obj", transform=Transform(t=(5, 0, 1), s=(1, 1, 1)),
                              geometry={"kind": "asset", "asset_id": "a1"},
                              semantic=Semantic(cls="prop", instance_id=1))])
    from argus.ir.io import save_world
    d = tmp_path / "w"
    save_world(w, d, {}, {})
    o = Oracles(w, d)
    hit = o.ray.raycast((0, 0, 1), (1, 0, 0))
    assert hit is not None and hit.node_id == "obj" and abs(hit.distance - 4.0) < 1e-6
    # scaled asset node
    w2 = w.model_copy(deep=True)
    w2.node("obj").transform.s = (2, 2, 2)
    save_world(w2, tmp_path / "w2", {}, {})
    o2 = Oracles(w2, tmp_path / "w2")
    hit2 = o2.ray.raycast((0, 0, 1), (1, 0, 0))
    assert hit2 is not None and abs(hit2.distance - 3.0) < 1e-6
    for eng in ("mujoco", "isaacsim"):
        r = get_adapter(eng).compile(w, d, tmp_path / "build")
        assert r["files"]
    out = build_preview(w, d)
    payload = json.loads((out / "index.html").read_text("utf-8").split('id="payload">')[1].split("</script>")[0])
    assert payload["nodes"][0]["geom"]["shape"] == "box"
    assert payload["nodes"][0]["s"] == [1, 1, 1]


def test_blender_bundle_only_referenced(tmp_path, monkeypatch):
    lib = tmp_path / "lib" / "models" / "x"
    lib.mkdir(parents=True)
    (lib / "m.gltf").write_text('{"asset":{"version":"2.0"}}', "utf-8")
    other = tmp_path / "lib" / "models" / "y"
    other.mkdir(parents=True)
    (other / "m.gltf").write_text("{}", "utf-8")
    monkeypatch.setenv("ARTLIBRARY_ROOT", str(tmp_path / "lib"))
    w = WorldSpec(meta=_meta(), ontology=default_ontology(),
                  assets=[AssetRef(asset_id="a1", root_var="ARTLIBRARY_ROOT", rel_path="models/x",
                                   mesh_rel_path="models/x/m.gltf",
                                   fallback=PrimitiveGeom(shape="box", size=(1, 1, 1)))],
                  nodes=[Node(id="obj", geometry={"kind": "asset", "asset_id": "a1"},
                              semantic=Semantic(cls="prop", instance_id=1))],
                  environment=Environment(lights=[Light(id="key", kind="area", energy=100, size=2)]))
    from argus.ir.io import save_world
    d = tmp_path / "w"
    save_world(w, d, {}, {})
    from argus.adapters.blender import BlenderAdapter
    r = BlenderAdapter().compile(w, d, tmp_path / "build", bundle_assets=True)
    assert (tmp_path / "build" / "blender" / "assets" / "a1" / "m.gltf").is_file()
    assert not (tmp_path / "build" / "blender" / "assets" / "y").exists()
    import py_compile
    py_compile.compile(str(tmp_path / "build" / "blender" / "build_blender.py"), doraise=True)
