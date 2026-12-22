import json
import struct
import numpy as np
from argus.datasets.exr import read_exr_float32
from argus.observers.episode import EpisodeWriter, validate_episode


def _attr(name, typ, data):
    return name.encode() + b"\0" + typ.encode() + b"\0" + struct.pack("<I", len(data)) + data


def write_exr_r32(path, a):
    h, w = a.shape
    header = struct.pack("<II", 20000630, 2)
    channel = b"R\0" + struct.pack("<iB3xii", 2, 0, 1, 1) + b"\0"
    header += _attr("channels", "chlist", channel)
    header += _attr("compression", "compression", b"\0")
    header += _attr("dataWindow", "box2i", struct.pack("<4i", 0, 0, w - 1, h - 1))
    header += _attr("lineOrder", "lineOrder", b"\0") + b"\0"
    table_pos = len(header) + h * 8
    offsets = []; chunks = []; pos = table_pos
    for y in range(h):
        payload = a[y].astype("<f4").tobytes()
        offsets.append(pos); chunks.append(struct.pack("<iI", y, len(payload)) + payload)
        pos += 8 + len(payload)
    path.write_bytes(header + struct.pack(f"<{h}Q", *offsets) + b"".join(chunks))


def test_exr_float32_protocol_and_reader(tmp_path):
    a = np.array([[1, np.nan], [3.5, 8]], np.float32)
    p = tmp_path / "depth.exr"; write_exr_r32(p, a)
    b = read_exr_float32(p)
    assert b.dtype == np.float32 and np.isnan(b[0, 1]) and np.allclose(b[[0, 1, 1], [0, 0, 1]], [1, 3.5, 8])
    ep = EpisodeWriter(tmp_path / "ep", {"depth": {"format": "exr_float32", "semantics": "z_buffer_meters", "invalid": "nan", "sky": "nan"}})
    write_exr_r32(ep.dir / "d.exr", a)
    ep.add_frame({"frame_idx": 0, "t": [0, 0, 2], "r_quat": [1, 0, 0, 0], "sensor_id": "c", "files": {"depth": "d.exr"}})
    ep.close()
    assert validate_episode(ep.dir) == []
    (ep.dir / "meta.json").write_text(json.dumps({**json.loads((ep.dir / "meta.json").read_text()), "depth": {"format": "exr_float32", "semantics": "bad"}}), "utf8")
    assert validate_episode(ep.dir)
