import json
import numpy as np
import pytest
from argus.datasets import export_world
from argus.generators.urban import generate
from argus.ir.extensions import UrbanBlock
from argus.ir.io import save_world
from argus.preview import build_preview
from argus.qa import run_qa
from argus.validators import has_errors, validate_world


@pytest.fixture(scope="module")
def urban_pkg(tmp_path_factory):
    d = tmp_path_factory.mktemp("urban")
    w, a, p = generate({"nx": 2, "ny": 2, "vegetation_per_block": 1, "props_per_block": 1}, 42, "urban_test")
    save_world(w, d / "world", a, p)
    return w, d / "world"


def test_urban_schema_and_four_road_gates(urban_pkg):
    w, wd = urban_pkg
    u = UrbanBlock.model_validate(w.extensions["urban_block"])
    assert len(u.blocks) == 4 and len(u.parcels) >= 4 and u.building_lots and u.roof_surfaces
    assert any(p.land_use == "green" for p in u.parcels)
    assert all(n.socket == "top_surface" for n in u.roof_surfaces)
    findings = validate_world(w, wd)
    assert not has_errors(findings), [vars(f) for f in findings if f.severity == "error"]
    assert len(w.road_network().lanes) >= 60
    assert any(n.semantic and n.semantic.cls in ("tree", "bush") for n in w.nodes)
    assert any(n.semantic and n.semantic.cls == "obstacle" for n in w.nodes)


def test_urban_lanelet_geotiff_qa_and_preview(urban_pkg, tmp_path):
    w, wd = urban_pkg
    out = tmp_path / "ds"
    export_world(w, wd, out)
    assert (out / "lanelet2_map.osm").is_file()
    assert "local_x" in (out / "lanelet2_map.osm").read_text("utf8")
    assert run_qa(wd, out)["passed"]
    preview = build_preview(w, wd)
    assert (preview / "index.html").is_file() and (preview / "vendor" / "three.module.min.js").is_file()
