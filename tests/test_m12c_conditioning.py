"""Offline checks of the exact worker inputs, independent of CUDA and SSH."""
import io
import json

import numpy as np
from PIL import Image
import pytest

from argus.datasets.exr import write_exr_float32
from argus.enhancers import EnhanceFrame
from argus.enhancers.conditioning import native_lock, pack_conditions, restore_rgb
from argus.utils import sha256_file


def _png(a):
    buffer = io.BytesIO()
    Image.fromarray(a).save(buffer, format="PNG")
    return buffer.getvalue()


def _frame(root, index, z, *, sem=None, edge=None, video=True):
    z = np.array(z, np.float32)
    path = root / "depth.exr"
    write_exr_float32(path, z)
    empty = np.zeros(z.shape, np.uint8)
    pixels = np.indices(z.shape).sum(axis=0) % 2 * 255
    rgb = np.stack([pixels, 255 - pixels, empty], axis=2).astype(np.uint8)
    meta = {"depth": {"semantics": "z_buffer_meters"}}
    if video:
        meta["video"] = {"fps": 12}
    return EnhanceFrame(index, Image.fromarray(rgb),
                        {"depth": path.read_bytes(), "semantic": _png(empty if sem is None else sem),
                         "edge": _png(empty if edge is None else edge)}, {}, meta)


def test_sequence_depth_and_stable_segmentation(tmp_path):
    root = tmp_path / "controls"
    sem = np.arange(256, dtype=np.uint8).reshape(16, 16)
    frames = []
    for i, extremes in enumerate(((1., 4.), (2., 8.))):
        z = np.full(sem.shape, 3.)
        z[0, :3] = [np.nan, *extremes]
        frames.append(_frame(tmp_path, i, z, sem=sem))
    original = [f.controls.copy() for f in frames]
    result = pack_conditions(iter(frames), root, width=16, height=16)
    assert json.loads((root / "conditioning.json").read_text("utf8")) == result
    assert result["schema"] == "argus_conditions/1"
    assert result["temporal"] and result["fps"] == 12 and result["frame_count"] == 2
    assert result["depth_range"] == [.125, 1.]
    assert len(result["sha256"]) == 10
    for name, digest in result["sha256"].items():
        assert sha256_file(root / name) == digest
        with Image.open(root / name) as img:
            assert img.mode == ("RGB" if name.startswith(("visual/", "seg/")) else "L")
            assert img.size == (16, 16)
    a, b = [np.asarray(Image.open(root / f"depth/frame_{i:04}.png")) for i in range(2)]
    assert a[0, 0] == b[0, 0] == 0
    assert a[0, 1] == 255 and b[0, 2] == 1
    assert np.array_equal(a[1:], b[1:]) and a[1, 1] == 61
    seg = np.asarray(Image.open(root / "seg/frame_0000.png"))
    assert len(np.unique(seg.reshape(-1, 3), axis=0)) == 256
    assert np.array_equal(seg, Image.open(root / "seg/frame_0001.png"))
    assert np.array_equal(frames[0].rgb, Image.open(root / "visual/frame_0000.png"))
    assert [f.controls for f in frames] == original


def test_native_edge_passthrough_and_locks(tmp_path):
    sem = np.array([[6, 24, 25, 2, 3, 4, 5, 0, 15, 16, 17, 18, 19]], np.uint8)
    edge = np.zeros_like(sem)
    edge[0, -1] = 255
    frame = _frame(tmp_path, 0, np.ones_like(sem), sem=sem, edge=edge, video=False)
    root = tmp_path / "input"
    result = pack_conditions([frame], root, width=sem.size, height=1)
    assert not result["temporal"]
    assert np.array_equal(Image.open(root / "edge/frame_0000.png"), edge)
    assert np.all(np.asarray(Image.open(root / "depth/frame_0000.png")) == 128)
    lock = native_lock(frame)
    assert lock.mode == "L" and np.array_equal(lock, Image.open(root / "lock/frame_0000.png"))
    assert np.asarray(lock).tolist()[0] == [255, 255, 255, 160, 32, 32, 96, 64, 32, 32, 32, 32, 255]


def test_shrinking_preserves_single_pixel_contours_and_exact_source_size(tmp_path):
    edge = np.zeros((27, 49), np.uint8)
    edge[:, 0] = 255
    sem = np.full_like(edge, 3)
    sem[-1, -1] = 24
    frame = _frame(tmp_path, 0, np.full(edge.shape, 8.), sem=sem, edge=edge)
    root = tmp_path / "input"
    result = pack_conditions([frame], root, width=16, height=9)
    assert result["source_size"] == [49, 27] and result["size"] == [16, 9]
    assert result["resampling"]["restore"] == "lanczos"
    resized = np.asarray(Image.open(root / "edge/frame_0000.png"))
    assert (resized[:, 0] == 255).all() and not resized[:, 1:].any()
    assert np.asarray(Image.open(root / "lock/frame_0000.png"))[-1, -1] == 255
    restored = restore_rgb(Image.new("RGB", (16, 9), (0, 170, 235)), result["source_size"])
    assert restored.size == frame.rgb.size and restored.mode == "RGB"
    assert np.all(np.asarray(restored) == [0, 170, 235])


@pytest.mark.parametrize("defect", ["invalid_depth", "empty_depth", "absent_edge",
                                    "misaligned", "bad_edge", "incomplete", "disordered"])
def test_malformed_controls_never_publish_manifest(tmp_path, defect):
    z = {"invalid_depth": 0, "empty_depth": np.nan}.get(defect, 8)
    frame = _frame(tmp_path, int(defect == "disordered"), np.full((3, 4), z))
    if defect == "absent_edge":
        frame.controls.pop("edge")
    elif defect == "misaligned":
        frame.controls["semantic"] = _png(np.zeros((3, 5), np.uint8))
    elif defect == "bad_edge":
        frame.controls["edge"] = _png(np.full((3, 4), 80, np.uint8))
    elif defect == "incomplete":
        frame.meta["video"]["frame_count"] = 2
    out = tmp_path / "input"
    with pytest.raises(ValueError):
        pack_conditions([frame], out, width=4, height=3)
    assert not (out / "conditioning.json").exists()
