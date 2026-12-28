"""Stage 6: end-to-end QA — exported dataset vs IR ground truth.

Independent re-verification (FlowEpisode pattern): never trusts exporter state,
re-reads every artifact from disk. Produces qa_report.json + qa_report.html.
"""
from __future__ import annotations

import base64
import io
import json
import math
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import rasterio
import yaml
from PIL import Image
from shapely.geometry import LineString

from ..ir.georef import GeoRef
from ..ir.geometry import heightfield_grid, lane_boundaries, resample_polyline, sample_heightfield
from ..ir.io import load_world, verify_manifest
from ..utils import atomic_write
from ..validators import Finding, validate_world


def _hausdorff(a, b):
    return float(LineString(a).hausdorff_distance(LineString(b)))


def run_qa(world_dir, dataset_dir) -> dict:
    world_dir, dataset_dir = Path(world_dir), Path(dataset_dir)
    world = load_world(world_dir)
    rn = world.road_network() if "road_network" in world.extensions else None
    gr = GeoRef(world.georef) if world.georef is not None else None
    findings: list[Finding] = []
    metrics: dict = {}

    def add(code, ok, msg, **ctx):
        findings.append(Finding(code, "info" if ok else "error", msg, ctx))

    # 0. manifest + IR gates
    problems = verify_manifest(world_dir)
    add("qa.manifest", not problems, f"manifest: {len(problems)} problem(s)" + ("; ".join(problems[:3])))
    gate_findings = validate_world(world, world_dir)
    findings.extend(gate_findings)

    # 1. raster trio alignment
    paths = {k: dataset_dir / f for k, f in
             (("ortho", "ortho.tif"), ("semantic", "semantic_ortho.tif"), ("dsm", "dsm.tif"))}
    if rn is not None and all(p.is_file() for p in paths.values()):
        ds = {k: rasterio.open(p) for k, p in paths.items()}
        ref = ds["ortho"]
        aligned = all(d.shape == ref.shape and d.transform == ref.transform and d.crs == ref.crs
                      for d in ds.values())
        add("qa.raster.align", aligned, "ortho/semantic/dsm share grid, affine and CRS")
        add("qa.raster.dtypes", ds["ortho"].dtypes[0] == "uint8" and ds["semantic"].dtypes[0] == "uint8"
            and ds["dsm"].dtypes[0] == "float32", "dtypes uint8/uint8/float32")
        add("qa.raster.nodata", ds["dsm"].nodata == -9999.0, f"dsm NoData={ds['dsm'].nodata} (WebODM convention)")
        sem = ds["semantic"].read(1)
        dsm = ds["dsm"].read(1)
        ortho = ds["ortho"].read()
        valid_ids = {c.stencil for c in world.ontology.classes} | {255}
        bad = set(np.unique(sem)) - valid_ids
        add("qa.semantic.ids", not bad, f"semantic ids within ontology ({len(bad)} unknown)")
        # DSM vs IR truth
        hf = next(n for n in world.nodes if n.geometry is not None and n.geometry.kind == "heightfield")
        h, xmin, ymin, dx, dy = heightfield_grid(world, hf, world_dir)
        tf = ref.transform
        H, W = sem.shape
        rng = np.random.default_rng(0)
        cols = rng.integers(0, W, 4000); rows = rng.integers(0, H, 4000)
        ux = tf.c + (cols + 0.5) * tf.a; uy = tf.f + (rows + 0.5) * tf.e
        ex, ey, _ = gr.local_to_enu(ux - gr.origin_utm[0], uy - gr.origin_utm[1])
        truth = sample_heightfield(h, xmin, ymin, dx, dy, ex, ey)
        grass_id = world.ontology.by_id()["grass"].stencil
        # pure-terrain pixels only: exclude any pixel covered by a non-terrain node
        # (raised grass islands legitimately differ from the bare heightfield)
        from shapely import transform as shp_transform
        from rasterio.features import rasterize as _rast
        from ..ir.geometry import mesh_world_vertices, node_footprint, node_z_range, rasterize_mesh_top_z
        m2 = gr.map_frame_matrix()[:2, :2]
        ox_, oy_ = gr.origin_utm

        def _to_utm(coords):
            out = np.asarray(coords, float) @ m2.T
            out[:, 0] += ox_; out[:, 1] += oy_
            return out

        xs_utm_q = tf.c + (np.arange(W) + 0.5) * tf.a
        ys_utm_q = tf.f + (np.arange(H) + 0.5) * tf.e
        coverage = np.zeros((H, W), bool)
        objects = []
        road_expected = np.full((H, W), np.nan, dtype=np.float32)
        for n in world.nodes:
            if n.geometry is None or n.geometry.kind == "heightfield" or n.semantic is None:
                continue
            if n.geometry.kind == "mesh":
                verts, faces = mesh_world_vertices(world, n, world_dir)
                v_utm = verts.copy()
                v_utm[:, :2] = _to_utm(verts[:, :2])
                # Independent full-resolution coverage; restrict memory writes to
                # the mesh AABB instead of clearing an entire city per canopy.
                lo, hi = v_utm[:, :2].min(axis=0), v_utm[:, :2].max(axis=0)
                c0, c1 = np.searchsorted(xs_utm_q, [lo[0], hi[0]])
                r0, r1 = np.searchsorted(-ys_utm_q, [-hi[1], -lo[1]])
                r = slice(max(0, r0-1), r1+2)
                c = slice(max(0, c0-1), c1+2)
                z_top = rasterize_mesh_top_z(v_utm, faces, xs_utm_q[c], ys_utm_q[r])
                rmask = np.isfinite(z_top)
                coverage[r, c] |= rmask
                if n.semantic.cls == "road":
                    road_expected[r, c][rmask] = z_top[rmask]
                continue
            fp = node_footprint(world, n)
            if fp is None or fp.is_empty:
                continue
            if n.semantic.cls != "road":
                objects.append(shp_transform(fp, _to_utm))
                continue
            rmask = _rast([(shp_transform(fp, _to_utm), 1)], out_shape=(H, W),
                          transform=tf, fill=0, dtype=np.uint8).astype(bool)
            coverage |= rmask
            zr = node_z_range(world, n)
            if zr is not None:
                road_expected[rmask] = float(zr[1])
        if objects:
            # Independent full-frame coverage pass; all non-road objects burn the same value.
            coverage |= _rast(objects, out_shape=(H, W), transform=tf, dtype=np.uint8).astype(bool)
        m_grass = (sem[rows, cols] == grass_id) & ~coverage[rows, cols]
        err_t = float(np.max(np.abs(dsm[rows, cols][m_grass] - truth[m_grass]))) if m_grass.any() else 0.0
        add("qa.dsm.terrain", err_t < 0.15, f"DSM vs IR terrain max err {err_t:.4f} m (<0.15)")
        road_id = world.ontology.by_id()["road"].stencil
        m_road = (sem[rows, cols] == road_id) & np.isfinite(road_expected[rows, cols])
        err_r = float(np.max(np.abs(dsm[rows, cols][m_road] - road_expected[rows, cols][m_road]))) if m_road.any() else 0.0
        add("qa.dsm.road", err_r < 0.05, f"DSM vs IR road elevation max err {err_r:.4f} m (<0.05)")
        metrics["dsm_terrain_max_err_m"] = err_t
        metrics["dsm_road_max_abs_m"] = err_r
        metrics["raster_shape"] = [H, W]
        metrics["gsd_m"] = tf.a
        for d in ds.values():
            d.close()
    elif rn is not None:
        add("qa.raster.files", False, "missing GeoTIFF trio")
        ortho = sem = dsm = None
    else:
        ortho = sem = dsm = None

    # 2. lanelet2 vs IR
    osm_path = dataset_dir / "lanelet2_map.osm"
    if rn is not None and osm_path.is_file():
        root = ET.parse(osm_path).getroot()
        nodes = {}
        for el in root.findall("node"):
            tags = {t.get("k"): t.get("v") for t in el.findall("tag")}
            nodes[el.get("id")] = (float(el.get("lat")), float(el.get("lon")),
                                   float(tags["local_x"]), float(tags["local_y"]), float(tags.get("ele", 0)))
        ways = {el.get("id"): [nd.get("ref") for nd in el.findall("nd")] for el in root.findall("way")}
        way_tags = {el.get("id"): {t.get("k"): t.get("v") for t in el.findall("tag")} for el in root.findall("way")}
        rels = []
        for el in root.findall("relation"):
            tags = {t.get("k"): t.get("v") for t in el.findall("tag")}
            members = {m.get("role"): m.get("ref") for m in el.findall("member")}
            rels.append((tags, members))
        lanelets = [(t, m) for t, m in rels if t.get("type") == "lanelet"]
        add("qa.lanelet.count", len(lanelets) == len(rn.lanes),
            f"lanelet count {len(lanelets)} == IR lanes {len(rn.lanes)}")
        worst_h = 0.0
        worst_proj = 0.0
        for (tags, members), lane in zip(lanelets, rn.lanes):
            lpts = [nodes[i] for i in ways[members["left"]]]
            rpts = [nodes[i] for i in ways[members["right"]]]
            if len(lpts) != len(rpts) or len(lpts) != len(lane.centerline):
                add("qa.lanelet.shape", False, f"lane {lane.id}: boundary point count mismatch")
                continue
            cl_local = [((a[2] + b[2]) / 2, (a[3] + b[3]) / 2) for a, b in zip(lpts, rpts)]
            ce, cn, _ = gr.local_to_enu(np.array([p[0] for p in cl_local]),
                                        np.array([p[1] for p in cl_local]))
            cl = list(zip(ce, cn))
            worst_h = max(worst_h, _hausdorff(cl, [(p[0], p[1]) for p in lane.centerline]))
            for lat, lon, lx, ly, _ in lpts + rpts:
                e, n, _ = gr.wgs84_to_enu(lat, lon, 0)
                ex, ey, _ = gr.enu_to_local(e, n, 0)
                worst_proj = max(worst_proj, abs(ex - lx), abs(ey - ly))
            ok_tags = tags.get("subtype") == "road" and tags.get("location") == "urban" and "speed_limit" in tags
            if not ok_tags:
                add("qa.lanelet.tags", False, f"lane {lane.id}: missing subtype/location/speed_limit")
        add("qa.lanelet.hausdorff", worst_h <= 0.02, f"centerline Hausdorff max {worst_h:.4f} m (<=0.02)")
        add("qa.lanelet.georef", worst_proj <= 1e-3, f"lat/lon vs local_x/y max err {worst_proj:.6f} m (<=0.001)")
        metrics["lanelet_hausdorff_max_m"] = worst_h
        metrics["lanelet_georef_max_err_m"] = worst_proj
        n_cross = sum(1 for t, _ in rels if t.get("subtype") == "crosswalk")
        n_stop = sum(1 for wt in way_tags.values() if wt.get("type") == "stop_line")
        exp_cross = sum(1 for m in rn.markings if m.kind == "crosswalk")
        exp_stop = sum(1 for m in rn.markings if m.kind == "stop_line")
        add("qa.lanelet.elements", n_cross == exp_cross and n_stop == exp_stop,
            f"crosswalks {n_cross}/{exp_cross}, stop_lines {n_stop}/{exp_stop}")
        # left/right ordering sanity: left boundary must be left of travel direction
        t0, m0 = lanelets[0]
        lp = [nodes[i] for i in ways[m0["left"]]]; rp = [nodes[i] for i in ways[m0["right"]]]
        d = np.array(lp[-1][2:4]) - np.array(lp[0][2:4])
        side = np.array([(rp[0][2] - lp[0][2]), (rp[0][3] - lp[0][3])])
        add("qa.lanelet.leftright", float(d[0] * side[1] - d[1] * side[0]) < 0,
            "right boundary lies to the right of travel (left/right role order)")
    elif rn is not None:
        add("qa.lanelet.file", False, "missing lanelet2_map.osm")

    # 3. projector info
    pi_path = dataset_dir / "map_projector_info.yaml"
    if rn is not None and pi_path.is_file():
        pi = yaml.safe_load(pi_path.read_text("utf-8"))
        ok = (pi["projector_type"] == world.georef.projector
              and abs(pi["map_origin"]["latitude"] - gr.lat) < 1e-12
              and abs(pi["map_origin"]["longitude"] - gr.lon) < 1e-12)
        add("qa.projector", ok, f"map_projector_info.yaml matches georef ({pi['projector_type']})")
    elif rn is not None:
        add("qa.projector", False, "missing map_projector_info.yaml")

    # 4. occupancy: every lane centerline sample must be free
    occ_png = dataset_dir / "occupancy_grid.png"
    occ_yaml = dataset_dir / "occupancy_grid.yaml"
    if rn is not None and occ_png.is_file() and occ_yaml.is_file():
        meta = yaml.safe_load(occ_yaml.read_text("utf-8"))
        img = np.array(Image.open(occ_png))
        res = meta["resolution"]; ox, oy, _ = meta["origin"]
        Hh = img.shape[0]
        bad_pts = 0; total = 0
        for lane in rn.lanes:
            for p in resample_polyline(np.asarray(lane.centerline, float), 1.0):
                lx, ly, _ = gr.enu_to_local(p[0], p[1], 0)
                c = int((lx - ox) / res); r = int(Hh - (ly - oy) / res)
                total += 1
                if not (0 <= r < img.shape[0] and 0 <= c < img.shape[1]) or img[r, c] != 254:
                    bad_pts += 1
        add("qa.occupancy.paths", bad_pts == 0, f"centerline samples on free pixels: {total - bad_pts}/{total}")
        metrics["occupancy_bad_samples"] = bad_pts
    elif rn is not None:
        add("qa.occupancy", False, "missing occupancy grid")

    if "hybrid_graph" in world.extensions:
        from .causal import measure_causal
        try:
            m = measure_causal(world)
            metrics["causal"] = m
            add("qa.causal.frontage", m["core_buildings"] > 0 and m["median_frontage_error_deg"] < 5,
                f"median building-to-street deviation: {m['median_frontage_error_deg']} deg")
            add("qa.causal.support", m["supported_core"] == m["core_buildings"] and
                min(m["plaza"], m["parking"]) > 0, "core building footprints supported on hardscape")
            add("qa.causal.relief", m["misplaced_rough"] == 0 and m["rough_hazards"] > 0,
                f"{m['misplaced_rough']} misplaced physical road defects")
            add("qa.causal.parking", .6 <= m["parking_fraction"] <= .8 and m["parking_max_yaw_deg"] <= 3,
                f"occupied bays {m['parked']}/{m['parking_bays']}, max yaw {m['parking_max_yaw_deg']:.3f} deg")
        except (KeyError, ValueError) as exc:
            add("qa.causal.contract", False, str(exc))

    if "palimpsest" in world.extensions:
        from .palimpsest import measure_palimpsest, check_palimpsest
        try:
            m = measure_palimpsest(world, world_dir)
            metrics["palimpsest"] = m
            for key, ok in check_palimpsest(m).items():
                add(f"qa.palimpsest.{key}", ok, f"{key}: {'PASS' if ok else 'FAIL'} (see metrics.palimpsest)")
        except (KeyError, ValueError, OSError) as exc:
            add("qa.palimpsest.contract", False, str(exc))

    # M10 worlds opt into the visual-semantic foundation gates.  Keeping this
    # conditional preserves the exact M1-M9 QA contract for historical worlds.
    if "m10" in world.extensions or "m11" in world.extensions:
        from .foundation import run_foundation_gates
        fnd, fmetrics = run_foundation_gates(world, world_dir)
        findings.extend(fnd)
        metrics["m10_foundation"] = fmetrics

    if ((dataset_dir / "rover_display/display_map.json").is_file() and
            (dataset_dir / "sim_scenario_anchors.json").is_file()):
        from .causal import rover_roundtrip
        try:
            err = rover_roundtrip(dataset_dir)
            metrics["rover_roundtrip_m"] = err
            add("qa.rover.display", err < .001, f"max anchor WGS84 recovery error {err:.7f} m")
        except (KeyError, ValueError) as exc:
            add("qa.rover.display", False, str(exc))

    # 5. report
    errors = [f for f in findings if f.severity == "error"]
    report = {"world": str(world_dir), "dataset": str(dataset_dir),
              "content_hash": world.meta.generator.params_hash,
              "passed": not errors, "metrics": metrics,
              "findings": [vars(f) for f in findings]}
    atomic_write(dataset_dir / "qa_report.json", json.dumps(report, indent=2, ensure_ascii=False))
    _write_html(dataset_dir / "qa_report.html", report, ortho, sem, dsm, world)
    return report


def _png_b64(arr):
    img = Image.fromarray(arr)
    img.thumbnail((560, 560))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


def _write_html(path, report, ortho, sem, dsm, world):
    rows = "".join(
        f"<tr class='{f['severity']}'><td>{f['code']}</td><td>{f['severity'].upper()}</td><td>{f['message']}</td></tr>"
        for f in report["findings"])
    imgs = ""
    if ortho is not None:
        imgs += f"<div><h3>ortho.tif</h3><img src='data:image/png;base64,{_png_b64(ortho.transpose(1, 2, 0))}'></div>"
    if sem is not None:
        pal = np.zeros((256, 3), np.uint8)
        for c in world.ontology.classes:
            pal[c.stencil] = c.color
        imgs += f"<div><h3>semantic_ortho.tif</h3><img src='data:image/png;base64,{_png_b64(pal[sem])}'></div>"
    if dsm is not None:
        lo, hi = float(dsm.min()), float(dsm.max())
        g = ((dsm - lo) / max(hi - lo, 1e-6) * 255).astype(np.uint8)
        imgs += f"<div><h3>dsm.tif ({lo:.2f}..{hi:.2f} m)</h3><img src='data:image/png;base64,{_png_b64(g)}'></div>"
    badge = "PASS" if report["passed"] else "FAIL"
    color = "#2e7d32" if report["passed"] else "#c62828"
    metrics = "".join(f"<li><b>{k}</b>: {v}</li>" for k, v in report["metrics"].items())
    html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Argus QA report</title>
<style>body{{font-family:system-ui,sans-serif;margin:24px;background:#fafafa}}
table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ddd;padding:6px 10px;font-size:13px;text-align:left}}
tr.error td{{background:#ffebee}}tr.info td{{background:#fff}}.badge{{color:#fff;background:{color};padding:4px 14px;border-radius:6px;font-weight:700}}
.imgs{{display:flex;gap:18px;flex-wrap:wrap}}img{{border:1px solid #ccc;max-width:560px}}</style></head><body>
<h1>Argus QA report <span class="badge">{badge}</span></h1>
<p>world: {report['world']}<br>dataset: {report['dataset']}</p>
<ul>{metrics}</ul><div class="imgs">{imgs}</div>
<h2>Findings</h2><table><tr><th>code</th><th>severity</th><th>message</th></tr>{rows}</table>
</body></html>"""
    atomic_write(path, html)
