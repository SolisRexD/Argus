"""R1 measurements against actual grid values, wet geometry and OBJ faces."""
import numpy as np
import pytest
import shapely
from shapely.geometry import LineString, Polygon

from argus.ir.geometry import load_obj_mesh
from argus.pcg.hydrology import add_water, build_hydrology, water_level
from argus.pcg.road_assembly import RoadScene


@pytest.fixture(scope="module", params=[
    (800, 18, 36, False, 20),
    (750, 8, 55, False, 35),
    (800, 16, 32, True, 18),
], ids=["valley", "mountain", "lake"])
def basin(request):
    extent, width, relief, lake, minimum = request.param
    cfg = dict(extent_m=extent, river_width_m=width, relief_m=relief, lake=lake)
    return build_hydrology(cfg, 42), cfg, minimum


def test_network_continuity_and_river_law(basin):
    field, cfg, _ = basin
    r = cfg["extent_m"] / 2
    main = LineString(field.main)
    assert field.main[0][0] == -r and field.main[-1][0] == r
    assert field.water.is_valid and field.water.geom_type == "Polygon"
    sinuosity = main.length / np.linalg.norm(np.subtract(field.main[-1][:2], field.main[0][:2]))
    assert 1.15 <= sinuosity <= (1.2 if field.width_m <= 8 else 1.45)
    assert 10 <= field.wavelength_m / field.width_m <= 14
    assert 3 <= field.floodplain_m / field.width_m <= 6
    assert len(field.tributaries) == len(field.tributary_widths_m) == 1
    assert bool(field.lakes) is cfg["lake"]
    for ring in field.lakes:
        assert Polygon(ring).intersects(main)
        assert Polygon(ring).difference(field.water).area < 1e-8
    for branch in field.tributaries:
        assert branch[-1] in field.main and branch[0][2] > branch[-1][2] + 5
    for line in [field.main, *field.tributaries]:
        assert field.water.covers(LineString(line))
        x, y, z = np.asarray(line).T
        assert np.all(np.diff(z) < 0)
        np.testing.assert_allclose(z, water_level(field, x, y))
        assert np.all(field.eval(x, y) < z)


def test_biome_stencils_shoreline_and_alluvial_bench(basin):
    field, cfg, minimum = basin
    g = field.grid
    radius = cfg["extent_m"] / 2
    assert g.bounds == ((-radius, -radius), (radius, radius))
    assert g.elevation.shape == (513, 513)
    assert np.ptp(g.elevation) >= minimum
    assert g.slope.max() <= .7
    np.testing.assert_allclose(g.slope, np.hypot(*np.gradient(g.elevation, g.dx)))
    assert g.catchment.min() == 1 and g.catchment.max() > 100
    upstream = np.log(g.catchment) / np.log(g.catchment.max())
    np.testing.assert_allclose(g.moisture, np.clip(np.exp(-g.water_dist/45) + .35*upstream, 0, 1))
    x, y = np.meshgrid(*[np.linspace(-radius, radius, 513)]*2)
    points = shapely.points(x[::16, ::16], y[::16, ::16])
    np.testing.assert_allclose(g.water_dist[::16, ::16], shapely.distance(points, field.water), atol=1e-8)
    stage = water_level(field, x, y)
    wet = g.water_dist == 0
    assert (g.elevation[wet] < stage[wet]).all()
    bench = (abs(y) < .4*radius) & (g.water_dist > 10) & (g.water_dist < field.floodplain_m)
    assert np.mean(g.slope[bench] < .03) > .95
    assert 1.2 <= np.median((g.elevation-stage)[bench]) <= 2.8


def test_obj_is_contiguous_noncolliding_and_matches_design_stage(basin, tmp_path):
    field, _, _ = basin
    scene = RoadScene()
    add_water(scene, field)
    patches = []
    for node in scene.nodes:
        assert "water" in node.tags and node.semantic.cls == "prop"
        assert node.physics.collision == "none" and node.geometry.kind == "mesh"
        path = tmp_path / f"{node.id}.obj"
        path.write_text(scene.attachments[node.geometry.file], encoding="utf-8")
        vertices, faces = load_obj_mesh(path)
        assert np.ptp(vertices[:, 2]) <= .4
        assert np.all(field.eval(*vertices[:, :2].T) < vertices[:, 2])
        # A barycentric probe inside every rendered triangle catches reversed
        # faces, grade-break shortcuts or flat meshes with a plausible bbox.
        triangles = vertices[faces]
        x, y, z = triangles.mean(axis=1).T
        np.testing.assert_allclose(z, water_level(field, x, y), atol=1e-5)
        areas = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])[:, 2] / 2
        polygon = Polygon(node.geometry.footprint)
        assert (areas > 0).all() and areas.sum() == pytest.approx(polygon.area)
        assert shapely.union_all(shapely.polygons(triangles[:, :, :2])).symmetric_difference(polygon).area < 1e-6
        patches.append(polygon)
    water = shapely.union_all(patches)
    assert water.geom_type == "Polygon" and not water.interiors
    assert water.symmetric_difference(field.water).area < field.water.length * 1e-5
    assert sum(p.area for p in patches) == pytest.approx(water.area)


def test_multibranch_reproducibility_and_publication():
    cfg = dict(tributaries=3, lake=True)
    f, repeat = (build_hydrology(cfg, 7) for _ in range(2))
    assert len(f.tributaries) == 3
    assert all(branch[-1] in f.main for branch in f.tributaries)
    assert f.water.is_valid and f.water.geom_type == "Polygon"
    a, b = {}, {}
    metadata = f.publish(a)
    assert metadata == repeat.publish(b)
    for name, path in metadata["grid"]["layers"].items():
        assert a[path].dtype == np.float32
        np.testing.assert_array_equal(a[path], b[path])
        np.testing.assert_allclose(a[path], getattr(f.grid, name), rtol=1e-6)
    with pytest.raises(ValueError, match="tributaries"):
        build_hydrology({"tributaries": 4}, 7)
