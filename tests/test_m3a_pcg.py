"""M3a: catalog glTF dims, uniform-scale binder, prefab trees, layout solver."""
import json
import random

import numpy as np
import pytest
from shapely.geometry import Polygon

from argus.assets import gltf_dimensions, import_artlibrary, map_semantic
from argus.catalog.binder import Binder, SemanticSlot
from argus.pcg.layout import LayoutSolver, PlaceRequest, SupportSurface
from argus.pcg.prefab import Prefab, instantiate, socket_world_pose
from argus.ir.core import WorldSpec, Meta, GeneratorInfo
from argus.ontology import default_ontology


def _gltf_fixture(tmp_path):
    doc = {"asset": {"version": "2.0"},
           "accessors": [{"min": [-0.5, 0.0, -0.3], "max": [0.5, 0.8, 0.3], "count": 8}],
           "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}]}
    g = tmp_path / "models" / "props" / "x" / "thing_01"
    g.mkdir(parents=True)
    (g / "thing.gltf").write_text(json.dumps(doc), "utf-8")
    (g / "SOURCE.json").write_text(json.dumps({
        "asset_id": "thing_01", "license": "CC0 1.0 Universal",
        "publisher_category": "Furniture/Tables", "publisher_tags": ["table", "wood"]}), "utf-8")
    (g / "CLASSIFICATION.json").write_text(json.dumps({
        "concept_id": "manmade.furniture.table", "confidence": "medium",
        "verified_by_human": False}), "utf-8")
    return tmp_path


def test_gltf_dims_yup_to_zup(tmp_path):
    root = _gltf_fixture(tmp_path)
    dims, name = gltf_dimensions(root / "models" / "props" / "x" / "thing_01" / "thing.gltf")
    assert name == "thing.gltf"
    assert np.allclose(dims, (1.0, 0.6, 0.8))  # (dx, dz, dy)
    cat = import_artlibrary(root, tmp_path / "cat.json")
    a = cat["assets"][0]
    assert a["semantic_class"] == "table"
    assert "table" in a["open_vocab"] and a["confidence"] == "medium"
    assert a["mesh_rel_path"].endswith("thing.gltf")
    assert np.allclose(a["dimensions_m"], (1.0, 0.6, 0.8))


def test_binder_uniform_scale_and_ref(tmp_path):
    root = _gltf_fixture(tmp_path)
    cat = import_artlibrary(root, tmp_path / "cat.json")
    slot = SemanticSlot(slot_id="s", semantic_class="table",
                        size_range_m={"x": (1.8, 2.2), "y": (1.0, 1.4), "z": (1.4, 1.8)})
    b, ref = Binder(cat, "dev").bind_ref(slot, random.Random(5))
    assert b.kind == "asset" and b.scale is not None
    assert b.scale[0] == b.scale[1] == b.scale[2]  # uniform, no stretch
    assert ref.asset_id == "thing_01" and ref.fallback is not None
    assert ref.mesh_rel_path.endswith("thing.gltf")
    assert ref.content_hash and len(ref.content_hash) == 64
    # size prefilter: absurd range -> proxy
    slot2 = SemanticSlot(slot_id="s2", semantic_class="table",
                         size_range_m={"x": (0.01, 0.02)})
    b2 = Binder(cat, "dev").bind(slot2, random.Random(5))
    assert b2.proxy or b2.scale[0] < 0.05


def test_prefab_hierarchy_invariance():
    pf = Prefab(prefab_id="desk_set", nodes=[
        {"local_id": "desk", "geometry": {"shape": "box", "size": (1.2, 0.7, 0.75)}, "cls": "table",
         "t": (0, 0, 0.375), "sockets": [{"name": "top", "t": (0, 0, 0.375), "kind": "support"}]},
        {"local_id": "mug", "parent": "desk", "geometry": {"shape": "cylinder", "radius": 0.04, "height": 0.1},
         "cls": "prop", "t": (0.3, 0.1, 0.8)},
    ], sub_slots=[{"slot_id": "lamp", "semantic_class": "lamp", "attach_node": "desk", "socket": "top",
                   "offset": (-0.4, 0, 0)}])
    nodes, att = instantiate(pf, "a", parent="root", t=(5, 5, 0), yaw=0.9, instance_base=10)
    w = WorldSpec(meta=Meta(id="t", name="t", generator=GeneratorInfo(name="t", version="0", seed=1, params_hash="x")),
                  ontology=default_ontology(), nodes=nodes)
    assert w.node("a_mug").parent == "a_desk"
    t1, q1 = socket_world_pose(w, "a_desk", "top")
    # move/rotate the whole prefab root: relative pose desk->mug must stay identical
    rel_before = w.world_pose(w.node("a_mug"))[0] - w.world_pose(w.node("a_desk"))[0]
    from argus.utils import quat_mul, quat_to_matrix
    dq = (0.7071, 0, 0, 0.7071)
    for n in w.nodes:
        if n.id == "a_desk":
            n.transform.t = tuple(np.array(n.transform.t) + np.array([4, -3, 0]))
            n.transform.r_quat = tuple(quat_mul(dq, n.transform.r_quat))
    w2 = w.model_copy(deep=True)
    rel_after = w2.world_pose(w2.node("a_mug"))[0] - w2.world_pose(w2.node("a_desk"))[0]
    R = quat_to_matrix(dq)
    assert np.allclose(rel_after, R @ rel_before, atol=1e-9)
    assert att[0]["attach_node"] == "a_desk" and att[0]["socket"] == "top"


def test_layout_edge_facing_and_collision():
    surf = SupportSurface(polygon=[(0, 0), (6, 0), (6, 4), (0, 4)],
                          forbidden=[[(2.6, -0.1), (3.4, -0.1), (3.4, 1.0), (2.6, 1.0)]])
    reqs = [
        PlaceRequest("cab", (1.0, 0.5), [{"kind": "against_edge", "edges": [0]}]),
        PlaceRequest("chair", (0.5, 0.5), [{"kind": "facing", "target": (3, 2)}]),
        PlaceRequest("box", (0.6, 0.6), []),
    ]
    s1 = LayoutSolver(surf, random.Random(7)).solve(reqs)
    s2 = LayoutSolver(surf, random.Random(7)).solve(reqs)
    assert [(p.req_id, round(p.x, 6), round(p.y, 6), round(p.yaw, 6)) for p in s1] == \
           [(p.req_id, round(p.x, 6), round(p.y, 6), round(p.yaw, 6)) for p in s2]
    cab = next(p for p in s1 if p.req_id == "cab")
    assert abs(cab.y - 0.52) < 1e-6          # depth = dx/2 + margin along inward normal
    assert abs(cab.yaw - 1.5707963267948966) < 1e-6   # +X forward = inward (+Y)
    assert not (2.6 < cab.x < 3.4)            # door forbidden zone avoided
    fps = []
    for p, r in zip(s1, reqs):
        from argus.pcg.layout import _rect_fp
        fps.append(_rect_fp(p.x, p.y, p.yaw, *r.footprint, r.margin))
    for i in range(len(fps)):
        for j in range(i + 1, len(fps)):
            assert not fps[i].intersects(fps[j])
    # infeasible: too many big objects -> bounded backtracking then explicit error
    big = [PlaceRequest(f"b{i}", (3.0, 3.0), []) for i in range(3)]
    with pytest.raises(RuntimeError):
        LayoutSolver(surf, random.Random(1), max_backtracks=8).solve(big)
