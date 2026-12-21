"""Catalog: reference registration survives root rebinding (drive-letter change)."""
import json
import shutil

from argus.assets import import_artlibrary, resolve_asset, validate_catalog


def _make_lib(root):
    adir = root / "models" / "props" / "polyhaven" / "crate_01"
    (adir / "textures").mkdir(parents=True)
    (adir / "crate.gltf").write_text("{}", "utf-8")
    (adir / "textures" / "diff.jpg").write_bytes(b"\xff\xd8fake")
    (adir / "SOURCE.json").write_text(json.dumps({
        "asset_id": "polyhaven_crate_01", "license": "CC0 1.0 Universal",
        "publisher_category": "Props"}), "utf-8")


def test_import_resolve_rebind(tmp_path):
    lib = tmp_path / "ArtLibrary"
    _make_lib(lib)
    cat_path = tmp_path / "catalog.json"
    cat = import_artlibrary(lib, cat_path)
    assert len(cat["assets"]) == 1
    a = cat["assets"][0]
    assert a["root_var"] == "ARTLIBRARY_ROOT"
    assert all(not f["path"].startswith(str(lib)) for f in a["files"])  # relative only
    assert all(len(f["sha256"]) == 64 and f["size"] > 0 for f in a["files"])
    r = resolve_asset(cat, "polyhaven_crate_01")
    assert r["dir"].is_dir()
    assert validate_catalog(cat_path) == []
    # simulate cross-machine mount: move the library, rebind the root variable
    lib2 = tmp_path / "Mounted" / "ArtLibrary"
    shutil.move(str(lib), str(lib2))
    assert validate_catalog(cat_path, roots={"ARTLIBRARY_ROOT": str(lib2)}) == []
    r2 = resolve_asset(cat, "polyhaven_crate_01", roots={"ARTLIBRARY_ROOT": str(lib2)})
    assert r2["dir"].is_dir()


def test_catalog_detects_tamper(tmp_path):
    lib = tmp_path / "ArtLibrary"
    _make_lib(lib)
    cat_path = tmp_path / "catalog.json"
    import_artlibrary(lib, cat_path)
    (lib / "models" / "props" / "polyhaven" / "crate_01" / "crate.gltf").write_text("changed!", "utf-8")
    problems = validate_catalog(cat_path, verify_hash=True)
    assert any("hash mismatch" in p or "size changed" in p for p in problems)
