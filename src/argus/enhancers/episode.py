"""Publish and independently verify RGB-only episode derivatives."""
from __future__ import annotations

from copy import deepcopy
import io
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import tempfile
import time
from typing import Literal

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

from ..utils import canonical_json, sha256_file
from .backends import EnhanceFrame, get_backend


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class _FrameRecord(_Record):
    frame_idx: int
    rgb_cg: str
    rgb_cg_sha256: str
    rgb_sha256: str
    control_sha256: dict[str, str]
    elapsed_ms: float = Field(ge=0)
    retries: int = Field(ge=0)
    redraw_retried: bool


class _Provenance(_Record):
    schema_version: Literal["argus_enhancement/1.0"]
    backend: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    model_version: str = Field(min_length=1)
    seed: int
    options: dict
    control_weights: dict[str, float]
    source_frames_sha256: str
    frames_sha256: str
    metadata_sha256: dict[str, str]
    frames: list[_FrameRecord]
    attempts: list[dict] | None = None


_PROVENANCE = "enhance_provenance.json"
_SIDECARS = ("episode_meta.json", "poses.json", "poses.jsonl", "poses.npy")


def _local(root: Path, rel: str) -> Path:
    """Reject aliases outside the episode, including Windows drives and junctions."""
    path = PureWindowsPath(rel)
    if (not path.parts or path.anchor or ".." in path.parts
            or any(":" in part or part.endswith((" ", ".")) for part in path.parts)):
        raise ValueError(f"invalid episode path {rel!r}")
    file = root.joinpath(*path.parts)
    if file.resolve() != file:
        raise ValueError(f"linked episode path {rel!r}")
    return file


def _cg_path(rel: str) -> str:
    path = Path(*PureWindowsPath(rel).parts)
    if path.parts[0].lower() == "rgb":
        path = path.relative_to(path.parts[0])
    return (Path("rgb_cg") / path).as_posix()


def _records(root: Path) -> list[dict]:
    return [json.loads(row) for row in _local(root, "frames.jsonl").read_text("utf8").splitlines()
            if row.strip()]


def _source(root: Path):
    meta = json.loads(_local(root, "meta.json").read_text("utf8"))
    frames = _records(root)
    if not frames or not isinstance(meta, dict) or meta.get("frame_count") != len(frames):
        raise ValueError("empty or incomplete source episode")
    metadata = ["meta.json"] + [s for s in _SIDECARS if _local(root, s).exists()]
    if "episode_meta.json" in metadata and json.loads((root / "episode_meta.json").read_text("utf8")) != meta:
        raise ValueError("inconsistent source metadata")
    for i, f in enumerate(frames):
        if (not isinstance(f, dict) or f.get("frame_idx") != i or not isinstance(f.get("files"), dict)
                or "rgb" not in f["files"] or not all(isinstance(p, str) for p in f["files"].values())):
            raise ValueError(f"missing or disordered source RGB at frame {i}")
        if set(meta.get("streams", ())) - _streams(f, metadata):
            raise ValueError(f"missing declared source stream at frame {i}")
    return meta, frames, metadata


def _streams(frame: dict, metadata: list[str]) -> set[str]:
    streams = set(frame["files"])
    if ("t" in frame and "r_quat" in frame) or any(p.startswith("poses.") for p in metadata):
        streams.add("poses")
    return streams


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)


def _inputs(root, stage, meta, records):
    for i, frame in enumerate(records):
        controls = {}
        for name, rel in frame["files"].items():
            data = _local(root, rel).read_bytes()
            if name == "rgb":
                _write(_local(stage, _cg_path(rel)), data)
                with Image.open(io.BytesIO(data)) as image:
                    rgb = image.convert("RGB")
            else:
                _write(_local(stage, rel), data)
                controls[name] = data
        # A model can hold a sequence window or mutate these objects without
        # exposing the authoritative manifest or any writable source path.
        yield EnhanceFrame(i, rgb, controls, deepcopy(frame), deepcopy(meta))


def _required_streams(backend, weights):
    if backend == "cosmos_transfer":
        return {"rgb", "depth", "semantic", "edge"}
    return set(weights)


def _publish(root, stage, backend, seed, control_weights, options, history):
    model = get_backend(backend)
    meta, records, metadata = _source(root)
    for rel in metadata:
        _write(stage / rel, (root / rel).read_bytes())
    provenance = _Provenance(
        schema_version="argus_enhancement/1.0", backend=backend,
        model_id=model.model_id, model_version=model.model_version, seed=seed,
        options=options, control_weights=control_weights, frames=[],
        source_frames_sha256=sha256_file(root / "frames.jsonl"), frames_sha256="",
        metadata_sha256={rel: sha256_file(stage / rel) for rel in metadata},
    )
    required = _required_streams(backend, control_weights)
    if any(required - _streams(f, metadata) for f in records):
        raise ValueError("control weight references a missing stream")
    if backend == "cosmos_transfer":
        model.attempt = len(history)
    start = time.perf_counter()
    results = model.enhance(_inputs(root, stage, meta, records), seed=seed,
                            control_weights=dict(control_weights), options=deepcopy(options))
    for i, result in enumerate(results):
        elapsed = (time.perf_counter() - start) * 1000
        if i >= len(records) or result.index != i:
            raise ValueError(f"backend output out of order at frame {i}")
        frame = records[i]
        rel = frame["files"]["rgb"]
        original = _local(stage, _cg_path(rel))
        output = _local(stage, rel)
        with Image.open(original) as cg:
            if result.rgb.mode != "RGB" or result.rgb.size != cg.size:
                raise ValueError(f"backend changed RGB mode or resolution at frame {i}")
        if backend == "identity":
            _write(output, original.read_bytes())
        else:
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open("xb") as stream:
                result.rgb.save(stream, format=Image.registered_extensions()[output.suffix.lower()])
        digest = sha256_file(output)
        if "sha256" in frame:
            frame["sha256"]["rgb"] = digest
        provenance.frames.append(_FrameRecord(
            frame_idx=i, rgb_cg=_cg_path(rel), rgb_cg_sha256=sha256_file(original),
            rgb_sha256=digest, elapsed_ms=elapsed, retries=result.retries,
            redraw_retried=result.retries > 0,
            control_sha256={k: sha256_file(_local(stage, path))
                            for k, path in frame["files"].items() if k != "rgb"},
        ))
        start = time.perf_counter()
    if len(provenance.frames) != len(records):
        raise ValueError("backend omitted output frames")
    if backend == "cosmos_transfer":
        provenance.attempts = [*history, model.execution]
        provenance.control_weights = model.execution["control_weights"]
    _write(stage / "frames.jsonl", "".join(canonical_json(f) + "\n" for f in records).encode())
    provenance.frames_sha256 = sha256_file(stage / "frames.jsonl")
    _write(stage / _PROVENANCE, provenance.model_dump_json(indent=2, exclude_none=True).encode())
    return provenance


def enhance_episode(source: Path | str, out: Path | str, backend: str = "identity", seed: int = 0,
                    *, control_weights: dict[str, float] | None = None, options: dict | None = None) -> Path:
    """Stage beside the destination, verify, then atomically publish a new directory."""
    root = Path(source).resolve(strict=True)
    dest = Path(out).resolve()
    if dest.is_relative_to(root) or root.is_relative_to(dest):
        raise ValueError("source and output directories must be disjoint")
    if os.path.lexists(out):
        raise FileExistsError(f"output already exists: {dest}")
    options = {} if options is None else options
    control_weights = {} if control_weights is None else control_weights
    audit = None
    history = []
    if backend == "cosmos_transfer":
        from .cosmos_transfer import CosmosOptions
        cfg = CosmosOptions.model_validate(options)
        options = cfg.model_dump()
        if cfg.max_retries:
            from ..qa.sim2real import EpisodeAudit
            audit = EpisodeAudit(cfg.world_dir, root)

    dest.parent.mkdir(parents=True, exist_ok=True)
    while True:
        stage = Path(tempfile.mkdtemp(prefix=f".{dest.name}.", dir=dest.parent))
        try:
            manifest = _publish(root, stage, backend, seed, control_weights, options, history)
            errors = verify_enhancement(root, stage)
            if errors:
                raise ValueError("; ".join(errors))
            if audit is not None:
                # Only the independent judge can request a redraw. A malformed
                # result or infrastructure failure aborts without retrying.
                report = audit.run(stage)
                current = manifest.attempts[-1]
                current["audit"] = dict(passed=report["passed"], failures=report["failures"])
                if not report["passed"]:
                    history.append(current)
                    if len(history) > cfg.max_retries:
                        from .gpu_guard import WorkerError
                        raise WorkerError("conservation_rejected", attempts=history)
                    continue
                (stage / _PROVENANCE).write_text(manifest.model_dump_json(indent=2), "utf-8")
            stage.rename(dest)
            return dest
        finally:
            if stage.exists():
                shutil.rmtree(stage)


def _verify(root: Path, dst: Path) -> list[str]:
    if dst.is_relative_to(root) or root.is_relative_to(dst):
        raise ValueError("source and candidate directories must be disjoint")
    _, source, metadata = _source(root)
    frames = _records(dst)
    manifest = _Provenance.model_validate_json(_local(dst, _PROVENANCE).read_bytes())
    if len(source) != len(frames) or len(source) != len(manifest.frames):
        return ["frame count differs from source"]
    issues = []
    if manifest.backend == "cosmos_transfer":
        from .cosmos_transfer import verify_execution
        verify_execution(manifest)
    elif manifest.attempts is not None:
        issues.append("unexpected remote attempt history")
    if (manifest.source_frames_sha256 != sha256_file(root / "frames.jsonl")
            or manifest.frames_sha256 != sha256_file(dst / "frames.jsonl")):
        issues.append("frame manifest hash mismatch")
    hashes = {s: sha256_file(root / s) for s in metadata}
    if (hashes != manifest.metadata_sha256
            or any(sha256_file(_local(dst, s)) != digest for s, digest in hashes.items())
            or any(_local(dst, s).exists() for s in _SIDECARS if s not in metadata)):
        issues.append("metadata or pose sidecar differs from source")
    for i, (ref, frame, record) in enumerate(zip(source, frames, manifest.frames)):
        # All paths, ordering and labels come from the caller's trusted source.
        if _required_streams(manifest.backend, manifest.control_weights) - _streams(ref, metadata):
            issues.append(f"frame {i}: nonexistent control stream")
        rel = ref["files"]["rgb"]
        rgb = _local(dst, rel)
        original = _local(root, rel)
        cg = _local(dst, _cg_path(rel))
        raw_digest, digest = sha256_file(original), sha256_file(rgb)
        if (record.frame_idx != i or record.rgb_cg != _cg_path(rel)
                or not raw_digest == sha256_file(cg) == record.rgb_cg_sha256
                or record.rgb_sha256 != digest or record.redraw_retried != (record.retries > 0)
                or manifest.backend == "identity" and digest != raw_digest):
            issues.append(f"frame {i}: RGB provenance mismatch")
        with Image.open(original) as a, Image.open(rgb) as b:
            a.load()
            b.load()
            if a.size != b.size or (b.mode != "RGB" and not (digest == raw_digest and "R" in a.getbands())):
                issues.append(f"frame {i}: invalid RGB dimensions or channels")
        controls = {k: sha256_file(_local(root, path)) for k, path in ref["files"].items() if k != "rgb"}
        if (controls != record.control_sha256 or any(
                sha256_file(_local(dst, ref["files"][k])) != value for k, value in controls.items())):
            issues.append(f"frame {i}: ground truth differs from source")
        if "sha256" in ref:
            if ref["sha256"] != {**controls, "rgb": raw_digest}:
                issues.append(f"frame {i}: stale source hashes")
            ref["sha256"]["rgb"] = digest
        if canonical_json(ref) != canonical_json(frame):
            issues.append(f"frame {i}: pose, timing, stream or digest changed")
    return issues


def verify_enhancement(source: Path | str, candidate: Path | str) -> list[str]:
    """Return integrity errors, independent of visual quality or any model's claims."""
    try:
        return _verify(Path(source).resolve(strict=True), Path(candidate).resolve(strict=True))
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, SyntaxError,
            Image.DecompressionBombError) as exc:
        return [f"invalid enhancement: {exc}"]
