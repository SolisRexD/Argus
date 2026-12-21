"""Gazebo SDF + Blender build kit compile checks."""
import json
import math
import py_compile
import xml.etree.ElementTree as ET

import pytest

from argus.adapters import get_adapter
from argus.ir.georef import GeoRef


@pytest.fixture(scope="module")
def builds(world_pkg, tmp_path_factory):
    w, wd = world_pkg
    out = tmp_path_factory.mktemp("builds")
    get_adapter("gazebo").compile(w, wd, out)
    get_adapter("blender").compile(w, wd, out)
    return w, out


def test_sdf_structure(builds):
    w, out = builds
    root = ET.parse(out / "gazebo" / "world.sdf").getroot()
    assert root.tag == "sdf" and root.get("version") == "1.10"
    model = ET.parse(out / "gazebo" / "argus_world" / "model.sdf").getroot()
    links = model.findall(".//link")
    n_geom = sum(1 for n in w.nodes if n.geometry is not None)
    assert len(links) == n_geom
    assert (out / "gazebo" / "argus_world" / "meshes" / "terrain.obj").is_file()
    sem = json.loads((out / "gazebo" / "semantics.json").read_text("utf-8"))
    assert len(sem) == n_geom
    assert all(v["stencil"] >= 1 for v in sem.values())


def test_spherical_coordinates_convergence(builds):
    w, out = builds
    gr = GeoRef(w.georef)
    sc = ET.parse(out / "gazebo" / "world.sdf").getroot().find(".//spherical_coordinates")
    assert float(sc.findtext("latitude_deg")) == pytest.approx(gr.lat, abs=1e-9)
    assert float(sc.findtext("longitude_deg")) == pytest.approx(gr.lon, abs=1e-9)
    heading = float(sc.findtext("heading_deg"))
    assert heading == pytest.approx(-gr.convergence_deg, abs=1e-3)
    assert heading != 0.0  # must be explicitly computed, not defaulted


def test_sdf_poses_in_map_frame(builds):
    """A known ENU point must land at k*Rz(alpha)*p in the SDF (grid-aligned frame)."""
    w, out = builds
    gr = GeoRef(w.georef)
    model = ET.parse(out / "gazebo" / "argus_world" / "model.sdf").getroot()
    ego = next(n for n in w.nodes if n.id == "ego")
    link = model.find(f".//link[@name='ego']")
    pose = [float(v) for v in link.findtext("pose").split()]
    t, _ = w.world_pose(ego)
    expect = gr.map_frame_matrix() @ t
    assert abs(pose[0] - expect[0]) < 1e-4 and abs(pose[1] - expect[1]) < 1e-4


def test_blender_kit(builds):
    w, out = builds
    kit = out / "blender"
    assert (kit / "build_blender.py").is_file()
    assert (kit / "world_spec.json").is_file()
    assert (kit / "attachments" / "terrain.f32.npy").is_file()
    py_compile.compile(str(kit / "build_blender.py"), doraise=True)


def test_unimplemented_adapters_explicit():
    from argus.adapters.base import UnsupportedWorld
    with pytest.raises(UnsupportedWorld, match="Milestone"):
        get_adapter("ue5")


def test_terrain_obj_triangles_and_normals(builds):
    """Regression: quads without normals crashed DART/ODE in real gz sim (WSL smoke)."""
    w, out = builds
    obj = (out / "gazebo" / "argus_world" / "meshes" / "terrain.obj").read_text("utf-8")
    nv = sum(1 for l in obj.splitlines() if l.startswith("v "))
    nn = sum(1 for l in obj.splitlines() if l.startswith("vn "))
    faces = [l for l in obj.splitlines() if l.startswith("f ")]
    assert nv == nn == 257 * 257
    assert len(faces) == 2 * 256 * 256
    assert all(len(l.split()) == 4 and "//" in l for l in faces)
