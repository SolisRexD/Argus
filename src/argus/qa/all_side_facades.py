"""Measure secondary openings in the local frame of each load-bearing mass."""
from collections import defaultdict

import numpy as np
from shapely import STRtree
from shapely.geometry import LineString, Polygon

from ..ir.geometry import chain_scale, node_footprint, node_z_range
from ..utils import quat_to_matrix
from ..validators import Finding


def gate_all_side_facades(world, world_dir=None):
    """Check wall contact, exposed spans, reveal depth, frame and sill geometry.

    Roles group the solids. No published window counts, occupancy flags or
    claimed clearances participate in the measurements.
    """
    code = "gate_all_side_facades"
    findings = []
    solids, owners = [], []
    details, bases, frontage = defaultdict(list), {}, defaultdict(list)
    for n in world.nodes:
        if not n.semantic:
            continue
        attrs = n.semantic.attributes
        owner = attrs.get("building_id")
        if "building_body" in n.tags:
            solids.append(n)
            owners.append(n.id)
        elif {"wing_-1", "wing_1", "annex", "recess"}.intersection(n.tags):
            solids.append(n)
            owners.append(owner)
        elif "court" in n.tags:
            bases[owner] = node_z_range(world, n)[1]
        elif "facade_plinth" in n.tags or "facade_door" in n.tags:
            frontage[owner].append(n)
        elif attrs.get("elevation"):
            details[attrs["elevation"]].append(n)

    def error(label, msg):
        findings.append(Finding(code, "error", f"{label}: {msg}"))

    stats = dict(buildings=0, elevations=0, plinths=0, windows=0,
                 eligible_elevations=0, glazed_elevations=0, blind_elevations=0,
                 wing_elevations=0, stepped_elevations=0)
    depths = []
    tree = STRtree([node_footprint(world, n) for n in solids])
    for node, owner in zip(solids, owners):
        if owner not in bases or getattr(node.geometry, "shape", None) != "box":
            error(node.id, "missing grade or structural solid")
            continue
        t, q = world.world_pose(node)
        u, v = quat_to_matrix(q)[:2, :2].T
        w, d, h = chain_scale(world, node)*node.geometry.size
        upper = "recess" in node.tags
        base = float(t[2]-h/2) if upper else bases[owner]
        height = float(t[2]+h/2-base)
        principal = "building_body" in node.tags
        if principal:
            stats["buildings"] += 1
            # M11's door interrupts the front plinth. Both shoulders must
            # span from their respective outer corners up to the door jambs.
            front = frontage[owner]
            plinths = [n for n in front if "facade_plinth" in n.tags and n.material == "facade_plinth"]
            doors = [n for n in front if "facade_door" in n.tags]
            if len(plinths) != 2 or len(doors) != 1:
                error(node.id, "missing entrance plinth")
            else:
                def span(n):
                    x = (np.asarray(node_footprint(world, n).exterior.coords) - t[:2]) @ u
                    return min(x), max(x)
                left, right = sorted(map(span, plinths))
                l, r = span(doors[0])
                if max(abs(left[0]+w/2), abs(right[1]-w/2), abs(l-left[1]), abs(r-right[0])) > .10:
                    error(node.id, "discontinuous entrance plinth")

        sides = [("east", u, w, d), ("west", -u, w, d), ("rear", v, d, w)]
        if upper:
            sides.append(("front", -v, d, w))
        for side, outward, depth, length in sides:
            label = f"{node.id}_{side}"
            tangent = np.array([-outward[1], outward[0]])
            origin = t[:2] + depth/2*outward
            axes = np.eye(3)
            axes[:2, :2] = np.stack((tangent, outward))
            # Intersect the back wall with the real wing footprints. This
            # also recovers an asymmetric farmhouse annex without assuming
            # a courtyard width from the generator.
            lo, hi = -length/2, length/2
            if principal and side == "rear":
                line = LineString([origin+x*tangent+.01*outward for x in (lo, hi)])
                for k in tree.query(line, predicate="intersects"):
                    if owners[k] == owner:
                        line = line.difference(tree.geometries[k])
                # Coincident wing / wall corners can leave zero-length slivers
                # after transforming the boxes from the lot's local frame.
                if line.geom_type == "MultiLineString":
                    spans = [s for s in line.geoms if s.length > .001]
                    if len(spans) == 1:
                        line = spans[0]
                if line.is_empty or line.geom_type != "LineString":
                    error(label, "unexpected courtyard outline")
                    continue
                lo, hi = (np.asarray(line.coords)[[0, -1]] - origin) @ tangent
            stats["elevations"] += 1
            stats["wing_elevations"] += int("wing_1" in node.tags or "wing_-1" in node.tags)
            stats["stepped_elevations"] += int(upper)
            parts = defaultdict(list)
            for part in details.pop(label, ()):
                if (getattr(part.geometry, "shape", None) != "box"
                        or part.semantic.attributes.get("building_id") != owner
                        or "facade_detail" not in part.tags or part.semantic.cls != "building"):
                    error(part.id, "invalid secondary solid or building owner")
                    continue
                pt, pq = world.world_pose(part)
                c = axes @ (pt - np.array([*origin, base]))
                half = np.abs(axes @ quat_to_matrix(pq)) @ (chain_scale(world, part)*part.geometry.size)/2
                for role in part.tags:
                    if role.startswith("secondary_"):
                        parts[role[10:]].append((c-half, c+half, part.material))
            if len(parts["plinth"]) != 1:
                error(label, "missing continuous plinth")
                continue
            a, b, mat = parts["plinth"][0]
            if (mat != "facade_plinth" or a[0] > lo+.001 or b[0] < hi-.001
                    or a[0] < lo-.30 or b[0] > hi+.30 or abs(a[1]) > .001 or b[1] < .15
                    or a[2] > .001 or b[2] < (.10 if upper else .60)):
                error(label, "plinth does not span and abut the base")
            else:
                stats["plinths"] += 1

            def clear(x0, x1, distance):
                poly = Polygon([origin+x*tangent+y*outward for x, y in
                                [(x0, .01), (x1, .01), (x1, distance), (x0, distance)]])
                return not any(owners[k] != owner for k in tree.query(poly, predicate="intersects"))

            # Reconstruct the bay grid from the measured envelope. The 0.5 m
            # allowance covers the two opposing projecting sill courses.
            count = max(1, round((b[0]-a[0])/4.55))
            pitch = (b[0]-a[0])/count
            radius = min(1.04, pitch*.26)
            expected = [x for x in a[0]+(np.arange(count)+.5)*pitch
                        if clear(x-radius, x+radius, 4.5)]
            panes = parts["glass"]
            stats["eligible_elevations"] += bool(expected)
            stats["blind_elevations"] += not expected
            stats["glazed_elevations"] += bool(panes)
            stats["windows"] += len(panes)
            floors = max(1, round(height/3.25))
            if len(parts["course"]) < floors-1:
                error(label, "missing belt courses")
            # Require a pane in every free bay at every storey.
            for x in expected:
                for floor in range(floors):
                    if not any(l[0] < x < r[0] and floor < (l[2]+r[2])*.5*floors/height < floor+1
                               for l, r, _ in panes):
                        error(label, f"open bay at {x:.2f} m, storey {floor} is blank")
            for l, r, glass in panes:
                if (glass != "window_glass" or not clear(l[0], r[0], 4.0)
                        or abs(l[1]) > .001 or r[1]-l[1] < .01
                        or r[0]-l[0] < .55 or r[2]-l[2] < .40):
                    error(label, "invalid, detached or obstructed pane")
                    continue
                jambs = [(p, q) for p, q, m in parts["jamb"] if m == "facade_frame"
                         and p[2] <= l[2]+.001 and q[2] >= r[2]-.001 and q[1] > r[1]]
                if not (any(abs(q[0]-l[0]) <= .001 for p, q in jambs)
                        and any(abs(p[0]-r[0]) <= .001 for p, q in jambs)):
                    error(label, "missing 3D window frame")
                if not any(abs(q[2]-l[2]) <= .001 and p[0] < l[0] and q[0] > r[0]
                           and q[1] >= .20 for p, q, _ in parts["sill"]):
                    error(label, "missing projecting sill")
                piers = parts["pier"]
                reveal = min((q[1] for _, q, _ in piers), default=0.)-r[1]
                depths.append(float(reveal))
                if reveal < .14 or any(p[0] < r[0]-.001 and q[0] > l[0]+.001
                                        and p[2] < r[2]-.001 and q[2] > l[2]+.001
                                        for p, q, _ in piers+parts["apron"]):
                    error(label, "flush or covered glazing")
    if details or not stats["buildings"]:
        error("buildings", "missing bodies or orphaned elevations")
    stats.update(min_recess_m=min(depths, default=None), failures=len(findings))
    findings.append(Finding(code, "info", f"{stats['elevations']} secondary elevations", stats))
    return findings, stats
