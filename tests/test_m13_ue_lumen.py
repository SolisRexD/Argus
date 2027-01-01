"""Offline contracts for the M13 UE5 SM6/Lumen adapter."""
from __future__ import annotations

import ast
from pathlib import Path
import py_compile

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "src/argus/adapters/ue5/build_ue_scene.py"
CAPTURE = ROOT / "src/argus/adapters/ue5/capture_ue_episode.py"


def _text(path):
    return path.read_text(encoding="utf-8-sig")


def test_ue_scripts_compile_without_engine_import():
    py_compile.compile(str(BUILD), doraise=True)
    py_compile.compile(str(CAPTURE), doraise=True)


def test_m13_renderer_contract_is_explicit():
    text = _text(BUILD) + _text(CAPTURE)
    for token in (
        "r.ShaderModel 6", "r.DynamicGlobalIlluminationMethod 1",
        "r.ReflectionMethod 1", "D3D12", "feature_level",
        "ARGUS_M13_RENDERER", "ARGUS_M13_CAPTURE_RENDERER",
        "LUMEN", "getattr(unreal.DynamicGlobalIlluminationMethod",
    ):
        assert token in text


def test_layered_material_contract_has_physical_controls():
    text = _text(BUILD)
    for token in (
        "MacroScaleM", "MicroScaleM", "Wetness", "WallDirtHeightM",
        "ARGUS_LAYERED_MATERIAL", "AOStrength", "physical_tile_size_m",
        "SAMPLERTYPE_LINEAR_COLOR", "SAMPLERTYPE_NORMAL",
        "MSM_TWO_SIDED_FOLIAGE", "ARGUS_FOLIAGE_SUBSURFACE",
        "lit_foliage=False", "MSM_UNLIT",
        "ARGUS_WINDOW_INTERIOR", "opaque=true roughness=.06",
    ):
        assert token in text


def test_all_programmatic_obj_imports_disable_nanite():
    text = _text(BUILD)
    assert "def import_obj_mesh" in text
    assert "_disable_procedural_nanite(mesh)" in text
    assert "nanite=0" in text


def test_capture_declares_and_checks_all_truth_streams():
    text = _text(CAPTURE)
    for stream in ("rgb", "depth", "normal", "semantic", "instance", "edge"):
        assert stream in text
    assert "_validate_truth_frame" in text
    assert "ARGUS_M13_TRUTH" in text
    assert "capture_normal" in text


def test_ue_runtime_has_no_ml_or_third_party_imports():
    allowed = {"hashlib", "json", "os", "pathlib", "math", "unreal"}
    for path in (BUILD, CAPTURE):
        tree = ast.parse(_text(path), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module.split(".")[0]] if node.module else []
            else:
                continue
            assert set(names) <= allowed, (path, names)
            assert not ({"torch", "numpy"} & set(names))
