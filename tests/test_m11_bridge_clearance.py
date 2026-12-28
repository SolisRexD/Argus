from types import SimpleNamespace

import numpy as np
import pytest

from argus.pcg.causal_types import BridgeSpan
from argus.pcg.road_assembly import RoadScene, _bridge_structure
from argus.pcg.spline_road import sweep_road_ribbon


def test_bridge_caps_contact_deck_below_graded_road_skirts():
    scene = RoadScene()
    arc = np.arange(41.)
    alignment = np.column_stack((arc, arc * 0., 3. - .001 * (arc-20)**2))
    widths = np.full(len(arc), 3.4)
    v, f, fp, _ = sweep_road_ribbon(alignment, widths)
    scene.add_mesh_node("road_x", v, f, "road", "asphalt", fp)
    span = BridgeSpan(edge_id="x", center=(20, 0), length_m=20., water_z=0.)
    edge = SimpleNamespace(edge_id="x", curb_width_m=.15, sidewalk_width_m=1.8)
    _bridge_structure(scene, edge, alignment, widths, arc, [span], m11=True)
    deck = scene.nodes[1]
    bottom = deck.transform.t[2] - deck.geometry.size[2]/2
    caps = [n for n in scene.nodes if {"abutment", "wing_wall"}.intersection(n.tags)]
    assert len(caps) == 6
    for support in caps:
        cap = support.transform.t[2] + support.geometry.size[2]/2
        assert cap == pytest.approx(bottom)
        approach = v[np.abs(v[:, 0] - support.transform.t[0]) <= 2.5]
        assert approach[:, 2].min() - cap >= .049
