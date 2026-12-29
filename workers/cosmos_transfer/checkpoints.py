"""Pinned to the checkpoint registry of Cosmos-Transfer2.5 at UPSTREAM.

HEAD probes use the installed Hub client and its normal implicit credentials.
Do not emit signed locations, response bodies, exception text or command lines.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path

UPSTREAM = "2ff49d0717af02057ae79bc75c00fbff9da1b4e7"
MIRROR = "https://hf-mirror.com"
REPO = "nvidia/Cosmos-Transfer2.5-2B"
BRANCHES = {
    "general/edge/61f5694b-0ad5-4ecd-8ad7-c8545627d125_ema_bf16.pt": "b67b64abda3801a9aceddbff2bdb86126c06db74",
    "general/depth/626e6618-bfcd-4d9a-a077-1409e2ce353f_ema_bf16.pt": "dea7737ca29dd8d9086413c6dc5724b8250a0bb4",
    "general/blur/ba2f44f2-c726-4fe7-949f-597069d9b91c_ema_bf16.pt": "eb5325b77d358944da58a690157dd2b8071bbf85",
    "general/seg/5136ef49-6d8d-42e8-8abf-7dac722a304a_ema_bf16.pt": "23057a4167b89de89a4a397fdbf3887994d115eb",
}
VAE = ("nvidia/Cosmos-Predict2.5-2B", "tokenizer.pth", "f176dc95b4a70f53ce01c4b302851595e7322b00")
REASON = ("nvidia/Cosmos-Reason1-7B", "model.safetensors.index.json", "3210bec0495fdc7a8d3dbb8d58da5711eab4b423")
GUARD = ("nvidia/Cosmos-Guardrail1", "d6d4bfa899a71454a700907664f3e88f503950cf")
GUARD_ENCODERS = {
    "google/siglip-so400m-patch14-384": "9fdffc58afc957d1a03a25b10dba0329ab15c2a3",
    "Qwen/Qwen3Guard-Gen-0.6B": "fada3b2f655b89601929198343c94cd2f64d93cc",
}


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def probe(spec):
    from huggingface_hub import get_hf_file_metadata, hf_hub_url
    repo, filename, revision = spec
    record = dict(repo=repo, filename=filename, revision=revision)
    try:
        url = hf_hub_url(repo, filename, revision=revision, endpoint=MIRROR)
        info = get_hf_file_metadata(url, timeout=20)
        record.update(status=200, bytes=info.size, commit=info.commit_hash)
    except Exception as exc:
        record.update(status=getattr(getattr(exc, "response", None), "status_code", None),
                      error=type(exc).__name__)
    return record


def probe_all():
    with ThreadPoolExecutor(max_workers=3) as pool:
        return list(pool.map(probe, [(REPO, f, rev) for f, rev in BRANCHES.items()] + [VAE, REASON]))


if __name__ == "__main__":
    print(json.dumps(probe_all()))
