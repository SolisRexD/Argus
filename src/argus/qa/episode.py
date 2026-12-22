"""Episode QA (M2 loop A hard probe): FlowEpisode integrity + Oracle-prefilter
visibility cross-check against real rendered semantic masks + 0 bad-frame check."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image

from ..ir.io import load_world
from ..oracles import Oracles
from ..observers.episode import DEPTH_SEMANTICS, validate_episode
from ..utils import atomic_write


def qa_episode(world_dir, episode_dir) -> dict:
    world_dir, ep = Path(world_dir), Path(episode_dir)
    world = load_world(world_dir)
    oracles = Oracles(world, world_dir)
    onto = world.ontology.by_id()
    findings = []
    metrics = {}

    def add(code, ok, msg):
        findings.append({"code": code, "severity": "info" if ok else "error", "message": msg})

    problems = validate_episode(ep)
    add("episode.integrity", not problems, f"episode integrity: {len(problems)} problem(s) " + "; ".join(problems[:3]))
    meta = json.loads((ep / "meta.json").read_text("utf-8")) if (ep / "meta.json").is_file() else {}
    frames = [json.loads(l) for l in (ep / "frames.jsonl").read_text("utf-8").splitlines() if l.strip()] if (ep / "frames.jsonl").is_file() else []
    add("episode.depth_semantics", meta.get("depth", {}).get("semantics") in DEPTH_SEMANTICS,
        f"depth semantics declared: {meta.get('depth', {}).get('semantics')}")
    bad_frames = 0
    vis_checks = 0
    vis_fail = 0
    ratios = []
    for fr in frames:
        t = fr["t"]
        # penetration / wall-hug: camera must be clear of obstacles and above ground
        if oracles.clearance.distance_to(t[0], t[1], t[2]) < 0.2:
            bad_frames += 1
            add("episode.penetration", False, f"frame {fr['frame_idx']}: camera inside obstacle clearance")
            continue
        if t[2] <= oracles.height.height_at(t[0], t[1]) + 0.05:
            bad_frames += 1
            add("episode.penetration", False, f"frame {fr['frame_idx']}: camera at/below terrain")
            continue
        sem = np.array(Image.open(ep / fr["files"]["semantic"]))
        inst = np.array(Image.open(ep / fr["files"]["instance"])).astype(np.int64)
        depth = np.load(ep / fr["files"]["depth"])
        valid_ids = {c.stencil for c in world.ontology.classes}
        add_ok = set(np.unique(sem)) <= valid_ids | {0}
        if not add_ok:
            add("episode.semantic_ids", False, f"frame {fr['frame_idx']}: unknown semantic ids")
        known = {n.semantic.instance_id for n in world.nodes if n.semantic is not None}
        unknown = set(int(v) for v in np.unique(inst)) - {0} - known
        if unknown:
            add("episode.instance_ids", False, f"frame {fr['frame_idx']}: unknown instance ids {sorted(unknown)[:5]}")
        align = float((np.isnan(depth) == (sem == 0)).mean())
        add("episode.depth_alignment", align >= 0.99,
            f"frame {fr['frame_idx']}: depth-NaN vs semantic-background agreement {align:.4f} (>=0.99)")
        nan_ratio = float(np.isnan(depth).mean())
        if nan_ratio > 0.6:
            add("episode.depth_nan", False, f"frame {fr['frame_idx']}: NaN ratio {nan_ratio:.2f}")
        fin = depth[np.isfinite(depth)]
        if fin.size and (fin.min() < 0.05 or fin.max() > 2000):
            add("episode.depth_range", False, f"frame {fr['frame_idx']}: depth out of range")
        # Oracle prefilter claim vs rendered truth
        for cls, claimed in fr.get("meta", {}).get("visibility", {}).items():
            if claimed <= 0:
                continue
            vis_checks += 1
            rendered = float((sem == onto[cls].stencil).mean())
            ratios.append(rendered / claimed if claimed else 0)
            if rendered <= 0 or rendered < 0.25 * claimed:
                vis_fail += 1
                add("episode.visibility_crosscheck", False,
                    f"frame {fr['frame_idx']}: claimed {cls} {claimed:.4f} but rendered {rendered:.4f}")
    add("episode.bad_frames", bad_frames == 0, f"bad frames (penetration/wall): {bad_frames}/{len(frames)}")
    add("episode.visibility_crosscheck", vis_fail == 0,
        f"visibility cross-checks {vis_checks}, failures {vis_fail}" +
        (f", median rendered/claimed {np.median(ratios):.2f}" if ratios else ""))
    metrics.update({"frames": len(frames), "bad_frames": bad_frames,
                    "visibility_checks": vis_checks, "visibility_failures": vis_fail,
                    "median_rendered_over_claimed": float(np.median(ratios)) if ratios else None})
    passed = not any(f["severity"] == "error" for f in findings)
    report = {"passed": passed, "metrics": metrics, "findings": findings}
    atomic_write(ep / "episode_qa.json", json.dumps(report, indent=2, ensure_ascii=False))
    return report
