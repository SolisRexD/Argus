"""View-specific promotion with offline RGB-only predictions and unchanged controls."""
import json

import numpy as np
from PIL import Image
import pytest

from argus.enhancers import enhance_episode
from argus.ir.io import content_hash
from argus.observers.episode import EpisodeWriter
from argus.qa import sim2real as audit


class Responses:
    """Encode a controlled number of missed road rows for each source and graded frame."""
    info = {"test": "missed road rows"}

    def __init__(self, misses):
        self.misses = misses

    def predict(self, rgb):
        vehicle = rgb[..., 0] > 155
        seg = np.where(vehicle, 13, 0)
        index = (int(rgb[0, 0, 0]) - 30) // 10
        graded = int(rgb.max() > 210)
        seg[:self.misses[index][graded]] = 4  # unmapped prediction on road
        return seg, np.ones(vehicle.shape), np.where(vehicle, 2., 1.)


def make_pair(world_pkg, root, kinds, misses):
    world, directory = world_pkg
    source = root / "source"
    writer = EpisodeWriter(source, dict(world_id=world.meta.id, world_hash=content_hash(world),
                                        sensors={"cam": dict(width=160, height=96)}))
    vehicle = np.zeros((96, 160), bool)
    vehicle[22:75, 21:74] = True
    depth = np.where(vehicle, 5., 10.).astype(np.float32)
    for i, kind in enumerate(kinds):
        files = {"depth": f"depth{i}.npy"}
        np.save(source / files["depth"], depth)
        images = dict(rgb=np.where(vehicle, 210, 30 + 10*i).astype(np.uint8),
                      semantic=np.where(vehicle, 6, 2).astype(np.uint8),
                      instance=np.where(vehicle, 42, 1).astype(np.uint16),
                      edge=audit.common_edges(depth, vehicle))
        for name, a in images.items():
            files[name] = f"{name}{i}.png"
            image = Image.fromarray(a)
            (image.convert("RGB") if name == "rgb" else image).save(source / files[name])
        writer.add_frame(dict(frame_idx=i, t=[0, 0, 1], r_quat=[1, 0, 0, 0], sensor_id="cam",
                              meta={"frame_kind": kind}, files=files))
    writer.close()
    candidate = enhance_episode(source, root / "grade", "dryrun_grade", options={"gain": 1.05, "gamma": 1})
    return audit.EpisodeAudit(directory, source, judges=Responses(misses)), candidate


def test_promotion_pools_only_street_pixels_and_keeps_default_qa(world_pkg, tmp_path):
    session, dst = make_pair(world_pkg, tmp_path, ["street_bridge", "aerial_oblique_40deg", "facade_vehicle"],
                             [(10, 0), (0, 20), (0, 0)])
    promoted = session.run(dst, promote=True)
    assert promoted["passed"] and promoted["promotion_eligible"]
    assert promoted["regime"] == "mixed" and promoted["bad_frames"] == 0
    assert promoted["regimes"]["street"]["frame_indices"] == [0, 2]
    assert promoted["pooled_miou_gain"] >= .02 and promoted["all_views_pooled_miou_gain"] < 0
    assert "miou" not in promoted["frames"][1]["applied_gates"]
    plain = session.run(dst)
    assert not plain["passed"] and plain["failures"] == [{"frame": 1, "code": "miou"}]
    assert plain["bad_frames"] == 1 and plain["pooled_miou_gain"] < 0
    assert "miou" in plain["frames"][1]["applied_gates"]
    assert "miou" not in promoted["frames"][1]["applied_gates"]
    json.dumps(promoted, allow_nan=False)


def test_aerial_gain_cannot_promote_an_unchanged_street_score(world_pkg, tmp_path):
    session, dst = make_pair(world_pkg, tmp_path, ["trajectory_video", "junction_closeup"],
                             [(0, 0), (20, 0)])
    result = session.run(dst, promote=True)
    assert result["all_views_pooled_miou_gain"] > .02 and result["pooled_miou_gain"] == 0
    assert not result["passed"] and result["failures"] == [{"code": "promotion"}]


def test_lock_ablation_ineligible_even_with_gain(world_pkg, tmp_path, monkeypatch):
    session, dst = make_pair(world_pkg, tmp_path, ["street_bridge"], [(10, 0)])
    path = dst / "enhance_provenance.json"
    info = json.loads(path.read_text())
    info.update(backend="cosmos_transfer", options={"composite_mode": "lock_blend"})
    path.write_text(json.dumps(info))
    monkeypatch.setattr(audit, "verify_enhancement", lambda *_: [])
    plain = session.run(dst)
    assert plain["passed"] and plain["pooled_miou_gain"] >= .02 and not plain["promotion_eligible"]
    promoted = session.run(dst, promote=True)
    assert not promoted["passed"] and {"code": "composite_ablation"} in promoted["failures"]


def test_overhead_only_certifies_conservation_without_gain_claim(world_pkg, tmp_path):
    session, dst = make_pair(world_pkg, tmp_path, ["aerial_nadir", "oblique_basin"], [(0, 12), (0, 18)])
    result = session.run(dst, promote=True)
    assert result["passed"] and not result["promotion_eligible"]
    assert result["promotion_scope"] == "conservation_only" and result["regime"] == "aerial"
    assert result["pooled_miou_gain"] is None and result["all_views_pooled_miou_gain"] < 0
    # A derivative cannot reclassify a view by rewriting camera metadata.
    path = dst / "frames.jsonl"
    path.write_text(path.read_text("utf-8").replace("oblique_basin", "street_bridge"), "utf-8")
    assert session.run(dst, promote=True)["failures"][0]["code"] == "provenance"


@pytest.mark.parametrize("kind", ["aerial_nadir", "aerial_oblique", "oblique_riverside", "junction_closeup"])
def test_overhead_only_exempts_miou_and_never_trusts_candidate_kind(kind):
    source = dict(kind=kind, edge_source="published", boundary_f1=.82, edge_recall=.85,
                  spearman=.95, miou=.75, high_frequency=2., road_vehicle_fp_rate=.001,
                  per_class_iou={"vehicle": .90}, vehicle_edge_recall={"123": .87})
    edited = dict(source, kind="street_bridge", boundary_f1=.72, edge_recall=.73, spearman=.87,
                  miou=.50, high_frequency=1., excess_blob_fraction=.006, road_vehicle_fp_rate=.01,
                  per_class_iou={"vehicle": .81}, vehicle_edge_recall={"123": .70})
    alarms = {"boundary_f1", "edge_recall", "spearman", "high_frequency", "depth_blob",
              "vehicle_fp", "vehicle_iou", "vehicle_edge_recall"}
    assert set(audit.frame_failures(source, edited, promote=True)) == alarms
    for street in ("drive", "trajectory_video", "unknown", "street_bridge", "facade_vehicle"):
        assert set(audit.frame_failures(dict(source, kind=street), dict(edited, kind=kind),
                                        promote=True)) == alarms | {"miou"}
