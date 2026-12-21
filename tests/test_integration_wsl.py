"""Optional real-engine integration tests (WSL2 Ubuntu-24.04 + ROS 2 Jazzy).

Auto-skip when WSL or the ROS/gz/lanelet2 toolchain is absent, so the core
suite stays runnable anywhere. Locked facts verified here:
  * lanelet2 C++ (1.2.3) loads our OSM with Autoware's LocalCartesianUTM
    projector: lanelet/area/stop_line counts, tags, centerline geometry;
  * Gazebo NavSat publishes the true lat/lon of a known world pose only when
    spherical_coordinates/heading_deg carries the FRAME rotation sign.
"""
import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from shapely.geometry import LineString

from argus.adapters import get_adapter
from argus.ir.georef import GeoRef
from argus.ir.geometry import lane_boundaries

WSL = shutil.which("wsl")
pytestmark = pytest.mark.skipif(WSL is None, reason="WSL not available")
DISTRO = "Ubuntu-24.04"


def wsl_bash(script: str, timeout=240):
    return subprocess.run([WSL, "-d", DISTRO, "--", "bash", "-c", script],
                          capture_output=True, text=True, timeout=timeout)


def win2wsl(p) -> str:
    p = Path(p).resolve()
    drive = p.drive[0].lower()
    return f"/mnt/{drive}/" + p.relative_to(p.anchor).as_posix()


@pytest.fixture(scope="module")
def ros_env():
    r = wsl_bash("test -f /opt/ros/jazzy/setup.bash && echo YES")
    if "YES" not in r.stdout:
        pytest.skip("ROS 2 jazzy not installed in WSL")
    return True


def test_lanelet2_real_cpp_load(world_pkg, dataset_dir, ros_env):
    w, _ = world_pkg
    rn = w.road_network()
    gr = GeoRef(w.georef)
    src = Path(__file__).resolve().parents[1] / ".agent-workbench" / "tools" / "lanelet2_load_check.cpp"
    script = f"""
source /opt/ros/jazzy/setup.bash

g++ -std=c++17 -O1 -I/opt/ros/jazzy/include -I/usr/include/eigen3 {win2wsl(src)} \
  -o /tmp/lanelet2_load_check -L/opt/ros/jazzy/lib/x86_64-linux-gnu -llanelet2_core -llanelet2_io -llanelet2_projection \
  -Wl,-rpath,/opt/ros/jazzy/lib/x86_64-linux-gnu 2>/tmp/ll2_build.err || {{ cat /tmp/ll2_build.err; exit 3; }}
/tmp/lanelet2_load_check {win2wsl(dataset_dir / 'lanelet2_map.osm')} \
  {gr.lat} {gr.lon} {gr.alt}
"""
    r = wsl_bash(script)
    if r.returncode == 3:
        pytest.skip("lanelet2 C++ build deps missing in WSL")
    assert r.returncode == 0, r.stderr[-800:]
    d = json.loads(r.stdout)
    assert d["counts"]["lanelet"] == len(rn.lanes)
    assert d["counts"]["area"] == sum(1 for m in rn.markings if m.kind == "crosswalk")
    assert len(d["stop_lines"]) == sum(1 for m in rn.markings if m.kind == "stop_line")
    assert all(a["subtype"] == "crosswalk" for a in d["areas"])
    # C++ LaneletLayer is unordered; exporter assigns relation ids in lane order
    by_id = {ll["id"]: ll for ll in d["lanelets"]}
    worst_bound = worst_cl = 0.0

    def haus(a, b):
        return LineString(a).hausdorff_distance(LineString(b))

    for i, lane in enumerate(rn.lanes):
        ll = by_id[200001 + i]
        assert ll["subtype"] == "road" and ll["location"] == "urban"
        assert ll["one_way"] == "yes" and ll["speed_limit"] == str(int(round(lane.speed_limit_mps * 3.6)))
        left, right = lane_boundaries(lane)
        for key, expect in (("left_local", left), ("right_local", right)):
            got = ll[key]
            ge, gn, _ = gr.local_to_enu([p[0] for p in got], [p[1] for p in got])
            g2 = list(zip(ge, gn))
            e2 = [(p[0], p[1]) for p in expect]
            # lanelet2 may flip bound orientation; geometry is what matters
            worst_bound = max(worst_bound, min(haus(g2, e2), haus(g2, e2[::-1])))
        cl = ll["centerline_local"]
        ce, cn, _ = gr.local_to_enu([p[0] for p in cl], [p[1] for p in cl])
        worst_cl = max(worst_cl, haus(list(zip(ce, cn)), [(p[0], p[1]) for p in lane.centerline]))
    assert worst_bound <= 0.02, f"loaded boundaries deviate {worst_bound} m from IR"
    # lanelet2 recomputes centerlines by arc-length pairing of the bounds, so on
    # tight junction curves its centerline may slide along the curve (~0.3 m);
    # boundaries are the exported truth and are locked at 2 cm above.
    assert worst_cl <= 0.5, f"loaded centerline deviates {worst_cl} m from IR"


def test_navsat_heading_sign(world_pkg, tmp_path, ros_env):
    w, wd = world_pkg
    gr = GeoRef(w.georef)
    out = tmp_path / "build"
    get_adapter("gazebo").compile(w, wd, out)
    sdf = ET.parse(out / "gazebo" / "world.sdf").getroot()
    heading = float(sdf.find(".//spherical_coordinates/heading_deg").text)
    assert heading == pytest.approx(gr.heading_deg, abs=1e-6)
    probe_enu = (30.0, 40.0, 2.0)
    pose = gr.map_frame_matrix() @ __import__("numpy").array(probe_enu)
    exp_lat, exp_lon, _ = gr.enu_to_wgs84(*probe_enu)
    wrapper = tmp_path / "wrapper.sdf"
    wrapper.write_text(f"""<?xml version="1.0"?>
<sdf version="1.10"><world name="sign_check">
<physics name="1ms" type="ignored"><max_step_size>0.001</max_step_size><real_time_factor>1.0</real_time_factor></physics>
<plugin filename="gz-sim-physics-system" name="gz::sim::systems::Physics"/>
<plugin filename="gz-sim-sensors-system" name="gz::sim::systems::Sensors"><render_engine>ogre2</render_engine></plugin>
<plugin filename="gz-sim-navsat-system" name="gz::sim::systems::NavSat"/>
<spherical_coordinates><surface_model>EARTH_WGS84</surface_model>
<world_frame_orientation>ENU</world_frame_orientation>
<latitude_deg>{gr.lat:.10f}</latitude_deg><longitude_deg>{gr.lon:.10f}</longitude_deg>
<elevation>{gr.alt}</elevation><heading_deg>{heading:.6f}</heading_deg></spherical_coordinates>
<include><uri>model://argus_world</uri></include>
<model name="probe"><static>true</static><pose>{pose[0]:.6f} {pose[1]:.6f} {pose[2]:.6f} 0 0 0</pose>
<link name="l"><sensor name="navsat" type="navsat"><always_on>true</always_on>
<update_rate>10</update_rate><topic>/navsat</topic></sensor></link></model>
</world></sdf>
""", encoding="utf-8")
    script = f"""
source /opt/ros/jazzy/setup.bash
command -v gz >/dev/null || exit 3
export GZ_SIM_RESOURCE_PATH={win2wsl(out / 'gazebo')}
gz sim -s -r {win2wsl(wrapper)} > /tmp/gz_sign.log 2>&1 &
PID=$!
sleep 6
timeout 8 gz topic -e -t /navsat > /tmp/navsat_sign.txt 2>&1
kill -9 $PID 2>/dev/null
pkill -9 -P $PID 2>/dev/null
sleep 1
grep -m1 latitude_deg /tmp/navsat_sign.txt
grep -m1 longitude_deg /tmp/navsat_sign.txt
"""
    r = wsl_bash(script)
    if r.returncode == 3:
        pytest.skip("gz not available in WSL")
    lat = lon = None
    for line in r.stdout.splitlines():
        if "latitude_deg" in line:
            lat = float(line.split(":")[1])
        if "longitude_deg" in line:
            lon = float(line.split(":")[1])
    assert lat is not None and lon is not None, r.stdout + r.stderr
    assert abs(lat - exp_lat) < 5e-7, f"NavSat lat off by {abs(lat - exp_lat)} deg (heading sign?)"
    assert abs(lon - exp_lon) < 5e-7, f"NavSat lon off by {abs(lon - exp_lon)} deg (heading sign?)"
