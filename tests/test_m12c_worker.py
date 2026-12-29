"""Linux worker protocol without torch, Cosmos, SSH, network or GPU."""
import json
from pathlib import Path
import subprocess

from PIL import Image
import pytest

from argus.enhancers.cosmos_transfer import CosmosOptions, _request
from argus.enhancers.gpu_guard import GPU_UUIDS, WorkerError

with pytest.MonkeyPatch.context() as import_path:
    import_path.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from workers.cosmos_transfer import worker


def _job(root, count=2, temporal=False, cards=1):
    data = dict(schema="argus_conditions/1", size=[1280, 720], frame_count=count, temporal=temporal,
                fps=12, sha256={})
    for name in worker.STREAMS:
        folder = root / "input" / name
        folder.mkdir(parents=True)
        for i in range(count):
            path = folder / f"frame_{i:04}.png"
            Image.new("RGB" if name in ("visual", "seg") else "L", (1280, 720), 42).save(path)
            data["sha256"][f"{name}/{path.name}"] = worker.digest(path)
    request = _request(CosmosOptions(num_gpus=cards), 42, {}, 0)
    worker.write_json(root / "request.json", request)
    worker.write_json(root / "input/conditioning.json", data)
    return request, data


def test_native_guidance_applies_lock_only_in_latent_steps(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(worker, "encode", lambda *args: calls.append(args))
    req, data = _job(tmp_path)
    req.update(guided_steps=14, num_steps=20)
    specs = worker.make_specs(tmp_path, req, data)
    assert [c[-1] for c in calls] == [0, 1]
    for i, s in enumerate(specs):
        assert s["guided_generation_mask"].endswith(f"lock_{i:04}.mp4")
        assert s["guided_generation_step_threshold"] == 13 and "mask_path" not in s["vis"]
    video, = worker.make_specs(tmp_path, req, dict(data, temporal=True, frame_count=25))
    assert video["guided_generation_mask"].endswith("lock.mp4")
    with pytest.raises(ValueError):
        CosmosOptions(guided_steps=20, num_steps=20)


def test_native_visual_augmentor_keeps_precomputed_geometry(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "encode", lambda *args: None)
    _, data = _job(tmp_path, temporal=True)
    req = _request(CosmosOptions(guided_steps=12, visual_blur="very_low"), 42, {}, 0)
    s, = worker.make_specs(tmp_path, req, data)
    assert s["vis"] == dict(preset_blur_strength="very_low", control_weight=req["control_weights"]["visual"])
    assert s["video_path"].endswith("visual.mp4")
    assert all(s[k]["control_path"].endswith(k+".mp4") for k in ("edge", "depth", "seg"))
    with pytest.raises(ValueError):
        CosmosOptions(visual_blur="low")


def test_cpu_preparation_separates_stills(tmp_path, monkeypatch):
    _job(tmp_path)
    monkeypatch.setattr(worker, "query", lambda *_: pytest.fail("GPU touched by CPU preparation"))
    result = worker.execute(tmp_path, prepare_only=True)
    specs = json.loads((tmp_path / "samples.json").read_text())
    assert result["status"] == "prepared" and len(specs) == 2
    assert not (tmp_path / "output").exists()
    assert all(s["max_frames"] == s["num_video_frames_per_chunk"] == 1 for s in specs)
    assert specs[0]["edge"]["control_path"] != specs[1]["edge"]["control_path"]
    for s in specs:
        assert s["resolution"] == "720p" and "lock" in s["vis"]["mask_path"]
        assert all(Path(s[k]["control_path"]).is_file() for k in ("vis", "edge", "depth", "seg"))
        for path in (s["edge"]["control_path"], s["depth"]["control_path"], s["vis"]["mask_path"]):
            with Image.open(path) as control:
                assert control.mode == "RGB" and control.getpixel((0, 0)) == (42, 42, 42)


def test_clip_and_two_rank_launch(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(worker, "encode", lambda *args: calls.append(args))
    req = _request(CosmosOptions(num_gpus=2), 42, {}, 0)
    data = dict(size=[832, 480], frame_count=25, temporal=True, fps=12)
    spec, = worker.make_specs(tmp_path, req, data)
    assert spec["max_frames"] == spec["num_video_frames_per_chunk"] == 25
    assert spec["resolution"] == "480p" and spec["video_path"].endswith("visual.mp4")
    assert len(calls) == 5 and all(call[2:] == (25, 12) for call in calls)
    assert "--nproc-per-node=2" in worker.launch(tmp_path, req)
    assert "torch.distributed.run" not in worker.launch(tmp_path, dict(num_gpus=1))


@pytest.mark.parametrize("failure", ["busy", "tamper", "uuid", "hidden"])
def test_refuse_before_download_or_launch(tmp_path, monkeypatch, failure):
    req, _ = _job(tmp_path, 1)
    monkeypatch.setattr(worker, "fetch_weights", lambda: pytest.fail("downloaded weights"))
    if failure == "uuid":
        req.update(gpu_uuids=["GPU-other"])
        worker.write_json(tmp_path / "request.json", req)
    if failure == "tamper":
        (tmp_path / "input/edge/frame_0000.png").write_bytes(b"x")
    if failure == "hidden":
        monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: b"<nvidia_smi_log/>")
    else:
        xml = (f"<log><gpu><uuid>{GPU_UUIDS[0]}</uuid><fb_memory_usage><free>30100 MiB</free>"
               "</fb_memory_usage><processes><process_info/></processes></gpu></log>")
        monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: xml)
    with pytest.raises(WorkerError) as err:
        worker.execute(tmp_path)
    assert err.value.reason["code"] == {"busy": "gpu_busy", "uuid": "invalid_gpu_selection",
                                        "tamper": "control_checksum_mismatch", "hidden": "gpu_not_visible"}[failure]
    assert not (tmp_path / "output").exists()


def test_synthetic_guardrail_exception_bound_to_approved_controls(tmp_path, monkeypatch):
    req, _ = _job(tmp_path)
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    req["guardrail_mode"] = "synthetic_qwen_only"
    worker.write_json(tmp_path / "request.json", req)
    with pytest.raises(WorkerError, match="synthetic_input_not_approved"):
        worker.validate(tmp_path)
    approved = worker.digest(tmp_path / "input/conditioning.json")
    worker.write_json(tmp_path / "approved_synthetic.json", [approved])
    worker.validate(tmp_path)
    req["composite_mode"] = "lock_blend"
    worker.write_json(tmp_path / "request.json", req)
    with pytest.raises(WorkerError, match="synthetic_input_not_approved"):
        worker.validate(tmp_path)


def test_hash_cache_invalidates_on_blob_replacement(tmp_path, monkeypatch):
    import hashlib
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    path = tmp_path / hashlib.sha256(b"first").hexdigest()
    path.write_bytes(b"first")
    assert worker.verified_digest(path) == path.name
    assert worker.verified_digest(path) == path.name
    other = tmp_path / "other"
    other.write_bytes(b"other")
    other.replace(path)
    with pytest.raises(WorkerError, match="bad_checkpoint_checksum"):
        worker.verified_digest(path)
