"""Isolated Linux job runner. CPU validation never launches a CUDA subprocess."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from PIL import Image

if __package__:
    from .checkpoints import BRANCHES, MIRROR, REPO, UPSTREAM, VAE, REASON, digest
    from argus.enhancers.gpu_guard import WorkerError, guard, select_gpus
else:  # standalone deployment copies gpu_guard.py alongside this script
    from checkpoints import BRANCHES, MIRROR, REPO, UPSTREAM, VAE, REASON, digest
    from gpu_guard import WorkerError, guard, select_gpus

ROOT = Path(__file__).resolve().parent
STREAMS = ("visual", "edge", "depth", "seg", "lock")
RESOLUTION = {(1280, 720): "720p", (832, 480): "480p"}


def write_json(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, allow_nan=False), encoding="utf8")
    tmp.replace(path)


def validate(job):
    req = json.loads((job / "request.json").read_text("utf8"))
    folder = job / "input"
    data = json.loads((folder / "conditioning.json").read_text("utf8"))
    if req["schema"] != "argus_cosmos/1" or data["schema"] != "argus_conditions/1":
        raise WorkerError("bad_schema")
    if select_gpus(req["gpu_uuids"], req["num_gpus"]) != req["gpu_uuids"]:
        raise WorkerError("invalid_gpu_selection")
    w = req["control_weights"]
    if (set(w) != set(STREAMS[:-1]) or not all(0 <= x <= 1 for x in w.values())
            or req["preset"] not in {"daylight_natural", "overcast_wet"}
            or not isinstance(req["prompt"], str) or not req["prompt"].strip()
            or type(req["seed"]) is not int or req["attempt"] not in range(4)):
        raise WorkerError("invalid_request")
    size, count = tuple(data["size"]), data["frame_count"]
    if (size not in RESOLUTION or type(count) is not int or not 0 < count <= 10000
            or type(data["temporal"]) is not bool or not math.isfinite(data["fps"]) or data["fps"] <= 0):
        raise WorkerError("invalid_geometry")
    if len(data["sha256"]) != len(STREAMS) * count:
        raise WorkerError("incomplete_controls")
    for key in STREAMS:
        for i in range(count):
            rel = f"{key}/frame_{i:04}.png"
            path = folder / rel
            if path.resolve() != path or digest(path) != data["sha256"].get(rel):
                raise WorkerError("control_checksum_mismatch")
            with Image.open(path) as img:
                if (img.format != "PNG" or img.size != size or img.n_frames != 1
                        or img.mode != ("RGB" if key in ("visual", "seg") else "L")):
                    raise WorkerError("invalid_control_raster")
                img.verify()
    return req, data


def encode(folder, dest, count, fps):
    """Lossless RGB H.264, no RGB-to-YUV transform or chroma subsampling."""
    from imageio_ffmpeg import get_ffmpeg_exe
    subprocess.run([get_ffmpeg_exe(), "-loglevel", "error", "-nostdin", "-y", "-framerate", str(fps),
                    "-i", str(folder / "frame_%04d.png"), "-frames:v", str(count), "-vcodec", "libx264rgb",
                    "-pix_fmt", "rgb24", "-crf", "0", "-preset", "fast", "-threads", "4", str(dest)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def make_specs(job, req, data):
    controls = job / "input"
    count = data["frame_count"]
    temporal = data["temporal"]
    if temporal:
        for key in STREAMS:
            encode(controls / key, job / (key + ".mp4"), count, data["fps"])
    samples = []
    if not temporal:
        # Upstream expects HWC, even for a one-channel, one-frame control.
        (job / "expanded").mkdir(exist_ok=True)
    for i in range(1 if temporal else count):
        def media(key):
            if temporal:
                return str(job / (key + ".mp4"))
            path = controls / key / f"frame_{i:04}.png"
            if key in ("edge", "lock", "depth"):
                dest = job / "expanded" / f"{key}_{i:04}.png"
                with Image.open(path) as image:
                    image.convert("RGB").save(dest)
                return str(dest)
            return str(path)

        # Keep unrelated still cameras independent. Latent time compression is 4.
        chunk = min(93, 4 * math.ceil((count - 1) / 4) + 1) if temporal else 1
        spec = dict(name=f"sample_{i:04}", video_path=media("visual"), prompt=req["prompt"],
                    resolution=RESOLUTION[tuple(data["size"])], keep_input_resolution=True,
                    max_frames=count if temporal else 1, seed=req["seed"], guidance=3,
                    num_steps=35, num_video_frames_per_chunk=chunk)
        for key, weight in req["control_weights"].items():
            branch = dict(control_path=media(key), control_weight=weight)
            if key == "visual":
                branch.update(mask_path=media("lock"))
            spec["vis" if key == "visual" else key] = branch
        samples.append(spec)
    write_json(job / "samples.json", samples)
    return samples


def query(uuids):
    try:
        xml = subprocess.check_output(["/usr/bin/nvidia-smi", "-q", "-x"], timeout=15)
    except (OSError, subprocess.SubprocessError):
        raise WorkerError("gpu_query_failed") from None
    return guard(xml, uuids)


@contextmanager
def reserve(uuids):
    import fcntl
    with ExitStack() as stack:
        for uid in sorted(uuids):
            lock = stack.enter_context((ROOT / (uid + ".lock")).open("a"))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise WorkerError("gpu_reserved") from None
        yield query(uuids)


def fetch_weights():
    """Resolve the required tokenizer first, before the four large branch files."""
    from huggingface_hub import hf_hub_download, snapshot_download
    from huggingface_hub.errors import GatedRepoError
    try:
        repo, file, revision = VAE
        paths = {"predict/" + file: hf_hub_download(repo, file, revision=revision, endpoint=MIRROR)}
        repo, _, revision = REASON
        reason = Path(snapshot_download(repo, revision=revision, endpoint=MIRROR))
        for p in reason.glob("*.safetensors"):
            paths["reason/" + p.name] = p
        for file, revision in BRANCHES.items():
            paths[file] = hf_hub_download(REPO, file, revision=revision, endpoint=MIRROR)
    except GatedRepoError:
        raise WorkerError("checkpoint_access_denied") from None
    except Exception:
        raise WorkerError("checkpoint_fetch_failed") from None
    return {name: digest(p) for name, p in paths.items()}


def launch(job, req):
    script = [str(ROOT / "runtime.py"), str(job)]
    if req["num_gpus"] == 2:
        script = ["-m", "torch.distributed.run", "--standalone", "--nproc-per-node=2", *script]
    return [sys.executable, *script]


def execute(job, prepare_only=False):
    start = time.monotonic()
    req, data = validate(job)
    if (job / "output").exists():
        raise WorkerError("already_run")
    specs = make_specs(job, req, data)
    count = data["frame_count"]
    if prepare_only:
        return dict(status="prepared", frame_count=count, samples=len(specs),
                    conditions_sha256=digest(job / "input/conditioning.json"))
    uuids = req["gpu_uuids"]
    query(uuids)
    hashes = fetch_weights()
    with reserve(uuids):
        env = dict(os.environ, CUDA_VISIBLE_DEVICES=",".join(uuids))
        proc = subprocess.run(launch(job, req), cwd=ROOT / "upstream", env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if proc.returncode:
        code = (job / "runtime_error.txt")
        kind = code.read_text().strip() if code.is_file() else ""
        raise WorkerError(kind if re.fullmatch("[a-z_]{1,48}", kind) else "inference_failed")
    output = job / "output"
    files = {p.name: digest(p) for p in output.glob("*.png")}
    if set(files) != {f"frame_{i:04}.png" for i in range(count)}:
        raise WorkerError("incomplete_output")
    info = dict(model_id=REPO, checkpoints=hashes, gpu_uuids=uuids, num_gpus=len(uuids),
                size=data["size"], seed=req["seed"], prompt=req["prompt"],
                control_weights=req["control_weights"], elapsed_s=time.monotonic() - start,
                upstream_commit=UPSTREAM, spec_sha256=digest(job / "samples.json"))
    return dict(status="ok", frame_count=count, sha256=files, provenance=info)


def main():
    os.umask(0o077)
    args = argparse.ArgumentParser()
    args.add_argument("--job", required=True)
    args.add_argument("--prepare-only", action="store_true")
    opts = args.parse_args()
    if not re.fullmatch("jobs/[0-9a-f]{32}", opts.job):
        raise SystemExit("invalid job path")
    job = ROOT / opts.job
    if job.resolve() != job or not job.is_dir():
        raise SystemExit("invalid job directory")
    os.environ.update(CUDA_VISIBLE_DEVICES="", HF_ENDPOINT=MIRROR, HF_HUB_DISABLE_XET="1",
                      HF_HUB_CACHE=str(ROOT / "hub"), UV_CACHE_DIR=str(ROOT / ".uv-cache"),
                      PATH=str(ROOT / ".venv/bin") + ":/usr/local/cuda/bin:" + os.environ["PATH"])
    try:
        version = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT / "upstream", text=True)
        if version.strip() != UPSTREAM:
            raise WorkerError("unexpected_upstream_version")
        result = execute(job, opts.prepare_only)
    except WorkerError as exc:
        result = dict(status="error", code=exc.reason["code"], message="Job refused or unsuccessful")
    except Exception as exc:
        result = dict(status="error", code="worker_error", message=type(exc).__name__)
    result["schema"] = "argus_cosmos_result/1"
    write_json(job / ("preparation.json" if opts.prepare_only else "worker_result.json"), result)
    return int(result["status"] == "error")


if __name__ == "__main__":
    sys.exit(main())
