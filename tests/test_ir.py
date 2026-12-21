"""IR schema, determinism, package IO."""
import json

import pytest
from pydantic import ValidationError

from argus.generators.road import generate
from argus.ir.core import (Meta, GeneratorInfo, Node, Ontology, OntologyClass, PrimitiveGeom,
                           Semantic, WorldSpec)
from argus.ir.io import content_hash, load_world, save_world, verify_manifest
from argus.utils import derived_seed


def _meta():
    return Meta(id="t", name="t", generator=GeneratorInfo(name="g", version="0", seed=1, params_hash="x"))


def test_ontology_unique_stencil():
    with pytest.raises(ValidationError):
        Ontology(classes=[OntologyClass(id="a", stencil=2, color=(1, 2, 3)),
                          OntologyClass(id="b", stencil=2, color=(4, 5, 6))])


def test_visible_node_requires_semantic():
    with pytest.raises(ValidationError):
        WorldSpec(meta=_meta(), ontology=Ontology(classes=[OntologyClass(id="road", stencil=2, color=(1, 2, 3))]),
                  nodes=[Node(id="n", geometry=PrimitiveGeom(shape="box", size=(1, 1, 1)))])


def test_unknown_parent_rejected():
    onto = Ontology(classes=[OntologyClass(id="road", stencil=2, color=(1, 2, 3))])
    with pytest.raises(ValidationError):
        WorldSpec(meta=_meta(), ontology=onto,
                  nodes=[Node(id="n", parent="ghost", geometry=PrimitiveGeom(shape="box", size=(1, 1, 1)),
                              semantic=Semantic(cls="road", instance_id=1))])


@pytest.mark.parametrize("kind", ["straight", "tee", "cross", "roundabout"])
def test_generator_determinism(kind):
    w1, a1, _ = generate({"kind": kind}, 42, "w")
    w2, a2, _ = generate({"kind": kind}, 42, "w")
    assert content_hash(w1) == content_hash(w2)
    assert (a1["attachments/terrain.f32.npy"] == a2["attachments/terrain.f32.npy"]).all()
    w3, _, _ = generate({"kind": kind}, 43, "w")
    assert content_hash(w1) != content_hash(w3)


def test_derived_seed_independent_streams():
    assert derived_seed("layout", 1) != derived_seed("camera", 1)
    assert derived_seed("layout", 1) == derived_seed("layout", 1)


def test_save_load_manifest(world_pkg):
    w, wd = world_pkg
    w2 = load_world(wd)
    assert content_hash(w2) == content_hash(w)
    assert verify_manifest(wd) == []
    # tamper detection
    p = wd / "world_spec.json"
    orig = p.read_bytes()
    p.write_bytes(orig + b" ")
    assert any("world_spec" in s for s in verify_manifest(wd))
    p.write_bytes(orig)
