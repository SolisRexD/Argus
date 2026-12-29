"""Canonical world normals and RGB-independent geometric edge controls."""
from __future__ import annotations

import numpy as np

NORMAL_CONTRACT = {
    "format": "exr_float32", "space": "world_ir", "channels": ["R", "G", "B"],
    "components": ["X", "Y", "Z"],
    "axes": ["east", "north", "up"], "sky_sentinel": [0., 0., 0.],
}
EDGE_CONTRACT = {
    "format": "png_uint8", "values": [0, 255], "sources": ["depth", "normal", "instance"],
    "depth_absolute_m": .18, "depth_relative": .03, "normal_angle_deg": 35.,
}


def normal_preview(normal):
    """Convert signed XYZ to display RGB, reserving black for the sky."""
    preview = np.rint(np.clip(normal * .5 + .5, 0., 1.) * 255).astype(np.uint8)
    preview[~normal.any(axis=2)] = 0
    return preview


def geometric_edges(depth, normal, instance):
    """One pixel per discontinuity in four-connectivity, on the near side."""
    if depth.ndim != 2 or normal.shape != (*depth.shape, 3) or instance.shape != depth.shape:
        raise ValueError("unaligned geometric edge inputs")
    edge = np.zeros(depth.shape, dtype=np.uint8)
    valid = np.isfinite(depth)
    has_normal = np.any(normal != 0, axis=2)
    cosine = np.cos(np.radians(EDGE_CONTRACT["normal_angle_deg"]))
    for a, b in ((np.s_[:-1, :], np.s_[1:, :]), (np.s_[:, :-1], np.s_[:, 1:])):
        z0, z1 = depth[a], depth[b]
        threshold = np.maximum(EDGE_CONTRACT["depth_absolute_m"],
                               EDGE_CONTRACT["depth_relative"] * np.minimum(z0, z1))
        cos_angle = np.einsum("...i,...i->...", normal[a], normal[b])
        jumps = ((valid[a] != valid[b]) | (np.abs(z0-z1) > threshold)
                 | (has_normal[a] & has_normal[b] & (cos_angle < cosine))
                 | (instance[a] != instance[b]))
        edge[a][jumps & valid[a] & (~valid[b] | (z0 <= z1))] = 255
        edge[b][jumps & valid[b] & (~valid[a] | (z1 < z0))] = 255
    return edge
