"""Bridge probes must see bank-edge violations, not just nominal bridge metadata."""
import numpy as np
import pytest

from argus.ir.core import HeightfieldGeom, Node, WorldSpec
from argus.ir.geometry import _keep_channels_open
from argus.pcg.road_assembly import RoadScene
from argus.qa.water import measure_water


def test_water_probe_intersects_triangle_interiors(tmp_path):
    scene = RoadScene()
    faces = np.array([[0, 1, 2], [0, 2, 3]])
    # Channel runs E-W. Both ends of the crossing deck are on dry land.
    scene.add_mesh_node("river", np.array([[-4, -1, 1], [4, -1, 1], [4, 1, 1], [-4, 1, 1]]),
                        faces, "prop", "water", tags=["water"])
    scene.add_mesh_node("road_ab", np.array([[-1, -4, 2], [1, -4, 2], [1, 4, 3.2], [-1, 4, 3.2]]),
                        faces, "road", "asphalt")
    (tmp_path / "attachments").mkdir()
    for path, text in scene.attachments.items():
        (tmp_path / path).write_text(text)
    scene.nodes.append(Node(id="terrain", geometry=HeightfieldGeom(file="bed.npy", size=(8, 8), rows=9, cols=9)))
    np.save(tmp_path / "bed.npy", np.zeros((9, 9)))
    site = dict(hydrology=dict(main=[(-4, 0, 1), (4, 0, 1)], tributaries=[]),
                graph=dict(edges=[dict(edge_id="ab", is_bridge=True)], bridges=[dict(edge_id="ab")]))
    world = WorldSpec.model_construct(nodes=scene.nodes, extensions={"palimpsest": site})
    m = measure_water(world, tmp_path)
    # Centre height would pass (1.6 m); the lower bank at y=-1 fails.
    assert m["spans_match"] and not m["dry_samples"]
    assert m["min_clearance_m"] == pytest.approx(1.45)
    site["graph"]["bridges"].clear()
    np.save(tmp_path / "bed.npy", np.full((9, 9), 1.1))
    m = measure_water(world, tmp_path)
    assert not m["spans_match"] and m["dry_samples"] == m["channel_samples"]


def test_coarse_diagonal_cannot_dam_a_narrow_stream():
    # SW-NE diagonal joins dry banks; bilinear centre alone would report water.
    z = np.array([[1.4, 0., 3.], [0., 1.4, 3.], [3., 3., 3.]])
    original = z.copy()
    _keep_channels_open(z, (0, 0), 6., [[(0, 6, 1.), (6, 0, 1.)]])
    assert (z[0, 0]+z[1, 1])/2 < 1.
    assert np.all(z <= original) and z[-1, -1] == 3.
