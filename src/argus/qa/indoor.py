"""Indoor hard gates (M3b): zero furniture/wall penetration, door clear width and
swing-sector freedom, room connectivity (single & duplex), OVON re-verification."""
from __future__ import annotations

from shapely.geometry import Point, Polygon

from ..ir.geometry import node_footprint, node_z_range
from ..ir.io import load_world
from ..oracles import Oracles

FURNITURE = {"table", "chair", "sofa", "bed", "cabinet", "shelf", "appliance", "lamp", "prop"}


def qa_indoor(world_dir, episodes=None) -> list[dict]:
    world = load_world(world_dir)
    oracles = Oracles(world, world_dir)
    il = world.extensions["indoor_layout"]
    out = []

    def add(code, ok, msg):
        out.append({"code": code, "severity": "info" if ok else "error", "message": msg})

    furn = [n for n in world.nodes if n.semantic and n.semantic.cls in FURNITURE and n.geometry is not None]
    walls = [n for n in world.nodes if n.semantic and n.semantic.cls == "wall" and n.geometry is not None]
    fps = {n.id: node_footprint(world, n) for n in furn + walls}
    zrs = {n.id: node_z_range(world, n) for n in furn + walls}
    bad = 0
    for i, a in enumerate(furn):
        for b in furn[i + 1:] + walls:
            fa, fb = fps[a.id], fps[b.id]
            za, zb = zrs[a.id], zrs[b.id]
            if fa is None or fb is None or za is None or zb is None:
                continue
            if za[1] <= zb[0] + 1e-6 or zb[1] <= za[0] + 1e-6:
                continue  # touching (on-support) is not penetration
            if fa.intersection(fb).area > 1e-6:
                bad += 1
                add("indoor.penetration", False, f"{a.id} intersects {b.id}")
    add("indoor.penetration", bad == 0, f"furniture/wall pairwise penetrations: {bad}")
    narrow = [o for o in il["openings"] if o["kind"] == "door" and o["width_m"] < 0.85]
    add("indoor.door_width", not narrow, f"doors below 0.85 m: {len(narrow)}")
    swing_bad = 0
    for o in il["openings"]:
        if not o["swing_poly"]:
            continue
        sp = Polygon(o["swing_poly"])
        for n in furn:
            fp = fps[n.id]
            if fp is not None and sp.intersection(fp).area > 1e-6:
                swing_bad += 1
                add("indoor.swing", False, f"furniture {n.id} inside door swing {o['wall_id']}")
    add("indoor.swing", swing_bad == 0, f"swing-sector intrusions: {swing_bad}")
    nav = oracles.navmesh
    rooms = il["rooms"]
    centers = {}
    for r in rooms:
        xs = [p[0] for p in r["polygon"]]; ys = [p[1] for p in r["polygon"]]
        poly = Polygon(r["polygon"])
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        candidate = (cx, cy, r["z_floor"])
        if not nav.walkable(candidate[0], candidate[1], z=candidate[2]):
            # Furniture may legitimately cover a room centroid. Connectivity is a
            # property of the room's free space, not of that single arithmetic point.
            import numpy as np
            step = nav.res
            pts = [(x, y, r["z_floor"]) for x in np.arange(min(xs) + step, max(xs), step)
                   for y in np.arange(min(ys) + step, max(ys), step)
                   if poly.covers(Point(x, y)) and nav.walkable(x, y, z=r["z_floor"])]
            if not pts:
                centers[r["room_id"]] = candidate  # path() reports the hard failure
                continue
            candidate = min(pts, key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2)
        centers[r["room_id"]] = candidate
    unreachable = 0
    ids = list(centers)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if nav.path(centers[a], centers[b]) is None:
                unreachable += 1
                add("indoor.connectivity", False, f"{a} -> {b} unreachable")
    add("indoor.connectivity", unreachable == 0, f"room pairs unreachable: {unreachable}/{len(ids)*(len(ids)-1)//2}")
    if episodes:
        bad_ep = 0
        for ep in episodes:
            vp = ep["goal_viewpoint"]
            ok = nav.walkable(vp[0], vp[1], z=vp[2]) and nav.path(ep["start"], vp) is not None
            if not ok:
                bad_ep += 1
                add("indoor.ovon", False, f"{ep['task_id']} viewpoint unreachable")
        add("indoor.ovon", bad_ep == 0, f"OVON episodes re-verified: {len(episodes) - bad_ep}/{len(episodes)}")
    return out
