"""TF tree over WorldSpec (ROS tf2-inspired, rigid frames).

Frames: every Node id, "<node_id>/<socket_name>", sensor mount "<sensor_id>"
and optical "<sensor_id>_optical" (z forward, x right, y down).
lookup_transform(target, source) maps source-frame coords into target-frame.
Node scale is deliberately excluded (rigid-frame convention).
"""
from __future__ import annotations

import numpy as np

from ..utils import quat_mul, quat_to_matrix
from .core import WorldSpec

# optical axes expressed in the IR sensor frame (+X fwd, +Y left, +Z up)
_OPTICAL = np.array([[0.0, 0.0, 1.0], [-1.0, 0.0, 0.0], [0.0, -1.0, 0.0]])


def _optical_quat():
    from ..utils import matrix_to_quat
    return matrix_to_quat(_OPTICAL)


class TFTree:
    def __init__(self, world: WorldSpec):
        self.world = world
        self._parent: dict[str, str] = {}
        self._local: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        for n in world.nodes:
            self._parent[n.id] = n.parent
            self._local[n.id] = (np.array(n.transform.t, float), np.array(n.transform.r_quat, float))
            for s in n.sockets:
                f = f"{n.id}/{s.name}"
                self._parent[f] = n.id
                self._local[f] = (np.array(s.t, float), np.array(s.r_quat, float))
        for s in world.sensors:
            self._parent[s.id] = s.mount_node
            self._local[s.id] = (np.array(s.mount_t, float), np.array(s.mount_r_quat, float))
            of = f"{s.id}_optical"
            self._parent[of] = s.id
            self._local[of] = (np.zeros(3), _optical_quat())
        self._cache: dict[str, tuple[np.ndarray, np.ndarray]] = {}

    def frames(self) -> list[str]:
        return list(self._parent)

    def _world(self, frame: str) -> tuple[np.ndarray, np.ndarray]:
        if frame in self._cache:
            return self._cache[frame]
        if frame == "root":
            res = (np.zeros(3), np.array([1.0, 0, 0, 0]))
        else:
            if frame not in self._parent:
                raise KeyError(f"unknown frame {frame!r}")
            pt, pq = self._world(self._parent[frame])
            lt, lq = self._local[frame]
            res = (pt + quat_to_matrix(pq) @ lt, quat_mul(pq, lq))
        self._cache[frame] = res
        return res

    def lookup_transform(self, target_frame: str, source_frame: str):
        """(t, q) such that p_target = R(q) @ p_source + t."""
        tt, tq = self._world(target_frame)
        st, sq = self._world(source_frame)
        R = quat_to_matrix(tq).T
        return R @ (st - tt), quat_mul(_inv(tq), sq)

    def transform_points(self, target_frame: str, source_frame: str, pts):
        t, q = self.lookup_transform(target_frame, source_frame)
        pts = np.asarray(pts, float)
        return pts @ quat_to_matrix(q).T + t


def _inv(q):
    w, x, y, z = q
    return np.array([w, -x, -y, -z])
