from __future__ import annotations

import json

import numpy as np
import rasterio
from rasterio.transform import Affine
from PIL import Image

from argus.datasets.orthophoto import mosaic_photographic_ortho
from argus.qa.episode import qa_episode


def test_mosaic_photographic_ortho_feathers_overlap_and_records_provenance(tmp_path):
    h, w = 20, 20
    left = np.zeros((h, w, 3), np.uint8)
    right = np.zeros((h, w, 3), np.uint8)
    left[:] = (80, 120, 160)
    right[:] = (84, 124, 164)
    frames = [
        {"rgb": left, "transform": Affine(0.1, 0, 500000, 0, -0.1, 4000000)},
        {"rgb": right, "transform": Affine(0.1, 0, 500001.0, 0, -0.1, 4000000)},
    ]
    path = mosaic_photographic_ortho(frames, tmp_path, gsd_m=0.1, crs="EPSG:32649")
    with rasterio.open(path) as ds:
        assert ds.crs.to_epsg() == 32649
        assert ds.tags()["ARGUS_ORTHO_SOURCE"] == "ue5_photographic_mosaic"
        assert ds.width == 30 and ds.height == 20
    provenance = json.loads((tmp_path / "ortho_provenance.json").read_text("utf-8"))
    assert provenance["frame_count"] == 2
    assert provenance["coverage_m"] == [3.0, 2.0]
    assert provenance["seam_mae_rgb"] < 10.0


def test_mosaic_accepts_center_xy_and_mask(tmp_path):
    rgb = np.full((8, 8, 3), 100, np.uint8)
    mask = np.ones((8, 8), bool)
    mask[:, :2] = False
    path = mosaic_photographic_ortho(
        [{"rgb": rgb, "center_xy": (10.0, 20.0), "mask": mask}], tmp_path, gsd_m=0.5
    )
    with rasterio.open(path) as ds:
        assert ds.width == 8 and ds.height == 8
        assert ds.read(1)[:, :2].max() == 0


def test_mosaic_depth_pinhole_projection_keeps_metric_ground_scale(tmp_path):
    """UE Nadir depth projection should place a known ray on the expected UTM cell."""
    h, w = 5, 5
    rgb = np.zeros((h, w, 3), np.uint8)
    rgb[2, 2] = (240, 120, 60)
    depth = np.full((h, w), 10.0, np.float32)
    path = mosaic_photographic_ortho(
        [{
            "rgb": rgb,
            "depth": depth,
            "center_xy": (500000.0, 4000000.0),
            "intrinsics": {"fx": 5.0, "fy": 5.0, "cx": 2.5, "cy": 2.5},
        }],
        tmp_path,
        gsd_m=0.1,
        crs="EPSG:32649",
    )
    with rasterio.open(path) as ds:
        assert ds.crs.to_epsg() == 32649
        # The central pixel ray intersects the camera centre within half a GSD.
        col_f, row_f = (~ds.transform) @ (500000.0, 4000000.0)
        col, row = int(round(col_f - 0.5)), int(round(row_f - 0.5))
        x, y = ds.transform @ (col + 0.5, row + 0.5)
        assert abs(x - 500000.0) < 0.1
        assert abs(y - 4000000.0) < 0.1
        assert ds.read(1)[row, col] == 240
    provenance = json.loads((tmp_path / "ortho_provenance.json").read_text("utf-8"))
    assert provenance["projection_modes"] == ["depth_pinhole_nadir"]


def test_episode_qa_reports_crushed_black_negative(world_pkg, tmp_path):
    import json

    world, world_dir = world_pkg
    ep = tmp_path / "ep"
    for sub in ("rgb", "depth", "semantic", "instance"):
        (ep / sub).mkdir(parents=True)
    h, w = 32, 48
    stencil = world.ontology.by_id()["building"].stencil
    sem = np.zeros((h, w), np.uint8)
    sem[:, :32] = stencil
    Image.fromarray(np.zeros((h, w, 3), np.uint8)).save(ep / "rgb" / "f0.png")
    Image.fromarray(sem).save(ep / "semantic" / "f0.png")
    Image.fromarray(np.ones((h, w), np.uint16)).save(ep / "instance" / "f0.png")
    np.save(ep / "depth" / "f0.npy", np.where(sem > 0, 10.0, np.nan).astype(np.float32))
    frame = {
        "frame_idx": 0, "t": [20.0, -1.75, 2.0], "r_quat": [1, 0, 0, 0],
        "sensor_id": "cam_front", "meta": {"visibility": {"building": 0.05}},
        "files": {"rgb": "rgb/f0.png", "semantic": "semantic/f0.png",
                  "instance": "instance/f0.png", "depth": "depth/f0.npy"},
    }
    (ep / "frames.jsonl").write_text(json.dumps(frame) + "\n", "utf-8")
    (ep / "meta.json").write_text(json.dumps({
        "schema_version": "argus_episode/1.0", "frame_count": 1,
        "depth": {"format": "npy_float32", "semantics": "z_buffer_meters",
                   "invalid": "nan", "sky": "nan"},
    }), "utf-8")
    report = qa_episode(world_dir, ep, crushed_black_hard=True)
    assert not report["passed"]
    assert report["metrics"]["crushed_black_ratio"] > 0.02
    assert any(f["code"] == "episode.crushed_black" and f["severity"] == "error"
               for f in report["findings"])
