"""Locked coordinate transforms: round trips + geometric equivalence (hard req #1)."""
import numpy as np
import pytest

from argus.ir import transforms as T
from argus.utils import matrix_to_quat, quat_from_yaw, quat_normalize, quat_to_matrix

RNG = np.random.default_rng(7)


def random_quats(n=30):
    q = RNG.normal(size=(n, 4))
    return [quat_normalize(x) for x in q]


@pytest.mark.parametrize("engine", T.ENGINES)
def test_position_roundtrip(engine):
    for _ in range(50):
        t = RNG.uniform(-500, 500, 3)
        back = T.inverse_position(engine, T.position(engine, t))
        assert np.allclose(back, t, atol=1e-9)


@pytest.mark.parametrize("engine", T.ENGINES)
def test_rotation_roundtrip(engine):
    for q in random_quats():
        back = T.inverse_rotation(engine, T.rotation(engine, q))
        assert np.allclose(back, q, atol=1e-9) or np.allclose(back, -q, atol=1e-9)


@pytest.mark.parametrize("engine", T.ENGINES)
def test_geometric_equivalence(engine):
    """S @ (R(q) @ v) == R(q_engine) @ (S @ v) — rotation acts identically after conversion."""
    S = T.linear(engine)
    for q in random_quats(20):
        qe = T.rotation(engine, q)
        R, Re = quat_to_matrix(q), quat_to_matrix(qe)
        for _ in range(5):
            v = RNG.uniform(-10, 10, 3)
            assert np.allclose(S @ (R @ v), Re @ (S @ v), atol=1e-8)


def test_ue5_locked_values():
    assert np.allclose(T.position("ue5", (1.0, 2.0, 3.0)), (100.0, -200.0, 300.0))
    q = quat_normalize((0.7, 0.1, -0.2, 0.3))
    w, x, y, z = q
    assert np.allclose(T.rotation("ue5", q), (w, -x, y, -z))
    # yaw convention: IR CCW yaw -> UE clockwise (left-handed) yaw
    yaw = 0.6
    qe = T.rotation("ue5", quat_from_yaw(yaw))
    assert np.allclose(qe, quat_from_yaw(-yaw), atol=1e-12)


def test_handedness():
    assert np.linalg.det(T.linear("ue5")) < 0          # RH -> LH mirror
    assert np.linalg.det(T.linear("three")) == pytest.approx(1.0)  # proper rotation
    for e in ("blender", "gazebo", "mujoco", "isaacsim"):
        assert np.allclose(T.linear(e), np.eye(3))


def test_three_axis_mapping():
    assert np.allclose(T.position("three", (1, 2, 3)), (1, 3, -2))
