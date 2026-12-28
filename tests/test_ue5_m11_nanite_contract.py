"""Exercise the editor functions with a minimal mock of UE's reflected API."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


SOURCE = Path("src/argus/adapters/ue5/build_ue_scene.py")


def test_crosswalk_paint_follows_grade_and_clears_asphalt_crown():
    import numpy as np
    from argus.adapters.ue5.crosswalk import fit_stripe

    # Subdivide at y=0. Fitting only the outside corners buries the centre.
    triangles = []
    for y0, y1 in ((-.2, 0.), (0., .2)):
        a, b, c, d = [(x, y, 3.+.07*x-.06*abs(y))
                      for x, y in ((-.75, y0), (.75, y0), (.75, y1), (-.75, y1))]
        triangles.extend([(a, b, c), (a, c, d)])
    triangles = np.asarray(triangles)
    origin, axes = fit_stripe(np.array([0., 0., 3.]), np.eye(3),
                              np.array([1.5, .4, .015]), triangles)
    assert axes.T @ axes == pytest.approx(np.eye(3))
    top = origin + .0075*axes[:, 2]
    clearance = (top-triangles) @ axes[:, 2]
    assert .0039 < clearance.min() < .0041
    assert axes[2, 0]/axes[0, 0] == pytest.approx(.07)


@pytest.mark.parametrize("existing", [True, False])
def test_all_procedural_obj_imports_keep_authored_triangles(tmp_path, existing, monkeypatch):
    monkeypatch.delenv("ARGUS_REIMPORT_PROCEDURAL", raising=False)
    source = ast.parse(SOURCE.read_text("utf-8"))
    source.body = [fn for fn in source.body if isinstance(fn, ast.FunctionDef) and
                   fn.name in ("import_obj_mesh", "_disable_procedural_nanite")]
    editor = Mock()
    mesh = Mock()
    mesh.get_editor_property.return_value = SimpleNamespace(enabled=True)
    lookup = Mock(side_effect=[mesh] if existing else [None, mesh])
    api = dict(unreal=editor, ROOT=tmp_path, Path=Path, os=__import__("os"), EAL=Mock(),
               _first_asset_of=lookup, _import_file=Mock())
    exec(compile(source, str(SOURCE), "exec"), api)
    filename = "infra_batch_road_asphalt.obj"
    (tmp_path / filename).touch()
    cache = {}
    for actor in ("road_junc_n21", "road_t1"):
        assert api["import_obj_mesh"](actor, filename, cache) is mesh
    settings = mesh.get_editor_property("nanite_settings")
    assert not settings.enabled
    editor.get_editor_subsystem.return_value.set_nanite_settings.assert_called_once_with(mesh, settings)
    assert api["_import_file"].call_count == int(not existing)


def test_deferred_channels_and_instanced_facade_truth():
    source = SOURCE.read_text("utf-8")
    decal = source.split("def _decal_material", 1)[1].split("def spawn_decal", 1)[0]
    assert decal.index("BlendMode.BLEND_TRANSLUCENT") < decal.index("MaterialDomain.MD_DEFERRED_DECAL")
    assert 'set_editor_property("decal_blend_mode"' not in decal
    for item in ("MD_DEFERRED_DECAL", "MP_OPACITY", "normal_dx",
                 "InstancedStaticMeshComponent", "apply_truth(rec, actor, components=[comp])"):
        assert item in source
    assert '"Decals"' in SOURCE.with_name("capture_ue_episode.py").read_text("utf-8")


def test_vehicle_assembly_keeps_scene_wheels_and_reflective_glass(tmp_path):
    import json
    import struct
    from argus.adapters.ue5.vehicle import assemble_vehicle

    catalog = json.loads(Path("catalog/catalog.json").read_text("utf8"))
    rec = next(a for a in catalog["assets"] if a["asset_id"] == "mcfletch_evsedan24")
    path = Path(catalog["roots"][rec["root_var"]]) / rec["mesh_rel_path"]
    if not path.is_file():
        pytest.skip("Wave 4.1 binaries unavailable")
    data = assemble_vehicle(path, tmp_path).read_bytes()
    doc = json.loads(data[20:20+struct.unpack_from("<I", data, 12)[0]])
    assert len(doc["meshes"]) == len(doc["nodes"]) == 1
    assert "MSFT_lod" not in doc["extensionsUsed"]
    rubber = [doc["accessors"][part["attributes"]["POSITION"]]
              for part in doc["meshes"][0]["primitives"]
              if "rubber" in doc["materials"][part["material"]]["name"]]
    assert min(a["min"][1] for a in rubber) == pytest.approx(0., abs=.01)
    assert min(a["min"][0] for a in rubber) < -1.3
    assert max(a["max"][0] for a in rubber) > 1.3
    glass = next(m for m in doc["materials"] if "glass" in m["name"])
    assert glass["alphaMode"] == "OPAQUE"
    assert glass["pbrMetallicRoughness"]["roughnessFactor"] <= .12
