"""Make evaluation plates from the published candidates and frozen independent judges."""
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from argus.qa import sim2real as qa
from argus.qa.sim2real_perception import CLASSES

OUT = Path(".agent-workbench/verification")
ROOT = Path("datasets")
BASE = "river_valley_town_800m_m12a"
PALETTE = np.array([(136, 121, 145), (239, 147, 206), (191, 176, 148), (46, 126, 239),
                    (106, 183, 89), (117, 206, 239), (39, 44, 55)], np.uint8)
HEAT = np.array([(15, 24, 49), (62, 81, 164), (182, 58, 127), (251, 132, 59), (255, 238, 156)])
BLANK = (10, 15, 22)


def ramp(x):
    t = np.clip(x, 0, 1) * (len(HEAT) - 1)
    k = np.minimum(t.astype(int), len(HEAT) - 2)
    return (HEAT[k] + (t - k)[..., None] * (HEAT[k + 1] - HEAT[k])).astype(np.uint8)


def heat(values, valid, limit):
    pixels = ramp(values / limit)
    pixels[~valid] = BLANK
    return pixels


def plate(name, title, columns, rows, semantic=False):
    w = 640 if semantic else 512
    h, pad, step = w * 9 // 16, 26, w + 8
    canvas = Image.new("RGB", (pad * 2 + step * len(columns) - 8, 218 + len(rows) * (h + 54)), (21, 28, 39))
    draw = ImageDraw.Draw(canvas)

    def label(x, y, text, size=22, bold=False, fill="#e5eaf2"):
        font = "segoeuib.ttf" if bold else "segoeui.ttf"
        draw.text((x, y), text, font=ImageFont.truetype(font, size), fill=fill)

    label(pad, 16, "ARGUS    /    M12-C     +     " + title, 34, True)
    label(pad, 70, "Pure neural RGB    /    1280 × 720   to   1920 × 1080    /    No CG compositing"
          + ("    /    Matched sampling in columns 2–3, stronger guidance and weaker RGB control in column 4"
             if not semantic else ""),
          22, fill="#97afc9")
    for j, text in enumerate(columns):
        label(pad + j * step, 118, text, 23, True, "#6edccf")
    y = 158
    for caption, images in rows:
        for j, rgb in enumerate(images):
            image = Image.fromarray(rgb).resize((w, h), Image.Resampling.LANCZOS)
            canvas.paste(image, (pad + j * step, y))
        label(pad, y + h + 7, caption)
        y += h + 54
    if semantic:
        for i, text in enumerate((*CLASSES, "unmapped")):
            x = pad + i * 294
            draw.rectangle((x, y+6, x+24, y+30), tuple(PALETTE[i]))
            label(x+34, y, text)
    else:
        canvas.paste(Image.fromarray(ramp(np.linspace(0, 1, 440)[None, :]).repeat(18, axis=0)), (pad, y+9))
        label(pad+466, y, "Low to high    /    Relative depth error   0–60%    /    Mean absolute RGB warp error   0–0.20    /    Black = invalid or occluded")
    canvas.save(OUT / name, quality=92, subsampling=0, optimize=True)


def make(judges, drive):
    src = ROOT / (BASE + ("_drive" if drive else "") + "_episode")
    day = ROOT / ("m12c_drive_daylight" if drive else "m12c_town_daylight")
    wet = ROOT / "m12c_drive_overcast_wet"
    strong = ROOT / "m12c_drive_overcast_wet_strong"
    for path in ([day, wet, strong] if drive else [day]):
        assert not qa.verify_enhancement(src, path)
        assert json.loads((path / "enhance_provenance.json").read_text())["options"]["composite_mode"] == "none"
    frames = [json.loads(row) for row in (src / "frames.jsonl").read_text().splitlines()]
    meta = json.loads((src / "meta.json").read_text())
    rows = []
    for i in ([0, 8, 16, 23] if drive else [0, 3, 10, 11]):
        frame = frames[i]
        files = frame["files"]
        cg, rgb = (qa._image(p / files["rgb"], True) for p in (src, day))
        depth = qa._depth(src / files["depth"])
        pred = judges.predict(rgb)
        if drive:
            maps = {}
            nxt = frames[i+1]
            k = meta["sensors"][frame["sensor_id"]]
            geom = qa.depth_metrics(depth, pred[2], maps=maps)
            temporal = qa.warp_metrics(rgb, qa._image(day / nxt["files"]["rgb"], True), depth,
                                       qa._depth(src / nxt["files"]["depth"]), frame, nxt, k, diagnostics=maps)
            images = [cg, rgb, qa._image(wet / files["rgb"], True), qa._image(strong / files["rgb"], True),
                      heat(maps["depth_residual"], np.isfinite(depth) & (depth > 0), .60),
                      heat(maps["warp_error"], maps["warp_valid"], .20)]
            caption = (f'Frame {i:02d}    /    Daylight depth Spearman   {geom["spearman"]:.4f}'
                       f'       •       Frame {i:02d} → {i+1:02d}    /    Warp L1   {temporal["warp_l1"]:.4f}'
                       f'       •       Warp SSIM   {temporal["warp_ssim"]:.4f}')
        else:
            gt = qa._image(src / files["semantic"])
            images, scores = [cg, rgb], []
            for model_output in (judges.predict(cg), pred):
                maps = {}
                scores.append(qa.semantic_metrics(gt, *model_output[:2], maps=maps))
                images.append(PALETTE[maps["pred_coarse"]])
            caption = (f'Frame {i:02d}    /    {frame["meta"]["frame_kind"]}       •       Six-class mIoU   '
                       f'{scores[0]["miou"]:.4f} → {scores[1]["miou"]:.4f}')
        rows.append((caption, images))
    if drive:
        plate("m12c_drive_compare_strip.jpg", "DRIVE     /     12 FPS",
              ["M12-A    UE5 CG", "M12-C    Daylight", "M12-C    Overcast wet", "Wet    Strong guidance trial",
               "Daylight    Depth residual", "Daylight    3D warp L1"], rows)
    else:
        plate("m12c_town_street_compare.jpg", "RIVER VALLEY     /     STREET VIEWS",
              ["M12-A    UE5 CG", "M12-C    Daylight", "SegFormer    CG", "SegFormer    Daylight"], rows, True)


if __name__ == "__main__":
    judges = qa.FrozenJudges()
    for video in (True, False):
        make(judges, video)
