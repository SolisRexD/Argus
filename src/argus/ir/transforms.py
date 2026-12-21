"""Locked IR -> engine coordinate transforms (RFC-0001 §6, reviewed 2026-12-22).

IR basis: right-handed, Z-up, ENU, metres, node +X forward, yaw CCW from +X.
All engine conversions live HERE; adapters must never hand-roll conversions.
Unit tests lock position round-trips AND geometric equivalence
S @ (R(q) @ v) == R(q_engine) @ (S @ v) for every engine.
"""
from __future__ import annotations

import numpy as np

from ..utils import matrix_to_quat, quat_normalize, quat_to_matrix

ENGINES = ("blender", "gazebo", "mujoco", "isaacsim", "ue5", "three")

_ID = np.eye(3)
# UE5: left-handed Z-up, centimetres, +X forward +Y right. Mirror Y, scale 100.
UE_LINEAR = 100.0 * np.diag([1.0, -1.0, 1.0])
# three.js preview: right-handed Y-up. (x, y, z) -> (x, z, -y)  (Rx(-90 deg), det +1)
THREE_LINEAR = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]])


def _check(engine: str) -> None:
    if engine not in ENGINES:
        raise ValueError(f"unknown engine {engine!r}; expected one of {ENGINES}")


def linear(engine: str) -> np.ndarray:
    _check(engine)
    if engine == "ue5":
        return UE_LINEAR
    if engine == "three":
        return THREE_LINEAR
    return _ID


def position(engine: str, t) -> np.ndarray:
    return linear(engine) @ np.asarray(t, dtype=float)


def inverse_position(engine: str, p) -> np.ndarray:
    return np.linalg.inv(linear(engine)) @ np.asarray(p, dtype=float)


def rotation(engine: str, q) -> np.ndarray:
    """IR wxyz quaternion -> engine wxyz quaternion."""
    _check(engine)
    q = quat_normalize(q)
    if engine == "ue5":
        w, x, y, z = q
        # conjugation by mirror diag(1,-1,1): axis component along mirrored axis
        # keeps sign, perpendicular components flip.
        return np.array([w, -x, y, -z])
    if engine == "three":
        m = THREE_LINEAR
        return matrix_to_quat(m @ quat_to_matrix(q) @ m.T)
    return q.copy()


def inverse_rotation(engine: str, q) -> np.ndarray:
    _check(engine)
    q = quat_normalize(q)
    if engine == "ue5":
        w, x, y, z = q
        return np.array([w, -x, y, -z])
    if engine == "three":
        m = THREE_LINEAR.T
        return matrix_to_quat(m @ quat_to_matrix(q) @ m.T)
    return q.copy()
