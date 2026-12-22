"""FlowEpisode-style deterministic capture episode (RFC-0002 §4, decision #5).

meta.json is published atomically only on successful close; frames.jsonl carries
per-frame pose + truth file refs; depth semantics are declared explicitly
(z_buffer_meters vs range_meters, invalid/sky = NaN) and checked by argus qa.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from ..utils import atomic_write

DEPTH_SEMANTICS = ("z_buffer_meters", "range_meters")
DEPTH_FORMATS = ("npy_float32", "exr_float32")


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
        atomic_write(self.dir / "meta.json", json.dumps(self.meta, indent=2, ensure_ascii=False, allow_nan=False))
        self.closed = True

    def abort(self):
        self.closed = True  # no meta.json published -> episode invalid by construction


def validate_episode(episode_dir) -> list[str]:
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
    frames = [json.loads(l) for l in (d / "frames.jsonl").read_text("utf-8").splitlines() if l.strip()]
    if len(frames) != meta.get("frame_count"):
        problems.append("frame_count mismatch")
    for i, fr in enumerate(frames):
        if fr["frame_idx"] != i:
            problems.append(f"frame_idx out of order at {i}")
        for key, rel in fr["files"].items():
            p = d / rel
            if not p.is_file():
                problems.append(f"frame {i}: missing {rel}")
                continue
            if key == "depth":
                try:
                    a = np.load(p) if meta["depth"]["format"] == "npy_float32" else __import__(
                        "argus.datasets.exr", fromlist=["read_exr_float32"]).read_exr_float32(p)
                except (ValueError, OSError) as exc:
                    problems.append(f"frame {i}: invalid depth file: {exc}")
                    continue
                if a.dtype != np.float32:
                    problems.append(f"frame {i}: depth dtype {a.dtype} != float32")
                if np.isinf(a).any():
                    problems.append(f"frame {i}: depth contains Inf")
    return problems
