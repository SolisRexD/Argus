"""End-to-end Milestone 1 slice via pipeline YAML, incl. incremental cache."""
import yaml

from argus.pipeline import run_pipeline


def _write_cfg(base, kind="cross"):
    (base / "configs" / "pipelines").mkdir(parents=True)
    (base / "configs" / "generators").mkdir(parents=True)
    (base / "configs" / "generators" / "g.yaml").write_text(f"kind: {kind}\ngeoref: nwpu_changan\n", "utf-8")
    cfg = {"name": "e2e", "seed": 42, "world_dir": "worlds/e2e", "build_dir": "build/e2e",
           "dataset_dir": "datasets/e2e",
           "generate": {"domain": "road", "config": "configs/generators/g.yaml"},
           "preview": {"enabled": True}, "compile": ["gazebo", "blender"],
           "export": {"formats": ["lanelet2", "geotiff", "occupancy"], "gsd": 0.1}}
    p = base / "configs" / "pipelines" / "e2e.yaml"
    p.write_text(yaml.safe_dump(cfg), "utf-8")
    return p


def test_e2e_and_cache(tmp_path):
    cfg = _write_cfg(tmp_path)
    r1 = run_pipeline(cfg)
    assert r1["qa_passed"] is True
    assert r1["steps"]["generate"] == "done"
    assert (tmp_path / "datasets" / "e2e" / "qa_report.html").is_file()
    assert (tmp_path / "datasets" / "e2e" / "lanelet2_map.osm").is_file()
    assert (tmp_path / "datasets" / "e2e" / "ortho.tif").is_file()
    assert (tmp_path / "build" / "e2e" / "gazebo" / "world.sdf").is_file()
    assert (tmp_path / "worlds" / "e2e" / "preview" / "index.html").is_file()
    r2 = run_pipeline(cfg)
    assert all(v.startswith("skipped") for v in r2["steps"].values())
    assert r2["qa_passed"] is True


def test_e2e_roundabout(tmp_path):
    cfg = _write_cfg(tmp_path, kind="roundabout")
    r = run_pipeline(cfg)
    assert r["qa_passed"] is True
