"""Georef: presets, round trips, map-frame affine vs exact projection, convergence."""
import math

import numpy as np
import pytest

from argus.ir.georef import PRESETS, GeoRef


@pytest.fixture(scope="module")
def gr():
    return GeoRef.from_preset("nwpu_changan")


def test_nwpu_preset(gr):
    assert gr.lat == 34.03141101072658
    assert gr.lon == 108.75914732708789
    assert gr.epsg == 32649 and gr.zone == 49 and gr.north
    assert gr.projector == "LocalCartesianUTM"
    assert gr.projector_info()["map_origin"]["latitude"] == gr.lat


def test_enu_wgs84_roundtrip(gr):
    for e, n in ((0, 0), (100, -80), (-120, 60), (500, 500)):
        lat, lon, _ = gr.enu_to_wgs84(e, n, 0)
        e2, n2, _ = gr.wgs84_to_enu(lat, lon, 0)
        assert abs(e2 - e) < 1e-4 and abs(n2 - n) < 1e-4


def test_map_frame_affine_vs_exact(gr):
    m = gr.map_frame_matrix()
    worst = 0.0
    for e in (-100, -50, 0, 50, 100):
        for n in (-100, 0, 100):
            exact = np.array(gr.enu_to_local(e, n, 0))
            approx = m @ np.array([e, n, 0.0])
            worst = max(worst, float(np.max(np.abs(exact - approx))))
    assert worst < 0.005, f"affine approximation error {worst} m"


def test_convergence_heading(gr):
    # west of zone-49 central meridian (111E) -> negative convergence ~ -1.25 deg
    assert gr.convergence_deg == pytest.approx(-1.2545, abs=0.01)
    assert gr.frame_rotation_deg == pytest.approx(gr.convergence_deg, abs=1e-3)
    # SDF heading is the frame rotation (East->world X), opposite sign of the
    # coordinate rotation; locked by real NavSat probe in WSL gz 8.15.
    assert gr.heading_deg == pytest.approx(-gr.convergence_deg, abs=1e-3)
    assert gr.point_scale == pytest.approx(1.0, abs=1e-3)


def test_local_vs_utm_offset(gr):
    x, y, _ = gr.enu_to_local(30, 40, 0)
    e, n = gr.enu_to_utm(30, 40, 0)
    assert x == pytest.approx(e - gr.origin_utm[0], abs=1e-9)
    assert y == pytest.approx(n - gr.origin_utm[1], abs=1e-9)


def test_generic_preset():
    g = GeoRef.from_preset("generic")
    assert g.epsg == 32651
