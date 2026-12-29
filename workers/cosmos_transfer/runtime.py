"""Run in the isolated CUDA environment only, one rank per admitted UUID."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

from PIL import Image

from checkpoints import BRANCHES, REASON, VAE, REPO, GUARD


def arguments(job, *, full=True):
    from cosmos_transfer2.config import CONTROL_KEYS, DEFAULT_MODEL_KEY, InferenceArguments, SetupArguments
    config = SetupArguments(model=DEFAULT_MODEL_KEY.name, output_dir=job / "runs", offload_guardrail_models=True,
                            disable_guardrails=not full, keep_going=False)
    samples = [InferenceArguments.model_validate(item)
               for item in json.loads((job / "samples.json").read_text())]
    for sample in samples:
        inputs = sample.control_modalities
        if (list(sample.hint_keys) != CONTROL_KEYS
                or not all(inputs[k] for k in ("edge", "depth", "seg"))
                or not (inputs["vis"] or (sample.guided_generation_mask and sample.video_path))):
            raise ValueError("missing geometry or visual input")
    return config, samples, CONTROL_KEYS


def bind_checkpoints(full):
    """Make upstream use the same pinned files that were hashed before admission."""
    from cosmos_transfer2._src.imaginaire.utils.checkpoint_db import CheckpointConfig
    from cosmos_transfer2._src.imaginaire.auxiliary.guardrail.common.core import GUARDRAIL1_CHECKPOINT
    from huggingface_hub import hf_hub_download, snapshot_download

    if (GUARDRAIL1_CHECKPOINT.repository, GUARDRAIL1_CHECKPOINT.revision) != GUARD:
        raise ValueError("guardrail registry mismatch")
    if full:
        GUARDRAIL1_CHECKPOINT._path = snapshot_download(GUARD[0], revision=GUARD[1], local_files_only=True)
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


def screen_prompts(samples):
    """The approved synthetic jobs still check positive and negative text on CPU."""
    from cosmos_transfer2._src.imaginaire.auxiliary.guardrail.qwen3guard.qwen3guard import Qwen3Guard
    guard = Qwen3Guard(offload_model_to_cpu=True)
    for prompt in sorted({text for s in samples for text in (s.prompt, s.negative_prompt) if text}):
        safe, _ = guard.extract_label_and_categories(prompt)
        if not safe:
            raise ValueError("prompt rejected")


def offload_text_encoder():
    """Place Reason on CPU between prompt encodes so it does not coexist with video activations."""
    import torch
    from cosmos_transfer2._src.predict2.text_encoders.text_encoder import TextEncoder
    init, encode = TextEncoder.__init__, TextEncoder.compute_text_embeddings_online

    def cpu_init(self, config, device="cuda"):
        init(self, config, device="cpu")
        self.device = device
        self._prompt_cache = {}

    def encode_then_evict(self, *args, **kwargs):
        data = args[0] if args else {}
        key = tuple(data.get("ai_caption", ())) if data.get("images") is None else ()
        if key in self._prompt_cache:
            return self._prompt_cache[key]
        try:
            # The pinned upstream implementation moves self.model to self.device.
            embeddings = encode(self, *args, **kwargs)
            if key:
                self._prompt_cache[key] = embeddings
            return embeddings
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
    # Keep the upstream default. Its inference config imports LazyConfig
    # through the trainer module, even though no training step is run.
    os.environ.pop("COSMOS_TRAINING", None)
    import torch
    from cosmos_oss.init import cleanup_environment, init_environment, init_output_dir
    from cosmos_transfer2._src.imaginaire.flags import SMOKE

    req = json.loads((job / "request.json").read_text())
    rank = int(os.environ.get("LOCAL_RANK", 0))
    if (SMOKE or torch.cuda.device_count() != req["num_gpus"]
            or os.environ["CUDA_VISIBLE_DEVICES"].split(",") != req["gpu_uuids"]):
        raise RuntimeError("wrong inference configuration")
    torch.cuda.set_device(rank)
    if str(torch.cuda.get_device_properties(rank).uuid) != req["gpu_uuids"][rank][4:]:
        raise RuntimeError("physical GPU mismatch")
    init_environment()
    try:
        full = req["guardrail_mode"] == "full"
        config, samples, keys = arguments(job, full=full)
        init_output_dir(config.output_dir, profile=False)
        import cosmos_transfer2.inference as upstream

        bind_checkpoints(full)
        if not full:
            screen_prompts(samples)
            (job / f"screened_{rank}").touch()
        offload_text_encoder()
        upstream.save_img_or_video = png_writer(job, samples)
        # The multi-control preset expects 93 pixels in time (24 causal
        # latents). Override its experiment before config.freeze() so the
        # upstream tokenizer checks our true chunk length, including stills.
        preset = upstream.EXPERIMENTS["multibranch_720p_t24_spaced_layer4_cr1pt1_rectified_flow_inference"]
        chunk = samples[0].num_video_frames_per_chunk
        state_t = 1 + (chunk - 1) // 4
        preset.command_args.append(f"model.config.state_t={state_t}")
        engine = upstream.Control2WorldInference(config, batch_hint_keys=keys)
        if engine.inference_pipeline.model.tokenizer.get_pixel_num_frames(state_t) != chunk:
            raise ValueError("temporal resolution mismatch")
        engine.generate(samples, output_dir=config.output_dir)
    finally:
        peak = dict(allocated=torch.cuda.max_memory_allocated(rank) / 2**20,
                    reserved=torch.cuda.max_memory_reserved(rank) / 2**20)
        (job / f"peak_{rank}.json").write_text(json.dumps(peak))
        cleanup_environment()


if __name__ == "__main__":
    job = Path(sys.argv[1])
    try:
        run(job)
    except Exception as exc:
        import traceback
        # No URLs or exception bodies from Hub, just locations for offline diagnosis.
        where = [(Path(f.filename).name, f.lineno, f.name) for f in traceback.extract_tb(exc.__traceback__)]
        (job / ("failure_" + os.environ.get("LOCAL_RANK", "0") + ".json")).write_text(
            json.dumps(dict(kind=type(exc).__name__, stack=where)))
        if int(os.environ.get("LOCAL_RANK", 0)) == 0:
            (job / "runtime_error.txt").write_text(type(exc).__name__.lower())
        sys.exit(1)
