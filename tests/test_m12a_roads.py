from types import SimpleNamespace

import numpy as np
import pytest

from argus.generators.palimpsest_world import DEFAULTS
from argus.pcg.causal_types import BridgeSpan, TensorEdge
from argus.pcg.road_assembly import RoadScene, _bridge_rails, sweep_network


def test_graded_parapets_and_steel_coping_follow_same_stations():
    scene = RoadScene()
    arc = np.arange(41.)
    alignment = np.column_stack((arc, .012 * (arc-20)**2, 3. - .001 * (arc-20)**2))
    edge = SimpleNamespace(edge_id="x", curb_width_m=.15, sidewalk_width_m=1.8, curb_height_m=.16)
    span = BridgeSpan(edge_id="x", center=(20, 0), length_m=20., water_z=0.)
    _bridge_rails(scene, edge, alignment, np.full_like(arc, 3.4), arc, [span], detailed=True)
    assert len([n for n in scene.nodes if "rail_post" in n.tags]) >= 4
    meshes = [n for n in scene.nodes if "swept_profile" in n.tags]
    assert len(meshes) == 4
    for rail, cap in zip(meshes[::2], meshes[1::2]):
        assert cap.material == "rail_steel"
        assert cap.geometry.bounds_min[2] == pytest.approx(rail.geometry.bounds_min[2] + .95)
        assert cap.geometry.bounds_max[2] == pytest.approx(rail.geometry.bounds_max[2] + .065)


def test_stop_lines_are_paint_on_inbound_lane_only():
    nodes = dict(o=(0., 0.), a=(-60., 0.), b=(60., 0.), c=(0., 60.), d=(0., -60.))
    edges = [TensorEdge(u+v, u, v, [nodes[u], nodes[v]], road_class="street")
             for u, v in (("a", "o"), ("o", "b"), ("c", "o"), ("o", "d"))]
    flat = SimpleNamespace(eval_scalar=lambda x, y: 0., eval=lambda x, y: np.zeros_like(x))
    scene = sweep_network(nodes, edges, flat, dict(DEFAULTS, m12a=True))
    bars = {n.id: n for n in scene.nodes if "stop_line" in n.tags}
    assert len(bars) == sum(m.kind == "crosswalk" for m in scene.markings) == 8
    for i, mark in enumerate(scene.markings):
        if mark.kind != "stop_line":
            continue
        bar = bars.pop(mark.node_ref)
        assert bar.physics.collision == "none" and bar.material == "marking"
        zebra = scene.markings[i-1]
        assert zebra.kind == "crosswalk"
        center = np.mean(zebra.polyline, axis=0)
        offset = center - nodes[bar.id.split("_")[1]]
        forward = offset / np.linalg.norm(offset)
        delta = np.asarray(mark.polyline) - center
        assert np.allclose(delta @ forward, 1.95)
        assert np.all(delta @ [-forward[1], forward[0]] > 0)
    assert not bars


def test_rounded_mesh_mouth_distinguishes_quantization_from_missing_support():
    from argus.qa.foundation import _triangle_z_at_xy

    triangle = np.array([[-325.43832, -14.58735, 3.59785],
                         [-325.68227, -13.71066, 3.59785],
                         [-323.92066, -15.15650, 3.56023]])
    x, y = -325.45708995246963, -14.519909965896376
    assert _triangle_z_at_xy(triangle, [[0, 1, 2]], x, y) == pytest.approx(3.59785)
    assert _triangle_z_at_xy(triangle, [[0, 1, 2]], x-.00001, y) is None
