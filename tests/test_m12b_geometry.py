"""Offline controls, spatial corruption and calibrated camera checks."""
import numpy as np
import pytest
from PIL import Image, ImageFilter

from argus.qa.sim2real_geometry import common_edges, edge_metrics, local_edge_recall, warp_metrics


def _scene():
    ids = np.zeros((128, 160), np.uint16)
    ids[20:52, 20:65] = 1
    ids[55:111, 85:137] = 2
    depth = np.where(ids, 6., 10.).astype(np.float32)
    rgb = np.repeat(np.where(ids[..., None], 202, 40).astype(np.uint8), 3, axis=2)
    return rgb, common_edges(depth, ids), ids


def test_structure_shift_blur_and_unrelated_texture():
    rgb, edge, _ = _scene()
    clean = edge_metrics(rgb, edge)
    shifted = edge_metrics(np.roll(rgb, 6, axis=1), edge)
    blur = np.asarray(Image.fromarray(rgb).filter(ImageFilter.GaussianBlur(12)))
    blurred = edge_metrics(blur, edge)
    assert clean["boundary_f1"] > .98
    assert shifted["edge_recall"] < .7 and shifted["boundary_f1"] < .7
    assert blurred["boundary_f1"] < .1
    assert blurred["high_frequency"] < .5*clean["high_frequency"]
    # Adding waves of contrast can preserve recall but must damage precision.
    rgb[64:, :70:4] = 230
    edited = edge_metrics(rgb, edge)
    assert edited["edge_recall"] == clean["edge_recall"]
    assert edited["edge_precision"] < .5


def test_exact_two_pixel_band_and_erased_object():
    rgb, edge, ids = _scene()
    roi = ids == 1
    assert local_edge_recall(rgb, edge, roi) > .98
    rgb[roi] = 40
    diagnostics = {}
    result = edge_metrics(rgb, edge, mask=roi, diagnostics=diagnostics)
    assert result["edge_recall"] == 0
    np.testing.assert_array_equal(diagnostics["missed_edges"], roi & (edge > 0))
    assert local_edge_recall(rgb, edge, ids == 2) > .98
    rgb.fill(0)
    rgb[:, 40:] = 255
    edge.fill(0)
    edge[5:-5, 39] = 255
    assert edge_metrics(np.roll(rgb, 2, axis=1), edge)["edge_recall"] == 1
    assert edge_metrics(np.roll(rgb, 3, axis=1), edge)["edge_recall"] == 0


_K = dict(fx=40., fy=40., cx=80., cy=64.)
_P = dict(t=[0., 0., 0.], r_quat=[1., 0., 0., 0.])


def test_warp_rotated_camera_translation_occlusion_and_bounds():
    rgb, _, _ = _scene()
    z0 = np.full(rgb.shape[:2], 10., np.float32)
    # World -X is camera left for yaw 90. Moving left and up by one
    # metre translates a 10 m frontal plane by +4 px right and down.
    r = [np.sqrt(.5), 0., 0., np.sqrt(.5)]
    p0, p1 = dict(t=[0., 0., 0.], r_quat=r), dict(t=[-1., 0., 1.], r_quat=r)
    target = np.roll(rgb, (4, 4), axis=(0, 1))
    z1 = z0.copy()
    z1[16:26, 22:42] = 2.
    z1[68:78, 43:63] = np.nan
    target[z1 != 10.] = 255
    maps = {}
    score = warp_metrics(rgb, target, z0, z1, p0, p1, _K, diagnostics=maps)
    assert score["valid_pixels"] == 124*156 - 400
    assert score["valid_ratio"] == score["valid_pixels"]/z0.size
    assert not maps["warp_valid"][12:22, 18:38].any()
    assert not maps["warp_valid"][-4:].any()
    assert score["warp_l1"] == pytest.approx(0., abs=1e-7)
    assert score["warp_ssim"] == pytest.approx(1.)


def test_warp_subpixel_sampling_rejects_mixed_surface():
    # Half-pixel horizontal motion on a linear ramp. Nearest-neighbour
    # sampling would introduce an error of 1/255 at every valid pixel.
    target = np.broadcast_to(2*np.arange(96, dtype=np.uint8)[None, :, None], (64, 96, 3))
    source = target + 1
    z0 = np.full(target.shape[:2], 10., np.float32)
    z1 = z0.copy()
    z1[:, 12] = 3.
    p1 = dict(_P, t=[0., .125, 0.])
    result = warp_metrics(source, target, z0, z1, _P, p1, dict(_K, cx=48., cy=32.))
    assert result["valid_pixels"] == 64 * (96 - 1 - 2)
    assert result["warp_l1"] == 0.


def test_warp_forward_motion_with_roll_and_sky():
    # At half the original forward depth, 180-degree roll projects
    # x to 49.5 - 2*(x-49.5), and analogously for y.
    y, x = np.indices((100, 100))
    channels = np.stack([x, y, x], axis=-1)
    target = (2*channels).astype(np.uint8)
    source = np.clip(297-4*channels, 0, 255).astype(np.uint8)
    z0 = np.full(x.shape, 10., np.float32)
    z0[46:48, 58:60] = np.nan
    z1 = np.full_like(z0, 5.)
    p1 = dict(t=[5., 0., 0.], r_quat=[0., 1., 0., 0.])
    result = warp_metrics(source, target, z0, z1, _P, p1, dict(_K, cx=50., cy=50.))
    assert result["valid_pixels"] == 50*50 - 4
    assert result["warp_l1"] == 0.


def test_temporal_flicker_global_and_local():
    rgb, _, _ = _scene()
    z = np.full(rgb.shape[:2], 10., np.float32)
    clean = warp_metrics(rgb, rgb, z, z, _P, _P, _K)
    flash = warp_metrics(rgb, rgb+50, z, z, _P, _P, _K)
    assert clean["warp_l1"] == 0 and clean["warp_ssim"] == pytest.approx(1.)
    assert flash["warp_l1"] == pytest.approx(50/255)
    assert flash["warp_ssim"] < .9
    corrupted = rgb.copy()
    corrupted[64:96, 32:64] = 230
    diag = {}
    patch = warp_metrics(rgb, corrupted, z, z, _P, _P, _K, diagnostics=diag)
    assert patch["warp_l1"] < .05 and patch["warp_worst_tile_l1"] > .7
    assert np.count_nonzero(diag["warp_error"]) == 32*32
    with pytest.raises(ValueError, match="no visible"):
        warp_metrics(rgb, rgb, z, z, _P, dict(_P, t=[11., 0., 0.]), _K)
