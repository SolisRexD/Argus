"""R4 acceptance measured from actual independent walls and their OBJ roofs."""
import math
from collections import Counter
from itertools import combinations

import numpy as np
import pytest
from rasterio.features import rasterize
from rasterio.transform import from_origin
from shapely.geometry import LineString, Polygon, box

from argus.ir.geometry import load_obj_mesh
from argus.pcg.causal_types import BiomeGrid, HydrologyField, TensorEdge, TensorGraph
from argus.pcg.parcel_architecture import build_architecture
from argus.pcg.road_assembly import RoadScene
from argus.utils import quat_to_matrix


def _fixture(theme, seed=42, *, submerged=False, steep=False):
    # Four rotated blocks. The eastern band is steep; a river crosses the west.
    y, x = np.mgrid[-170:171, -170:171]
    z = x*.016 + y*.005
    slope = np.where((x > 85) | steep, .22, .017)
    grid = BiomeGrid((-170., -170.), 1., z, slope, z*0, z*0, z*0)
    water = box(-170 if submerged else -56, -170, 170 if submerged else -43, 170)
    field = HydrologyField(grid, [], 13., water)
    scene = RoadScene()
    scene.xmin = scene.ymin = -170.
    scene.heightfield, scene.dx = z, 1.
    scene.edge_geoms, scene.lanes, scene.extra_materials = {}, {}, {}
    t = .37
    rotation = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    nodes = {f"{i}{j}": tuple(rotation @ [100*(i-1), 100*(j-1)])
             for i in range(3) for j in range(3)}
    graph = TensorGraph(nodes, [], nodes["01"], t)
    for i in range(3):
        for j in range(3):
            u = f"{i}{j}"
            if i < 2 and j < 2:
                graph.blocks[u] = [nodes[q] for q in (u, f"{i+1}{j}", f"{i+1}{j+1}", f"{i}{j+1}")]
            for v in (f"{i+1}{j}", f"{i}{j+1}"):
                if v not in nodes:
                    continue
                lane, walk = (2.5, 1.3) if theme == "village" else (3.15, 2.45)
                edge = TensorEdge(u+v, u, v, [nodes[u], nodes[v]], lane_width_m=lane,
                                  sidewalk_width_m=walk, road_class="street")
                graph.edges.append(edge)
                pts = np.linspace(*edge.control_pts, 101)[7:-7]
                scene.edge_geoms[u+v] = np.c_[pts, field.eval(*pts.T)], np.full(len(pts), lane)
    lots = build_architecture(scene, field, graph, {"theme": theme}, seed)
    return scene, field, graph, lots


def _box(node):
    rot = quat_to_matrix(node.transform.r_quat)[:2, :2]
    corners = np.array([[-1,-1], [1,-1], [1,1], [-1,1]]) * node.geometry.size[:2]/2
    return Polygon(corners @ rot.T + node.transform.t[:2])


@pytest.mark.parametrize("theme,ratio", [("town", (.625, 1.)), ("campus", (1/2.2, 1/1.2)),
                                         ("village", (.25, .5))])
def test_frontage_and_massing_from_ir(theme, ratio, tmp_path):
    scene, field, graph, lots = _fixture(theme)
    bodies = {n.id: n for n in scene.nodes if "building_body" in n.tags}
    assert len(bodies) == len(lots) == len({p.building_id for p in lots})
    if theme != "village":
        assert len(lots) >= 3 * len({p.block_id for p in lots})
    else:
        assert len(lots) >= 4
    expected = {"town": "streetwall", "village": "homestead", "campus": "courtyard"}[theme]
    assert {expected, "landmark"} <= {p.kind for p in lots}
    assert len({n.material for n in bodies.values()}) > 2
    assert all(n.material in scene.extra_materials for n in scene.nodes)
    plazas = [n for n in scene.nodes if "plaza" in n.tags]
    assert plazas and all(18 <= min(n.geometry.size[:2]) <= 45 for n in plazas)
    plots = [Polygon(p.polygon) for p in lots] + [_box(n) for n in plazas]
    assert all(a.disjoint(b) for a, b in combinations(plots, 2))
    corridors = [LineString(e.control_pts).buffer(e.lane_width_m + e.curb_width_m + e.sidewalk_width_m)
                 for e in graph.edges]
    assert all(a.disjoint(field.water) and a.bounds[2] < 85 for a in plots)
    assert all(a.disjoint(b) for a in plots for b in corridors)
    for node in scene.nodes:
        if "plaza" not in node.tags:
            idx = int(node.semantic.attributes["lot_id"].split("_")[-1])
            fp = _box(node) if node.geometry.kind == "primitive" else Polygon(node.geometry.footprint)
            assert plots[idx].buffer(1e-7).covers(fp)
    assert {"gable", "hip", "stepped"} <= {p.roof for p in lots}
    nodes = {n.id: n for n in scene.nodes}
    heights, widths = [], []
    building_lines = {}
    for p in lots:
        body = bodies[p.building_id]
        roof = nodes[body.semantic.attributes["roof_id"]]
        edge = next(e for e in graph.edges if e.edge_id == p.edge_id)
        line = LineString(edge.control_pts)
        along = quat_to_matrix(body.transform.r_quat)[:2, 0]
        assert abs(np.dot(np.subtract(*edge.control_pts), along)) == pytest.approx(line.length)
        half = edge.lane_width_m + edge.curb_width_m + edge.sidewalk_width_m
        wall_to_axis = line.distance(_box(body))
        assert wall_to_axis == pytest.approx(building_lines.setdefault(p.edge_id, wall_to_axis))
        assert wall_to_axis - half == pytest.approx(p.setback_m)
        assert p.street_width_m == pytest.approx(wall_to_axis*2)
        widths.append(wall_to_axis*2)
        assert Polygon(graph.blocks[p.block_id]).covers(Polygon(p.polygon))
        assert 10 <= p.frontage_m <= 22 or (theme == "campus" and 35 <= p.frontage_m <= 65)
        assert 16 <= p.depth_m <= (37 if theme == "campus" else 28)
        assert body.transform.t[2] - body.geometry.size[2]/2 < min(field.eval_scalar(*pt) for pt in p.polygon)-2.2
        if p.roof == "stepped":
            peak = roof.transform.t[2] + roof.geometry.size[2]/2
            assert roof.geometry.size[0] < body.geometry.size[0]
        else:
            path = tmp_path / f"{p.lot_id}.obj"
            path.write_text(scene.attachments[roof.geometry.file], encoding="utf-8")
            vertices, faces = load_obj_mesh(path)
            assert np.ptp(vertices[:, 2]) > .9
            assert vertices[:, 2].min() == pytest.approx(body.transform.t[2] + body.geometry.size[2]/2, abs=1e-5)
            peak = vertices[:, 2].max()
            edges = Counter(tuple(sorted(pair)) for f in faces for pair in combinations(f, 2))
            assert set(edges.values()) == {2}  # watertight, not a flat billboard
        yard = nodes[p.lot_id + "_court"]
        heights.append(peak - (yard.transform.t[2] + yard.geometry.size[2]/2))
        assert heights[-1] == pytest.approx(p.height_m, abs=1e-5)
    assert np.std(heights) > 1.5
    assert ratio[0] <= np.median(np.divide(heights, widths)) <= ratio[1]


def test_reproducibility_and_keepouts():
    scene, _, _, a = _fixture("town")
    again, _, _, b = _fixture("town")
    assert a == b and scene.nodes == again.nodes and scene.attachments == again.attachments
    assert a != _fixture("town", 21)[-1]
    for blocked in (dict(submerged=True), dict(steep=True)):
        scene, _, _, lots = _fixture("village", **blocked)
        assert not lots and not scene.nodes


def test_paving_margin_at_gate1_pixel_centres():
    scene, _, _, _ = _fixture("town")
    h = scene.heightfield
    tf = from_origin(scene.xmin, scene.ymin+(len(h)-1)*scene.dx, scene.dx, scene.dx)
    margins = []
    for node in scene.nodes:
        if node.semantic.cls == "sidewalk":
            cells = rasterize([(_box(node), 1)], out_shape=h.shape, transform=tf)[::-1].astype(bool)
            if cells.any():
                margins.append(node.transform.t[2] + node.geometry.size[2]/2 - h[cells].max())
    assert min(margins) >= .04
