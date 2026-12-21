"""Stage 1 (M1 subset): reference-based asset catalog.

ArtLibrary is registered BY REFERENCE (decision 2026-12-22 #4): root variable
(${ARTLIBRARY_ROOT}) + relative POSIX paths + size + SHA-256, so drive-letter
changes or cross-machine mounts only need the root variable rebound.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..utils import atomic_write, sha256_file


def import_artlibrary(root, catalog_path, root_var: str = "ARTLIBRARY_ROOT", limit: int | None = None) -> dict:
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(root)
    entries = []
    sources = sorted(root.glob("models/**/SOURCE.json"))
    if limit:
        sources = sources[:limit]
    for src in sources:
        adir = src.parent
        meta = json.loads(src.read_text("utf-8"))
        files = []
        for f in sorted(adir.rglob("*")):
            if f.is_file() and f.suffix != ".part":
                files.append({"path": f.relative_to(root).as_posix(),
                              "size": f.stat().st_size, "sha256": sha256_file(f)})
        entries.append({"asset_id": meta.get("asset_id", adir.name),
                        "root_var": root_var,
                        "rel_path": adir.relative_to(root).as_posix(),
                        "license": meta.get("license"),
                        "semantic_hint": meta.get("publisher_category"),
                        "files": files})
    catalog = {"schema_version": "asset_catalog/1.0", "roots": {root_var: root.as_posix()}, "assets": entries}
    atomic_write(catalog_path, json.dumps(catalog, indent=2, ensure_ascii=False))
    return catalog


def load_catalog(catalog_path) -> dict:
    return json.loads(Path(catalog_path).read_text("utf-8"))


def resolve_asset(catalog: dict, asset_id: str, roots: dict | None = None) -> dict:
    roots = {**catalog.get("roots", {}), **(roots or {})}
    for a in catalog["assets"]:
        if a["asset_id"] == asset_id:
            var = a["root_var"]
            if var not in roots:
                raise KeyError(f"root variable {var} unbound; set it via --root {var}=... or env")
            base = Path(roots[var])
            return {"asset_id": asset_id, "dir": base / a["rel_path"],
                    "files": [base / f["path"] for f in a["files"]]}
    raise KeyError(asset_id)


def validate_catalog(catalog_path, verify_hash: bool = False, roots: dict | None = None) -> list[str]:
    catalog = load_catalog(catalog_path)
    roots = {**catalog.get("roots", {}), **(roots or {})}
    problems = []
    for a in catalog["assets"]:
        base = roots.get(a["root_var"])
        if base is None:
            problems.append(f"{a['asset_id']}: unbound root {a['root_var']}")
            continue
        for f in a["files"]:
            p = Path(base) / f["path"]
            if not p.is_file():
                problems.append(f"{a['asset_id']}: missing {f['path']}")
            elif p.stat().st_size != f["size"]:
                problems.append(f"{a['asset_id']}: size changed {f['path']}")
            elif verify_hash and sha256_file(p) != f["sha256"]:
                problems.append(f"{a['asset_id']}: hash mismatch {f['path']}")
    return problems
