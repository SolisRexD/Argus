"""Real lanelet2 C++ load verification of an Argus-exported OSM map (run in WSL with ROS sourced).
Usage: python3 lanelet2_load_check.py <osm_path> <lat> <lon> <alt>  -> JSON on stdout
"""
import json
import sys

import lanelet2
from lanelet2.core import GPSPoint
from lanelet2.projection import UtmProjector

path, lat, lon, alt = sys.argv[1], float(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4])
origin = GPSPoint(lat, lon, alt)
# Autoware LocalCartesianUTM == UtmProjector with origin offset (useOffset=True)
projector = UtmProjector(origin, True, False)
m = lanelet2.io.load(path, projector)
out = {"lanelets": [], "areas": [], "linestrings": []}
for ll in m.laneletLayer:
    cl = [(p.x, p.y, p.z) for p in ll.centerline]
    out["lanelets"].append({
        "id": ll.id,
        "subtype": ll.attributes.get("subtype", ""),
        "location": ll.attributes.get("location", ""),
        "one_way": ll.attributes.get("one_way", ""),
        "speed_limit": ll.attributes.get("speed_limit", ""),
        "turn_direction": ll.attributes.get("turn_direction", ""),
        "centerline_local": cl,
        "left_len": len(ll.leftBound), "right_len": len(ll.rightBound),
    })
for a in m.areaLayer:
    out["areas"].append({"id": a.id, "subtype": a.attributes.get("subtype", "")})
for ls in m.lineStringLayer:
    t = ls.attributes.get("type", "")
    if t in ("stop_line", "line_thin"):
        out["linestrings"].append({"id": ls.id, "type": t, "subtype": ls.attributes.get("subtype", ""),
                                   "n": len(ls)})
out["counts"] = {"lanelet": len(m.laneletLayer), "area": len(m.areaLayer),
                 "linestring": len(m.lineStringLayer), "point": len(m.pointLayer)}
print(json.dumps(out))