"""Run in the isolated CUDA environment only, one rank per admitted UUID."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

from PIL import Image

from checkpoints import BRANCHES, REASON, VAE, REPO


def arguments(job):
    from cosmos_transfer2.config import CONTROL_KEYS, DEFAULT_MODEL_KEY, InferenceArguments, SetupArguments
    config = SetupArguments(model=DEFAULT_MODEL_KEY.name, output_dir=job / "runs", offload_guardrail_models=True,
                            disable_guardrails=False, keep_going=False)
    samples = [InferenceArguments.model_validate(item)
               for item in json.loads((job / "samples.json").read_text())]
    for sample in samples:
        if list(sample.hint_keys) != CONTROL_KEYS or not all(sample.control_modalities[k] for k in CONTROL_KEYS):
            raise ValueError("precomputed inputs required for all four branches")
    return config, samples, CONTROL_KEYS


def bind_checkpoints():
    """Make upstream use the same pinned files that were hashed before admission."""
    from cosmos_transfer2._src.imaginaire.utils.checkpoint_db import CheckpointConfig
    from huggingface_hub import hf_hub_download, snapshot_download

    files = {Path(k).name.split("_")[0]: (REPO, k, rev) for k, rev in BRANCHES.items()}
    files["685afcaa-4de2-42fe-b7b9-69f7a2dee4d8"] = VAE
    for uid, (repo, file, rev) in files.items():
        entry = CheckpointConfig.from_uri(uid).hf
        if (entry.repository, entry.filename, entry.revision) != (repo, file, rev):
            raise ValueError("checkpoint registry mismatch")
        entry._path = hf_hub_download(repo, file, revision=rev, local_files_only=True)
    repo, _, rev = REASON
    for uid in ("cb3e3ffa-7b08-4c34-822d-61c7aa31a14f", "7219c6c7-f878-4137-bbdb-76842ea85e70"):
        entry = CheckpointConfig.from_uri(uid).hf
        if (entry.repository, entry.revision) != (repo, rev):
            raise ValueError("reason registry mismatch")
        entry._path = snapshot_download(repo, revision=rev, local_files_only=True)


def offload_text_encoder():
    """Place Reason on CPU between prompt encodes so it does not coexist with video activations."""
    import torch
    from cosmos_transfer2._src.predict2.text_encoders.text_encoder import TextEncoder
    init, encode = TextEncoder.__init__, TextEncoder.compute_text_embeddings_online

    def cpu_init(self, config, device="cuda"):
        init(self, config, device="cpu")
        self.device = device

    def encode_then_evict(self, *args, **kwargs):
        try:
            # The pinned upstream implementation moves self.model to self.device.
            return encode(self, *args, **kwargs)
        finally:
            self.model.cpu()
            torch.cuda.empty_cache()

    TextEncoder.__init__ = cpu_init
    TextEncoder.compute_text_embeddings_online = encode_then_evict


def png_writer(job, samples):
    """Capture final, guardrail-processed RGB tensors before lossy MP4/JPEG output."""
    by_name = {sample.name: index for index, sample in enumerate(samples)}
    dest = job / "output"

    def save(tensor, path, fps):
        name = Path(path).name
        if name not in by_name:  # upstream also writes previews of controls
            return
        index = by_name[name]
        if tensor.ndim != 4 or tensor.shape[0] != 3 or tensor.shape[1] != samples[index].max_frames:
            raise ValueError("misaligned Cosmos output")
        dest.mkdir(exist_ok=True)
        for i, frame in enumerate(tensor.permute(1, 2, 3, 0)):
            rgb = (frame.float() * 255).clamp(0, 255).round().byte().cpu().numpy()
            with (dest / f"frame_{index+i:04d}.png").open("xb") as stream:
                Image.fromarray(rgb).save(stream, format="PNG")

    return save


def run(job):
    os.environ["COSMOS_TRAINING"] = "0"
    import torch
    from cosmos_oss.init import cleanup_environment, init_environment, init_output_dir
    from cosmos_transfer2._src.imaginaire.flags import SMOKE

    req = json.loads((job / "request.json").read_text())
    rank = int(os.environ.get("LOCAL_RANK", 0))
    if (SMOKE or torch.cuda.device_count() != req["num_gpus"]
            or os.environ["CUDA_VISIBLE_DEVICES"].split(",") != req["gpu_uuids"]):
        raise RuntimeError("wrong inference configuration")
    torch.cuda.set_device(rank)
    init_environment()
    try:
        config, samples, keys = arguments(job)
        init_output_dir(config.output_dir, profile=False)
        import cosmos_transfer2.inference as upstream

        bind_checkpoints()
        offload_text_encoder()
        upstream.save_img_or_video = png_writer(job, samples)
        engine = upstream.Control2WorldInference(config, batch_hint_keys=keys)
        engine.generate(samples, output_dir=config.output_dir)
    finally:
        cleanup_environment()


if __name__ == "__main__":
    job = Path(sys.argv[1])
    try:
        run(job)
    except Exception as exc:
        if int(os.environ.get("LOCAL_RANK", 0)) == 0:
            (job / "runtime_error.txt").write_text(type(exc).__name__.lower())
        sys.exit(1)
