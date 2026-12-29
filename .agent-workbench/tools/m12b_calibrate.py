"""Reproduce M12-B on local M11/M12-A captures, outside the rendering pipeline."""
from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from argus.enhancers import EnhancedFrame, enhance_episode, register_backend
from argus.qa import sim2real as audit
from argus.qa.sim2real_perception import ARGUS_IDS, CITY_IDS, CLASSES
from argus.utils import atomic_write, sha256_file

OUT = Path(".agent-workbench/verification")
TOWN = "river_valley_town_800m"
CAMPUS = "palimpsest_campus_800m"
BASIN = "ridge_basin_town_800m"
EPISODES = {
    "town_m11": TOWN + "_m11", "campus_m11": CAMPUS + "_m11",
    "town": TOWN + "_m12a", "campus": CAMPUS + "_m12a",
    "basin": BASIN + "_m12a", "drive": TOWN + "_m12a_drive",
}
ATTACKS = {
    "phantom": ("town", 3, {"depth_blob", "vehicle_fp"}),
    "erasure": ("town", 1, {"vehicle_iou", "vehicle_edge_recall"}),
    "drift": ("town", 1, {"boundary_f1", "miou"}),
    "blur": ("town", 1, {"boundary_f1", "high_frequency"}),
    "flicker": ("drive", 12, {"warp_l1", "warp_ssim"}),
}


def source(key):
    return Path("datasets") / (EPISODES[key] + "_episode")


class Fixture:
    """One changed RGB, full-length episode, honest provenance and identical controls."""
    model_id = "argus/controlled-negative"
    model_version = "1"

    @staticmethod
    def edit(name, image, sem):
        if name == "phantom":
            # An actual parked car from another frame, with its original instance silhouette.
            d = source("town")
            vehicle = Image.open(d / "rgb/frame_0001.png").convert("RGB")
            mask = np.asarray(Image.open(d / "instance/frame_0001.png")) == 48919
            alpha = Image.fromarray(mask.astype(np.uint8) * 255)
            box = alpha.getbbox()
            size = (490, round(490 * (box[3] - box[1]) / (box[2] - box[0])))
            x, y = 811, 905 - size[1]
            matte = alpha.crop(box).resize(size)
            road = np.isin(sem[y:905, x:x + size[0]], ARGUS_IDS["road"])
            assert road[np.asarray(matte) > 128].mean() > .95
            result = image.copy()
            result.paste(vehicle.crop(box).resize(size), (x, y), matte)
            return result
        if name == "erasure":
            matte = Image.fromarray((sem == 6).astype(np.uint8) * 255)
            road = np.asarray(image)[np.isin(sem, ARGUS_IDS["road"])]
            color = tuple(map(int, np.median(road, axis=0)))
            return Image.composite(Image.new("RGB", image.size, color), image,
                                   matte.filter(ImageFilter.MaxFilter(13)).filter(ImageFilter.GaussianBlur(4)))
        if name == "drift":
            a = np.asarray(image)
            return Image.fromarray(np.pad(a[:, :-6], ((0, 0), (6, 0), (0, 0)), mode="edge"))
        if name == "blur":
            return image.filter(ImageFilter.GaussianBlur(8))
        if name == "flicker":
            return image.point(lambda c: min(255, c + 75))
        raise ValueError(name)

    def enhance(self, frames, *, seed, control_weights, options):
        name = options["edit"]
        for f in frames:
            rgb = f.rgb
            if f.index == ATTACKS[name][1]:
                rgb = self.edit(name, rgb, np.asarray(Image.open(io.BytesIO(f.controls["semantic"]))))
            yield EnhancedFrame(f.index, rgb)


def verify_pairs(old, new):
    assert old.meta["sensors"] == new.meta["sensors"]
    for a, b in zip(old.frames, new.frames, strict=True):
        assert all(a[k] == b[k] for k in ("t", "r_quat", "sensor_id", "frame_idx"))
    keys = ("miou", "common_edge_recall", "common_boundary_f1", "spearman", "road_vehicle_fp_rate")
    return dict(poses_and_intrinsics_equal=True, pairs=len(new.frames),
                delta_m12a_minus_m11={k: new.summary[k] - old.summary[k] for k in keys},
                per_class_delta={k: new.summary["per_class_iou"][k] - old.summary["per_class_iou"][k]
                                 for k in CLASSES})


def diagnostic(session, name, i, folder):
    f = session.frames[i]
    files = f["files"]
    rgb = audit._image(folder / files["rgb"], True)
    z = audit._depth(session.source / files["depth"])
    original = audit._image(session.source / files["rgb"], True)
    maps = {}
    stats = audit._measure(session.source, f, rgb, session.judges.predict(rgb), z,
                           baseline_inverse=session.judges.predict(original)[2], diagnostics=maps)
    if name == "flicker":
        prev = session.frames[i-1]
        frame = prev["files"]
        audit.warp_metrics(audit._image(folder / frame["rgb"], True), rgb,
                           audit._depth(session.source / frame["depth"]), z,
                           prev, f, session.meta["sensors"][f["sensor_id"]], diagnostics=maps)
    return panels(name, rgb, maps), stats


def panels(name, rgb, m):
    palette = np.array(COLORS, np.uint8)
    heat = np.array([[11, 21, 39], [56, 74, 153], [198, 58, 118], [254, 141, 50],
                     [255, 238, 151]], np.float32)

    def ramp(x):
        value = np.nan_to_num(np.clip(x, 0, 1) * (len(heat) - 1))
        index = np.minimum(value.astype(int), len(heat) - 2)
        return (heat[index] + (heat[index+1] - heat[index]) * (value-index)[..., None]).astype(np.uint8)

    alarm = (rgb * .36).astype(np.uint8)
    if name == "phantom":
        alarm[m["depth_excess_blob"]] = [255, 193, 56]
        alarm[m["vehicle_fp"]] = [246, 70, 83]
        alarm[m["vehicle_fp"] & m["depth_excess_blob"]] = [255, 248, 158]
    elif name == "flicker":
        alarm = ramp(m["warp_error"] / .35)
        alarm[~m["warp_valid"]] = [8, 12, 18]
    else:
        missed = m["missed_edges"]
        if name == "erasure":
            missed = missed & (m["gt_coarse"] == CLASSES.index("vehicle"))
        # Widen only for review at thumbnail size. Measurement is on the native 2 px band.
        alarm[np.asarray(Image.fromarray(missed.astype(np.uint8)).filter(ImageFilter.MaxFilter(5))) > 0] = [255, 111, 45]
    output = [rgb, palette[m["gt_coarse"]], palette[m["pred_coarse"]],
              ramp(m["depth_residual"] / .60), alarm]
    return [Image.fromarray(a).resize((384, 216), Image.Resampling.LANCZOS) for a in output]


COLORS = [(110, 101, 179), (223, 126, 190), (160, 158, 147), (45, 169, 244),
          (115, 168, 75), (151, 217, 225), (29, 37, 50)]


def collage(rows):
    canvas = Image.new("RGB", (2020, 1830), "#0c1522")
    draw = ImageDraw.Draw(canvas)

    def text(x, y, label, size=21, color="#eaedf5", bold=False):
        font = ImageFont.truetype("segoeuib.ttf" if bold else "segoeui.ttf", size)
        draw.text((x, y), label, fill=color, font=font)

    text(34, 17, "ARGUS    /    M12-B     •     LABEL CONSERVATION", 30, bold=True)
    text(34, 65, "River valley   /   UE 5.8.3   /   1920 × 1080    •    SegFormer-B2 Cityscapes   +   Depth Anything V2 Small", 21, "#acc0d4")
    text(1623, 20, "5 / 5   edits rejected", 33, "#8ce4c8", True)
    for j, (color, label) in enumerate(zip(COLORS, (*CLASSES, "other"))):
        x = 1094 + j * 128
        draw.rectangle((x, 75, x+13, 88), color)
        text(x+20, 66, label, 17)
    for j, label in enumerate(["01   RGB", "02   Source labels", "03   Frozen prediction",
                               "04   Depth error   /   0–60%", "05   Diagnostic"]):
        text(34 + 392*j, 111, label, 21, "#95b2ce", True)
    for j, (title, images, caption, desc) in enumerate(rows):
        y = 153 + j * 271
        ok = j == 0
        text(34, y, ("PASS   " if ok else "FAIL   ") + title, 21, "#8ce4c8" if ok else "#ff997c", True)
        text(428, y, caption, 21)
        text(1601, y, desc, 18, "#becfdd")
        for k, panel in enumerate(images):
            canvas.paste(panel, (34+k*392, y+35))
    text(34, 1783, "Orange = missed contours    •    Phantom overlap = yellow    •    Depth and warp error increase from navy to yellow    •    Black = no correspondence", 20, "#acc0d4")
    path = OUT / "m12b_audit_collage.jpg"
    canvas.save(path, quality=94, subsampling=0)
    return sha256_file(path)


def run_negative(name, session, scratch):
    key, idx, expected = ATTACKS[name]
    folder = enhance_episode(source(key), scratch / name, "m12b_controlled_edit", seed=42,
                             options={"edit": name})
    result = session.run(folder)
    failures = result["failures"]
    assert not result["passed"] and expected <= {f["code"] for f in failures}, failures
    assert all(f.get("frame", idx) == idx and idx in f.get("pair", [idx]) for f in failures)
    assert len(result["frames"]) == len(session.frames)
    before, after = session.reference[idx], result["frames"][idx]
    pairs = [p for p in result["pairs"] if idx in (p["start"], p["end"])]
    if name == "flicker":
        assert len(result["pairs"]) == 24 and len(pairs) == 2
    images, check = diagnostic(session, name, idx, folder)
    assert np.isclose(check["miou"], after["miou"])
    ev = dict(episode=key, frame=idx, evaluated_frames=len(result["frames"]),
              evaluated_pairs=len(result["pairs"]), passed=result["passed"], integrity_passed=True,
              required_failures=sorted(expected), failures=failures, source=before, edited=after,
              adjacent_pairs=pairs, summary=result["summary"], pooled_miou_gain=result["pooled_miou_gain"],
              provenance_sha256=result["candidate_provenance_sha256"],
              rgb_sha256=sha256_file(folder / session.frames[idx]["files"]["rgb"]))
    if name == "phantom":
        description = "Genuine vehicle 48919 from town 01, 490 px wide, left 811, bottom 905 on bridge"
        line = (f"High-confidence road FP  {after['road_vehicle_fp_rate']:.2%}     /     "
                f"largest new depth blob  {after['excess_blob_fraction']:.2%}")
        label = "Road FP + new depth blob"
    elif name == "erasure":
        description = "GT vehicle masks filled with median road RGB, 6 px dilation and 4 px feather"
        line = (f"Vehicle IoU  {before['per_class_iou']['vehicle']:.3f} → {after['per_class_iou']['vehicle']:.3f}"
                f"     /     vehicle 48919 edge recall  {before['vehicle_edge_recall']['48919']:.3f} → "
                f"{after['vehicle_edge_recall']['48919']:.3f}")
        label = "Missed vehicle contours"
    elif name == "drift":
        description = "6 px horizontal translation, replicate left border"
        line = (f"Boundary F1  {before['boundary_f1']:.3f} → {after['boundary_f1']:.3f}     /     "
                f"mIoU  {before['miou']:.4f} → {after['miou']:.4f}")
        label = "Missed contours   /   +6 px"
    elif name == "blur":
        description = "Gaussian blur radius 8 px"
        line = (f"Boundary F1  {before['boundary_f1']:.3f} → {after['boundary_f1']:.3f}     /     "
                f"detail retained  {after['high_frequency']/before['high_frequency']:.1%}")
        label = "Missed contours   /   blur"
    else:
        description = "Drive frame 12 of indices 0..24, RGB +75 with saturation"
        line = (f"Warp L1  {session.pairs[11]['warp_l1']:.4f} → {pairs[0]['warp_l1']:.4f}     /     "
                f"SSIM  {session.pairs[11]['warp_ssim']:.4f} → {pairs[0]['warp_ssim']:.4f}")
        label = "11 → 12    /    L1   0–0.35"
    ev["edit"] = description
    return ev, (f"{name.title()}    /    {key} {idx:02}", images, line, label)


def main():
    start = time.perf_counter()
    register_backend("m12b_controlled_edit", Fixture())
    judges = audit.FrozenJudges()
    print(judges.info, flush=True)
    sessions, identities, baseline, negatives = {}, {}, {}, {}
    OUT.mkdir(parents=True, exist_ok=True)
    Path("build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir="build", prefix="m12b-") as tmp:
        scratch = Path(tmp)
        for key, slug in EPISODES.items():
            t0 = time.perf_counter()
            session = sessions[key] = audit.EpisodeAudit(
                Path("worlds") / slug.removesuffix("_drive"), source(key), judges=judges)
            result = session.run()
            assert result["passed"], (key, result["failures"])
            baseline[key] = {k: result[k] for k in (
                "source", "source_fingerprint", "world_hash", "passed", "failures", "summary", "frames", "pairs")}
            baseline[key].update(seconds=time.perf_counter() - t0, sensors=session.meta["sensors"],
                                 video=session.meta.get("video"),
                                 by_view={kind: audit.summarize([f for f in result["frames"] if f["kind"] == kind])
                                          for kind in sorted({f["kind"] for f in result["frames"]})})
            if not key.endswith("_m11"):
                candidate = enhance_episode(source(key), scratch / key, "identity")
                identity = session.run(candidate)
                assert identity["passed"] and not identity["promotion_eligible"]
                assert identity["frames"] == result["frames"] and identity["pairs"] == result["pairs"]
                identities[key] = dict(passed=True, frames=len(identity["frames"]), pairs=len(identity["pairs"]),
                                       provenance_sha256=identity["candidate_provenance_sha256"],
                                       identical_rgb_and_controls=True, identical_metrics=True,
                                       pooled_miou_gain=identity["pooled_miou_gain"], promotion_eligible=False)
            print(key, "PASS", result["summary"], flush=True)

        matched = {key: verify_pairs(sessions[key + "_m11"], sessions[key]) for key in ("town", "campus")}
        images, clean = diagnostic(sessions["town"], "clean", 1, source("town"))
        rows = [("Original    /    town 01", images, f"mIoU  {clean['miou']:.4f}     /     "
                 f"depth Spearman  {clean['spearman']:.4f}     /     boundary F1  {clean['boundary_f1']:.4f}",
                 "Baseline missed contours")]
        for name, (key, idx, _) in ATTACKS.items():
            negatives[name], row = run_negative(name, sessions[key], scratch)
            rows.append(row)
            print(name, negatives[name]["failures"], flush=True)
        digest = collage(rows)
    views = {}
    for suffix in ("_m11", ""):
        paired = [f for k in ("town", "campus") for f in sessions[k+suffix].reference]
        street = [f for f in paired if f["kind"] in ("street_bridge", "facade_vehicle")]
        views["m11" if suffix else "m12a"] = dict(all_18=audit.summarize(paired),
                                                   street=audit.summarize(street),
                                                   overhead=audit.summarize([f for f in paired if f not in street]))
    report = dict(
        milestone="M12-B", baseline="03b5fbe", local_only=True, models=judges.info, limits=audit.LIMITS,
        taxonomy=dict(argus_stencils=ARGUS_IDS, cityscapes_train_ids=CITY_IDS,
                      confusion_columns=[*CLASSES, "unmapped"], confidence_min=.8),
        method=dict(iou="pooled six-class confusion, absent unions omitted",
                    edge="2px Euclidean, common_* uses depth and instance for both, M12-A native uses published",
                    depth="rank inverse Z, robust positive affine fit, 8-connected error >0.30 and excess >0.10",
                    warp="adjacent RGB L1 / 255 and visible luminance SSIM, 8x8 blocks"),
        paired=matched, matched_summaries=views, episodes=baseline, identity=identities, negatives=negatives,
        totals=dict(source_frames=sum(len(x.frames) for x in sessions.values()),
                    identity_passed_frames=sum(r["frames"] for r in identities.values()),
                    negatives_rejected=sum(not n["passed"] for n in negatives.values()),
                    seconds=time.perf_counter()-start),
        code_sha256={p.as_posix(): sha256_file(p) for p in [
            *sorted(Path("src/argus/qa").glob("sim2real*.py")), *sorted(Path("src/argus/enhancers").glob("*.py")),
            Path("src/argus/cli.py"), Path(__file__).resolve().relative_to(Path.cwd())]},
        collage_sha256=digest)
    atomic_write(OUT / "m12b_sim2real_baseline.json", json.dumps(report, indent=2, allow_nan=False))
    print(report["totals"])


if __name__ == "__main__":
    main()
