"""Pinned RGB-only neural judges. No torch import on the ordinary CLI or in CPU tests."""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
from PIL import Image

from ..utils import sha256_file

SEGMENTER = {
    "id": "nvidia/segformer-b2-finetuned-cityscapes-1024-1024",
    "revision": "d633b2072669ca68d8f8e309de9b52bfdbf6bf72",
    "sha256": {
        "config.json": "3bafe3a84c87270732bb383f6ef33801d1cd441907da8cedc2c8a4986276945d",
        "pytorch_model.bin": "584d72ace8c17c5683c198e1a4c3eda2e1026bafc02711ac5e5a4dc097bd05fe",
    },
}
DEPTH = {
    "id": "depth-anything/Depth-Anything-V2-Small-hf",
    "revision": "5426e4f0f36572d16453bbda7a8389317b1bef99",
    "sha256": {
        "config.json": "c56698d3643dde1f83ea2212759e6b31a22b8f827246a36dd007ee8a22b3ff75",
        "model.safetensors": "3152477ce0d8d6978d76b995120de97cb5b928701fd0f817769f59e249a16b70",
    },
}


def _snapshot(spec):
    from huggingface_hub import hf_hub_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    for name, expected in spec["sha256"].items():
        kw = dict(repo_id=spec["id"], revision=spec["revision"], filename=name)
        try:
            p = Path(hf_hub_download(**kw, local_files_only=True))
        except LocalEntryNotFoundError:
            if os.getenv("HF_HUB_OFFLINE", "").upper() in {"1", "TRUE", "ON", "YES"}:
                raise
            p = Path(hf_hub_download(**kw, endpoint=os.getenv("HF_ENDPOINT")))
        if sha256_file(p) != expected:
            raise ValueError(f"judge checksum mismatch: {name} in {spec['id']}")
    return p.parent


class FrozenJudges:
    """One evaluator-owned pair for both source and candidate. Never executes repo code."""

    def __init__(self, device=None):
        import torch
        import transformers
        from transformers import DepthAnythingForDepthEstimation, SegformerForSemanticSegmentation

        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.info = dict(segmenter=SEGMENTER, depth=DEPTH, torch=str(torch.__version__),
                         transformers=transformers.__version__, cuda=torch.version.cuda,
                         device=torch.cuda.get_device_name() if self.device == "cuda" else self.device,
                         preprocessing="fp32 ImageNet RGB, short side 864/518, round to 32/14, "
                                       "PIL bilinear/bicubic, bilinear output align_corners=False")
        for attr, cls, spec in (("seg", SegformerForSemanticSegmentation, SEGMENTER),
                                ("depth", DepthAnythingForDepthEstimation, DEPTH)):
            model, info = cls.from_pretrained(
                str(_snapshot(spec)), local_files_only=True, output_loading_info=True,
                use_safetensors=spec is DEPTH, weights_only=True,
            )
            if any(info.get(k) for k in ("missing_keys", "mismatched_keys", "error_msgs")):
                raise ValueError(f"incomplete frozen judge: {info}")
            setattr(self, attr, model.eval().requires_grad_(False).to(self.device))

    def predict(self, rgb):
        import torch
        from torch.nn.functional import interpolate

        image = Image.fromarray(rgb)
        h, w = rgb.shape[:2]

        def tensor(short, stride, method):
            size = tuple(max(1, round(n * short / min(h, w) / stride)) * stride for n in (w, h))
            a = np.asarray(image.resize(size, method), np.float32) / 255.
            a -= np.array([.485, .456, .406], np.float32)
            a /= np.array([.229, .224, .225], np.float32)
            return torch.from_numpy(a.transpose(2, 0, 1).copy())[None].to(self.device)

        def restore(t):
            return interpolate(t, size=(h, w), mode="bilinear", align_corners=False)[0]

        with torch.inference_mode():
            logits = self.seg(pixel_values=tensor(864, 32, Image.Resampling.BILINEAR)).logits
            confidence, ids = restore(logits).softmax(0).max(0)
            relative = self.depth(pixel_values=tensor(518, 14, Image.Resampling.BICUBIC)).predicted_depth
            return (ids.byte().cpu().numpy(), confidence.cpu().numpy(),
                    restore(relative[:, None])[0].cpu().numpy())
