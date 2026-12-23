"""WorldSpec package IO: atomic writes, per-file SHA-256 manifest, content hash."""
from __future__ import annotations

import io as _io
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .. import __version__
from ..utils import atomic_write, canonical_json, fingerprint, sha256_file
from .core import WorldSpec


def content_hash(world: WorldSpec) -> str:
    return fingerprint(world.model_dump(mode="json", by_alias=True))


def save_world(world: WorldSpec, world_dir, attachments: dict[str, np.ndarray | str | bytes] | None = None,
               provenance: dict | None = None) -> Path:
    world_dir = Path(world_dir)
    (world_dir / "attachments").mkdir(parents=True, exist_ok=True)
    for name, payload in (attachments or {}).items():
        if isinstance(payload, (str, bytes)):
            atomic_write(world_dir / name, payload)
        else:
            buf = _io.BytesIO()
            np.save(buf, np.asarray(payload, dtype=np.float32), allow_pickle=False)
            atomic_write(world_dir / name, buf.getvalue())
    atomic_write(world_dir / "world_spec.json",
                 json.dumps(world.model_dump(mode="json", by_alias=True), ensure_ascii=False,
                            indent=2, allow_nan=False))
    prov = {"argus_version": __version__, "content_hash": content_hash(world),
            "saved_at": datetime.now(timezone.utc).isoformat(), **(provenance or {})}
    atomic_write(world_dir / "provenance.json", json.dumps(prov, ensure_ascii=False, indent=2))
    files = sorted(p for p in world_dir.rglob("*") if p.is_file()
                   and p.name not in ("manifest.json", ".pipeline_cache.json", "ovon_episodes.json")
                   and not p.name.startswith("plan_") and "preview" not in p.parts)
    manifest = {"files": {p.relative_to(world_dir).as_posix(): sha256_file(p) for p in files}}
    atomic_write(world_dir / "manifest.json", json.dumps(manifest, indent=2))
    return world_dir


def load_world(world_dir) -> WorldSpec:
    world_dir = Path(world_dir)
    return WorldSpec.model_validate(json.loads((world_dir / "world_spec.json").read_text("utf-8")))


def load_attachment(world_dir, rel: str) -> np.ndarray:
    return np.load(Path(world_dir) / rel, allow_pickle=False)


def verify_manifest(world_dir) -> list[str]:
    world_dir = Path(world_dir)
    manifest = json.loads((world_dir / "manifest.json").read_text("utf-8"))
    problems = []
    for rel, digest in manifest["files"].items():
        p = world_dir / rel
        if not p.is_file():
            problems.append(f"missing {rel}")
        elif sha256_file(p) != digest:
            problems.append(f"hash mismatch {rel}")
    return problems
