"""FlowEpisode-style deterministic capture episode (RFC-0002 §4, decision #5).

meta.json is published atomically only on successful close; frames.jsonl carries
per-frame pose + truth file refs; depth semantics are declared explicitly
(z_buffer_meters vs range_meters, invalid/sky = NaN) and checked by argus qa.
"""
from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

import numpy as np

from ..utils import atomic_write

DEPTH_SEMANTICS = ("z_buffer_meters", "range_meters")
DEPTH_FORMATS = ("npy_float32", "exr_float32")
CONTROL_STREAMS = ("rgb", "semantic", "instance", "depth", "normal", "edge")


class EpisodeWriter:
    def __init__(self, episode_dir, meta: dict):
        self.dir = Path(episode_dir)
        if self.dir.exists() and (self.dir / "meta.json").exists():
            raise FileExistsError(f"published episode already exists: {self.dir}")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.meta = dict(meta)
        self.meta.setdefault("schema_version", "argus_episode/1.0")
        self.meta.setdefault("depth", {"format": "npy_float32", "semantics": "z_buffer_meters",
                                       "invalid": "nan", "sky": "nan"})
        if self.meta["depth"].get("format") not in DEPTH_FORMATS:
            raise ValueError(f"depth format must be one of {DEPTH_FORMATS}")
        if self.meta["depth"]["semantics"] not in DEPTH_SEMANTICS:
            raise ValueError(f"depth semantics must be one of {DEPTH_SEMANTICS}")
        self.frames_path = self.dir / "frames.jsonl"
        self.frames_path.write_text("", "utf-8")
        self.count = 0
        self.closed = False

    def add_frame(self, frame: dict):
        if self.closed:
            raise RuntimeError("episode closed")
        for key in ("frame_idx", "t", "r_quat", "sensor_id", "files"):
            if key not in frame:
                raise ValueError(f"frame missing {key}")
        if frame["frame_idx"] != self.count:
            raise ValueError("frame_idx must be sequential")
        with self.frames_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(frame, ensure_ascii=False, allow_nan=False) + "\n")
        self.count += 1

    def close(self):
        self.meta["frame_count"] = self.count
        published = json.dumps(self.meta, indent=2, ensure_ascii=False, allow_nan=False)
        if "normal" in self.meta:
            atomic_write(self.dir / "episode_meta.json", published)
        atomic_write(self.dir / "meta.json", published)
        self.closed = True

    def abort(self):
        self.closed = True  # no meta.json published -> episode invalid by construction


def validate_episode(episode_dir, *, require_controls=False) -> list[str]:
    """Independent re-verification (never trusts writer state)."""
    d = Path(episode_dir)
    problems = []
    mp = d / "meta.json"
    if not mp.is_file():
        return ["meta.json missing (episode not published / aborted)"]
    meta = json.loads(mp.read_text("utf-8"))
    if meta.get("depth", {}).get("semantics") not in DEPTH_SEMANTICS:
        problems.append("depth semantics not declared correctly")
    if meta.get("depth", {}).get("format") not in DEPTH_FORMATS:
        problems.append("depth format must be npy_float32 or exr_float32")
    if not (d / "frames.jsonl").is_file():
        return ["frames.jsonl missing"]
    frames = [json.loads(l) for l in (d / "frames.jsonl").read_text("utf-8").splitlines() if l.strip()]
    controls = (require_controls or "normal" in meta or "video" in meta
                or meta.get("schema_version") == "argus_episode/1.1")
    if controls:
        from ..datasets.controls import NORMAL_CONTRACT, EDGE_CONTRACT
        if not frames or not set(CONTROL_STREAMS) <= set(meta.get("streams", [])):
            problems.append("empty episode or missing control streams")
        if any(meta.get("normal", {}).get(k) != v for k, v in NORMAL_CONTRACT.items()):
            problems.append("invalid world normal contract")
        if meta.get("edge") != EDGE_CONTRACT:
            problems.append("invalid geometric edge contract")
        mirror = d / "episode_meta.json"
        if not mirror.is_file() or json.loads(mirror.read_text("utf-8")) != meta:
            problems.append("episode_meta.json missing or differs from meta.json")
    if len(frames) != meta.get("frame_count"):
        problems.append("frame_count mismatch")
    for i, fr in enumerate(frames):
        if fr.get("frame_idx") != i:
            problems.append(f"frame_idx out of order at {i}")
        if controls:
            for key in CONTROL_STREAMS:
                ext = "exr" if key in ("depth", "normal") else "png"
                if fr.get("files", {}).get(key) != f"{key}/frame_{i:04d}.{ext}":
                    problems.append(f"frame {i}: missing or unsynchronized {key}")
        for key, rel in fr.get("files", {}).items():
            p = d / rel
            if not p.is_file():
                problems.append(f"frame {i}: missing {rel}")
                continue
            if key == "depth":
                try:
                    from ..datasets.exr import read_exr_float32
                    a = (np.load(p) if meta["depth"]["format"] == "npy_float32"
                         else read_exr_float32(p, require_float=controls))
                except (KeyError, ValueError, OSError, IndexError, struct.error, zlib.error) as exc:
                    problems.append(f"frame {i}: invalid depth file: {exc}")
                    continue
                if a.dtype != np.float32:
                    problems.append(f"frame {i}: depth dtype {a.dtype} != float32")
                if np.isinf(a).any():
                    problems.append(f"frame {i}: depth contains Inf")
    return problems
