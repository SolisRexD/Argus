"""Content-addressed, full-detail vehicle import for UE Interchange."""
import hashlib
import json
import struct
from pathlib import Path

from ...assets.vehicle import bake_vehicle


def assemble_vehicle(source: Path, destination: Path) -> Path:
    doc, buf = bake_vehicle(source)
    header = json.dumps(doc, separators=(",", ":")).encode()
    header += b" " * (-len(header) % 4)
    payload = (struct.pack("<4sIII4s", b"glTF", 2, 28 + len(header) + len(buf), len(header), b"JSON")
               + header + struct.pack("<I4s", len(buf), b"BIN\0") + buf)
    target = destination / f"{source.stem}_{hashlib.sha256(payload).hexdigest()[:12]}.glb"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    return target
