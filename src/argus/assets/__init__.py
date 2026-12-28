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


def _first_value(item: dict, *keys, default=None):
    """Read an index field while accepting ArtLibrary v1 and merged-v2 aliases."""
    for key in keys:
        value = item.get(key)
        if value is not None:
            return value
    return default


def _index_asset_entries(doc: dict) -> list[dict]:
    """Normalize old CATALOG_INDEX and merged/incremental index envelopes.

    The ArtLibrary publisher has used both ``assets`` and ``entries`` for the
    array, and merged indexes may put that array below ``catalog``.  Keep this
    parser deliberately structural so a newly published envelope can be
    imported without copying binary files or changing the Argus catalog schema.
    """
    for obj in (doc, doc.get("catalog", {}), doc.get("index", {}), doc.get("data", {})):
        if not isinstance(obj, dict):
            continue
        for key in ("assets", "entries", "items", "records"):
            value = obj.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
            if isinstance(value, dict):
                return [dict(v, asset_id=k) if isinstance(v, dict) else {"asset_id": k, "path": v}
                        for k, v in value.items()]
    return []


def _normalize_index_file(item: dict) -> tuple[str, dict]:
    """Return ``(relative path, file metadata)`` for string/dict file records."""
    if isinstance(item, str):
        return item.replace("\\", "/"), {"path": item.replace("\\", "/")}
    if not isinstance(item, dict):
        return "", {}
    path = _first_value(item, "path", "relative_path", "rel_path", "file", "name", default="")
    return str(path).replace("\\", "/"), item


def _import_catalog_index(root: Path, index_path: Path, root_var: str, limit: int | None) -> dict:
    """Read ArtLibrary's derivative total index without rescanning source metadata.

    Per-asset JSON remains authoritative upstream; this function only normalizes its
    paths/fingerprints into Argus' portable reference-catalog contract.
    """
    doc = json.loads(index_path.read_text("utf-8"))
    entries = []
    source_items = _index_asset_entries(doc)
    if limit is not None:
        source_items = source_items[:limit]
    for item in source_items:
        rel = _first_value(item, "relative_path", "rel_path", "asset_path", "directory", "path", default="")
        # A merged index may expose an absolute path for convenience.  Argus
        # references remain portable and must stay relative to ART_LIBRARY_ROOT.
        rel_path = Path(str(rel).replace("\\", "/"))
        if rel_path.is_absolute():
            try:
                rel_path = rel_path.relative_to(root)
            except ValueError:
                rel_path = Path(str(rel).replace("\\", "/")).name
        rel = rel_path.as_posix()
        primary = _first_value(item, "primary_file", "primary", "mesh_rel_path", "main_file")
        # Some merged records expose only the primary path as ``path``.
        # Treat its parent as the asset directory and retain the filename as
        # primary metadata, matching the historical relative_path/primary_file
        # pair.
        if rel_path.suffix.lower() in (".gltf", ".glb", ".hdr", ".exr", ".jpg", ".png", ".zip"):
            if not primary:
                primary = rel_path.name
            rel_path = rel_path.parent
            rel = rel_path.as_posix()
        adir = root / rel
        if primary:
            primary = str(primary).replace("\\", "/")
            # Some merged records store the primary path relative to the root.
            if primary.startswith(rel.rstrip("/") + "/"):
                primary = primary[len(rel.rstrip("/")) + 1:]
        files = []
        raw_files = _first_value(item, "files", "file_manifest", "artifacts", default=[])
        if isinstance(raw_files, dict):
            raw_files = [{"path": k, **(v if isinstance(v, dict) else {})}
                         for k, v in raw_files.items()]
        for raw_file in raw_files or []:
            file_path, f = _normalize_index_file(raw_file)
            if not file_path:
                continue
            # A fully rooted file path is normalized against the asset folder.
            if file_path.startswith(rel.rstrip("/") + "/"):
                file_path = file_path[len(rel.rstrip("/")) + 1:]
            fp = adir / file_path
            if not fp.is_file():
                # Keep the reference: validate_catalog reports the precise problem.
                digest = f.get("sha256") or f.get("hash")
                size = f.get("size", f.get("bytes", 0))
            else:
                digest = f.get("sha256") or f.get("hash") or sha256_file(fp)
                size = fp.stat().st_size
            files.append({"path": (Path(rel) / file_path).as_posix(),
                          "size": size, "sha256": digest})
        # A few increment records omit ``files`` but still carry a primary file.
        # Preserve that reference so an immediate re-import is useful.
        if primary and not files:
            fp = adir / primary
            files.append({"path": (Path(rel) / primary).as_posix(),
                          "size": fp.stat().st_size if fp.is_file() else 0,
                          "sha256": sha256_file(fp) if fp.is_file() else None})
        mesh_rel = (Path(rel) / primary).as_posix() if primary and Path(primary).suffix.lower() in (".gltf", ".glb") else None
        license_value = _first_value(item, "license", "license_name", "spdx_license")
        license_tier = _first_value(item, "license_tier", "licenseTier", "tier")
        if license_tier is None:
            license_tier = "cc0" if str(license_value or "").lower() in {
                "cc0", "cc0-1.0", "cc0 1.0", "cc0 1.0 universal", "public domain"
            } else "other"
        dimensions = _first_value(item, "dimensions_m_xyz", "dimensions_m", "dimensions", "size_m")
        if isinstance(dimensions, dict):
            dimensions = [dimensions.get(k, 1.0) for k in "xyz"]
        concept = _first_value(item, "concept_id", "semantic_hint", "semantic_concept")
        vocab = _first_value(item, "open_vocab", "tags", "keywords", default=[])
        if isinstance(vocab, str):
            vocab = [vocab]
        # The merged publisher index carries the structured PCG inference used
        # by the M10 outdoor binder.  Preserve it verbatim so importing the
        # catalog never throws away role, attachment, size, or environment
        # constraints.  Older indexes simply omit the field.
        pcg = _first_value(item, "pcg", "pcg_metadata", default={})
        if not isinstance(pcg, dict):
            pcg = {}
        # The merged index publishes style and projection maps on the record.
        # Older records keep the same metadata in the PCG block.
        visual_style = _first_value(item, "visual_style", "style", default=pcg.get("visual_style"))
        if visual_style:
            pcg = {**pcg, "visual_style": visual_style}
        environment = pcg.get("environment") or {}
        primary_rel = (Path(rel) / primary).as_posix() if primary else None
        entries.append({
            "asset_id": _first_value(item, "asset_id", "id", "uid"), "root_var": root_var, "rel_path": rel,
            "category": _first_value(item, "category", "asset_type", "kind"), "primary_file": primary,
            "license": license_value, "license_tier": license_tier,
            "redistribution": _first_value(item, "redistribution", "redistributable"),
            "semantic_hint": concept,
            "semantic_class": _first_value(item, "semantic_class", "ontology_class", default="prop"),
            "open_vocab": list(vocab or []), "tags": list(vocab or []),
            "pcg": pcg,
            "confidence": _first_value(item, "confidence", "classification_confidence", default="low"),
            "verified_by_human": bool(_first_value(item, "verified_by_human", "verified", default=False)),
            "quality_status": _first_value(item, "quality_status", "status"),
            "visual_style": visual_style,
            "biome": item.get("biome", environment.get("biome")),
            "vegetation_form": item.get("vegetation_form", pcg.get("vegetation_form")),
            "decal_channels": item.get("decal_channels", pcg.get("decal_channels", {})),
            "decal_channels_complete": item.get("decal_channels_complete"),
            "dimensions_m": dimensions,
            "pivot_offset": _first_value(item, "pivot_offset_m_xyz", "pivot_offset"),
            "support_surfaces": _first_value(item, "support_surfaces", "supports", default=[]),
            "sockets": _first_value(item, "sockets", default=[]), "affordances": _first_value(item, "affordances", default={}),
            "tile_size_m_xy": _first_value(item, "tile_size_m_xy", "tile_size_m"),
            "primary_file_rel_path": primary_rel,
            "mesh_rel_path": mesh_rel, "files": files,
        })
    return {"schema_version": "asset_catalog/1.2", "source_index": index_path.name,
            "roots": {root_var: root.as_posix()}, "assets": entries}


def import_artlibrary(root, catalog_path, root_var: str = "ARTLIBRARY_ROOT", limit: int | None = None) -> dict:
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(root)
    # Prefer a publisher-provided merged index, while retaining the historical
    # CATALOG_INDEX.json fallback used by the current ArtLibrary release.
    index_candidates = (
        "MERGED_CATALOG_INDEX.json", "COMBINED_INDEX.json", "CATALOG_INDEX_MERGED.json",
        "CATALOG_INDEX.merged.json", "CATALOG_INDEX_V2.json", "CATALOG_INDEX.json",
    )
    existing_indexes = [root / "_catalog" / name for name in index_candidates
                        if (root / "_catalog" / name).is_file()]
    for index_path in existing_indexes:
        catalog = _import_catalog_index(root, index_path, root_var, limit)
        # A partially published merged envelope can be present briefly while
        # the historical total index is already complete.  Fall through to the
        # next candidate in that case, while still preferring a non-empty
        # merged index whenever it is ready.
        if catalog.get("assets") or index_path == existing_indexes[-1]:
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
                        "pcg": meta.get("pcg") or cls_meta.get("pcg") or {},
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
