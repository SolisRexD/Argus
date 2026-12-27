import json

import numpy as np
from PIL import Image

from argus.ir.core import GeneratorInfo, Meta, Node, Physics, PrimitiveGeom, Semantic, Transform, WorldSpec
from argus.ontology import default_ontology
from argus.qa.foundation import gate_grounding, gate_visual_fidelity


def _world(node):
    return WorldSpec(meta=Meta(id="qa", name="qa", generator=GeneratorInfo(
        name="test", version="1", seed=1, params_hash="x")),
        ontology=default_ontology(), nodes=[node])


def test_grounding_gate_rejects_floating_entity(tmp_path):
    node = Node(id="float", transform=Transform(t=(0, 0, 3)),
                geometry=PrimitiveGeom(shape="box", size=(1, 1, 1)),
                semantic=Semantic(cls="prop", instance_id=1,
                                  attributes={"support_z": 0.0}))
    findings, metrics = gate_grounding(_world(node), tmp_path)
    assert any(f.severity == "error" for f in findings)
    assert metrics["worst_positive_error_m"] > 0.06


def test_visual_fidelity_gate_accepts_textured_frame(tmp_path):
    ep = tmp_path / "episode"
    ep.mkdir()
    arr = np.indices((64, 64)).sum(axis=0).astype(np.uint8) * 3
    Image.fromarray(arr).save(ep / "rgb.png")
    (ep / "frames.jsonl").write_text(json.dumps({"frame_idx": 0, "files": {"rgb": "rgb.png"}}) + "\n")
    findings, metrics = gate_visual_fidelity(ep)
    assert findings[0].severity == "info"
    assert metrics["gradient_p75_median"] >= 1.0
