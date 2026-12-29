"""CPU-only integration check of the M12-A inputs. Never dispatch inference."""
from __future__ import annotations

import json
from pathlib import Path
import tarfile
import tempfile
from uuid import uuid4

from PIL import Image

from argus.enhancers import EnhanceFrame
from argus.enhancers.conditioning import pack_conditions
from argus.enhancers.cosmos_transfer import CosmosOptions, _request
from argus.enhancers.remote_worker import WORKDIR, _ssh
from argus.utils import canonical_json, sha256_file


def frames(root):
    meta = json.loads((root / "meta.json").read_text("utf8"))
    for row in (root / "frames.jsonl").read_text("utf8").splitlines():
        f = json.loads(row)
        files = f["files"]
        with Image.open(root / files["rgb"]) as img:
            yield EnhanceFrame(f["frame_idx"], img.convert("RGB"),
                               {k: (root / files[k]).read_bytes() for k in ("depth", "semantic", "edge")},
                               f, meta)


def stage(key, path):
    job = uuid4().hex
    folder = path / job
    source = Path("datasets/river_valley_town_800m_m12a" + ("_drive" if key == "drive" else "") + "_episode")
    data = pack_conditions(frames(source), folder / "input")
    (folder / "request.json").write_text(canonical_json(_request(CosmosOptions(), 42, {}, 0)), "utf8")
    with tempfile.TemporaryFile() as stream:
        with tarfile.open(fileobj=stream, mode="w") as archive:
            archive.add(folder / "input", arcname="input")
            archive.add(folder / "request.json", arcname="request.json")
        stream.seek(0)
        result = _ssh("lab-09-dyy", f"cd {WORKDIR} && umask 077 && mkdir -p jobs && "
                      f"mkdir jobs/{job} && tar -xf - -C jobs/{job}", stdin=stream)
        if result.returncode:
            raise RuntimeError("CPU staging failed")
    return dict(job=job, manifest_sha256=sha256_file(folder / "input/conditioning.json"),
                files=len(data.pop("sha256")), **data)


if __name__ == "__main__":
    destination = Path("build/m12c")
    destination.mkdir(parents=True, exist_ok=True)
    result = {}
    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        for name in ("drive", "town"):
            result[name] = stage(name, Path(tmp))
            print(name, result[name]["job"], flush=True)
            (destination / "packed.json").write_text(json.dumps(result, indent=2), "utf8")
