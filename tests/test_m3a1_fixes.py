"""M3a.1 P0 regression locks: footprint scale, layout backtrack/+X/edge-only,
prefab external pose, asset fallback/scale contract."""
import math
import random

import numpy as np
import pytest
from shapely.geometry import Polygon

from argus.catalog.binder import Binder, SemanticSlot
from argus.ir.core import (AssetRef, GeneratorInfo, Meta, Node, PrimitiveGeom, Semantic,
                           Transform, WorldSpec)
from argus.ir.geometry import effective_geometry, node_footprint
from argus.ontology import default_ontology
from argus.pcg.layout import LayoutSolver, PlaceRequest, SupportSurface, _rect_fp
from argus.pcg.prefab import Prefab, instantiate


def _meta():
    return Meta(id="t", name="t", generator=GeneratorInfo(name="t", version="0", seed=1, params_hash="x"))


def test_footprint_scale_applied_once():
    w = WorldSpec(meta=_meta(), ontology=default_ontology(), nodes=[
        Node(id="b", transform=Transform(t=(0, 0, 0), s=(2, 3, 1)),
             geometry=PrimitiveGeom(shape="box", size=(1, 1, 1)),
             semantic=Semantic(cls="prop", instance_id=1))])
    fp = node_footprint(w, w.node("b"))
    assert abs(fp.area - 6.0) < 1e-9


def test_layout_backtrack_required():
    surf = SupportSurface(polygon=[(0, 0), (6, 0), (6, 3), (0, 3)],
                          forbidden=[[(3.6, 0), (6, 0), (6, 2.3), (3.6, 2.3)]])
    reqs = [PlaceRequest("a", (1.6, 0.8), [{"kind": "against_edge", "edges": [0]}], margin=0.02),
            PlaceRequest("b", (1.6, 2.2), [{"kind": "against_edge", "edges": [0]}], margin=0.02)]
    solver = LayoutSolver(surf, random.Random(3))
    sol = solver.solve(reqs)
    assert solver.stats["backtracks"] >= 1
    pa = next(p for p in sol if p.req_id == "a")
    pb = next(p for p in sol if p.req_id == "b")
    assert abs(pa.x - 3.0) < 1e-6 and abs(pb.x - 1.12) < 1e-6
    # +X forward = inward normal (south edge -> +Y): yaw = pi/2, depth = dx/2+margin
    assert abs(pa.yaw - math.pi / 2) < 1e-9
    assert abs(pa.y - (1.6 / 2 + 0.02)) < 1e-6
    fa = _rect_fp(pa.x, pa.y, pa.yaw, *reqs[0].footprint, 0.02)
    fb = _rect_fp(pb.x, pb.y, pb.yaw, *reqs[1].footprint, 0.02)
    assert not fa.intersects(fb)


def test_layout_edge_only_no_silent_fallback():
    surf = SupportSurface(polygon=[(0, 0), (2, 0), (2, 2), (0, 2)])
    req = PlaceRequest("wide", (3.0, 1.0), [{"kind": "against_edge"}])
    with pytest.raises(RuntimeError):
        LayoutSolver(surf, random.Random(1), max_backtracks=4).solve([req])


def test_prefab_external_pose_composed():
    pf = Prefab(prefab_id="p", nodes=[
        {"local_id": "root", "geometry": {"shape": "box", "size": (1, 1, 1)}, "cls": "table",
         "t": (1, 0, 0), "yaw": 0.3},
        {"local_id": "child", "parent": "root", "geometry": {"shape": "box", "size": (0.2, 0.2, 0.2)},
         "cls": "prop", "t": (0.5, 0, 0.6)},
    ])
    nodes, _ = instantiate(pf, "x", parent="root", t=(5, 5, 0), yaw=math.pi / 2, instance_base=0)
    w = WorldSpec(meta=_meta(), ontology=default_ontology(), nodes=nodes)
    t_root, q_root = w.world_pose(w.node("x_root"))
    expect = np.array([5, 5, 0]) + np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1]]) @ np.array([1, 0, 0])
    assert np.allclose(t_root, expect, atol=1e-9)
    rel = w.world_pose(w.node("x_child"))[0] - t_root
    from argus.utils import quat_from_yaw, quat_to_matrix
    R = quat_to_matrix(quat_from_yaw(math.pi / 2 + 0.3))   # external yaw + root local yaw
    assert np.allclose(rel, R @ np.array([0.5, 0, 0.6]), atol=1e-9)


def test_asset_fallback_unscaled_scale_in_node():
    cat = {"assets": [{"asset_id": "a1", "semantic_class": "table", "license": "CC0 1.0 Universal",
                       "confidence": "medium", "dimensions_m": [2.0, 1.0, 0.8],
                       "rel_path": "models/x", "root_var": "ARTLIBRARY_ROOT",
                       "mesh_rel_path": "models/x/m.gltf", "files": []}]}
    slot = SemanticSlot(slot_id="s", semantic_class="table",
                        size_range_m={"x": (3.8, 4.2), "y": (1.8, 2.2), "z": (1.4, 1.8)})
    b, ref = Binder(cat, "dev").bind_ref(slot, random.Random(1))
    assert ref.fallback.size == (2.0, 1.0, 0.8)   # unscaled centered box
    u = b.scale[0]
    w = WorldSpec(meta=_meta(), ontology=default_ontology(), assets=[ref], nodes=[
        Node(id="obj", transform=Transform(t=(0, 0, 0), s=b.scale),
             geometry={"kind": "asset", "asset_id": "a1"},
             semantic=Semantic(cls="table", instance_id=1))])
    fp = node_footprint(w, w.node("obj"))
    assert abs(fp.area - (2.0 * u) * (1.0 * u)) < 1e-9   # scale applied exactly once
