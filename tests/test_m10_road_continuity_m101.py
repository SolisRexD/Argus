"""Exercise the M10.1 geometry gate against real IR objects."""
import numpy as np
import pytest

from argus.ir.core import GeneratorInfo, Meta, Node, PrimitiveGeom, Semantic, Transform, WorldSpec
from argus.ir.extensions import RoadNetwork
from argus.ontology import default_ontology
from argus.pcg.road_assembly import _return_path
from argus.qa.foundation import gate_road_continuity


@pytest.mark.parametrize("angle", [60., 90., 115.])
def test_outer_arc_touches_both_arms_with_constant_radius(angle):
    theta = np.radians(angle)
    corner = np.array([4., 3.])
    a = np.array([1., 0.])
    b = np.array([np.cos(theta), np.sin(theta)])
    path = _return_path(corner + 14*a, corner + 11*b, a, b, 4.)
    run = 4. / np.tan(theta/2)
    np.testing.assert_allclose(path[1], corner + run*a)
    np.testing.assert_allclose(path[-2], corner + run*b)
    center = corner + [run, 4.]
    np.testing.assert_allclose(np.linalg.norm(path[1:-1] - center, axis=1), 4., atol=1e-6)


@pytest.mark.parametrize("kind", ["sidewalk", "curb_border"])
def test_moving_concrete_onto_asphalt_fails_independent_gate(tmp_path, kind):
    def slab(cls, i, y):
        return Node(id=cls, transform=Transform(t=(0, y, 0)),
                    geometry=PrimitiveGeom(shape="box", size=(10, 4, .2)),
                    semantic=Semantic(cls=cls, instance_id=i))

    world = WorldSpec(meta=Meta(id="road", name="road", generator=GeneratorInfo(
        name="test", version="1", seed=42, params_hash="x")),
        ontology=default_ontology(), nodes=[slab("road", 1, 0), slab(kind, 2, 4)],
        extensions={"road_network": RoadNetwork(lanes=[]).model_dump()})
    findings, metrics = gate_road_continuity(world, tmp_path)
    assert not any(f.severity == "error" for f in findings)
    assert metrics[kind]["overlap_ratio"] == 0.
    world.nodes[1].transform.t = (0, 3, 0)
    findings, metrics = gate_road_continuity(world, tmp_path)
    assert any(f.severity == "error" for f in findings)
    assert metrics[kind]["overlap_ratio"] == .25
