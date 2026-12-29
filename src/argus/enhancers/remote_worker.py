"""CPU-only SSH transport. The remote worker repeats the guard while holding GPU locks."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
from uuid import uuid4

from ..utils import canonical_json, sha256_file
from .gpu_guard import WorkerError, inspect_devices, select_gpus


NO_PROXY = "127.0.0.1,localhost,10.13.0.9"
WORKDIR = "/root/argus-m12c"


def _ssh(host, command, *, stdin=None, stdout=subprocess.PIPE):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", host):
        raise WorkerError("invalid_ssh_alias")
    try:
        return subprocess.run(
            ["ssh", "-T", "-oBatchMode=yes", "-oConnectTimeout=12",
             "-oServerAliveInterval=30", "-oServerAliveCountMax=3", host, command],
            env=dict(os.environ, NO_PROXY=NO_PROXY, no_proxy=NO_PROXY),
            stdin=stdin if stdin is not None else subprocess.DEVNULL,
            stdout=stdout, stderr=subprocess.DEVNULL, check=False,
        )
    except OSError as exc:
        raise WorkerError("ssh_unavailable", host=host) from exc


def _check_node(host, uuids, probe_uuids):
    result = _ssh(host, "/usr/bin/nvidia-smi -q -x")
    if result.returncode:
        raise WorkerError("gpu_query_failed", host=host)
    return inspect_devices(result.stdout, uuids, host, probe_uuids)


def check_gpus(uuids, ssh_host="lab-09-dyy", probe_uuids=()):
    """Probe once on explicitly authorized devices, then enforce a clean second scan."""
    selected = select_gpus(uuids, len(uuids))
    if not set(probe_uuids) <= set(selected):
        raise WorkerError("invalid_probe_selection")
    host, hg, hp = _check_node("host", selected, probe_uuids)
    container, cg, cp = _check_node(ssh_host, selected, probe_uuids)
    if hg != cg:
        raise WorkerError("foreign_graphics")
    if hp or cp:
        for uid in sorted(hp | cp):
            cmd = f"cd {WORKDIR} && timeout -k 2 15 .venv/bin/python probe.py {uid}"
            if _ssh(ssh_host, cmd).returncode:
                raise WorkerError("gpu_probe_failed", gpu_uuid=uid)
        checked = check_gpus(selected, ssh_host)
        checked["probed"] = sorted(hp | cp)
        return checked
    return {"host": host, "container": container}


def _receive(host, command, dest, hashes, size):
    """Accept only unique, expected, regular PNG files. Never extract archive paths."""
    dest.mkdir()
    seen = set()
    with tempfile.TemporaryFile() as archive:
        if _ssh(host, command, stdout=archive).returncode:
            raise WorkerError("download_failed")
        archive.seek(0)
        try:
            with tarfile.open(fileobj=archive, mode="r:") as tar:
                for member in tar:
                    name = member.name
                    if (name not in hashes or name in seen or not member.isreg()
                            or member.size > 4 * size[0] * size[1] + 65536):
                        raise WorkerError("invalid_output_archive")
                    path = dest / name
                    with tar.extractfile(member) as data:
                        path.write_bytes(data.read())
                    if sha256_file(path) != hashes[name]:
                        raise WorkerError("output_checksum_mismatch", frame=name)
                    seen.add(name)
        except tarfile.TarError as exc:
            raise WorkerError("invalid_output_archive") from exc
    if seen != set(hashes):
        raise WorkerError("incomplete_output")


def dispatch(directory: Path, request: dict, *, ssh_host="lab-09-dyy", remote_workdir=WORKDIR):
    """Upload packed inputs only and download RGB into a fresh local staging path."""
    if not re.fullmatch(WORKDIR + r"(?:/[A-Za-z0-9_-]+)*", remote_workdir):
        raise WorkerError("invalid_remote_workdir")
    selected = select_gpus(request["gpu_uuids"], request["num_gpus"])
    if selected != request["gpu_uuids"]:
        raise WorkerError("invalid_gpu_selection")
    initial = check_gpus(selected, ssh_host, request["probe_gpu_uuids"])
    job = uuid4().hex
    prefix = f'cd {remote_workdir} && test "$(pwd -P)" = {remote_workdir} && '
    path = f"jobs/{job}"
    control_dir = directory / "input"
    conditions = json.loads((control_dir / "conditioning.json").read_text("utf-8"))
    request_file = directory / "request.json"
    request_file.write_text(canonical_json(request), "utf-8")
    with tempfile.TemporaryFile() as stream:
        with tarfile.open(fileobj=stream, mode="w") as archive:
            archive.add(request_file, arcname="request.json")
            archive.add(control_dir, arcname="input")
        stream.seek(0)
        upload = (prefix + f"umask 077 && test ! -L jobs && mkdir -p jobs && mkdir {path} "
                  f"&& tar -xf - -C {path}")
        if _ssh(ssh_host, upload, stdin=stream).returncode:
            raise WorkerError("upload_failed", job=job)

    # Recheck after the potentially long upload. Only the worker can close the
    # final race by acquiring its own locks before binding CUDA_VISIBLE_DEVICES.
    guard = check_gpus(selected, ssh_host, request["probe_gpu_uuids"])
    command = (prefix + f"( .venv/bin/python worker.py --job {path} >/dev/null 2>&1; "
               f"rc=$?; cat {path}/worker_result.json; exit $rc )")
    result = _ssh(ssh_host, command)
    try:
        payload = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise WorkerError("missing_worker_result", job=job, returncode=result.returncode) from None
    if not isinstance(payload, dict) or payload.get("schema") != "argus_cosmos_result/1":
        raise WorkerError("invalid_worker_result", job=job)
    if result.returncode or payload.get("status") != "ok":
        code = payload.get("code")
        if not isinstance(code, str) or not re.fullmatch("[a-zA-Z_]{1,48}", code):
            code = "worker_failed"
        raise WorkerError(code, job=job, returncode=result.returncode)
    count = conditions["frame_count"]
    hashes = payload.get("sha256")
    if (payload.get("frame_count") != count or not isinstance(hashes, dict)
            or hashes.keys() != {f"frame_{i:04d}.png" for i in range(count)}):
        raise WorkerError("invalid_output_manifest", job=job)
    _receive(ssh_host, prefix + f"cd {path}/output && tar -cf - -- *.png",
             directory / "output", hashes, conditions["size"])
    return dict(job=job, initial_admission=initial, gpu_free_mib=guard, output_sha256=hashes,
                request_sha256=sha256_file(request_file), provenance=payload.get("provenance"))
