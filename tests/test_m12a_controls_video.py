"""Small end-to-end captures with independent clock, pose and raster faults."""
import json
from copy import deepcopy
from types import SimpleNamespace as NS

import numpy as np
import pytest
from PIL import Image

from argus.adapters.ue5.finalize import finalize_ue5_episode
from argus.datasets.controls import geometric_edges, normal_preview
from argus.datasets.exr import read_exr_float32, write_exr_float32
from argus.ir.extensions import Lane
from argus.observers import ObserverSampler, TrajectoryVideoSpec
from argus.observers.episode import CONTROL_STREAMS, validate_episode
from argus.oracles.frenet import RoadFrenetOracle
from argus.pcg.seeds import SeedTree
from argus.qa import episode
from argus.qa.video import gate_video_continuity


@pytest.fixture
def road():
    lane = Lane(id="east", centerline=[(0., 0., 0.), (40., 0., 0.)],
                width_m=3.5, speed_limit_mps=8.)
    nodes = [NS(semantic=NS(instance_id=i, cls="road"), tags=(), geometry=None) for i in (17, 18)]
    world = NS(extensions={"road_network": {}, "m12a": {}}, road_network=lambda: NS(lanes=[lane]),
               nodes=nodes, ontology=NS(by_id=lambda: {}, classes=[NS(stencil=5)]),
               sensors=[NS(id="cam_front", intrinsics=dict(width=10, height=8))])
    oracles = NS(frenet=RoadFrenetOracle(world), height=NS(height_at=lambda x, y: 0.),
                 clearance=NS(distance_to=lambda *args: 2.))
    return world, oracles


def trajectory(road, n=25):
    spec = TrajectoryVideoSpec(lane_id="east", start_s_m=1.)
    rng = SeedTree(42).stream("observer").derive(spec.kind)
    return spec, ObserverSampler(*road).sample(spec, rng, n).poses


def test_drive_is_deterministic_and_rejects_the_whole_blocked_take(road):
    spec, poses = trajectory(road)
    assert poses == trajectory(road)[1]
    np.testing.assert_allclose(np.diff([p.t[0] for p in poses]), spec.speed_mps/spec.fps)
    assert poses[-1].meta["timestamp_s"] == 2.
    with pytest.raises(ValueError, match="24 to 33"):
        trajectory(road, 23)
    road[1].clearance.distance_to = lambda x, y, z: abs(x-10.)
    with pytest.raises(ValueError, match="no uninterrupted"):
        trajectory(road)


def test_edges_use_all_three_geometry_cues():
    z = np.array([[np.nan, 3., 4., 4., 4., 4., 4.]])
    normal = np.zeros((*z.shape, 3))
    normal[:, 1:4, 0], normal[:, 4:, 2] = 1., 1.
    instance = np.array([[0, 5, 5, 5, 5, 6, 6]])
    assert geometric_edges(z, normal, instance).tolist() == [[0, 255, 0, 255, 255, 0, 0]]


@pytest.fixture
def capture(road, tmp_path, monkeypatch):
    world, oracles = road
    monkeypatch.setattr(episode, "load_world", lambda d: world)
    monkeypatch.setattr(episode, "Oracles", lambda w, d: oracles)
    spec, poses = trajectory(road)
    meta = {"depth": {"format": "exr_float32", "semantics": "z_buffer_meters"},
            "sensors": {"cam_front": world.sensors[0].intrinsics},
            "normal": {"source": "SCS_NORMAL", "raw_encoding": "ue_world_signed",
                       "raw_sky_sentinel": [-.57735026]*3},
            "video": {**spec.model_dump(), "frame_count": len(poses)}}
    sem = np.full((8, 10), 5, np.uint8)
    sem[0] = 0
    Image.fromarray(sem).save(tmp_path/"sem.png")
    instance = np.zeros((8, 10, 3), np.uint8)
    instance[1:, :5, 0], instance[1:, 5:, 0] = 17, 18
    Image.fromarray(instance).save(tmp_path/"inst.png")
    write_exr_float32(tmp_path/"z.exr", np.where(sem == 0, 1e9, 300))
    normal = np.zeros((8, 10, 3), np.float32)
    normal[0] = -.57735026
    normal[1:, :5, 1], normal[1:, 5:, 2] = 1., 1.
    write_exr_float32(tmp_path/"n.exr", normal)
    frames = []
    for i, pose in enumerate(poses):
        files = dict(rgb=f"{i}.png", semantic="sem.png", instance="inst.png",
                     depth="z.exr", normal="n.exr")
        Image.fromarray(np.full((8, 10, 3), 100+i, np.uint8)).save(tmp_path/files["rgb"])
        frames.append(dict(frame_idx=i, **pose.model_dump(), raw_files=files))
    doc = {"episode_meta": meta, "frames": frames}
    (tmp_path/"raw_frames.json").write_text(json.dumps(doc), encoding="utf-8")
    ep = finalize_ue5_episode(tmp_path, tmp_path/"published")
    published = json.loads((ep/"meta.json").read_text("utf-8"))
    records = [json.loads(line) for line in (ep/"frames.jsonl").read_text("utf-8").splitlines()]
    return ep, published, records


def test_normal_is_independent_signed_xyz_and_sky_is_declared(capture):
    ep, meta, records = capture
    assert not validate_episode(ep)
    assert meta["normal"]["sky_sentinel"] == [0., 0., 0.]
    assert meta["normal"]["channels"] == ["R", "G", "B"]
    normal = read_exr_float32(ep/records[0]["files"]["normal"], ("R", "G", "B"), require_float=True)
    assert not normal[0].any() and not normal_preview(normal)[0].any()
    assert normal[1, 1].tolist() == [0., -1., 0.]
    assert normal[1, 9].tolist() == [0., 0., 1.]
    assert set(records[0]["sha256"]) == set(CONTROL_STREAMS)
    report = episode.qa_episode(ep, ep)
    assert report["passed"], report["findings"]
    assert report["metrics"]["gate_video_continuity"]["distinct_rgb_frames"] == 25
    assert all(f["normal_alignment"] == 1 and f["edge_pixels"] for f in report["metrics"]["per_frame"])


def test_raw_bad_normals_cannot_be_fixed_by_normalization(capture):
    raw = capture[0].parent
    normal = read_exr_float32(raw/"n.exr", ("R", "G", "B"))
    normal[2, 2] *= .9
    write_exr_float32(raw/"n.exr", normal)
    with pytest.raises(ValueError, match="invalid foreground normal"):
        finalize_ue5_episode(raw, raw/"rejected")
    assert not (raw/"rejected"/"meta.json").exists()


def test_independent_episode_rejects_wrong_masks_norms_edges_and_missing_buffers(capture):
    ep, _, frames = capture
    for i, value in enumerate((0., .8)):
        path = ep/frames[i]["files"]["normal"]
        normal = read_exr_float32(path, ("R", "G", "B"))
        normal[2, 2] *= value
        write_exr_float32(path, normal)
    Image.new("L", (10, 8)).save(ep/frames[2]["files"]["edge"])
    report = episode.qa_episode(ep, ep)
    assert not report["passed"]
    failures = [f["code"] for f in report["findings"] if f["severity"] == "error"]
    assert failures.count("episode.normal_alignment") == 2
    assert "episode.geometric_edge" in failures and "gate_video_continuity" in failures
    (ep/frames[3]["files"]["normal"]).unlink()
    (ep/frames[4]["files"]["depth"]).write_bytes(b"broken")
    invalid = episode.qa_episode(ep, ep)
    assert not invalid["passed"] and "invalid depth file" in invalid["findings"][0]["message"]


def test_video_gate_rejects_pose_jump_clock_drift_missing_stream_and_penetration(road, capture):
    ep, meta, frames = capture

    def reject(records):
        findings, stats = gate_video_continuity(*road, ep, meta, records)
        assert stats["violations"] and findings[0].severity == "error"

    for key, value in (("t", [9., 0., 1.85]), ("r_quat", [0., 0., 0., 1.]),
                       ("timestamp_s", .42), ("sensor_id", "other")):
        changed = deepcopy(frames)
        changed[12][key] = value
        reject(changed)
    reject(frames[:-1])
    changed = deepcopy(frames)
    del changed[0]["files"]["edge"]
    reject(changed)
    # Geometry between exposures, clear at all actual shutter times.
    road[1].clearance.distance_to = lambda x, y, z: abs(x-4.25)
    reject(frames)
