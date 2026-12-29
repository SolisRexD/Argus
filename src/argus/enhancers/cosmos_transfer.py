"""Cosmos Transfer 2.5 backend. Only the remote process loads the video model."""
from __future__ import annotations

import math
from pathlib import Path
import re
import tempfile
from typing import Literal

from PIL import Image, ImageChops
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..utils import fingerprint, sha256_file
from .backends import EnhancedFrame
from .gpu_guard import GPU_UUIDS, WorkerError, select_gpus
from .remote_worker import WORKDIR, dispatch

MODEL = "nvidia/Cosmos-Transfer2.5-2B"
WEIGHTS = {"visual": .50, "depth": .70, "edge": .92, "seg": .55}
PRESETS = {
    "daylight_natural": (
        "Photorealistic outdoor camera footage, natural daylight, soft diffuse shadows, "
        "realistic leafy vegetation and subtle stone sidewalk texture."
    ),
    "overcast_wet": (
        "Photorealistic outdoor camera footage, soft overcast daylight after rain, "
        "damp pavement, subtle wet reflections and richly detailed foliage."
    ),
}
PRESERVE = (" Preserve viewpoint, motion, layout, buildings, parked vehicles, lane markings and "
            "object silhouettes exactly. No new vehicles, pedestrians, signs or other objects.")


class CosmosOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    ssh_host: str = Field(default="lab-09-dyy", pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    remote_workdir: str = Field(default=WORKDIR, pattern=r"^/root/argus-m12c(/[A-Za-z0-9_-]+)*$")
    allowed_gpu_uuids: list[str] = Field(default_factory=lambda: list(GPU_UUIDS))
    probe_gpu_uuids: list[str] = Field(default_factory=list)
    composite_mode: Literal["none", "lock_blend"] = "none"
    guardrail_mode: Literal["full", "synthetic_qwen_only"] = "full"
    guidance: int = Field(default=3, ge=0, le=7)
    num_steps: int = Field(default=35, ge=1, le=100)
    guided_steps: int = Field(default=0, ge=0, le=99)
    visual_blur: Literal["none", "very_low", "low", "medium"] = "none"
    num_gpus: int = 1
    preset: Literal["daylight_natural", "overcast_wet"] = "daylight_natural"
    width: int = 1280
    height: int = 720
    max_retries: int = Field(default=0, ge=0, le=3)
    world_dir: str | None = None

    def model_post_init(self, context):
        if self.visual_blur != "none" and not self.guided_steps:
            raise ValueError("native visual preprocessing requires a guided lock")
        if self.guided_steps >= self.num_steps:
            raise ValueError("leave at least one unguided denoising step")
        selected = select_gpus(self.allowed_gpu_uuids, self.num_gpus)
        if not set(self.probe_gpu_uuids) <= set(selected):
            raise ValueError("probe requires an explicitly selected device")
        if (self.width, self.height) not in ((1280, 720), (832, 480)):
            raise ValueError("unsupported inference size")
        if self.max_retries and not self.world_dir:
            raise ValueError("max_retries requires world_dir for independent conservation QA")


def _weights(controls, attempt):
    if set(controls) - WEIGHTS.keys() or any(
            type(x) not in (float, int) or not math.isfinite(x) or not 0 <= x <= 1
            for x in controls.values()):
        raise ValueError("Cosmos requires visual, depth, edge and seg weights in [0,1]")
    # Move the clip towards its source with each independent rejection.
    return {k: round(1 - (1 - round(v, 6)) * .6**attempt, 6) for k, v in (WEIGHTS | controls).items()}


def _request(cfg, seed, controls, attempt):
    return dict(schema="argus_cosmos/1", seed=seed, preset=cfg.preset, attempt=attempt,
                prompt=PRESETS[cfg.preset] + PRESERVE, num_gpus=cfg.num_gpus,
                gpu_uuids=select_gpus(cfg.allowed_gpu_uuids, cfg.num_gpus),
                probe_gpu_uuids=cfg.probe_gpu_uuids, composite_mode=cfg.composite_mode,
                guidance=cfg.guidance, num_steps=cfg.num_steps, guardrail_mode=cfg.guardrail_mode,
                control_weights=_weights(controls, attempt),
                **({"visual_blur": cfg.visual_blur} if cfg.visual_blur != "none" else {}),
                **({"guided_steps": cfg.guided_steps} if cfg.guided_steps else {}))


class _Inference(BaseModel):
    """Retain only RFC fields, never worker environment, raw output or log lines."""
    model_config = ConfigDict(strict=True, allow_inf_nan=False, hide_input_in_errors=True)
    model_id: str
    checkpoints: dict[str, str] = Field(min_length=1)
    gpu_uuids: list[str]
    num_gpus: int
    size: list[int]
    seed: int
    prompt: str
    control_weights: dict[str, float]
    elapsed_s: float = Field(gt=0)
    upstream_commit: str | None = None
    spec_sha256: str | None = None
    peak_mib: dict[str, dict[str, float]] | None = None
    inference_s: float | None = None
    guidance: int | None = None
    num_steps: int | None = None
    guided_steps: int = 0
    visual_blur: str = "none"
    guardrails: dict


def _validated_execution(payload, request, size):
    try:
        info = _Inference.model_validate(payload).model_dump()
    except ValidationError:
        raise WorkerError("invalid_inference_provenance") from None
    if (info["model_id"] != MODEL or info["size"] != list(size)
            or info["guardrails"].get("mode") != request["guardrail_mode"]
            or info["guardrails"].get("qwen3guard") is not True
            or info["guided_steps"] != request.get("guided_steps", 0)
            or info["visual_blur"] != request.get("visual_blur", "none")
            or any(info[k] != request[k] for k in ("guidance", "num_steps"))
            or any(info[k] != request[k] for k in ("gpu_uuids", "num_gpus", "seed", "prompt", "control_weights"))
            or any(not re.fullmatch(r"[a-zA-Z0-9_./@-]+", name) or not re.fullmatch("[0-9a-f]{64}", digest)
                   for name, digest in info["checkpoints"].items())):
        raise WorkerError("inference_provenance_mismatch")
    return info


def verify_execution(manifest):
    cfg = CosmosOptions.model_validate(manifest.options)
    history = manifest.attempts
    if (not history or len(history) > cfg.max_retries + 1 or manifest.model_id != MODEL
            or manifest.model_version != CosmosTransfer.model_version
            or manifest.control_weights != history[-1]["control_weights"]
            or any(f.retries != len(history)-1 for f in manifest.frames)):
        raise WorkerError("invalid_attempt_history")
    for i, record in enumerate(history):
        request = _request(cfg, manifest.seed, history[0]["control_weights"], i)
        _validated_execution(record, request, [cfg.width, cfg.height])
        if (record["attempt"] != i or record["preset"] != cfg.preset
                or record["composite_mode"] != cfg.composite_mode
                or record["request_sha256"] != fingerprint(request)
                or record["conditioning_sha256"] != history[0]["conditioning_sha256"]
                or (i < len(history)-1 and record["audit"]["passed"] is not False)):
            raise WorkerError("invalid_attempt_history")


def _native_inputs(frames, directory):
    """Keep full-resolution data on the client only, without buffering the whole take."""
    from .conditioning import native_lock

    for frame in frames:
        frame.rgb.save(directory / f"source_{frame.index}.png")
        native_lock(frame).save(directory / f"lock_{frame.index}.png")
        yield frame


class CosmosTransfer:
    """One instance per publication. Attempts always cover the complete ordered take."""
    model_id = MODEL
    model_version = "2.5-2B"

    def __init__(self):
        self.attempt = 0
        self.execution = None

    def enhance(self, frames, *, seed, control_weights, options):
        from .conditioning import pack_conditions, restore_rgb

        cfg = CosmosOptions.model_validate(options)
        request = _request(cfg, seed, control_weights, self.attempt)
        with tempfile.TemporaryDirectory(prefix="argus-cosmos-") as tmp:
            directory = Path(tmp)
            inputs = directory / "input"
            blend = cfg.composite_mode == "lock_blend"
            packed = pack_conditions(_native_inputs(frames, directory) if blend else frames, inputs,
                                     width=cfg.width, height=cfg.height)
            receipt = dispatch(directory, request, ssh_host=cfg.ssh_host, remote_workdir=cfg.remote_workdir)
            info = _validated_execution(receipt.pop("provenance"), request, packed["size"])
            self.execution = dict(
                attempt=self.attempt, preset=cfg.preset, **info, **receipt,
                conditioning_sha256=sha256_file(inputs / "conditioning.json"),
                source_size=packed["source_size"], resampling=packed["resampling"],
                depth_range=packed["depth_range"], lock_policy=packed["lock_policy"],
                composite_mode=cfg.composite_mode,
                composite="source * lock/255 + restored * (1 - lock/255)" if blend else "restored",
            )
            for i in range(packed["frame_count"]):
                filename = f"frame_{i:04d}.png"
                with Image.open(directory / "output" / filename) as image:
                    if (image.format != "PNG" or image.mode != "RGB" or image.n_frames != 1
                            or list(image.size) != packed["size"]):
                        raise WorkerError("invalid_worker_rgb", frame=i)
                    with Image.open(inputs / "visual" / filename) as visual:
                        if not ImageChops.difference(image, visual).getbbox():
                            raise WorkerError("worker_returned_input", frame=i)
                    restored = restore_rgb(image, packed["source_size"])
                if not blend:
                    yield EnhancedFrame(i, restored, retries=self.attempt)
                    continue
                with Image.open(directory / f"source_{i}.png") as original, \
                        Image.open(directory / f"lock_{i}.png") as lock:
                    rgb = Image.composite(original, restored, lock)
                    if not ImageChops.difference(rgb, original).getbbox():
                        raise WorkerError("unchanged_composite", frame=i)
                yield EnhancedFrame(i, rgb, retries=self.attempt)
