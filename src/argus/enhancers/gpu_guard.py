"""Dependency-free GPU admission shared by the SSH caller and the Linux worker."""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET

GPU_UUIDS = ("GPU-d4f94119-747f-d5f0-7671-2a8089ee5fa7",
             "GPU-1ba5825e-38ee-5dc3-2514-eb000355f95b")
MIN_FREE_MIB = 28000


class WorkerError(ValueError):
    """Only structured diagnostic fields cross the remote trust boundary."""

    def __init__(self, code, **context):
        self.reason = dict(code=code, **context)
        super().__init__(json.dumps(self.reason, sort_keys=True))


def select_gpus(allowed, count):
    if (not isinstance(allowed, (tuple, list)) or any(x not in GPU_UUIDS for x in allowed)
            or type(count) is not int or count not in (1, 2)
            or len(set(allowed)) != len(allowed) or len(allowed) < count):
        raise WorkerError("invalid_gpu_selection")
    # An occupied first choice cannot silently redirect an operator's job.
    return list(allowed[:count])


def guard(xml: str | bytes, uuids: list[str], host="worker") -> dict[str, int]:
    """Validate all requested UUIDs from /usr/bin/nvidia-smi -q -x. No index fallback."""
    select_gpus(uuids, len(uuids))
    try:
        nodes = ET.fromstring(xml).findall("gpu")
    except ET.ParseError as exc:
        raise WorkerError("gpu_query_invalid", host=host) from exc
    free = {}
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
        if len(processes):
            raise WorkerError("gpu_busy", host=host, gpu_uuid=uid, processes=len(processes),
                              free_mib=free[uid])
        if free[uid] < MIN_FREE_MIB:
            raise WorkerError("gpu_low_memory", host=host, gpu_uuid=uid, free_mib=free[uid],
                              required_mib=MIN_FREE_MIB)
    return free
