"""Photographic orthophoto publication boundary (M4a contract, M4b renderer input).

The UE renderer/mosaicker supplies an already georegistered RGB mosaic. This
function performs the final aligned GeoTIFF write and records provenance; it never
confuses the M1 semantic rasterizer with a photographic source.
"""
from __future__ import annotations
import json
from pathlib import Path
import numpy as np
import rasterio
from ..utils import atomic_write


def publish_photographic_ortho(rgb, transform, crs, dataset_dir, provenance=None):
    a = np.asarray(rgb)
    if a.ndim != 3 or a.shape[2] != 3 or a.dtype != np.uint8:
        raise ValueError("photographic ortho must be HxWx3 uint8")
    out = Path(dataset_dir); out.mkdir(parents=True, exist_ok=True)
    path = out / "ortho.tif"
    with rasterio.open(path, "w", driver="GTiff", height=a.shape[0], width=a.shape[1], count=3,
                       dtype="uint8", transform=transform, crs=crs, compress="deflate") as ds:
        ds.write(a.transpose(2, 0, 1))
        ds.update_tags(ARGUS_ORTHO_SOURCE="ue5_photographic")
    meta = {"schema_version": "argus_orthophoto/1.0", "source": "ue5_photographic",
            "crs": str(crs), "transform": list(transform)[:6], "shape": list(a.shape),
            "provenance": provenance or {}}
    atomic_write(out / "ortho_provenance.json", json.dumps(meta, indent=2, ensure_ascii=False))
    return path
