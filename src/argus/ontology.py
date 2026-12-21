"""Default semantic ontology (single source of truth; configs/ontology/core.yaml is an export view).

Stencil conventions inherited from legacy Argus: 0 = background/unlabeled, 250 = unknown.
"""
from __future__ import annotations

from .ir.core import Ontology, OntologyClass

CLASSES = [
    ("road", 2, (128, 64, 128), "surface"),
    ("sidewalk", 3, (244, 35, 232), "surface"),
    ("curb_border", 4, (196, 196, 196), "surface"),
    ("building", 5, (70, 70, 70), "object"),
    ("vehicle", 6, (0, 0, 142), "object"),
    ("sky", 7, (70, 130, 180), "environment"),
    ("traffic_sign", 8, (220, 220, 0), "object"),
    ("bench", 9, (153, 153, 153), "object"),
    ("fence", 10, (190, 153, 153), "object"),
    ("bridge", 11, (150, 100, 100), "structure"),
    ("manhole", 12, (80, 80, 80), "surface"),
    ("fountain", 13, (0, 80, 100), "object"),
    ("umbrella", 14, (255, 165, 0), "object"),
    ("tree", 15, (34, 139, 34), "vegetation"),
    ("bush", 16, (0, 100, 0), "vegetation"),
    ("grass", 17, (124, 205, 124), "vegetation"),
    ("flowerbed", 18, (255, 192, 203), "vegetation"),
    ("terrain", 19, (152, 130, 100), "surface"),
    ("prop", 20, (250, 170, 30), "object"),
    ("fx", 21, (200, 200, 255), "environment"),
    ("pedestrian", 22, (220, 20, 60), "object"),
    ("obstacle", 23, (255, 80, 0), "object"),
    ("road_marking", 24, (255, 255, 255), "surface"),
    ("crosswalk", 25, (230, 230, 230), "surface"),
]

BACKGROUND_STENCIL = 0
UNKNOWN_STENCIL = 250


def default_ontology() -> Ontology:
    return Ontology(classes=[OntologyClass(id=i, stencil=s, color=c, parent=p) for i, s, c, p in CLASSES])
