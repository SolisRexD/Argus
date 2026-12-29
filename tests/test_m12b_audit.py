"""Whole audit with offline controlled responses. Real model fixtures run in m12b_calibrate."""
import json

import numpy as np
from PIL import Image, ImageFilter
import pytest
from typer.testing import CliRunner

from argus.cli import app
from argus.datasets.controls import EDGE_CONTRACT, NORMAL_CONTRACT
from argus.datasets.exr import write_exr_float32
from argus.enhancers import EnhancedFrame, enhance_episode, register_backend
from argus.ir.io import content_hash
from argus.observers.episode import CONTROL_STREAMS, EpisodeWriter
from argus.qa import sim2real as audit


class OfflineJudges:
    info = {"test": "luminance threshold"}

    def predict(self, rgb):
        vehicle = rgb[..., 0] > 156
        return np.where(vehicle, 13, 0), np.ones(vehicle.shape), np.where(vehicle, 2., 1.)


class Edit:
    model_id = "test"
    model_version = "1"

    def enhance(self, frames, *, seed, control_weights, options):
        for f in frames:
            image = f.rgb
            if f.index == 1:
                name = options["name"]
                if name == "phantom":
                    image.paste((210,)*3, (98, 24, 143, 74))
                if name == "erase":
                    image.paste((32,)*3, (0, 0, *image.size))
                if name == "shift":
                    image = Image.fromarray(np.roll(np.asarray(image), 6, axis=1))
                if name == "blur":
                    image = image.filter(ImageFilter.GaussianBlur(13))
                if name == "flash":
                    image = image.point(lambda n: min(255, n + 75))
            yield EnhancedFrame(f.index, image)


@pytest.fixture(scope="module")
def take(world_pkg, tmp_path_factory):
    world, wd = world_pkg
    source = tmp_path_factory.mktemp("source")
    sensor = dict(model="pinhole", width=160, height=96, fx=80, fy=80, cx=80, cy=48)
    writer = EpisodeWriter(source, dict(world_id=world.meta.id, world_hash=content_hash(world),
                                         streams=CONTROL_STREAMS, normal=NORMAL_CONTRACT, edge=EDGE_CONTRACT,
                                         depth=dict(format="exr_float32", semantics="z_buffer_meters"),
                                         sensors={"cam": sensor}, video={"frame_count": 3, "fps": 12}))
    for key in CONTROL_STREAMS:
        (source / key).mkdir()
    vehicle = np.zeros((96, 160), bool)
    vehicle[22:75, 21:74] = True
    for i in range(3):
        paths = {k: f"{k}/frame_{i:04d}." + ("exr" if k in ("depth", "normal") else "png")
                 for k in CONTROL_STREAMS}
        Image.fromarray(np.where(vehicle, 210, 32).astype(np.uint8)).convert("RGB").save(source / paths["rgb"])
        Image.fromarray(np.where(vehicle, 6, 2).astype(np.uint8)).save(source / paths["semantic"])
        Image.fromarray(np.where(vehicle, 42, 1).astype(np.uint16)).save(source / paths["instance"])
        z = np.where(vehicle, 5., 10.).astype(np.float32)
        write_exr_float32(source / paths["depth"], z)
        normals = np.zeros((*z.shape, 3), np.float32)
        normals[..., 2] = 1.
        write_exr_float32(source / paths["normal"], normals)
        Image.fromarray(audit.common_edges(z, vehicle)).save(source / paths["edge"])
        writer.add_frame(dict(frame_idx=i, t=[0, 0, 1], r_quat=[1, 0, 0, 0], sensor_id="cam", files=paths))
    writer.close()
    register_backend("audit_edit", Edit())
    return wd, source


@pytest.mark.parametrize("name,codes", [
    ("phantom", {"depth_blob", "vehicle_fp"}),
    ("erase", {"vehicle_iou", "vehicle_edge_recall"}),
    ("shift", {"boundary_f1", "miou"}),
    ("blur", {"boundary_f1", "high_frequency"}),
    ("flash", {"warp_l1", "warp_ssim"}),
])
def test_full_length_negative(take, tmp_path, name, codes):
    wd, source = take
    candidate = enhance_episode(source, tmp_path / "candidate", "audit_edit", options={"name": name})
    result = audit.EpisodeAudit(wd, source, judges=OfflineJudges()).run(candidate)
    assert not result["passed"]
    assert codes <= {e["code"] for e in result["failures"]}
    assert len(result["pairs"]) == 2 and len(result["frames"]) == 3


def test_cli_integrity_promotion_and_unavailable_judges(take, tmp_path, monkeypatch):
    wd, source = take
    candidate = tmp_path / "identity"
    runner = CliRunner()
    assert runner.invoke(app, ["enhance", str(source), "--backend", "identity", "--out", str(candidate)]).exit_code == 0
    cmd = ["qa", str(wd), str(tmp_path), "--sim2real", "--episode", str(source), "--candidate", str(candidate)]
    report = tmp_path / "sim2real_qa.json"
    monkeypatch.setattr(audit, "FrozenJudges", OfflineJudges)
    assert runner.invoke(app, cmd).exit_code == 0
    result = json.loads(report.read_text("utf-8"))
    assert result["passed"] and not result["promotion_eligible"] and result["pooled_miou_gain"] == 0
    assert runner.invoke(app, cmd + ["--promote"]).exit_code == 1
    assert runner.invoke(app, cmd[:4] + ["--episode", str(candidate)]).exit_code == 1
    (candidate / "semantic/frame_0001.png").write_bytes(b"attack")
    assert runner.invoke(app, cmd).exit_code == 1
    assert json.loads(report.read_text("utf-8"))["failures"][0]["code"] == "provenance"

    def offline():
        raise ImportError("unavailable judges")

    monkeypatch.setattr(audit, "FrozenJudges", offline)
    assert runner.invoke(app, cmd[:-2]).exit_code == 1
    assert not json.loads(report.read_text("utf-8"))["passed"]
