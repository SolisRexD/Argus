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
