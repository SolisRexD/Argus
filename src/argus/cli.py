"""argus CLI: catalog / generate / validate / preview / compile / export / qa / run."""
from __future__ import annotations

import json
import threading
import webbrowser
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import typer
import yaml

from . import __version__
from .adapters import get_adapter
from .assets import import_artlibrary, load_catalog, validate_catalog
from .datasets import export_world
from .enhancers.cli import enhance
from .generators import GENERATORS
from .ir.io import content_hash, load_world, save_world
from .pipeline import run_pipeline
from .preview import build_preview
from .qa import run_qa
from .qa.episode import qa_episode
from .validators import has_errors, validate_world

app = typer.Typer(add_completion=False, help="Argus 2.0 synthetic world & data factory")
app.command("enhance")(enhance)
catalog_app = typer.Typer(help="Asset catalog (reference-based)")
app.add_typer(catalog_app, name="catalog")


def _echo(obj):
    typer.echo(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


@app.command()
def version():
    """Print version."""
    typer.echo(__version__)


@app.command()
def generate(domain: str, config: Path = typer.Option(None, help="YAML generator params"),
             seed: int = 42, out: Path = typer.Option(Path("worlds/world")),
             world_id: str = typer.Option(None),
             set_: list[str] = typer.Option([], "--set", help="key=value overrides")):
    """Generate a WorldSpec package (pure IR, no engine)."""
    if domain not in GENERATORS:
        raise typer.BadParameter(f"unknown domain {domain!r}; available {sorted(GENERATORS)}")
    params = yaml.safe_load(config.read_text("utf-8")) if config else {}
    for kv in set_:
        k, v = kv.split("=", 1)
        params[k] = yaml.safe_load(v)
    w, att, prov = GENERATORS[domain](params, seed, world_id or out.name)
    save_world(w, out, att, prov)
    _echo({"world_dir": str(out), "content_hash": content_hash(w), "nodes": len(w.nodes)})


@app.command()
def validate(world_dir: Path, strict: bool = typer.Option(False),
             json_out: Path = typer.Option(None)):
    """Zero-engine IR validation incl. the 4 engineering gates."""
    w = load_world(world_dir)
    findings = validate_world(w, world_dir)
    if json_out:
        json_out.write_text(json.dumps([vars(f) for f in findings], indent=2, ensure_ascii=False), "utf-8")
    for f in findings:
        typer.echo(f"[{f.severity.upper():7s}] {f.code}: {f.message}")
    bad = has_errors(findings) or (strict and any(f.severity == "warning" for f in findings))
    if bad:
        raise typer.Exit(2)


@app.command()
def preview(world_dir: Path, port: int = 8020, no_browser: bool = False,
            build_only: bool = False):
    """Offline three.js preview (top 2D / 3D free view, lane & obstacle overlays)."""
    w = load_world(world_dir)
    out = build_preview(w, world_dir)
    typer.echo(f"preview built: {out / 'index.html'}")
    if build_only:
        return
    handler = partial(SimpleHTTPRequestHandler, directory=str(out))
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/index.html"
    typer.echo(f"serving {url} (Ctrl+C to stop)")
    if not no_browser:
        webbrowser.open(url)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        server.shutdown()


@app.command("compile")
def compile_cmd(world_dir: Path, engine: str = typer.Argument(None),
                engine_opt: str = typer.Option(None, "--engine"), out: Path = typer.Option(Path("build")),
                bundle_assets: bool = typer.Option(False, "--bundle-assets"),
                profile: str = typer.Option("default", "--profile", help="Adapter profile (e.g. rover_sim for gazebo)")):
    """Compile IR to a native engine project / build kit (pure Python)."""
    engine = engine_opt or engine
    if not engine:
        raise typer.BadParameter("engine is required (positional or --engine)")
    w = load_world(world_dir)
    ad = get_adapter(engine)
    if engine in ("blender", "ue5"):
        _echo(ad.compile(w, world_dir, out, bundle_assets=bundle_assets))
    elif engine == "gazebo":
        _echo(ad.compile(w, world_dir, out, profile=profile))
    else:
        _echo(ad.compile(w, world_dir, out))


@app.command("export")
def export_cmd(world_dir: Path, out: Path = typer.Option(Path("datasets/ds")),
               formats: str = "lanelet2,geotiff,occupancy", gsd: float = 0.1):
    """Export task datasets from the IR."""
    w = load_world(world_dir)
    _echo(export_world(w, world_dir, out, tuple(formats.split(",")), gsd))



@app.command()
def sample(world_dir: Path, kind: str = "streetview", n: int = 6,
           out: Path = typer.Option(Path("plan.json")), preset: str = "survey",
           gsd: float = 0.05, level: int = 3):
    """Sample observer poses / robot tasks with Oracle prefiltering (deterministic)."""
    from .observers import AerialSpec, ObserverSampler, RobotTaskSpec, StreetViewSpec, TrajectoryVideoSpec
    from .oracles import Oracles
    from .pcg.seeds import SeedTree
    w = load_world(world_dir)
    if kind == "ovon":
        from .observers.ovon import OVONEpisodeSpec, sample_ovon
        spec = OVONEpisodeSpec(n_episodes=n)
        episodes, poses, stats = sample_ovon(w, Oracles(w, world_dir), spec,
                                             SeedTree(w.meta.generator.seed).stream("observer").derive(kind), n)
        plan = {"spec": spec.model_dump(), "poses": [p.model_dump() for p in poses], "stats": stats}
        out.write_text(json.dumps(plan, ensure_ascii=False, indent=2), "utf-8")
        ep_path = out.parent / "ovon_episodes.json"
        ep_path.write_text(json.dumps(episodes, ensure_ascii=False, indent=2), "utf-8")
        _echo({"out": str(out), "episodes": str(ep_path), "poses": len(poses), "stats": stats})
        return
    spec = {"streetview": StreetViewSpec(), "aerial": AerialSpec(preset=preset, gsd_m=gsd),
            "robot_task": RobotTaskSpec(level=level), "trajectory_video": TrajectoryVideoSpec()}[kind]
    sampler = ObserverSampler(w, Oracles(w, world_dir))
    res = sampler.sample(spec, SeedTree(w.meta.generator.seed).stream("observer").derive(kind), n)
    plan = {"spec": spec.model_dump(), "poses": [p.model_dump() for p in res.poses], "stats": res.stats}
    out.write_text(json.dumps(plan, ensure_ascii=False, indent=2), "utf-8")
    _echo({"out": str(out), "poses": len(res.poses), "stats": res.stats})


@app.command("capture-kit")
def capture_kit(world_dir: Path, plan: Path, out: Path = typer.Option(Path("build")),
                bundle_assets: bool = typer.Option(False, "--bundle-assets"), engine: str = "blender"):
    """Emit a multi-frame capture kit from a sampled plan."""
    w = load_world(world_dir)
    _echo(get_adapter(engine).compile_capture(w, world_dir, out, json.loads(plan.read_text("utf-8")), bundle_assets=bundle_assets))


@app.command()
def qa(world_dir: Path, dataset_dir: Path, episode: Path = typer.Option(None),
       sim2real: bool = typer.Option(False, "--sim2real", help="Audit RGB against trusted --episode."),
       candidate: Path = typer.Option(None, help="EnhancedEpisode to audit against the source."),
       promote: bool = typer.Option(False, "--promote", help="Also require M12-C perceptual gain.")):
    """QA exported dataset against IR truth; writes JSON + HTML report."""
    if sim2real:
        from .qa.sim2real import qa_sim2real
        from .utils import atomic_write
        if episode is None or (promote and candidate is None):
            raise typer.BadParameter("provide --episode SOURCE and, for --promote, --candidate DERIVED")
        path = dataset_dir / "sim2real_qa.json"
        try:
            audit = qa_sim2real(world_dir, episode, candidate, promote=promote)
        except (ImportError, OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
            audit = {"passed": False, "error": str(exc), "type": type(exc).__name__}
            typer.echo(f"Audit unavailable: {exc}", err=True)
        atomic_write(path, json.dumps(audit, indent=2, ensure_ascii=False, allow_nan=False))
        typer.echo(("Sim2Real PASS" if audit["passed"] else "Sim2Real FAIL") + f" -> {path}")
        if not audit["passed"]:
            raise typer.Exit(1)
        return
    if candidate is not None or promote:
        raise typer.BadParameter("--candidate and --promote require --sim2real")
    report = run_qa(world_dir, dataset_dir)
    w = load_world(world_dir)
    if "indoor_layout" in w.extensions:
        from .qa.indoor import qa_indoor
        ep_file = world_dir / "ovon_episodes.json"
        eps = json.loads(ep_file.read_text("utf-8")) if ep_file.is_file() else None
        ind = qa_indoor(world_dir, eps)
        report["findings"].extend(ind)
        report["passed"] = report["passed"] and not any(f["severity"] == "error" for f in ind)
        for f in ind:
            if f["severity"] == "error":
                typer.echo(f"  [ERROR] {f['code']}: {f['message']}")
    typer.echo(("QA PASS" if report["passed"] else "QA FAIL") + f" -> {dataset_dir / 'qa_report.html'}")
    if episode is not None:
        er = qa_episode(world_dir, episode)
        if "m10" in w.extensions:
            from .qa.foundation import gate_visual_fidelity
            vf, vm = gate_visual_fidelity(episode, w.ontology)
            er["findings"].extend(vars(f) for f in vf)
            er.setdefault("metrics", {})["m10_visual_fidelity"] = vm
            er["passed"] = er["passed"] and not any(f.severity == "error" for f in vf)
            (episode / "episode_qa.json").write_text(json.dumps(er, indent=2, ensure_ascii=False), "utf-8")
        typer.echo(("EPISODE QA PASS" if er["passed"] else "EPISODE QA FAIL") + f" -> {episode / 'episode_qa.json'}")
        for f in er["findings"]:
            if f["severity"] == "error":
                typer.echo(f"  [ERROR] {f['code']}: {f['message']}")
        if not er["passed"]:
            raise typer.Exit(2)
    for f in report["findings"]:
        if f["severity"] == "error":
            typer.echo(f"  [ERROR] {f['code']}: {f['message']}")
    if not report["passed"]:
        raise typer.Exit(2)


@app.command()
def run(pipeline: Path):
    """Run an end-to-end pipeline YAML (incremental, fingerprint-cached)."""
    _echo(run_pipeline(pipeline))


@catalog_app.command("import-artlibrary")
def catalog_import(root: Path, catalog: Path = typer.Option(Path("catalog/catalog.json")),
                   root_var: str = "ARTLIBRARY_ROOT", limit: int = typer.Option(None)):
    """Register ArtLibrary assets BY REFERENCE (read-only scan, no copying)."""
    cat = import_artlibrary(root, catalog, root_var, limit)
    _echo({"catalog": str(catalog), "assets": len(cat["assets"]), "roots": cat["roots"]})


@catalog_app.command("list")
def catalog_list(catalog: Path = typer.Option(Path("catalog/catalog.json")), query: str = typer.Option(None)):
    cat = load_catalog(catalog)
    for a in cat["assets"]:
        if query and query.lower() not in json.dumps(a).lower():
            continue
        typer.echo(f"{a['asset_id']:40s} {a.get('license', '?'):24s} {a['rel_path']}")


@catalog_app.command("validate")
def catalog_validate(catalog: Path = typer.Option(Path("catalog/catalog.json")),
                     verify_hash: bool = False,
                     root: list[str] = typer.Option([], help="VAR=PATH root overrides")):
    roots = dict(kv.split("=", 1) for kv in root)
    problems = validate_catalog(catalog, verify_hash, roots)
    for p in problems[:50]:
        typer.echo(p)
    typer.echo(f"{len(problems)} problem(s)")
    if problems:
        raise typer.Exit(2)


def main():
    app()


if __name__ == "__main__":
    main()

