"""Independent paired RGB audit. Only the trusted source defines pixels and cameras."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image

from ..datasets.exr import read_exr_float32
from ..enhancers import verify_enhancement
from ..ir.io import content_hash, load_world
from ..observers.episode import validate_episode
from ..utils import fingerprint, sha256_file
from .sim2real_geometry import common_edges, edge_metrics, warp_metrics
from .sim2real_models import FrozenJudges
from .sim2real_perception import depth_metrics, pooled_semantics, semantic_metrics


def _image(path, rgb=False):
    with Image.open(path) as image:
        return np.asarray(image.convert("RGB") if rgb else image)


def _depth(path):
    return np.load(path, allow_pickle=False) if path.suffix == ".npy" else read_exr_float32(path)


def _measure(source, frame, rgb, prediction, depth, *, baseline_inverse=None, diagnostics=None):
    files = frame["files"]
    semantic = _image(source / files["semantic"])
    instance = _image(source / files["instance"])
    if semantic.shape != instance.shape or depth.shape != semantic.shape or rgb.shape[:2] != depth.shape:
        raise ValueError("unaligned source or candidate rasters")
    common = common_edges(depth, instance)
    edge = _image(source / files["edge"]) if "edge" in files else common
    details = diagnostics if diagnostics is not None else {}
    edges = edge_metrics(rgb, edge, diagnostics=details)
    # Measure edges inside each vehicle independently of the predicted object mask.
    # Ignore sub-pixel fragments and isolated mismatches between stencil and instance.
    vehicles = {}
    region = (semantic == 6) & (instance != 0)
    ids, counts = np.unique(instance[region], return_counts=True)
    for iid in ids[counts >= 1024]:
        contour = region & (instance == iid) & (edge != 0)
        n = int(contour.sum())
        if n >= 64:
            vehicles[str(iid)] = 1 - int((contour & details["missed_edges"]).sum()) / n
    semantic_stats = semantic_metrics(semantic, *prediction[:2], maps=diagnostics)
    if semantic_stats["miou"] is None:
        raise ValueError("no mapped pixels to evaluate")
    geometry = depth_metrics(depth, prediction[2], baseline_inverse=baseline_inverse, maps=diagnostics)
    matched = edges if common is edge else edge_metrics(rgb, common)
    return {
        "frame_idx": frame["frame_idx"], "kind": frame.get("meta", {}).get("frame_kind", "unknown"),
        **edges, **semantic_stats, **geometry, "vehicle_edge_recall": vehicles,
        "edge_source": "depth_instance" if edge is common else "published",
        "common_edge_recall": matched["edge_recall"], "common_boundary_f1": matched["boundary_f1"],
    }


def summarize(frames, pairs=()):
    """Pool pixel counts for IoU. Average frame and temporal measurements separately."""
    confusion = np.sum([f["confusion"] for f in frames], axis=0)
    road = sum(f["road_pixels"] for f in frames)
    fp = sum(f["road_vehicle_fp_pixels"] for f in frames)
    result = dict(frame_count=len(frames), **pooled_semantics(confusion),
                  mean_frame_miou=float(np.mean([f["miou"] for f in frames])),
                  road_vehicle_fp_rate=fp / road if road else None,
                  video_pairs=len(pairs))
    for key in ("edge_recall", "boundary_f1", "common_edge_recall", "common_boundary_f1",
                "high_frequency", "spearman", "largest_blob_fraction", "excess_blob_fraction"):
        result[key] = float(np.mean([f[key] for f in frames]))
    if pairs:
        for key in ("warp_l1", "warp_ssim", "valid_ratio", "warp_worst_tile_l1"):
            result[key] = float(np.mean([p[key] for p in pairs]))
    return result


# Policy is evaluator-owned. Do not read limits from a plugin or its manifest.
LIMITS = dict(edge_recall_min=.74, f1_min=.73, common_f1_min=.50, edge_drop=.05,
              vehicle_edge_drop=.15, hf_retained=.65, hf_min=.50,
              spearman_min=.90, flat_spearman_min=.40, spearman_drop=.03,
              excess_blob_max=.005, miou_drop=.005, vehicle_iou_drop=.08,
              fp_max=.02, fp_increase=.003, warp_l1_max=.025, warp_l1_increase=.008,
              warp_ssim_min=.90, warp_ssim_drop=.035, valid_min=.50, tile_l1_increase=.12,
              promotion_miou_gain=.02)


def frame_failures(ref, current):
    """No averaging away one damaged frame or one missing parked vehicle."""
    t = LIMITS
    flat = ref["kind"] in ("aerial_nadir", "junction_closeup")
    f1_min = t["f1_min"] if ref["edge_source"] == "published" else t["common_f1_min"]
    failed = []
    for key, floor, drop in (
        ("boundary_f1", f1_min, t["edge_drop"]),
        ("edge_recall", t["edge_recall_min"], t["edge_drop"]),
        ("spearman", t["flat_spearman_min" if flat else "spearman_min"], t["spearman_drop"]),
        ("miou", 0., t["miou_drop"]),
    ):
        if current[key] < max(floor, ref[key] - drop):
            failed.append(key)
    if current["high_frequency"] < max(t["hf_min"], ref["high_frequency"] * t["hf_retained"]):
        failed.append("high_frequency")
    if current["excess_blob_fraction"] > t["excess_blob_max"]:
        failed.append("depth_blob")
    if current["road_vehicle_fp_rate"] > min(t["fp_max"], ref["road_vehicle_fp_rate"] + t["fp_increase"]):
        failed.append("vehicle_fp")
    if (current["per_class_iou"]["vehicle"] or 0) < (ref["per_class_iou"]["vehicle"] or 0) - t["vehicle_iou_drop"]:
        failed.append("vehicle_iou")
    if any(current["vehicle_edge_recall"][k] < v - t["vehicle_edge_drop"]
           for k, v in ref["vehicle_edge_recall"].items()):
        failed.append("vehicle_edge_recall")
    return failed


def pair_failures(ref, current):
    t = LIMITS
    tests = {
        "warp_l1": current["warp_l1"] <= min(t["warp_l1_max"], ref["warp_l1"] + t["warp_l1_increase"]),
        "warp_ssim": current["warp_ssim"] >= max(t["warp_ssim_min"], ref["warp_ssim"] - t["warp_ssim_drop"]),
        "warp_local": current["warp_worst_tile_l1"] <= ref["warp_worst_tile_l1"] + t["tile_l1_increase"],
        "warp_coverage": current["valid_ratio"] >= t["valid_min"],
    }
    return [name for name, ok in tests.items() if not ok]


class EpisodeAudit:
    """Measure a trusted source once. Reuse only exact source pixels in the same audit."""

    def __init__(self, world_dir, source, *, judges=None):
        self.source = root = Path(source)
        if (root / "enhance_provenance.json").exists():
            raise ValueError("--episode must be trusted CG, pass the enhancement via --candidate")
        world = load_world(world_dir)
        problems = validate_episode(root, require_controls="m12a" in world.extensions)
        if problems:
            raise ValueError("; ".join(problems[:3]))
        meta = json.loads((root / "meta.json").read_text("utf-8"))
        if meta["world_id"] != world.meta.id or meta["world_hash"] != content_hash(world):
            raise ValueError("source world identity mismatch")
        if meta["depth"]["semantics"] != "z_buffer_meters":
            raise ValueError("audit requires metric z-buffer depth")
        self.frames = [json.loads(line) for line in (root / "frames.jsonl").read_text("utf-8").splitlines()
                       if line.strip()]
        if not self.frames:
            raise ValueError("cannot audit an empty episode")
        self.meta = meta
        self.video = "video" in meta
        if self.video and (len(self.frames) < 2 or meta["video"].get("frame_count") != len(self.frames)
                           or len({f["sensor_id"] for f in self.frames}) != 1):
            raise ValueError("video requires a complete ordered single-camera sequence")
        self.hashes = self._source_hashes()
        self.judges = judges or FrozenJudges()
        self.reference, self.pairs = self._measure_all(root, reference=True)
        self.summary = summarize(self.reference, self.pairs)

    def _source_hashes(self):
        hashes = []
        for f in self.frames:
            digests = {k: sha256_file(self.source / p) for k, p in f["files"].items()}
            if "sha256" in f and f["sha256"] != digests:
                raise ValueError(f"source hash mismatch at frame {f['frame_idx']}")
            hashes.append(digests)
        return hashes

    def _measure_all(self, target, *, reference=False):
        scores, pairs = [], []
        previous = None
        for i, f in enumerate(self.frames):
            files = f["files"]
            rgb = _image(target / files["rgb"], True)
            depth = _depth(self.source / files["depth"])
            k = self.meta["sensors"][f["sensor_id"]]
            if depth.shape != (k["height"], k["width"]):
                raise ValueError("sensor dimensions differ from depth grid")
            original = rgb if reference else _image(self.source / files["rgb"], True)
            unchanged = not reference and np.array_equal(rgb, original)
            if unchanged:
                scores.append(self.reference[i])
            else:
                baseline = None if reference else self.judges.predict(original)[2]
                scores.append(_measure(self.source, f, rgb, self.judges.predict(rgb), depth,
                                       baseline_inverse=baseline))
            if self.video and previous is not None:
                prev_rgb, prev_depth, prev_unchanged = previous
                if unchanged and prev_unchanged:
                    pairs.append(self.pairs[i-1])
                else:
                    pairs.append(dict(start=i-1, end=i, **warp_metrics(
                        prev_rgb, rgb, prev_depth, depth, self.frames[i-1], f, k)))
            previous = rgb, depth, unchanged
        return scores, pairs

    def run(self, candidate=None, *, promote=False):
        if candidate is not None:
            problems = verify_enhancement(self.source, candidate)
            if problems:
                return {"passed": False, "failures": [{"code": "provenance", "errors": problems}]}
            if self._source_hashes() != self.hashes:
                raise ValueError("source changed after calibration")
            frames, pairs = self._measure_all(Path(candidate))
        else:
            frames, pairs = self.reference, self.pairs
        failures = []
        for i, (ref, cur) in enumerate(zip(self.reference, frames, strict=True)):
            failures.extend(dict(frame=i, code=c) for c in frame_failures(ref, cur))
        for i, (ref, cur) in enumerate(zip(self.pairs, pairs, strict=True)):
            failures.extend(dict(pair=[i, i+1], code=c) for c in pair_failures(ref, cur))
        summary = summarize(frames, pairs)
        gain = summary["miou"] - self.summary["miou"]
        eligible = (candidate is not None and not failures and gain >= LIMITS["promotion_miou_gain"]
                    and all(f["edge_source"] == "published" for f in frames))
        if promote and not eligible:
            failures.append({"code": "promotion"})
        return {
            "passed": not failures, "failures": failures, "promotion_eligible": eligible,
            "promotion_required": promote, "pooled_miou_gain": gain,
            "source": self.source.name, "world_hash": self.meta["world_hash"],
            "source_fingerprint": fingerprint([self.meta, self.frames, self.hashes]),
            "candidate_provenance_sha256": (sha256_file(Path(candidate) / "enhance_provenance.json")
                                            if candidate is not None else None),
            "models": self.judges.info, "limits": LIMITS, "reference_summary": self.summary,
            "summary": summary, "frames": frames, "pairs": pairs,
        }


def qa_sim2real(world_dir, source, candidate=None, *, promote=False):
    """Missing adjudicators raise, never certify a partial result."""
    return EpisodeAudit(world_dir, source).run(candidate, promote=promote)
