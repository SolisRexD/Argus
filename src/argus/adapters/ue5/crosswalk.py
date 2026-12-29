"""Fit narrow paint actors to banked asphalt without changing the road mesh."""
import numpy as np
import shapely

from ...ir.geometry import mesh_world_vertices
from ...ir.transforms import position, rotation
from ...utils import matrix_to_quat, quat_to_matrix


def fit_stripe(center, axes, size, triangles):
    """Fit a plane above the clipped pavement, including its interior ridges."""
    corners = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]]) * size[:2] * .5
    footprint = shapely.Polygon(center[:2] + corners @ axes[:2, :2].T)
    clips = shapely.intersection(shapely.polygons(triangles[:, :, :2]), footprint)
    xy, idx = shapely.get_coordinates(clips, return_index=True)
    if len(xy) < 3:
        raise ValueError("Crosswalk outside the asphalt surface")
    a, b, c = triangles.transpose(1, 0, 2)
    normals = np.cross(b-a, c-a)
    dz = np.sum((xy-a[idx, :2]) * normals[idx, :2], axis=1) / normals[idx, 2]
    # A shared edge or closing ring vertex must not bias the fitted slope.
    xy, inverse = np.unique(xy, axis=0, return_inverse=True)
    z = np.full(len(xy), -np.inf)
    np.maximum.at(z, inverse.ravel(), a[idx, 2] - dz)
    delta = xy-center[:2]
    slope = np.linalg.lstsq(delta-delta.mean(0), z-z.mean(), rcond=None)[0]
    normal = np.r_[-slope, 1.]
    normal /= np.linalg.norm(normal)
    front = np.r_[axes[:2, 0], axes[:2, 0] @ slope]
    front /= np.linalg.norm(front)
    # The difference of two planes is linear, so checking all intersection
    # vertices also bounds the clearance everywhere inside each triangle.
    top = np.max(z-delta @ slope) + .004
    origin = np.r_[center[:2], top] - .5*size[2]*normal
    return origin, np.column_stack([front, np.cross(normal, front), normal])


def align_crosswalks(world, world_dir, actors):
    nodes = {n.id: n for n in world.nodes}
    ribbons = []
    for n in nodes.values():
        if n.semantic and n.semantic.cls == "road" and getattr(n.geometry, "kind", None) == "mesh":
            v, f = mesh_world_vertices(world, n, world_dir)
            ribbons.append(v[f])
    if not ribbons:
        return
    tris = np.concatenate(ribbons)
    # Drop vertical and underside triangles before the spatial query.
    a, b, c = tris.transpose(1, 0, 2)
    tris = tris[np.cross(b-a, c-a)[:, 2] > 1e-9]
    tree = shapely.STRtree(shapely.polygons(tris[:, :, :2]))
    for rec in actors:
        if rec["kind"] != "primitive" or (rec["semantic_class"] != "crosswalk"
                                           and "stop_line" not in rec["tags"]):
            continue
        node = nodes[rec["id"]]
        center, q = world.world_pose(node)
        size = np.asarray(node.geometry.size) * rec["scale_ir"]
        indices = tree.query(shapely.Point(center[:2]).buffer(np.linalg.norm(size[:2])/2))
        origin, axes = fit_stripe(center, quat_to_matrix(q), size, tris[indices])
        rec["position_ue_cm"] = position("ue5", origin).tolist()
        rec["rotation_ue_wxyz"] = rotation("ue5", matrix_to_quat(axes)).tolist()
