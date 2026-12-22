"""Stage 5: dataset export orchestration (pure-Python exporters over the IR)."""
from __future__ import annotations

from pathlib import Path

from .exporters.geotiff import build_raster_bundle, write_geotiffs
from .exporters.lanelet2 import export_lanelet2
from .exporters.occupancy import export_occupancy

FORMATS = ("lanelet2", "geotiff", "occupancy")


def export_world(world, world_dir, out_dir, formats=FORMATS, gsd: float = 0.1) -> dict:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    unknown = set(formats) - set(FORMATS)
    if unknown:
        raise ValueError(f"unknown export formats: {sorted(unknown)}")
    files: list[Path] = []
    bundle = None
    if "geotiff" in formats or "occupancy" in formats:
        bundle = build_raster_bundle(world, world_dir, gsd=gsd)
    if "lanelet2" in formats:
        files += export_lanelet2(world, out_dir)
    if "geotiff" in formats:
        files += write_geotiffs(bundle, out_dir)
    if "occupancy" in formats:
        files += export_occupancy(world, bundle, out_dir)
    return {"out_dir": str(out_dir), "files": [str(p) for p in files]}
