"""GeoTIFF trio: strict pixel alignment, dtypes, NoData, IR truth consistency."""
import numpy as np
import rasterio

from argus.ir.georef import GeoRef
from argus.ir.geometry import heightfield_grid, sample_heightfield


def test_trio_alignment(world_pkg, dataset_dir):
    w, _ = world_pkg
    with rasterio.open(dataset_dir / "ortho.tif") as o, \
         rasterio.open(dataset_dir / "semantic_ortho.tif") as s, \
         rasterio.open(dataset_dir / "dsm.tif") as d:
        assert o.shape == s.shape == d.shape
        assert o.transform == s.transform == d.transform
        assert o.crs == s.crs == d.crs == rasterio.crs.CRS.from_epsg(32649)
        assert o.dtypes[0] == "uint8" and o.count == 3
        assert s.dtypes[0] == "uint8"
        assert d.dtypes[0] == "float32" and d.nodata == -9999.0
        assert o.transform.a == 0.1  # GSD


def test_semantic_ids_and_dsm_truth(world_pkg, dataset_dir):
    w, wd = world_pkg
    gr = GeoRef(w.georef)
    with rasterio.open(dataset_dir / "semantic_ortho.tif") as s, rasterio.open(dataset_dir / "dsm.tif") as d:
        sem, dsm, tf = s.read(1), d.read(1), s.transform
    valid = {c.stencil for c in w.ontology.classes} | {255}
    assert set(np.unique(sem)) <= valid
    hf = next(n for n in w.nodes if n.geometry.kind == "heightfield")
    h, xmin, ymin, dx, dy = heightfield_grid(w, hf, wd)
    rng = np.random.default_rng(1)
    H, W = sem.shape
    cols, rows = rng.integers(0, W, 3000), rng.integers(0, H, 3000)
    ux, uy = tf.c + (cols + 0.5) * tf.a, tf.f + (rows + 0.5) * tf.e
    ex, ey, _ = gr.local_to_enu(ux - gr.origin_utm[0], uy - gr.origin_utm[1])
    truth = sample_heightfield(h, xmin, ymin, dx, dy, ex, ey)
    grass = w.ontology.by_id()["grass"].stencil
    m = sem[rows, cols] == grass
    assert np.max(np.abs(dsm[rows, cols][m] - truth[m])) < 0.15
    road = w.ontology.by_id()["road"].stencil
    mr = sem[rows, cols] == road
    assert np.max(np.abs(dsm[rows, cols][mr])) < 0.05
