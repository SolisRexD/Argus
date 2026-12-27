from __future__ import annotations

import json

import numpy as np
import rasterio
from rasterio.transform import Affine

from argus.datasets.orthophoto import mosaic_photographic_ortho


def test_coarse_source_has_no_internal_mosaic_holes(tmp_path):
    """A source coarser than the target GSD must be continuously covered."""
    rgb = np.full((4, 4, 3), 96, dtype=np.uint8)
    path = mosaic_photographic_ortho(
        [{"rgb": rgb, "transform": Affine(1.0, 0, 500000.0, 0, -1.0, 400004.0)}],
        tmp_path,
        gsd_m=0.25,
        crs="EPSG:32649",
    )
    provenance = json.loads((tmp_path / "ortho_provenance.json").read_text("utf-8"))
    assert provenance["resampling"] == "bilinear_footprint_splat"
    assert provenance["internal_holes_before"] > 0
    assert provenance["internal_holes_after"] == 0
    with rasterio.open(path) as ds:
        image = ds.read(1)
        assert np.all(image[1:-1, 1:-1] > 0)


def test_overlap_exposure_is_normalized_before_feathering(tmp_path):
    left = np.full((8, 8, 3), 70, dtype=np.uint8)
    right = np.full((8, 8, 3), 150, dtype=np.uint8)
    frames = [
        {"rgb": left, "transform": Affine(0.5, 0, 500000.0, 0, -0.5, 400004.0)},
        {"rgb": right, "transform": Affine(0.5, 0, 500002.0, 0, -0.5, 400004.0)},
    ]
    path = mosaic_photographic_ortho(frames, tmp_path, gsd_m=0.5, crs="EPSG:32649")
    provenance = json.loads((tmp_path / "ortho_provenance.json").read_text("utf-8"))
    assert provenance["exposure_scales"][0] > 1.0
    assert provenance["exposure_scales"][1] < 1.0
    assert provenance["seam_mae_rgb"] < 1.0
    with rasterio.open(path) as ds:
        assert 95 <= float(np.median(ds.read(1))) <= 125
