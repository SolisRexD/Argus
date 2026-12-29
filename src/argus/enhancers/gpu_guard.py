"""Dependency-free GPU admission shared by the SSH caller and the Linux worker."""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET

GPU_UUIDS = ("GPU-65b7ecd9-a6bb-b087-8492-051076f1be14",
             "GPU-1ba5825e-38ee-5dc3-2514-eb000355f95b")
UUID = re.compile(r"GPU-[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
MIN_FREE_MIB = 28000


class WorkerError(ValueError):
    """Only structured diagnostic fields cross the remote trust boundary."""

    def __init__(self, code, **context):
        self.reason = dict(code=code, **context)
        super().__init__(json.dumps(self.reason, sort_keys=True))


def select_gpus(allowed, count):
    if (not isinstance(allowed, (tuple, list))
            or any(not isinstance(x, str) or not UUID.fullmatch(x) for x in allowed)
            or type(count) is not int or count not in (1, 2)
            or len(set(allowed)) != len(allowed) or len(allowed) < count):
        raise WorkerError("invalid_gpu_selection")
    # An occupied first choice cannot silently redirect an operator's job.
    return list(allowed[:count])


def inspect_devices(xml, uuids, host, probe_uuids=()):
    """Validate all requested UUIDs from /usr/bin/nvidia-smi -q -x. No index fallback."""
    select_gpus(uuids, len(uuids))
    try:
        nodes = ET.fromstring(xml).findall("gpu")
    except ET.ParseError as exc:
        raise WorkerError("gpu_query_invalid", host=host) from exc
    free, graphics, pending = {}, {}, set()
    for uid in uuids:
        matches = [node for node in nodes if node.findtext("uuid") == uid]
        if len(matches) != 1:
            raise WorkerError("gpu_not_visible", host=host, gpu_uuid=uid)
        device = matches[0]
        amount = re.fullmatch(r"(\d+)\s+MiB", device.findtext("fb_memory_usage/free", "").strip())
        processes = device.find("processes")
        if not amount or processes is None or (processes.text or "").strip():
            raise WorkerError("gpu_status_unknown", host=host, gpu_uuid=uid)
        free[uid] = int(amount.group(1))
        graphics[uid] = sorted(p.findtext("process_name") for p in processes
                               if p.findtext("type") == "G" and p.findtext("process_name"))
        if len(processes) != len(graphics[uid]):
            # A small training job is still a job. Only the operator-identified
            # lab background process can trigger a probe. It must disappear.
            if (uid in probe_uuids and len(processes) == 1 and processes[0].findtext("type") == "C"
                    and processes[0].findtext("process_name") == "/root/train/train.py"
                    and (used := re.fullmatch(r"(\d+) MiB", processes[0].findtext("used_memory", "")))
                    and 0 < int(used[1]) <= 1280):
                pending.add(uid)
            else:
                raise WorkerError("gpu_busy", host=host, gpu_uuid=uid, processes=len(processes),
                                  free_mib=free[uid])
        if free[uid] < MIN_FREE_MIB:
            raise WorkerError("gpu_low_memory", host=host, gpu_uuid=uid, free_mib=free[uid],
                              required_mib=MIN_FREE_MIB)
    return free, graphics, pending


def guard(xml: str | bytes, uuids: list[str], host="worker") -> dict[str, int]:
    """Final local check never permits remaining compute, including background load."""
    return inspect_devices(xml, uuids, host)[0]
