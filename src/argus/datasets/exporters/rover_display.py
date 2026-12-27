"""RoverControl Cloud display map & local WebP tile pyramid exporter.

Matches InvincibleRover `components/rovercontrol/tools/build_campus_tiles.py` and
`Rover/real/domain_controller/{navigation,http_move}.py` wire contracts exactly:
- Reprojects aligned UTM ortho.tif (M1 cartographic or M4b UE5 photographic) to
  north-up EPSG:4326 RGB GeoTIFF.
- Cuts 512x512 WebP tile pyramid into `rover_display/tiles/{level}/{x}/{y}.webp`.
- Writes `rover_display/display_map.json` and `rover_display/map_manifest.json`.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

import numpy as np
from PIL import Image
import rasterio
from rasterio.enums import Resampling
from rasterio.warp import calculate_default_transform, reproject

from ...ir.core import WorldSpec
from ...ir.georef import GeoRef
from ...utils import atomic_write

TILE_SIZE = 512


def _slug(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-").lower()
    return s or "argus-map"


def metres_per_degree(latitude: float) -> tuple[float, float]:
    radians = math.radians(latitude)
    east = 111412.84 * math.cos(radians) - 93.5 * math.cos(3 * radians)
    north = 111132.92 - 559.82 * math.cos(2 * radians) + 1.175 * math.cos(4 * radians)
    return east, north


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _warp_to_wgs84(src_tif: Path, dst_tif: Path) -> Path:
    with rasterio.open(src_tif) as src:
        source_tags = src.tags()
        dst_crs = "EPSG:4326"
        transform, width, height = calculate_default_transform(
            src.crs, dst_crs, src.width, src.height, *src.bounds
        )
        profile = src.profile.copy()
        profile.update(
            driver="GTiff",
            crs=dst_crs,
            transform=transform,
            width=width,
            height=height,
            count=3,
            dtype="uint8",
            compress="deflate",
        )
        dst_tif.parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(dst_tif, "w", **profile) as dst:
            for band in (1, 2, 3):
                reproject(
                    source=rasterio.band(src, band),
                    destination=rasterio.band(dst, band),
                    src_transform=src.transform,
                    src_crs=src.crs,
                    dst_transform=transform,
                    dst_crs=dst_crs,
                    resampling=Resampling.bilinear,
                )
            if source_tags:
                dst.update_tags(**source_tags)
    return dst_tif


def export_rover_display(world: WorldSpec, ortho_tif: Path, out_dir: Path,
                         max_level: int | None = None, display_name: str | None = None) -> list[Path]:
    """Export RoverControl display_map.json, map_manifest.json, and 512px WebP tiles."""
    if world.georef is None:
        raise ValueError("rover_display export requires georef")
    ortho_tif = Path(ortho_tif)
    out_dir = Path(out_dir)
    disp_dir = out_dir / "rover_display"
    tiles_dir = disp_dir / "tiles"
    disp_dir.mkdir(parents=True, exist_ok=True)

    slug = _slug(world.meta.id)
    wgs_tif = disp_dir / "ortho_wgs84.tif"
    _warp_to_wgs84(ortho_tif, wgs_tif)
    source_hash = _file_sha256(wgs_tif)
    tile_digest = hashlib.sha256()

    gr = GeoRef(world.georef)
    with rasterio.open(wgs_tif) as raster:
        source_tags = raster.tags()
        ortho_source = source_tags.get("ARGUS_ORTHO_SOURCE", "")
        photographic = ortho_source.startswith("ue5_photographic")
        west, south, east, north = raster.bounds
        east_scale, north_scale = metres_per_degree((south + north) / 2.0)
        width_m = (east - west) * east_scale
        height_m = (north - south) * north_scale
        if max_level is None:
            needed = max(1, math.ceil(math.log2(max(raster.width, raster.height) / TILE_SIZE)))
            ml = min(4, max(0, needed))
        else:
            ml = max(0, min(4, int(max_level)))

        count = 0
        for level in range(ml + 1):
            source_tile_size = TILE_SIZE * (2 ** (ml - level))
            columns = math.ceil(raster.width / source_tile_size)
            rows = math.ceil(raster.height / source_tile_size)
            for x in range(columns):
                for y in range(rows):
                    win = rasterio.windows.Window(
                        x * source_tile_size,
                        y * source_tile_size,
                        source_tile_size,
                        source_tile_size,
                    )
                    data = raster.read(
                        indexes=(1, 2, 3),
                        window=win,
                        out_shape=(3, TILE_SIZE, TILE_SIZE),
                        boundless=True,
                        fill_value=0,
                        resampling=Resampling.bilinear,
                    )
                    tile = Image.fromarray(data.transpose(1, 2, 0).astype(np.uint8), "RGB")
                    dest = tiles_dir / str(level) / str(x) / f"{y}.webp"
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tile.save(dest, "WEBP", quality=82, method=4)
                    tile_digest.update(f"{level}/{x}/{y}:".encode())
                    tile_digest.update(bytes.fromhex(_file_sha256(dest)))
                    count += 1

        center_x = (gr.lon - west) * east_scale
        center_y = (gr.lat - south) * north_scale
        display_doc = {
            "map_id": f"{slug}-display",
            "name": display_name or f"Argus {world.meta.id}",
            "map_version": source_hash[:12],
            "capability_level": "DISPLAY_ONLY",
            "frame_id": f"{slug}-local",
            "initial_view": {
                "mode": "FILL_WIDTH",
                "center": [round(center_x, 6), round(center_y, 6)],
            },
            "bounds": [0.0, round(width_m, 6), 0.0, round(height_m, 6)],
            "resolution": round(max(width_m / raster.width, height_m / raster.height), 6),
            "inflation_radius": 0.0,
            "obstacles": [],
            "georeference": {
                "epsg": 4326,
                "bounds": [west, south, east, north],
                "local_origin": "southwest",
                "metres_per_degree": [east_scale, north_scale],
                "approximate": True,
            },
            "tile_source": {
                "type": "LOCAL_RASTER_PYRAMID",
                "source": ortho_source or "geotiff",
                "photographic": photographic,
                "url_template": f"/maps/{slug}/{{level}}/{{x}}/{{y}}.webp",
                "tile_size": TILE_SIZE,
                "max_level": ml,
                "image_width": raster.width,
                "image_height": raster.height,
                "tile_count": count,
                "tile_sha256": tile_digest.hexdigest(),
                "source_sha256": source_hash,
            },
        }

    manifest_doc = {
        "map_id": f"{slug}-map",
        "frame_id": "map",
        "projector_type": "LocalCartesian",
        "vertical_datum": "WGS84",
        "origin": {
            "latitude": gr.lat,
            "longitude": gr.lon,
            "altitude": gr.alt,
        },
        "utm_epsg": gr.epsg,
        "meridian_convergence_deg": gr.convergence_deg,
        "gazebo_heading_deg": gr.heading_deg,
    }
    display_path = disp_dir / "display_map.json"
    manifest_path = disp_dir / "map_manifest.json"
    atomic_write(display_path, json.dumps(display_doc, indent=2, ensure_ascii=False) + "\n")
    atomic_write(manifest_path, json.dumps(manifest_doc, indent=2, ensure_ascii=False) + "\n")
    return [display_path, manifest_path, wgs_tif]
