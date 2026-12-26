"""Pixel-aligned GeoTIFF trio: ortho.tif (uint8 RGB + hillshade),
semantic_ortho.tif (uint8 class stencil ids), dsm.tif (float32, NoData=-9999).

All three share one north-up UTM affine transform / CRS / grid (WebODM-style).
M1 ortho is an IR top-down rasterization (non-photoreal); photoreal comes in M4.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import rasterio
from rasterio.features import rasterize
from rasterio.transform import from_origin
from shapely import transform as shp_transform

from ...ir.core import WorldSpec
from ...ir.georef import GeoRef
from ...ir.geometry import heightfield_grid, node_footprint, node_z_range, sample_heightfield

DSM_NODATA = -9999.0
SEM_NODATA = 255
# Extra cartographic swatches, independent of the ontology and its stencil budget.
SURFACE_COLORS = {"water": (49, 125, 163), "plaza": (198, 184, 166),
                  "parking": (79, 82, 86), "courtyard_green": (94, 142, 78),
                  "rock": (123, 117, 110), "cone": (245, 75, 12)}
# painter order: later burns overwrite earlier ones
ORDER = {"sidewalk": 1, "curb_border": 2, "grass": 3, "road": 4, "road_marking": 5,
         "crosswalk": 6, "building": 7, "tree": 8, "obstacle": 9, "traffic_sign": 10,
         "lamp": 8, "flowerbed": 7, "bush": 8, "vehicle": 11, "pedestrian": 12, "prop": 7, "bench": 7, "fence": 7,
         "bridge": 7}


def build_raster_bundle(world: WorldSpec, world_dir, gsd: float = 0.1, margin: float = 2.0) -> dict:
    if world.georef is None:
        raise ValueError("geotiff export requires georef")
    gr = GeoRef(world.georef)
    hf = next(n for n in world.nodes if n.geometry is not None and n.geometry.kind == "heightfield")
    h, xmin, ymin, dx, dy = heightfield_grid(world, hf, world_dir)
    sx, sy = hf.geometry.size
    xmax, ymax = xmin + sx, ymin + sy
    corners = [(xmin - margin, ymin - margin), (xmax + margin, ymin - margin),
               (xmax + margin, ymax + margin), (xmin - margin, ymax + margin)]
    utm = np.array([gr.enu_to_utm(x, y) for x, y in corners])
    g = gsd
    umin_x = np.floor(utm[:, 0].min() / g) * g
    umax_x = np.ceil(utm[:, 0].max() / g) * g
    umin_y = np.floor(utm[:, 1].min() / g) * g
    umax_y = np.ceil(utm[:, 1].max() / g) * g
    W = int(round((umax_x - umin_x) / g))
    H = int(round((umax_y - umin_y) / g))
    tf = from_origin(umin_x, umax_y, g, g)
    # pixel centres -> ENU via inverse of the conformal map-frame affine
    cols = umin_x + (np.arange(W) + 0.5) * g - gr.origin_utm[0]
    rows = umax_y - (np.arange(H) + 0.5) * g - gr.origin_utm[1]
    m2inv = np.linalg.inv(gr.map_frame_matrix()[:2, :2])
    CX, CY = cols[None, :], rows[:, None]
    EX = m2inv[0, 0] * CX + m2inv[0, 1] * CY
    EY = m2inv[1, 0] * CX + m2inv[1, 1] * CY
    dtm = sample_heightfield(h, xmin, ymin, dx, dy, EX.ravel(), EY.ravel()).reshape(H, W)
    del EX, EY
    dsm = dtm.copy()
    onto = world.ontology.by_id()
    sem = np.full((H, W), onto["grass"].stencil, dtype=np.uint8)
    swatch = np.zeros((H, W), dtype=np.uint16)
    color_ids = {tag: i for i, tag in enumerate(SURFACE_COLORS, 1)}
    colors = list(SURFACE_COLORS.values())
    material_ids = {}
    if "palimpsest" in world.extensions:
        for m in world.materials:
            colors.append(np.clip(np.round(np.array(m.base_color)*255), 0, 255))
            material_ids[m.id] = len(colors)
    m2 = gr.map_frame_matrix()[:2, :2]
    ox, oy = gr.origin_utm

    def to_utm(coords):
        coords = np.asarray(coords, float)
        out = coords @ m2.T
        out[:, 0] += ox
        out[:, 1] += oy
        return out

    from ...ir.geometry import mesh_world_vertices, rasterize_mesh_top_z
    xs_utm = umin_x + (np.arange(W) + 0.5) * g
    ys_utm = umax_y - (np.arange(H) + 0.5) * g

    def window(left, bottom, right, top):
        # Pixel-aligned, 1-cell halo. Avoid allocating a city-sized mask per bench or stripe.
        c = slice(max(0, int((left-umin_x)/g)-1), max(0, int((right-umin_x)/g)+2))
        r = slice(max(0, int((umax_y-top)/g)-1), max(0, int((umax_y-bottom)/g)+2))
        return r, c

    nodes = [n for n in world.nodes if n.semantic is not None and n.semantic.cls in ORDER]
    # Water under a bridge is not an obstacle on the deck. Paint it before any paving.
    nodes.sort(key=lambda n: 0 if "water" in n.tags else ORDER[n.semantic.cls])
    for n in nodes:
        if n.geometry is not None and n.geometry.kind == "mesh":
            verts, faces = mesh_world_vertices(world, n, world_dir)
            verts[:, :2] = to_utm(verts[:, :2])
            xy = verts[:, :2]
            r, c = window(*xy.min(axis=0), *xy.max(axis=0))
            z_top = rasterize_mesh_top_z(verts, faces, xs_utm[c], ys_utm[r])
            mask = np.isfinite(z_top)
            height = z_top[mask]
        else:
            fp = node_footprint(world, n)
            zr = node_z_range(world, n)
            if fp is None or fp.is_empty or zr is None:
                continue
            fp_utm = shp_transform(fp, to_utm)
            r, c = window(*fp_utm.bounds)
            if not sem[r, c].size:
                continue
            local = from_origin(umin_x + c.start*g, umax_y - r.start*g, g, g)
            mask = rasterize([(fp_utm, 1)], out_shape=sem[r, c].shape, transform=local,
                             fill=0, dtype=np.uint8).astype(bool)
            height = zr[1]
        sem[r, c][mask] = onto[n.semantic.cls].stencil
        # Use the same painter order. A vehicle over a parking slab keeps its own color.
        tag = next((t for t in n.tags if t in color_ids), None)
        tint = 0 if n.semantic.cls == "vehicle" else color_ids.get(tag, 0)
        if n.semantic.cls in ("building", "tree", "bush", "vehicle") and n.material in material_ids:
            tint = material_ids[n.material]
        swatch[r, c][mask] = tint
        patch = dsm[r, c]
        if n.semantic.cls in ("road", "sidewalk", "curb_border", "grass", "road_marking", "crosswalk"):
            patch[mask] = height
        else:
            patch[mask] = np.maximum(patch[mask], height)
    # hillshade from DSM (azimuth 315, altitude 45)
    dzdy, dzdx = np.gradient(dsm, g, g)
    az, alt = np.radians(315.0), np.radians(45.0)
    nx, ny, nz = -dzdx, -dzdy, np.ones_like(dsm)
    norm = np.sqrt(nx * nx + ny * ny + nz * nz)
    lx, ly, lz = np.cos(alt) * np.sin(az), np.cos(alt) * np.cos(az), np.sin(alt)
    shade = np.clip((nx * lx + ny * ly + nz * lz) / norm, 0.0, 1.0)
    shade = 0.72 + 0.28 * shade
    # semantic truth keeps ontology colors; the visual basemap uses a cartographic
    # palette (road asphalt / white markings / grey curbs / green vegetation)
    palette = np.zeros((256, 3), dtype=np.uint8)
    for c in world.ontology.classes:
        palette[c.stencil] = c.color
    viz = dict(road=(62, 62, 66), road_marking=(235, 235, 230), crosswalk=(225, 225, 220),
               sidewalk=(168, 166, 160), curb_border=(120, 120, 118), grass=(110, 160, 95),
               building=(150, 140, 130), tree=(60, 110, 60), obstacle=(200, 110, 40),
               traffic_sign=(210, 190, 60), vehicle=(40, 70, 140), pedestrian=(180, 60, 60))
    viz_palette = palette.copy()
    onto = world.ontology.by_id()
    for cls, col in viz.items():
        if cls in onto:
            viz_palette[onto[cls].stencil] = col
    rgb = viz_palette[sem]
    tinted = swatch != 0
    rgb[tinted] = np.asarray(colors, dtype=np.uint8)[swatch[tinted]-1]
    ortho = np.clip(rgb.astype(np.float32) * shade[..., None], 0, 255).astype(np.uint8)
    return {"transform": tf, "crs": f"EPSG:{world.georef.epsg}", "shape": (H, W), "gsd": g,
            "semantic": sem, "dsm": dsm.astype(np.float32), "dtm": dtm.astype(np.float32),
            "ortho": ortho, "palette": palette, "georef": gr, "bounds_enu": (xmin - margin, ymin - margin, xmax + margin, ymax + margin)}


def write_geotiffs(bundle: dict, out_dir) -> list[Path]:
    out_dir = Path(out_dir)
    H, W = bundle["shape"]
    base = dict(driver="GTiff", width=W, height=H, transform=bundle["transform"],
                crs=bundle["crs"], compress="deflate", tiled=True, blockxsize=256, blockysize=256)
    paths = []
    with rasterio.open(out_dir / "ortho.tif", "w", count=3, dtype="uint8", photometric="RGB", **base) as ds:
        for i in range(3):
            ds.write(bundle["ortho"][..., i], i + 1)
    paths.append(out_dir / "ortho.tif")
    with rasterio.open(out_dir / "semantic_ortho.tif", "w", count=1, dtype="uint8", nodata=SEM_NODATA, **base) as ds:
        ds.write(bundle["semantic"], 1)
        pal = bundle["palette"]
        ds.write_colormap(1, {int(s): (int(pal[s][0]), int(pal[s][1]), int(pal[s][2]), 255)
                              for s in np.unique(bundle["semantic"])})
    paths.append(out_dir / "semantic_ortho.tif")
    with rasterio.open(out_dir / "dsm.tif", "w", count=1, dtype="float32", nodata=DSM_NODATA, **base) as ds:
        ds.write(bundle["dsm"], 1)
    paths.append(out_dir / "dsm.tif")
    return paths
