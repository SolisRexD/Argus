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


def _node_matrix(node):
    import math
    if "matrix" in node:
        m = node["matrix"]
        return [[m[0], m[4], m[8], m[12]], [m[1], m[5], m[9], m[13]],
                [m[2], m[6], m[10], m[14]], [0, 0, 0, 1]]
    t = node.get("translation", [0, 0, 0])
    r = node.get("rotation", [0, 0, 0, 1])
    s = node.get("scale", [1, 1, 1])
    x, y, z, w = r
    R = [[1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
         [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
         [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]]
    return [[R[i][0] * s[0], R[i][1] * s[1], R[i][2] * s[2], t[i]] for i in range(3)] + [[0, 0, 0, 1]]


def _mat_mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def gltf_dimensions(gltf_path: Path):
    """World-space bbox over node hierarchy (accessor min/max corners transformed);
    glTF Y-up -> Argus Z-up (dx, dz, dy). Node scales/rotations respected."""
    try:
        doc = json.loads(gltf_path.read_text("utf-8"))
    except (OSError, ValueError):
        return None, None
    acc = doc.get("accessors", [])
    nodes = doc.get("nodes", [])
    mesh_boxes = {}
    for mi, mesh in enumerate(doc.get("meshes", [])):
        lo = [float("inf")] * 3
        hi = [float("-inf")] * 3
        ok = False
        for prim in mesh.get("primitives", []):
            i = prim.get("attributes", {}).get("POSITION")
            if i is None:
                continue
            a = acc[i]
            if "min" not in a or "max" not in a:
                continue
            ok = True
            for k in range(3):
                lo[k] = min(lo[k], a["min"][k])
                hi[k] = max(hi[k], a["max"][k])
        if ok:
            mesh_boxes[mi] = (lo, hi)
    if not mesh_boxes:
        return None, None
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3

    def walk(ni, parent):
        node = nodes[ni]
        M = _mat_mul(parent, _node_matrix(node))
        if node.get("mesh") in mesh_boxes:
            blo, bhi = mesh_boxes[node["mesh"]]
            for cx in (blo[0], bhi[0]):
                for cy in (blo[1], bhi[1]):
                    for cz in (blo[2], bhi[2]):
                        w = [sum(M[i][k] * v for k, v in enumerate((cx, cy, cz, 1))) for i in range(3)]
                        for k in range(3):
                            lo[k] = min(lo[k], w[k])
                            hi[k] = max(hi[k], w[k])
        for ch in node.get("children", []):
            walk(ch, M)

    ident = [[1 if i == j else 0 for j in range(4)] for i in range(4)]
    if not nodes:
        for blo, bhi in mesh_boxes.values():
            for k in range(3):
                lo[k] = min(lo[k], blo[k])
                hi[k] = max(hi[k], bhi[k])
    else:
        scenes = doc.get("scenes", [{"nodes": list(range(len(nodes)))}])
        for sc in scenes:
            for ni in sc.get("nodes", []):
                walk(ni, ident)
    if lo[0] == float("inf"):
        return None, None
    dx, dy, dz = (hi[k] - lo[k] for k in range(3))
    return (dx, dz, dy), gltf_path.name


def _import_catalog_index(root: Path, index_path: Path, root_var: str, limit: int | None) -> dict:
    """Read ArtLibrary's derivative total index without rescanning source metadata.

    Per-asset JSON remains authoritative upstream; this function only normalizes its
    paths/fingerprints into Argus' portable reference-catalog contract.
    """
    doc = json.loads(index_path.read_text("utf-8"))
    entries = []
    for item in doc.get("assets", [])[:limit]:
        rel = item["relative_path"]
        adir = root / rel
        primary = item.get("primary_file")
        files = []
        for f in item.get("files", []):
            fp = adir / f["path"]
            if not fp.is_file():
                # Keep the reference: validate_catalog reports the precise problem.
                digest = f.get("sha256")
                size = f.get("size", 0)
            else:
                digest = f.get("sha256") or sha256_file(fp)
                size = fp.stat().st_size
            files.append({"path": (Path(rel) / f["path"]).as_posix(),
                          "size": size, "sha256": digest})
        mesh_rel = (Path(rel) / primary).as_posix() if primary and Path(primary).suffix in (".gltf", ".glb") else None
        entries.append({
            "asset_id": item["asset_id"], "root_var": root_var, "rel_path": rel,
            "category": item.get("category"), "primary_file": primary,
            "license": item.get("license"), "license_tier": item.get("license_tier"),
            "redistribution": item.get("redistribution"),
            "semantic_hint": item.get("concept_id"),
            "semantic_class": item.get("semantic_class", "prop"),
            "open_vocab": item.get("open_vocab", []), "tags": item.get("open_vocab", []),
            "confidence": item.get("confidence", "low"),
            "verified_by_human": item.get("verified_by_human", False),
            "quality_status": item.get("quality_status"),
            "dimensions_m": item.get("dimensions_m_xyz"),
            "pivot_offset": item.get("pivot_offset_m_xyz"),
            "support_surfaces": item.get("support_surfaces", []),
            "sockets": item.get("sockets", []), "affordances": item.get("affordances", {}),
            "tile_size_m_xy": item.get("tile_size_m_xy"),
            "mesh_rel_path": mesh_rel, "files": files,
        })
    return {"schema_version": "asset_catalog/1.2", "source_index": "CATALOG_INDEX.json",
            "roots": {root_var: root.as_posix()}, "assets": entries}


def import_artlibrary(root, catalog_path, root_var: str = "ARTLIBRARY_ROOT", limit: int | None = None) -> dict:
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(root)
    index_path = root / "_catalog" / "CATALOG_INDEX.json"
    if index_path.is_file():
        catalog = _import_catalog_index(root, index_path, root_var, limit)
        atomic_write(catalog_path, json.dumps(catalog, indent=2, ensure_ascii=False))
        return catalog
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
                        "license_tier": "cc0" if (meta.get("license") in ("CC0 1.0 Universal", "CC0", "CC0-1.0", "CC0 1.0")) else "other",
                        "category": "model_3d",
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
