"""Lanelet2 OSM export, directly loadable by Autoware lanelet2_map_loader.

Locked conventions (verified against lanelet2 / autoware_core sources):
- nodes carry consistent lat/lon AND local_x/local_y (exact UTM minus origin UTM,
  == lanelet2 UtmProjector(useOffset=true) used for projector_type LocalCartesianUTM);
- relation members: role left then right; subtype=road, location=urban, one_way=yes;
- speed_limit: bare number parsed as km/h by lanelet2 (Attribute.cpp getUnit);
- crosswalks: multipolygon relations subtype=crosswalk with closed outer way;
- stop lines: ways tagged type=stop_line.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

from ...ir.core import WorldSpec
from ...ir.georef import GeoRef
from ...ir.geometry import lane_boundaries
from ...utils import atomic_write


def export_lanelet2(world: WorldSpec, out_dir) -> list[Path]:
    if world.georef is None:
        raise ValueError("lanelet2 export requires georef")
    out_dir = Path(out_dir)
    gr = GeoRef(world.georef)
    rn = world.road_network()
    osm = ET.Element("osm", {"version": "0.6", "generator": "argus2"})
    ids = {"node": 0, "way": 100000, "rel": 200000}

    def nid(kind):
        ids[kind] += 1
        return ids[kind]

    def add_node(x, y, z):
        i = nid("node")
        lat, lon, _ = gr.enu_to_wgs84(x, y, z)
        lx, ly, _ = gr.enu_to_local(x, y, z)
        el = ET.SubElement(osm, "node", {"id": str(i), "lat": f"{lat:.10f}", "lon": f"{lon:.10f}", "visible": "true"})
        for k, v in (("local_x", f"{lx:.4f}"), ("local_y", f"{ly:.4f}"), ("ele", f"{z:.3f}")):
            ET.SubElement(el, "tag", {"k": k, "v": v})
        return i

    def add_way(points, tags):
        i = nid("way")
        el = ET.SubElement(osm, "way", {"id": str(i), "visible": "true"})
        for x, y, z in points:
            ET.SubElement(el, "nd", {"ref": str(add_node(x, y, z))})
        for k, v in tags.items():
            ET.SubElement(el, "tag", {"k": k, "v": str(v)})
        return i

    for lane in rn.lanes:
        left, right = lane_boundaries(lane)
        lw = add_way(left, {"type": "line_thin", "subtype": "solid"})
        rw = add_way(right, {"type": "line_thin",
                             "subtype": "dashed" if lane.right_neighbor else "solid"})
        i = nid("rel")
        el = ET.SubElement(osm, "relation", {"id": str(i), "visible": "true"})
        ET.SubElement(el, "member", {"type": "way", "ref": str(lw), "role": "left"})
        ET.SubElement(el, "member", {"type": "way", "ref": str(rw), "role": "right"})
        tags = {"type": "lanelet", "subtype": "road", "location": "urban", "one_way": "yes",
                "speed_limit": str(int(round(lane.speed_limit_mps * 3.6))), "participant:vehicle": "yes"}
        if lane.turn_direction:
            tags["turn_direction"] = lane.turn_direction
        for k, v in tags.items():
            ET.SubElement(el, "tag", {"k": k, "v": v})

    for m in rn.markings:
        if m.kind == "crosswalk":
            # OSM closed way: first and last nd must reference the SAME node id,
            # otherwise lanelet2 io does not recognise the polygon as an Area.
            pts = [(p[0], p[1], 0.0) for p in m.polyline]
            node_ids = [add_node(x, y, z) for x, y, z in pts]
            ow = nid("way")
            el = ET.SubElement(osm, "way", {"id": str(ow), "visible": "true"})
            for ref in node_ids + [node_ids[0]]:
                ET.SubElement(el, "nd", {"ref": str(ref)})
            # NO area=yes tag: lanelet2 loadWays routes area-tagged ways into
            # polygons_, and getOuterRing only assembles rings from lineStrings_.
            i = nid("rel")
            el = ET.SubElement(osm, "relation", {"id": str(i), "visible": "true"})
            ET.SubElement(el, "member", {"type": "way", "ref": str(ow), "role": "outer"})
            for k, v in {"type": "multipolygon", "subtype": "crosswalk", "participant:pedestrian": "yes"}.items():
                ET.SubElement(el, "tag", {"k": k, "v": v})
        elif m.kind == "stop_line":
            add_way([(p[0], p[1], 0.0) for p in m.polyline], {"type": "stop_line"})

    ET.indent(osm, space="  ")
    osm_path = out_dir / "lanelet2_map.osm"
    atomic_write(osm_path, '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(osm, encoding="unicode"))
    yaml_path = out_dir / "map_projector_info.yaml"
    atomic_write(yaml_path, yaml.safe_dump(gr.projector_info(), sort_keys=False, allow_unicode=True))
    return [osm_path, yaml_path]
