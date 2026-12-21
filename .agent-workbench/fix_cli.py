from pathlib import Path
# 1) BlenderAdapter.compile_capture
p = Path("E:/Argus/src/argus/adapters/blender/__init__.py")
t = p.read_text("utf-8")
add = '''
    def compile_capture(self, world, world_dir, out_dir, plan: dict) -> dict:
        """Emit a multi-frame capture kit consuming an ObserverSampler plan."""
        import json
        import shutil
        out = Path(out_dir) / "blender_capture"
        out.mkdir(parents=True, exist_ok=True)
        atomic_write(out / "world_spec.json",
                     json.dumps(world.model_dump(mode="json", by_alias=True), ensure_ascii=False, indent=2))
        for n in world.nodes:
            if n.geometry is not None and n.geometry.kind == "heightfield":
                dst = out / n.geometry.file
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(Path(world_dir) / n.geometry.file, dst)
        here = Path(__file__).parent
        shutil.copyfile(here / "build_blender_template.py", out / "build_blender.py")
        shutil.copyfile(here / "capture_template.py", out / "capture.py")
        sensor = next(s for s in world.sensors if s.id == plan["poses"][0]["sensor_id"])
        full = dict(plan)
        full["intrinsics"] = sensor.intrinsics.model_dump()
        full.setdefault("samples", 16)
        full["episode_meta"] = {
            "schema_version": "argus_episode/1.0",
            "world_hash": world.meta.generator.params_hash,
            "world_id": world.meta.id,
            "seed": world.meta.generator.seed,
            "spec": plan.get("spec", {}),
            "sampler_stats": plan.get("stats", {}),
            "sensors": {sensor.id: sensor.intrinsics.model_dump()},
            "depth": {"format": "npy_float32", "semantics": "z_buffer_meters",
                      "invalid": "nan", "sky": "nan"},
            "streams": ["rgb", "semantic", "instance", "depth"],
        }
        atomic_write(out / "plan.json", json.dumps(full, ensure_ascii=False, indent=2))
        return {"engine": "blender", "files": [str(out / "capture.py"), str(out / "plan.json")],
                "notes": ["capture kit: blender --background --python capture.py"],
                "run": "blender --background --python capture.py"}
'''
t = t.rstrip() + "\n" + add
p.write_text(t, "utf-8")
# 2) CLI: sample + capture-kit + qa --episode
p = Path("E:/Argus/src/argus/cli.py")
t = p.read_text("utf-8")
t = t.replace("from .qa import run_qa", "from .qa import run_qa\nfrom .qa.episode import qa_episode")
add_cmds = '''
@app.command()
def sample(world_dir: Path, kind: str = "streetview", n: int = 6,
           out: Path = typer.Option(Path("plan.json")), preset: str = "survey",
           gsd: float = 0.05, level: int = 3):
    """Sample observer poses / robot tasks with Oracle prefiltering (deterministic)."""
    from .observers import AerialSpec, ObserverSampler, RobotTaskSpec, StreetViewSpec
    from .oracles import Oracles
    from .pcg.seeds import SeedTree
    w = load_world(world_dir)
    spec = {"streetview": StreetViewSpec(), "aerial": AerialSpec(preset=preset, gsd_m=gsd),
            "robot_task": RobotTaskSpec(level=level)}[kind]
    sampler = ObserverSampler(w, Oracles(w, world_dir))
    res = sampler.sample(spec, SeedTree(w.meta.generator.seed).stream("observer").derive(kind), n)
    plan = {"spec": spec.model_dump(), "poses": [p.model_dump() for p in res.poses], "stats": res.stats}
    out.write_text(json.dumps(plan, ensure_ascii=False, indent=2), "utf-8")
    _echo({"out": str(out), "poses": len(res.poses), "stats": res.stats})


@app.command("capture-kit")
def capture_kit(world_dir: Path, plan: Path, out: Path = typer.Option(Path("build"))):
    """Emit Blender multi-frame capture kit from a sampled plan."""
    w = load_world(world_dir)
    from .adapters.blender import BlenderAdapter
    _echo(BlenderAdapter().compile_capture(w, world_dir, out, json.loads(plan.read_text("utf-8"))))
'''
t = t.replace('@app.command()\ndef qa(world_dir: Path, dataset_dir: Path):', add_cmds + '\n\n@app.command()\ndef qa(world_dir: Path, dataset_dir: Path, episode: Path = typer.Option(None)):')
t = t.replace('    report = run_qa(world_dir, dataset_dir)\n    typer.echo(("QA PASS" if report["passed"] else "QA FAIL") + f" -> {dataset_dir / \'qa_report.html\'}")',
              '    report = run_qa(world_dir, dataset_dir)\n    typer.echo(("QA PASS" if report["passed"] else "QA FAIL") + f" -> {dataset_dir / \'qa_report.html\'}")\n    if episode is not None:\n        er = qa_episode(world_dir, episode)\n        typer.echo(("EPISODE QA PASS" if er["passed"] else "EPISODE QA FAIL") + f" -> {episode / \'episode_qa.json\'}")\n        for f in er["findings"]:\n            if f["severity"] == "error":\n                typer.echo(f"  [ERROR] {f[\'code\']}: {f[\'message\']}")\n        if not er["passed"]:\n            raise typer.Exit(2)')
p.write_text(t, "utf-8")
print("adapter + cli patched")