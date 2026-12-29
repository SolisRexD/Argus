"""Offline unit tests of reported judge outputs, independent of model weights."""

import json

import numpy as np
import pytest

from argus.qa.sim2real_perception import (
    CLASSES,
    IGNORE,
    depth_metrics,
    pooled_semantics,
    semantic_metrics,
)


def test_coarse_classes_unknown_predictions_and_pixel_pooling():
    gt = np.array([[0, 2, 3, 4, 5, 6, 7, 15, 19, 24, 25, 37, 38, 39, 250]], np.uint8)
    pred = np.array([[10, 0, 1, 1, 2, 13, 10, 8, 9, 0, 0, 2, 2, 2, 13]], np.uint8)
    maps = {}
    clean = semantic_metrics(gt, pred, np.ones_like(gt), maps=maps)
    assert clean["per_class_iou"] == dict.fromkeys(CLASSES, 1.0)
    assert np.sum(clean["confusion"]) == gt.size - 1
    assert maps["gt_coarse"][0, -1] == IGNORE
    assert maps["pred_coarse"][0, -1] == CLASSES.index("vehicle")

    # A pole prediction on a true vehicle must still count as a miss.
    miss = semantic_metrics([[6, 6]], [[5, 5]], [[0.9, 0.9]])
    assert miss["confusion"][CLASSES.index("vehicle")][IGNORE] == 2
    assert miss["miou"] == 0 and miss["per_class_iou"]["sky"] is None
    pooled = pooled_semantics(np.add(clean["confusion"], miss["confusion"]))
    assert pooled["per_class_iou"]["vehicle"] == pytest.approx(1 / 3)
    assert pooled["miou"] == pytest.approx((5 + 1 / 3) / 6)
    json.dumps(pooled, allow_nan=False)


def test_phantom_vehicle_on_road_uses_high_confidence_and_gt_denominator():
    maps = {}
    result = semantic_metrics(
        [[2, 2, 12, 25, 6, 5]], [[13, 0, 14, 15, 13, 13]],
        [[0.99, 0.98, 0.8, 0.79, 1.0, 1.0]], maps=maps,
    )
    assert result["road_pixels"] == 4
    assert result["road_vehicle_fp_pixels"] == 2
    assert result["road_vehicle_fp_rate"] == 0.5
    assert result["per_class_iou"]["vehicle"] == pytest.approx(1 / 5)
    assert maps["vehicle_fp"].tolist() == [[True, False, True, False, False, False]]


def test_erasure_loses_vehicle_iou_and_exposes_missing_geometry():
    gt = np.full((60, 80), 2, dtype=np.uint8)
    vehicle = np.s_[20:30, 15:35]
    gt[vehicle] = 6
    pred = np.zeros_like(gt)
    pred[vehicle] = 13
    assert semantic_metrics(gt, pred, np.ones_like(gt))["miou"] == 1
    pred[vehicle] = 0
    assert semantic_metrics(gt, pred, np.ones_like(gt))["per_class_iou"]["vehicle"] == 0

    road = np.linspace(30, 10, gt.size).reshape(gt.shape)
    depth = road.copy()
    depth[vehicle] = 5
    result = depth_metrics(depth, 5 / road + 0.8, baseline_inverse=10 / depth)
    assert result["excess_blob_fraction"] == pytest.approx(200 / gt.size)


def test_phantom_blob_separates_new_obstacle_from_existing_cg_error():
    depth = np.linspace(35, 5, 6000).reshape(60, 100)
    depth[:10] = np.nan
    baseline = 20 / depth + 2
    baseline[15:25, 20:40] += 5  # systematic error on clean RGB
    candidate = 3 * baseline + 10
    same = depth_metrics(depth, candidate, baseline_inverse=baseline)
    assert same["largest_blob_fraction"] == pytest.approx(200 / 5000)
    assert same["excess_blob_fraction"] == 0

    candidate[30:35, 20:30] += 10
    candidate[35:40, 30:40] += 10  # diagonal contact connects these pieces
    candidate[45:48, 95:] += 10  # disjoint patch touching image edge
    maps = {}
    changed = depth_metrics(depth, candidate, baseline_inverse=baseline, maps=maps)
    assert changed["foreground_pixels"] == 5000
    assert changed["spearman"] < same["spearman"]
    assert changed["largest_blob_fraction"] == pytest.approx(200 / 5000)
    assert changed["excess_blob_fraction"] == pytest.approx(100 / 5000)
    assert maps["depth_excess_blob"].sum() == 115
    assert not maps["depth_residual"][:10].any()
    assert maps["depth_blob"][15:25, 20:40].all()
    assert not maps["depth_excess_blob"][15:25, 20:40].any()
    json.dumps(changed, allow_nan=False)


def test_tie_correct_spearman_and_flat_depth():
    depth = np.array([[1.0, 2.0, 2.0, 4.0]])
    assert depth_metrics(depth, 8 / depth + 0.75)["spearman"] == 1
    assert depth_metrics(depth, depth)["spearman"] == -1
    # Centered ranks [1.5,0,0,-1.5] and [1,1,-0.5,-1.5].
    assert depth_metrics(depth, [[4, 4, 3, 2]])["spearman"] == pytest.approx(3.75 / 4.5)
    flat = np.full((10, 20), 5.0)
    obstacle = np.ones_like(flat)
    obstacle[-2:, -3:] += 1
    result = depth_metrics(flat, obstacle)
    assert result["spearman"] == 0
    assert result["largest_blob_fraction"] == pytest.approx(6 / flat.size)


def test_foreground_cannot_be_shrunk_by_invalid_predictions():
    with pytest.raises(ValueError, match="foreground grid"):
        depth_metrics([[1, 2]], [[0.5, np.nan]])
    with pytest.raises(ValueError, match="foreground depth"):
        depth_metrics([[0, np.nan]], [[1, 2]])
    with pytest.raises(ValueError, match="train IDs"):
        semantic_metrics([[6]], [[-1]], [[1.0]])
    with pytest.raises(ValueError, match="probabilities"):
        semantic_metrics([[6]], [[1]], [[np.nan]])
