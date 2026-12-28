"""M11 CGA facade grammar and independent opening gate."""
from __future__ import annotations

import numpy as np
import pytest

from argus.generators.palimpsest_world import generate
from argus.ir.core import (GeneratorInfo, Meta, Node, PrimitiveGeom, Semantic,
                           WorldSpec)
from argus.ontology import default_ontology
from argus.qa.foundation import gate_facade_openings
from argus.utils import quat_to_matrix


@pytest.fixture(scope="module")
def town():
    cfg = {
        "theme": "town", "extent_m": 800, "river_width_m": 18,
        "relief_m": 36, "tributaries": 1, "lake": False,
        "georef": "nwpu_changan", "m11": True,
    }
    return generate(cfg, 42, "m11_facade_test")[0]


def test_m11_facades_emit_real_openings_and_attach_socket(town):
    world = town
    bodies = [n for n in world.nodes if "building_body" in (n.tags or [])]
    details = [n for n in world.nodes if "facade_detail" in (n.tags or [])]
    assert len(bodies) >= 20
    assert len(details) >= len(bodies) * 8
    assert all(any(s.kind == "attach" and s.polygon for s in n.sockets) for n in bodies)
    findings, metrics = gate_facade_openings(world)
    assert metrics["passed_buildings"] == metrics["checked_buildings"]
    assert not [f for f in findings if f.severity == "error"]
    assert all(n.semantic.cls == "building" and n.physics.collision == "none" for n in details)
    assert metrics["min_window_recess_m"] == pytest.approx(.17)
    assert metrics["min_door_recess_m"] == pytest.approx(.18)
    assert metrics["doors"] == len(bodies) < metrics["windows"]
    assert {"stringcourse", "canopy", "step", "mullion", "sill", "coping",
            "roof_equipment", "eaves_overhang", "rail"} <= {t for n in details for t in n.tags}


@pytest.mark.parametrize("tag", ["window_glass", "facade_door"])
def test_gate_rejects_flush_openings_even_with_forged_depth(town, tag):
    target = next(n for n in town.nodes if tag in n.tags)
    body = town.node(target.semantic.attributes["building_id"])
    moved = target.model_copy(deep=True)
    normal = quat_to_matrix(body.transform.r_quat)[:, 1]
    moved.transform.t = tuple(np.array(target.transform.t) - .15*normal)
    moved.semantic.attributes["recess_depth_m"] = .25
    nodes = [moved if n is target else n for n in town.nodes
             if n.semantic.attributes.get("building_id") == body.id]
    findings, metrics = gate_facade_openings(town.model_copy(update={"nodes": nodes}))
    assert metrics["passed_buildings"] == 0
    assert any("invalid inset" in f.message for f in findings if f.severity == "error")


def test_gate_facade_openings_rejects_proxy_building_without_geometry():
    world = WorldSpec(
        meta=Meta(id="negative", name="negative",
                  generator=GeneratorInfo(name="test", version="1", seed=1,
                                          params_hash="negative")),
        ontology=default_ontology(),
        nodes=[Node(
            id="lot_0_body",
            geometry=PrimitiveGeom(shape="box", size=(10.0, 12.0, 8.0)),
            semantic=Semantic(cls="building", instance_id=1),
            tags=["body", "building_body"],
        )],
    )
    findings, metrics = gate_facade_openings(world)
    assert metrics["checked_buildings"] == 1
    assert metrics["passed_buildings"] == 0
    assert any(f.severity == "error" and "window_glass" in f.message for f in findings)
