"""CPU-only check of the installed upstream parser, codecs and checkpoint registry."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

os.environ.update(CUDA_VISIBLE_DEVICES="", HF_HUB_OFFLINE="1")
import numpy as np
from PIL import Image
import torch

from checkpoints import BRANCHES, VAE, REASON, UPSTREAM, REPO
from worker import ROOT, STREAMS, validate
from runtime import arguments


def check_job(job):
    from cosmos_transfer2._src.transfer2.inference.utils import read_and_resize_input

    request, data = validate(job)
    config, samples, keys = arguments(job)
    assert config.enable_guardrails and config.offload_guardrail_models
    n = data["frame_count"]
    w, h = data["size"]
    assert len(samples) == (1 if data["temporal"] else n)
    errors = dict.fromkeys(STREAMS, 0)
    for i, sample in enumerate(samples):
        for name in STREAMS:
            paths = sample.control_modalities
            path = dict(visual=str(sample.video_path), lock=paths["vis_mask"]).get(name, paths.get(name))
            if name == "visual":
                assert paths["vis"] == path
            video, fps, _, original = read_and_resize_input(path, resolution=sample.resolution)
            assert tuple(original) == (h, w) and tuple(video.shape) == (3, sample.max_frames, h, w)
            if data["temporal"]:
                assert fps == data["fps"]
            for j, decoded in enumerate(video.permute(1, 2, 3, 0).numpy()):
                with Image.open(job / "input" / name / f"frame_{i+j:04}.png") as image:
                    errors[name] += int(np.count_nonzero(decoded != np.asarray(image.convert("RGB"))))
    assert not any(errors.values()), errors
    return dict(job=job.name, decoded_frames=n, mismatched_channels=errors, size=[w, h],
                samples=len(samples), branches=keys, preset=request["preset"],
                raw_rgb_emitted=(job / "output").exists())


def main():
    from cosmos_transfer2.config import CheckpointConfig
    from flash_attn import flash_attn_varlen_func

    assert not torch.cuda.is_available() and not torch.cuda.is_initialized()
    arch = torch._C._cuda_getArchFlags().split()
    assert "sm_120" in arch
    assert subprocess.check_output(["git", "-C", ROOT / "upstream", "rev-parse", "HEAD"],
                                   text=True).strip() == UPSTREAM
    for name, rev in BRANCHES.items():
        item = CheckpointConfig.from_uri(Path(name).name.split("_")[0]).hf
        assert (item.repository, item.filename, item.revision) == (REPO, name, rev)
    vae = CheckpointConfig.from_uri("685afcaa-4de2-42fe-b7b9-69f7a2dee4d8").hf
    assert (vae.repository, vae.filename, vae.revision) == VAE
    reason = CheckpointConfig.from_uri("cb3e3ffa-7b08-4c34-822d-61c7aa31a14f").hf
    assert (reason.repository, reason.revision) == (REASON[0], REASON[2])
    assert callable(flash_attn_varlen_func)
    jobs = [check_job(ROOT / path) for path in sys.argv[1:]]
    assert not torch.cuda.is_initialized()
    print(json.dumps(dict(upstream=UPSTREAM, python=sys.version.split()[0], torch=torch.__version__,
                          cuda_build=torch.version.cuda, arch=arch, cuda_initialized=False,
                          flash_attn_extension_import=True, model_import="requires_visible_gpu",
                          jobs=jobs)))


if __name__ == "__main__":
    main()
