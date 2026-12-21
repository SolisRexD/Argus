"""End-to-end pipeline orchestration with fingerprint-based incremental skip."""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from . import __version__
from .adapters import get_adapter
from .datasets import export_world
from .generators import GENERATORS
from .ir.io import content_hash, load_world, save_world
from .preview import build_preview
from .qa import run_qa
from .utils import atomic_write, fingerprint, sha256_file
from .validators import has_errors, validate_world


def _code_fingerprint() -> str:
    root = Path(__file__).parent
    return fingerprint({p.relative_to(root).as_posix(): sha256_file(p)
                        for p in sorted(root.rglob("*.py"))})


def run_pipeline(config_path, base_dir=None) -> dict:
    config_path = Path(config_path)
    cfg = yaml.safe_load(config_path.read_text("utf-8"))
    base = Path(base_dir) if base_dir else config_path.parent.parent.parent
    world_dir = base / cfg["world_dir"]
    build_dir = base / cfg.get("build_dir", "build/" + cfg["name"])
    dataset_dir = base / cfg.get("dataset_dir", "datasets/" + cfg["name"])
    seed = int(cfg["seed"])
    cache_path = world_dir / ".pipeline_cache.json"
    cache = json.loads(cache_path.read_text("utf-8")) if cache_path.is_file() else {}
    code_fp = _code_fingerprint()
    results = {"name": cfg["name"], "steps": {}}

    def step(name, fp, fn, outputs):
        outs_exist = all(Path(o).exists() for o in outputs)
        if cache.get(name) == fp and outs_exist:
            results["steps"][name] = "skipped (cached)"
            return None
        value = fn()
        cache[name] = fp
        atomic_write(cache_path, json.dumps(cache, indent=2))
        results["steps"][name] = "done"
        return value

    gen_cfg = dict(cfg.get("generate", {}))
    domain = gen_cfg.pop("domain", "road")
    if domain not in GENERATORS:
        raise KeyError(f"unknown generator domain {domain!r}")
    gcfg_path = gen_cfg.pop("config", None)
    gparams = {}
    if gcfg_path:
        gparams = yaml.safe_load((base / gcfg_path).read_text("utf-8"))
    gparams.update(gen_cfg)
    gen_fp = fingerprint({"seed": seed, "params": gparams, "code": code_fp, "v": __version__})

    def do_generate():
        w, att, prov = GENERATORS[domain](gparams, seed, cfg["name"])
        save_world(w, world_dir, att, prov)
        return content_hash(w)

    wh = step("generate", gen_fp, do_generate, [world_dir / "world_spec.json"])
    world = load_world(world_dir)

    def do_validate():
        findings = validate_world(world, world_dir)
        if has_errors(findings):
            raise RuntimeError("validation failed: " + "; ".join(
                f.message for f in findings if f.severity == "error"))
        return len(findings)

    step("validate", fingerprint({"wh": content_hash(world), "code": code_fp}), do_validate,
         [world_dir / "world_spec.json"])
    if cfg.get("preview", {}).get("enabled", True):
        step("preview", fingerprint({"wh": content_hash(world), "code": code_fp}),
             lambda: str(build_preview(world, world_dir)), [world_dir / "preview" / "index.html"])
    for eng in cfg.get("compile", []):
        step(f"compile.{eng}", fingerprint({"wh": content_hash(world), "eng": eng, "code": code_fp}),
             lambda e=eng: get_adapter(e).compile(world, world_dir, build_dir),
             [build_dir / eng])
    exp = cfg.get("export", {})
    formats = tuple(exp.get("formats", ["lanelet2", "geotiff", "occupancy"]))
    gsd = float(exp.get("gsd", 0.1))
    step("export", fingerprint({"wh": content_hash(world), "formats": formats, "gsd": gsd, "code": code_fp}),
         lambda: export_world(world, world_dir, dataset_dir, formats, gsd),
         [dataset_dir / "lanelet2_map.osm"])
    report = run_qa(world_dir, dataset_dir)
    results["qa_passed"] = report["passed"]
    results["qa_metrics"] = report["metrics"]
    if not report["passed"]:
        raise RuntimeError("QA failed; see " + str(dataset_dir / "qa_report.html"))
    return results
