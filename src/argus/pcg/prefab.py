"""Declarative Prefab: node groups with sub-slots, instantiated as real parent trees.

Domain-neutral: a prefab is any rigid group (table+mug, sign+pole, robot+sensor).
Sub-slots attach to a parent local frame or a named socket; the Binder resolves them.
"""
from __future__ import annotations

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from ..ir.core import Node, PrimitiveGeom, Semantic, Socket, Transform
from ..utils import quat_from_yaw, quat_mul, quat_to_matrix


class PrefabNode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    local_id: str
    parent: str | None = None          # None = prefab root; else local_id within prefab
    geometry: dict                     # PrimitiveGeom kwargs
    cls: str
    t: tuple[float, float, float] = (0, 0, 0)
    yaw: float = 0.0
    sockets: list[dict] = []
    tags: list[str] = []
    open_vocab: list[str] = []


class SubSlot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slot_id: str
    semantic_class: str
    open_vocab: list[str] = []
    size_range_m: dict = {}
    attach_node: str                   # local_id within prefab
    socket: str | None = None          # named socket on attach_node, else node origin
    offset: tuple[float, float, float] = (0, 0, 0)


class Prefab(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prefab_id: str
    nodes: list[PrefabNode]
    sub_slots: list[SubSlot] = []


def instantiate(prefab: Prefab, prefix: str, parent: str = "root",
                t=(0, 0, 0), yaw: float = 0.0, instance_base: int = 0) -> tuple[list[Node], list[dict]]:
    """Return (nodes, resolved_subslot_attachments). Relative poses invariant under
    parent translation/rotation by construction (real parent chain)."""
    nodes = []
    iid = instance_base
    q_ext = quat_from_yaw(yaw)
    R_ext = quat_to_matrix(q_ext)
    t_ext = np.asarray(t, float)
    for pn in prefab.nodes:
        iid += 1
        geom = PrimitiveGeom(**pn.geometry)
        if pn.parent is None:
            wt = t_ext + R_ext @ np.asarray(pn.t, float)
            wq = quat_mul(q_ext, quat_from_yaw(pn.yaw))
        else:
            wt, wq = pn.t, quat_from_yaw(pn.yaw)
        nodes.append(Node(
            id=f"{prefix}_{pn.local_id}",
            parent=parent if pn.parent is None else f"{prefix}_{pn.parent}",
            transform=Transform(t=tuple(wt), r_quat=tuple(wq)),
            geometry=geom,
            semantic=Semantic(cls=pn.cls, instance_id=iid, open_vocab=pn.open_vocab),
            sockets=[Socket(**s) for s in pn.sockets],
            tags=pn.tags))
    attachments = []
    for ss in prefab.sub_slots:
        attachments.append({"slot_id": f"{prefix}_{ss.slot_id}", "semantic_class": ss.semantic_class,
                            "open_vocab": ss.open_vocab, "size_range_m": ss.size_range_m,
                            "attach_node": f"{prefix}_{ss.attach_node}", "socket": ss.socket,
                            "offset": ss.offset})
    return nodes, attachments


def socket_world_pose(world, node_id: str, socket_name: str | None):
    """World (t, q) of a node origin or named socket (rigid, scale-free)."""
    n = world.node(node_id)
    t, q = world.world_pose(n)
    if socket_name is None:
        return t, q
    s = next(s for s in n.sockets if s.name == socket_name)
    st = quat_to_matrix(q) @ __import__("numpy").array(s.t) + t
    return st, quat_mul(q, __import__("numpy").array(s.r_quat))
