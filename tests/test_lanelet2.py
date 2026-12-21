"""Lanelet2 export: Autoware-loadable structure + IR consistency."""
import xml.etree.ElementTree as ET

import numpy as np
import yaml
from shapely.geometry import LineString

from argus.ir.georef import GeoRef


def _parse(dataset_dir):
    root = ET.parse(dataset_dir / "lanelet2_map.osm").getroot()
    nodes = {}
    for el in root.findall("node"):
        tags = {t.get("k"): t.get("v") for t in el.findall("tag")}
        nodes[el.get("id")] = dict(lat=float(el.get("lat")), lon=float(el.get("lon")),
                                   lx=float(tags["local_x"]), ly=float(tags["local_y"]))
    ways = {el.get("id"): [nd.get("ref") for nd in el.findall("nd")] for el in root.findall("way")}
    way_tags = {el.get("id"): {t.get("k"): t.get("v") for t in el.findall("tag")} for el in root.findall("way")}
    rels = []
    for el in root.findall("relation"):
        tags = {t.get("k"): t.get("v") for t in el.findall("tag")}
        members = {m.get("role"): m.get("ref") for m in el.findall("member")}
        rels.append((tags, members))
    return nodes, ways, way_tags, rels


def test_lanelet_structure(world_pkg, dataset_dir):
    w, _ = world_pkg
    rn = w.road_network()
    nodes, ways, way_tags, rels = _parse(dataset_dir)
    lanelets = [(t, m) for t, m in rels if t.get("type") == "lanelet"]
    assert len(lanelets) == len(rn.lanes)
    for tags, members in lanelets:
        assert tags["subtype"] == "road" and tags["location"] == "urban"
        assert tags["one_way"] == "yes" and int(tags["speed_limit"]) == 30
        assert "left" in members and "right" in members
        assert len(ways[members["left"]]) == len(ways[members["right"]])
    cross = [t for t, _ in rels if t.get("subtype") == "crosswalk"]
    stops = [t for t in way_tags.values() if t.get("type") == "stop_line"]
    assert len(cross) == sum(1 for m in rn.markings if m.kind == "crosswalk") == 4
    assert len(stops) == sum(1 for m in rn.markings if m.kind == "stop_line") == 4


def test_georef_consistency_and_hausdorff(world_pkg, dataset_dir):
    w, _ = world_pkg
    gr = GeoRef(w.georef)
    nodes, ways, _, rels = _parse(dataset_dir)
    lanelets = [(t, m) for t, m in rels if t.get("type") == "lanelet"]
    worst_h = worst_p = 0.0
    for (_, members), lane in zip(lanelets, w.road_network().lanes):
        lp = [nodes[i] for i in ways[members["left"]]]
        rp = [nodes[i] for i in ways[members["right"]]]
        cl_local = [((a["lx"] + b["lx"]) / 2, (a["ly"] + b["ly"]) / 2) for a, b in zip(lp, rp)]
        ce, cn, _ = gr.local_to_enu(np.array([p[0] for p in cl_local]), np.array([p[1] for p in cl_local]))
        worst_h = max(worst_h, LineString(list(zip(ce, cn))).hausdorff_distance(
            LineString([(p[0], p[1]) for p in lane.centerline])))
        for nd in lp + rp:
            e, n, _ = gr.wgs84_to_enu(nd["lat"], nd["lon"], 0)
            ex, ey, _ = gr.enu_to_local(e, n, 0)
            worst_p = max(worst_p, abs(ex - nd["lx"]), abs(ey - nd["ly"]))
    assert worst_h <= 0.02
    assert worst_p <= 1e-3


def test_left_right_order(world_pkg, dataset_dir):
    w, _ = world_pkg
    nodes, ways, _, rels = _parse(dataset_dir)
    for _, members in [(t, m) for t, m in rels if t.get("type") == "lanelet"]:
        lp = [nodes[i] for i in ways[members["left"]]]
        rp = [nodes[i] for i in ways[members["right"]]]
        d = np.array([lp[-1]["lx"] - lp[0]["lx"], lp[-1]["ly"] - lp[0]["ly"]])
        side = np.array([rp[0]["lx"] - lp[0]["lx"], rp[0]["ly"] - lp[0]["ly"]])
        assert d[0] * side[1] - d[1] * side[0] < 0  # right boundary is right of travel


def test_projector_info(world_pkg, dataset_dir):
    w, _ = world_pkg
    pi = yaml.safe_load((dataset_dir / "map_projector_info.yaml").read_text("utf-8"))
    assert pi["projector_type"] == "LocalCartesianUTM"
    assert pi["vertical_datum"] == "WGS84"
    assert pi["map_origin"]["latitude"] == w.georef.origin_wgs84.lat
    assert pi["map_origin"]["longitude"] == w.georef.origin_wgs84.lon
