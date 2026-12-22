"""M3a: TF tree round-trips and 3D-DOM selector semantics."""
import numpy as np
import pytest

from argus.ir.core import (GeneratorInfo, Meta, Node, PrimitiveGeom, Semantic, Sensor,
                           CameraIntrinsics, Socket, Transform, WorldSpec)
from argus.ir.query import select
from argus.ir.tf import TFTree
from argus.ontology import default_ontology
from argus.utils import quat_from_yaw, quat_mul


def _chain_world():
    q = lambda y, p=0.0: tuple(quat_mul(quat_from_yaw(y), np.array([np.cos(p / 2), 0, np.sin(p / 2), 0])))
    nodes = [
        Node(id="floor", transform=Transform(t=(1, 2, 0), r_quat=q(0.3)),
             geometry=PrimitiveGeom(shape="box", size=(10, 10, 0.1)),
             semantic=Semantic(cls="floor", instance_id=1), tags=["level1"]),
        Node(id="room", parent="floor", transform=Transform(t=(2, 1, 0.1), r_quat=q(0.7)),
             geometry=PrimitiveGeom(shape="box", size=(4, 4, 2.5)),
             semantic=Semantic(cls="wall", instance_id=2), tags=["living"]),
        Node(id="table", parent="room", transform=Transform(t=(0.5, 0.4, 0.75), r_quat=q(1.1, 0.05)),
             geometry=PrimitiveGeom(shape="box", size=(1.2, 0.8, 0.75)),
             semantic=Semantic(cls="table", instance_id=3, open_vocab=["table", "desk"]),
             sockets=[Socket(name="top", t=(0, 0, 0.375), kind="support",
                             polygon=[(-0.6, -0.4), (0.6, -0.4), (0.6, 0.4), (-0.6, 0.4)])]),
        Node(id="mug", parent="table", transform=Transform(t=(0.2, 0.1, 0.45), r_quat=q(2.0, 0.2)),
             geometry=PrimitiveGeom(shape="cylinder", radius=0.04, height=0.1),
             semantic=Semantic(cls="prop", instance_id=4, open_vocab=["mug", "cup"]),
             tags=["graspable"]),
        Node(id="lamp", parent="room", transform=Transform(t=(-1, 1, 1.2), r_quat=q(0.2)),
             geometry=PrimitiveGeom(shape="cylinder", radius=0.1, height=0.4),
             semantic=Semantic(cls="lamp", instance_id=5, open_vocab=["lamp", "light"])),
    ]
    sensors = [Sensor(id="cam", intrinsics=CameraIntrinsics(width=64, height=48, fx=32, fy=32, cx=32, cy=24),
                      mount_node="mug", mount_t=(0, 0, 0.1), mount_r_quat=q(0.4))]
    return WorldSpec(meta=Meta(id="t", name="t", generator=GeneratorInfo(
        name="t", version="0", seed=1, params_hash="x")), ontology=default_ontology(),
        nodes=nodes, sensors=sensors)


def test_tf_nested_roundtrip():
    w = _chain_world()
    tf = TFTree(w)
    frames = ["root", "floor", "room", "table", "mug", "table/top", "cam", "cam_optical"]
    rng = np.random.default_rng(3)
    for a in frames:
        for b in frames:
            t_ab, q_ab = tf.lookup_transform(a, b)
            t_ba, q_ba = tf.lookup_transform(b, a)
            p = rng.uniform(-2, 2, 3)
            p_a = tf.transform_points(a, b, p[None, :])[0]
            p_back = tf.transform_points(b, a, p_a[None, :])[0]
            assert np.linalg.norm(p_back - p) < 1e-9, (a, b)
            # inverse consistency
            R = np.eye(3)
            from argus.utils import quat_to_matrix
            assert np.allclose(quat_to_matrix(q_ab) @ quat_to_matrix(q_ba), R, atol=1e-9)
            assert np.allclose(quat_to_matrix(q_ab) @ t_ba + t_ab, 0, atol=1e-9)


def test_tf_optical_axes():
    w = _chain_world()
    tf = TFTree(w)
    t, q = tf.lookup_transform("cam", "cam_optical")
    from argus.utils import quat_to_matrix
    R = quat_to_matrix(q)
    assert np.allclose(R @ np.array([0, 0, 1]), [1, 0, 0], atol=1e-9)   # optical z -> sensor +X
    assert np.allclose(R @ np.array([1, 0, 0]), [0, -1, 0], atol=1e-9)  # optical x -> sensor -Y
    assert np.allclose(R @ np.array([0, 1, 0]), [0, 0, -1], atol=1e-9)  # optical y -> sensor -Z


def test_dom_selectors():
    w = _chain_world()
    assert [n.id for n in select(w, cls="lamp")] == ["lamp"]
    assert [n.id for n in select(w, open_vocab="mug")] == ["mug"]
    assert [n.id for n in select(w, tag="living")] == ["room"]
    assert [n.id for n in select(w, parent="table")] == ["mug"]
    assert [n.id for n in select(w, ancestor="floor")] == ["room", "table", "mug", "lamp"]
    assert [n.id for n in select(w, has_socket="top")] == ["table"]
    expr = "room[tag=living] > [class=furniture] > [open_vocab~=lamp]"
    assert select(w, expr) == []  # negative: no furniture class in chain
    expr2 = "[tag=living] > [class=lamp]"
    assert [n.id for n in select(w, expr2)] == ["lamp"]
    expr3 = "[tag=living] [open_vocab~=cup]"
    assert [n.id for n in select(w, expr3)] == ["mug"]
    expr4 = "[class=table] > [socket=top]"
    assert select(w, expr4) == []  # socket attr matches node owning socket, not child
    with pytest.raises(ValueError):
        select(w, "[bogus=1]")
