"""CPU-only integration of SSH dispatch, worker receipts, native masks and retries."""
from __future__ import annotations

import hashlib
import io
import json
import subprocess
import tarfile

import numpy as np
from PIL import Image
import pytest
from typer.testing import CliRunner

from argus.cli import app
from argus.datasets.exr import write_exr_float32
from argus.enhancers import enhance_episode, verify_enhancement
from argus.enhancers import remote_worker as remote
from argus.enhancers.cosmos_transfer import MODEL
from argus.enhancers.gpu_guard import GPU_UUIDS, WorkerError, guard
from argus.observers.episode import EpisodeWriter
from argus.qa import sim2real


def xml(uid=GPU_UUIDS[0], free=30000, processes=""):
    return (f"<nvidia_smi_log><gpu><uuid>{uid}</uuid>"
            f"<fb_memory_usage><free>{free} MiB</free></fb_memory_usage>"
            f"<processes>{processes}</processes></gpu></nvidia_smi_log>").encode()


@pytest.mark.parametrize("response,code", [
    (xml(processes="<process_info><pid>12</pid></process_info>"), "gpu_busy"),
    (xml(free=27999), "gpu_low_memory"),
    (xml(processes="N/A"), "gpu_status_unknown"),
    (xml().replace(b"<processes></processes>", b""), "gpu_status_unknown"),
    (xml(GPU_UUIDS[1]), "gpu_not_visible"),
    (b"<invalid>", "gpu_query_invalid"),
])
def test_gpu_guard_fails_closed(response, code):
    with pytest.raises(WorkerError) as raised:
        guard(response, [GPU_UUIDS[0]])
    assert raised.value.reason["code"] == code


def test_physical_uuid_selection_and_dual_admission():
    assert guard(xml(GPU_UUIDS[1], 28000), [GPU_UUIDS[1]]) == {GPU_UUIDS[1]: 28000}
    for allowed, count in ((GPU_UUIDS, 3), ([GPU_UUIDS[0]] * 2, 2), (["GPU-unknown"], 1), ([], 1)):
        with pytest.raises(WorkerError, match="invalid_gpu_selection"):
            remote.select_gpus(allowed, count)
    with pytest.raises(WorkerError, match="gpu_not_visible"):
        guard(xml(), list(GPU_UUIDS))


@pytest.fixture
def episode(tmp_path):
    src = tmp_path / "source"
    writer = EpisodeWriter(src, dict(depth=dict(format="exr_float32", semantics="z_buffer_meters"),
                                     video=dict(fps=12)))
    for i in range(2):
        files = {k: f"{k}/frame_{i:04d}.png" for k in ("rgb", "edge", "semantic")}
        files["depth"] = f"depth/frame_{i:04d}.exr"
        for key in files:
            (src / key).mkdir(exist_ok=True)
        Image.new("RGB", (32, 16), (10, 20, 30)).save(src / files["rgb"])
        labels = np.full((16, 32), 17, dtype=np.uint8)
        labels[:, 5:11] = 6
        labels[:, 13] = 24
        Image.fromarray(labels).save(src / files["semantic"])
        edge = np.zeros_like(labels)
        edge[:, 26] = 255
        Image.fromarray(edge).save(src / files["edge"])
        write_exr_float32(src / files["depth"], np.full((16, 32), i + 1., np.float32))
        writer.add_frame(dict(frame_idx=i, sensor_id="cam", t=[i, 0, 0], r_quat=[1, 0, 0, 0], files=files))
    writer.close()
    return src


class MockSSH:
    """Read the actual tar wire format, emit response bytes, never launch a child process."""

    def __init__(self):
        self.launched, self.probes, self.jobs = [], [], []
        self.fault = None

    def __call__(self, args, *, env, stdin, stdout, stderr, check):
        host, command = args[-2:]
        assert args[0] == "ssh" and host in ("host", "lab-09-dyy")
        assert env["NO_PROXY"] == env["no_proxy"] == "127.0.0.1,localhost,10.13.0.9"
        assert stderr == subprocess.DEVNULL
        if "nvidia-smi" in command:
            self.probes.append(host)
            response = xml(GPU_UUIDS[1])[:-17] + xml()[16:]
            if (self.fault == "busy" and len(self.probes) == 1
                    or self.fault == "race" and len(self.probes) == 4):
                response = xml(processes="<process_info><pid>1234</pid></process_info>")
            return subprocess.CompletedProcess(args, 0, response)
        if "tar -xf" in command:
            self.jobs.append(command)
            with tarfile.open(fileobj=stdin, mode="r:") as tar:
                self.request = json.load(tar.extractfile("request.json"))
                self.conditions = json.load(tar.extractfile("input/conditioning.json"))
                assert self.conditions["temporal"] and self.conditions["fps"] == 12
                assert all(n == "request.json" or n == "input" or n.startswith("input/") for n in tar.getnames())
                assert self.request["schema"] == "argus_cosmos/1"
            return subprocess.CompletedProcess(args, 0)
        if "worker.py" in command:
            request = self.request
            self.launched.append(request)
            if self.fault == "error":
                return subprocess.CompletedProcess(args, 1, json.dumps(
                    dict(schema="argus_cosmos_result/1", status="error", code="worker_failed",
                         message="private diagnostic")).encode())
            size = self.conditions["size"]
            b = io.BytesIO()
            color = (10, 20, 30) if self.fault == "echo" else (180, 120, 100)
            Image.new("RGB", size if self.fault != "size" else (16, 12), color).save(b, "PNG")
            self.data = b.getvalue()
            checksum = hashlib.sha256(self.data).hexdigest()
            hashes = {f"frame_{i:04d}.png": checksum for i in range(2)}
            info = {k: request[k] for k in ("gpu_uuids", "num_gpus", "control_weights", "seed", "prompt",
                                            "guidance", "num_steps")}
            info.update(model_id=MODEL, checkpoints={"edge.pt": "e"*64}, size=size, elapsed_s=12.3,
                        guardrails=dict(mode="full", qwen3guard=True),
                        unknown="not trusted")
            if self.fault == "checksum":
                hashes["frame_0000.png"] = "0"*64
            if self.fault == "device":
                info["gpu_uuids"] = ["foreign"]
            output = dict(schema="argus_cosmos_result/1", status="ok", frame_count=2,
                          sha256=hashes, provenance=info)
            return subprocess.CompletedProcess(args, 0, json.dumps(output).encode())
        assert "tar -cf" in command
        with tarfile.open(fileobj=stdout, mode="w") as tar:
            for i in range(2):
                entry = tarfile.TarInfo("../leak.png" if self.fault == "escape" else f"frame_{i:04d}.png")
                entry.size = len(self.data)
                tar.addfile(entry, io.BytesIO(self.data))
        return subprocess.CompletedProcess(args, 0)


@pytest.fixture
def ssh(monkeypatch):
    ssh = MockSSH()
    monkeypatch.setattr(remote.subprocess, "run", ssh)
    return ssh


def test_cosmos_dual_cli_and_native_lock(episode, tmp_path, ssh):
    out = tmp_path / "result"
    result = CliRunner().invoke(app, ["enhance", str(episode), "--backend", "cosmos_transfer",
        "--out", str(out), "--seed", "42", "--control-weights", '{"visual":0.6, "seg":0.7}',
        "--options", '{"num_gpus":2,"preset":"overcast_wet","composite_mode":"lock_blend"}'])
    assert result.exit_code == 0, result.output
    assert ssh.probes == ["host", "lab-09-dyy"] * 2
    assert verify_enhancement(episode, out) == []
    manifest = json.loads((out / "enhance_provenance.json").read_text("utf-8"))
    record, = manifest["attempts"]
    assert record["composite_mode"] == "lock_blend"
    assert record["gpu_uuids"] == list(GPU_UUIDS)
    assert record["checkpoints"] == {"edge.pt": "e"*64}
    assert record["seed"] == 42 and record["num_gpus"] == 2 and "overcast" in record["prompt"]
    assert record["control_weights"]["visual"] == .6 and record["control_weights"]["seg"] == .7
    assert record["size"] == [1280, 720] and record["source_size"] == [32, 16]
    assert "unknown" not in record and record["elapsed_s"] == 12.3
    with Image.open(out / "rgb/frame_0000.png") as image:
        assert image.size == (32, 16)
        assert all(image.getpixel((x, 8)) == (10, 20, 30) for x in (7, 13, 26))
        assert image.getpixel((2, 8))[0] > 150
    record["seed"] = 99
    (out / "enhance_provenance.json").write_text(json.dumps(manifest), "utf-8")
    assert verify_enhancement(episode, out)


def test_no_composite_even_on_vehicle_markings_and_contours(episode, tmp_path, ssh):
    out = enhance_episode(episode, tmp_path / "pure", "cosmos_transfer")
    manifest = json.loads((out / "enhance_provenance.json").read_text())
    assert manifest["options"]["composite_mode"] == manifest["attempts"][0]["composite_mode"] == "none"
    with Image.open(out / "rgb/frame_0000.png") as image:
        assert image.getcolors() == [(512, (180, 120, 100))]
    manifest["attempts"][0]["composite_mode"] = "lock_blend"
    (out / "enhance_provenance.json").write_text(json.dumps(manifest))
    assert verify_enhancement(episode, out)


def test_configurable_uuid_requires_full_value():
    uid = "GPU-12345678-1234-1234-1234-123456789abc"
    assert remote.select_gpus([uid], 1) == [uid]
    for value in ("3", 6, uid[:10], uid + ";"):
        with pytest.raises(WorkerError):
            remote.select_gpus([value], 1)


@pytest.mark.parametrize("outcome", ["yield", "busy", "small_job", "unauthorized", "memory", "foreign", "own"])
def test_scoped_probe_and_strict_recheck(outcome, monkeypatch):
    uid = GPU_UUIDS[1]
    background = ("<process_info><type>C</type><process_name>/root/train/train.py</process_name>"
                  "<used_memory>1138 MiB</used_memory></process_info>")
    graphics = "<process_info><type>G</type><process_name>gazebo</process_name></process_info>"
    response = xml(uid, 27990 if outcome == "memory" else 30500,
                   graphics if outcome in ("own", "foreign") else
                   background.replace("/root/train/train.py", "python") if outcome == "small_job" else background)
    calls = []

    def ssh(host, command):
        calls.append((host, command))
        if "probe.py" in command:
            assert host == "lab-09-dyy" and command.endswith(uid)
            return subprocess.CompletedProcess([], 0)
        clean = (host != "host" and outcome != "own") or (len(calls) > 3 and outcome == "yield")
        return subprocess.CompletedProcess([], 0, xml(uid) if clean else response)

    monkeypatch.setattr(remote, "_ssh", ssh)
    if outcome in ("yield", "own"):
        report = remote.check_gpus([uid], probe_uuids=[uid])
        assert report["host"][uid] >= 28000
        assert len(calls) == (5 if outcome == "yield" else 2)
    else:
        with pytest.raises(WorkerError):
            remote.check_gpus([uid], probe_uuids=[] if outcome == "unauthorized" else [uid])
    assert sum("probe.py" in cmd for _, cmd in calls) == int(outcome in ("busy", "yield"))


@pytest.mark.parametrize("fault,code", [
    ("busy", "gpu_busy"), ("race", "gpu_busy"), ("error", "worker_failed"),
    ("escape", "invalid_output_archive"), ("checksum", "output_checksum_mismatch"),
    ("device", "inference_provenance_mismatch"), ("size", "invalid_worker_rgb"),
    ("echo", "worker_returned_input"),
])
def test_failed_jobs_never_publish(episode, tmp_path, ssh, fault, code):
    ssh.fault = fault
    with pytest.raises(WorkerError, match=code) as exc:
        enhance_episode(episode, tmp_path / "output", "cosmos_transfer")
    if fault in ("busy", "race"):
        assert not ssh.launched
    assert "private diagnostic" not in str(exc.value)
    assert list(tmp_path.iterdir()) == [episode]


@pytest.mark.parametrize("options", [
    {"remote_workdir": "/root/basalt2flow"}, {"ssh_host": "-bad"},
    {"allowed_gpu_uuids": ["not-authorized"]}, {"num_gpus": 3}, {"max_retries": 1},
    {"preset": "unspecified"}, {"width": 100},
])
def test_config_rejected_before_ssh(episode, tmp_path, ssh, options):
    with pytest.raises(ValueError):
        enhance_episode(episode, tmp_path / "output", "cosmos_transfer", options=options)
    assert not ssh.probes


@pytest.mark.parametrize("accepted", [True, False])
def test_independent_conservation_retry(episode, tmp_path, ssh, monkeypatch, accepted):
    runs = []

    class Audit:
        def __init__(self, world_dir, root):
            assert world_dir == "worlds/test" and root == episode

        def run(self, candidate):
            assert not verify_enhancement(episode, candidate)
            runs.append(candidate)
            ok = accepted and len(runs) == 2
            return {"passed": ok, "failures": [] if ok else [{"frame": 1, "code": "boundary_f1"}]}

    monkeypatch.setattr(sim2real, "EpisodeAudit", Audit)
    cfg = dict(world_dir="worlds/test", max_retries=1, allowed_gpu_uuids=[GPU_UUIDS[1]], width=832, height=480)
    out = tmp_path / "candidate"
    if accepted:
        enhance_episode(episode, out, "cosmos_transfer", options=cfg)
        assert not verify_enhancement(episode, out)
        history = json.loads((out / "enhance_provenance.json").read_text("utf-8"))
        assert all(f["retries"] == 1 and f["redraw_retried"] for f in history["frames"])
        assert [a["audit"]["passed"] for a in history["attempts"]] == [False, True]
    else:
        with pytest.raises(WorkerError, match="conservation_rejected") as raised:
            enhance_episode(episode, out, "cosmos_transfer", options=cfg)
        assert len(raised.value.reason["attempts"]) == 2 and not out.exists()
    assert len(runs) == 2 and len(set(ssh.jobs)) == 2
    a, b = ssh.launched
    assert a["gpu_uuids"] == b["gpu_uuids"] == [GPU_UUIDS[1]]
    assert b["control_weights"]["edge"] > a["control_weights"]["edge"]
