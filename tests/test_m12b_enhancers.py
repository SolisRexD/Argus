"""Offline protocol tests. The trusted source is never supplied by the candidate."""
import json

import numpy as np
from PIL import Image
import pytest
import typer
from typer.testing import CliRunner

from argus.datasets.controls import EDGE_CONTRACT, NORMAL_CONTRACT
from argus.datasets.exr import write_exr_float32
from argus.enhancers import EnhancedFrame, enhance_episode, register_backend, verify_enhancement
from argus.enhancers.cli import enhance
from argus.observers.episode import CONTROL_STREAMS, EpisodeWriter, validate_episode
from argus.utils import sha256_file


def _source(root, count=6):
    streams = CONTROL_STREAMS[:count]
    meta = {"streams": streams, "depth": {"format": "exr_float32", "semantics": "z_buffer_meters"}}
    if count == 6:
        meta.update(normal=NORMAL_CONTRACT, edge=EDGE_CONTRACT, video={"fps": 12})
    writer = EpisodeWriter(root, meta)
    for name in streams:
        (root / name).mkdir()
    for i in range(2):
        files = {}
        for name in streams:
            ext = "exr" if name in {"depth", "normal"} else "png"
            files[name] = f"{name}/frame_{i:04d}.{ext}"
            path = root / files[name]
            if ext == "exr":
                write_exr_float32(path, np.ones((8, 9, 3) if name == "normal" else (8, 9)))
            elif name == "rgb":
                Image.new("RGB", (9, 8), (80 + i, 72, 96)).save(path)
            else:
                Image.new("I;16" if name == "instance" else "L", (9, 8), i).save(path)
        frame = dict(frame_idx=i, sensor_id="cam", t=[i, 0, 0], r_quat=[1, 0, 0, 0], files=files)
        if count == 6:
            frame.update(timestamp_s=i / 12, sha256={k: sha256_file(root / p) for k, p in files.items()})
        writer.add_frame(frame)
    writer.close()
    (root / "poses.json").write_text("[0,1]", "utf8")
    return root


def _hashes(root):
    return {p.relative_to(root): sha256_file(p) for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("streams", [1, 4, 6])
def test_identity_preserves_source_and_all_controls(tmp_path, streams):
    src = _source(tmp_path / "src", streams)
    hashes = _hashes(src)
    dst = enhance_episode(src, tmp_path / "copy")
    assert _hashes(src) == hashes
    assert validate_episode(dst) == verify_enhancement(src, dst) == []
    for rel, digest in hashes.items():
        if rel.name != "frames.jsonl":
            assert digest == sha256_file(dst / rel)
        if rel.parts[0] == "rgb":
            assert digest == sha256_file(dst / "rgb_cg" / rel.name)


def test_grade_cli_is_deterministic_and_refreshes_video_hashes(tmp_path):
    src = _source(tmp_path / "src")
    app = typer.Typer()
    app.command()(enhance)
    args = [str(src), "--backend", "dryrun_grade", "--seed", "46", "--control-weights",
            '{"depth":0.7}', "--options", '{"gain":1.15}', "--out", str(tmp_path / "cli")]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    dst = tmp_path / "cli"
    assert CliRunner().invoke(app, args).exit_code != 0
    ref = enhance_episode(src, tmp_path / "api", "dryrun_grade", 46, options={"gain": 1.15})
    assert _hashes(dst / "rgb") == _hashes(ref / "rgb") != _hashes(src / "rgb")
    assert verify_enhancement(src, dst) == []
    manifest = json.loads((dst / "enhance_provenance.json").read_text("utf8"))
    assert manifest["control_weights"] == {"depth": .7} and manifest["seed"] == 46
    assert manifest["model_id"] == "argus/dryrun_grade" and manifest["model_version"]
    for line, record in zip((dst / "frames.jsonl").read_text("utf8").splitlines(),
                            manifest["frames"], strict=True):
        fr = json.loads(line)
        assert fr["sha256"] == {k: sha256_file(dst / p) for k, p in fr["files"].items()}
        assert record["elapsed_ms"] >= 0 and not record["redraw_retried"]


@pytest.mark.parametrize("edit", ["instance", "rgb_cg", "pose", "missing", "mirror", "metadata",
                                  "sidecar", "file_path", "stale_source", "provenance", "absent_control"])
def test_independent_verifier_detects_reforged_manifests(tmp_path, edit):
    src = _source(tmp_path / "src")
    dst = enhance_episode(src, tmp_path / "copy")
    prov = dst / "enhance_provenance.json"
    manifest = json.loads(prov.read_text("utf8"))
    frames = dst / "frames.jsonl"
    data = [json.loads(row) for row in frames.read_text("utf8").splitlines()]
    if edit == "pose":
        data[0]["t"][0] += 1
    elif edit == "instance":
        path = dst / data[0]["files"]["instance"]
        Image.new("I;16", (9, 8), 500).save(path)
        data[0]["sha256"]["instance"] = sha256_file(path)
        manifest["frames"][0]["control_sha256"]["instance"] = sha256_file(path)
    elif edit == "rgb_cg":
        path = dst / manifest["frames"][0]["rgb_cg"]
        Image.new("RGB", (9, 8)).save(path)
        manifest["frames"][0]["rgb_cg_sha256"] = sha256_file(path)
    elif edit == "file_path":
        data[0]["files"]["rgb"] = "../src/rgb/frame_0000.png"
    elif edit == "missing":
        data.pop()
        manifest["frames"].pop()
    elif edit == "provenance":
        del manifest["frames"][0]["elapsed_ms"]
    elif edit == "absent_control":
        manifest["control_weights"]["unknown"] = 1.0
    elif edit == "stale_source":
        (src / data[0]["files"]["rgb"]).write_bytes((src / data[1]["files"]["rgb"]).read_bytes())
    else:
        path = dst / {"mirror": "episode_meta.json", "metadata": "meta.json", "sidecar": "poses.json"}[edit]
        path.write_text("{}", "utf8")
        manifest["metadata_sha256"][path.name] = sha256_file(path)
    frames.write_text("".join(json.dumps(row) + "\n" for row in data), "utf8")
    manifest["frames_sha256"] = sha256_file(frames)
    prov.write_text(json.dumps(manifest), "utf8")
    assert verify_enhancement(src, dst)


def test_plugin_isolation_retries_and_atomic_abort(tmp_path):
    class Backend:
        model_id, model_version = "fixture", "test"

        def enhance(self, frames, *, seed, control_weights, options):
            for frame in frames:
                assert frame.index == frame.frame["frame_idx"]
                assert frame.controls["depth"] == (src / frame.frame["files"]["depth"]).read_bytes()
                frame.frame["t"][0] += 1
                frame.controls.clear()
                yield EnhancedFrame(frame.index, frame.rgb, retries=2)
                if options.get("short"):
                    return

    src = _source(tmp_path / "src")
    register_backend("fixture_m12b", Backend())
    dst = enhance_episode(src, tmp_path / "ok", "fixture_m12b")
    assert not verify_enhancement(src, dst)
    manifest = json.loads((dst / "enhance_provenance.json").read_text("utf8"))
    assert all(r["redraw_retried"] and r["retries"] == 2 for r in manifest["frames"])
    with pytest.raises(ValueError, match="omitted"):
        enhance_episode(src, tmp_path / "missing", "fixture_m12b", options={"short": True})
    assert set(tmp_path.iterdir()) == {src, dst}


def test_writer_rejects_aliases_and_traversal(tmp_path):
    src = _source(tmp_path / "src")
    for dst in (src, src / "out", tmp_path):
        with pytest.raises(ValueError, match="disjoint"):
            enhance_episode(src, dst)
    frames = src / "frames.jsonl"
    data = [json.loads(row) for row in frames.read_text("utf8").splitlines()]
    for path in ("../outside", r"..\outside", r"C:\outside", "//host/dir/file"):
        data[0]["files"]["rgb"] = path
        frames.write_text("".join(json.dumps(row) + "\n" for row in data), "utf8")
        with pytest.raises(ValueError, match="invalid episode path"):
            enhance_episode(src, tmp_path / "out")
    assert set(tmp_path.iterdir()) == {src}
