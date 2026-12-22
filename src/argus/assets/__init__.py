"""Stage 1 (M1 subset): reference-based asset catalog.

ArtLibrary is registered BY REFERENCE (decision 2026-12-22 #4): root variable
(${ARTLIBRARY_ROOT}) + relative POSIX paths + size + SHA-256, so drive-letter
changes or cross-machine mounts only need the root variable rebound.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..utils import atomic_write, sha256_file


_SEM_RULES = (
    ("table", ("table", "desk")), ("chair", ("chair", "stool", "seat")),
    ("sofa", ("sofa", "couch")), ("bed", ("bed",)), ("lamp", ("lamp", "light", "lantern")),
    ("cabinet", ("cabinet", "wardrobe", "dresser", "cupboard")), ("shelf", ("shelf", "bookcase", "bookshelf")),
    ("rug", ("rug", "carpet")), ("appliance", ("appliance", "fridge", "oven", "washing", "clock")),
    ("door", ("door",)), ("window", ("window",)), ("bush", ("plant", "flower", "bush")),
    ("tree", ("tree",)), ("vehicle", ("vehicle", "car", "aircraft")), ("building", ("building", "architecture")),
    ("furniture", ("furniture",)),
)


def map_semantic(concept_id: str, category: str, asset_id: str, tags: list[str]):
    """Deterministic concept/category/name -> ontology class + open vocab."""
    hay = " ".join([concept_id or "", category or "", asset_id or ""]).lower()
    cls = "prop"
    for name, keys in _SEM_RULES:
        if any(k in hay for k in keys):
            cls = name
            break
    vocab = [cls] + [w for w in asset_id.replace("-", "_").split("_") if len(w) > 2]
    leaf = (concept_id or "").split(".")[-1]
    if leaf and leaf not in vocab:
        vocab.append(leaf)
    vocab += [t.lower() for t in (tags or [])[:8]]
    seen, out = set(), []
    for v in vocab:
        if v not in seen:
            seen.add(v)
            out.append(v)
    return cls, out


def gltf_dimensions(gltf_path: Path):
    """Pure-python POSITION accessor min/max union; glTF Y-up -> Argus Z-up (dx, dz, dy)."""
    try:
        doc = json.loads(gltf_path.read_text("utf-8"))
    except (OSError, ValueError):
        return None, None
    acc = doc.get("accessors", [])
    pos_idx = set()
    for mesh in doc.get("meshes", []):
        for prim in mesh.get("primitives", []):
            i = prim.get("attributes", {}).get("POSITION")
            if i is not None:
                pos_idx.add(i)
    if not pos_idx:
        return None, None
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    for i in pos_idx:
        a = acc[i]
        if "min" not in a or "max" not in a:
            return None, None
        for k in range(3):
            lo[k] = min(lo[k], a["min"][k])
            hi[k] = max(hi[k], a["max"][k])
    dx, dy, dz = (hi[k] - lo[k] for k in range(3))
    return (dx, dz, dy), gltf_path.name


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
        cls_meta = {}
        cp = adir / "CLASSIFICATION.json"
        if cp.is_file():
            cls_meta = json.loads(cp.read_text("utf-8"))
        gltfs = sorted(adir.glob("*.gltf")) or sorted(adir.glob("*.glb"))
        dims, mesh_name = (None, None)
        if gltfs and gltfs[0].suffix == ".gltf":
            dims, mesh_name = gltf_dimensions(gltfs[0])
        mesh_rel = (gltfs[0].relative_to(root).as_posix() if gltfs else None)
        tags = meta.get("publisher_tags", [])
        cls, vocab = map_semantic(cls_meta.get("concept_id", ""), meta.get("publisher_category", ""),
                                  meta.get("asset_id", adir.name), tags)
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
                        "semantic_class": cls,
                        "open_vocab": vocab,
                        "tags": tags,
                        "confidence": cls_meta.get("confidence", "low"),
                        "verified_by_human": cls_meta.get("verified_by_human", False),
                        "dimensions_m": list(dims) if dims else None,
                        "mesh_rel_path": mesh_rel,
                        "files": files})
    catalog = {"schema_version": "asset_catalog/1.1", "roots": {root_var: root.as_posix()}, "assets": entries}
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
