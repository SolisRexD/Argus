import math
import random
from types import SimpleNamespace

import numpy as np
import pytest
from shapely.geometry import box

from argus.ir.core import WorldSpec
from argus.pcg.parcel_architecture import _Site, _building, _secondary_facades
from argus.pcg.road_assembly import RoadScene
from argus.qa.all_side_facades import gate_all_side_facades


def _block(campus=False, gap=None):
    scene = RoadScene()
    sites = {}
    u = np.array([math.cos(.56), math.sin(.56)])
    width = 39. if campus else 16.
    kind = "courtyard" if campus else "residence"
    for i in range(1 if gap is None else 2):
        start = np.array([15., -81.]) + i*(width*.76 + (gap or 0.))*u
        site = _Site("b", SimpleNamespace(edge_id="a"), start, u, 5., width, 28.,
                     .5, box(0, 0, width, 28.), 0., 2.)
        sites[f"lot_{i}"] = site
        _building(scene, site, i, kind, "stepped" if campus else "gable",
                  "wall_ash", 15., 4., random.Random(9), m11=True)
    _secondary_facades(scene, sites)
    return WorldSpec.model_construct(nodes=scene.nodes)


def test_rotated_campus_wings_courtyard_and_setback():
    world = _block(campus=True)
    findings, m = gate_all_side_facades(world)
    assert not [f for f in findings if f.severity == "error"]
    assert m["wing_elevations"] == 6
    assert m["stepped_elevations"] == 4
    assert m["plinths"] == m["eligible_elevations"] == m["glazed_elevations"] == 13
    assert m["min_recess_m"] == pytest.approx(.165)
    assert any("secondary_downpipe" in n.tags for n in world.nodes)


def test_neighbour_blocks_opposing_faces_and_keeps_plinths():
    world = _block(gap=1.)
    findings, m = gate_all_side_facades(world)
    assert not [f for f in findings if f.severity == "error"]
    assert m["blind_elevations"] == 2
    assert m["glazed_elevations"] == 4
    assert m["plinths"] == m["elevations"] == 6


@pytest.mark.parametrize("role", ["glass", "plinth", "jamb", "sill", "course", "pier"])
def test_missing_side_solids_fail_independent_measurement(role):
    world = _block()
    world.nodes[:] = [n for n in world.nodes
                      if not (n.semantic.attributes.get("elevation") == "lot_0_body_rear"
                              and f"secondary_{role}" in n.tags)]
    findings, m = gate_all_side_facades(world)
    assert m["failures"] and any(f.severity == "error" for f in findings)


def test_moved_pane_fails_even_when_geometry_claims_are_untouched():
    world = _block()
    glass = next(n for n in world.nodes if "secondary_glass" in n.tags)
    glass.transform.t = tuple(np.add(glass.transform.t, [0., .15, 0.]))
    findings, _ = gate_all_side_facades(world)
    assert any(f.severity == "error" for f in findings)
