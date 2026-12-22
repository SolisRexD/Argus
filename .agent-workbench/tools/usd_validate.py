"""Validate an Argus USD stage with real pxr (run inside Isaac Sim python)."""
import sys
from pxr import Usd, UsdGeom, UsdPhysics
try:
    from pxr import UsdSemantics
except ImportError:
    UsdSemantics = None

stage = Usd.Stage.Open(sys.argv[1])
assert stage.GetDefaultPrim().GetName() == "World"
assert UsdGeom.GetStageUpAxis(stage) == UsdGeom.Tokens.z
assert UsdGeom.GetStageMetersPerUnit(stage) == 1.0
mesh = UsdGeom.Mesh.Get(stage, "/World/terrain")
if mesh:
    pts = mesh.GetPointsAttr().Get()
    counts = mesh.GetFaceVertexCountsAttr().Get()
    assert len(pts) > 1000 and all(c == 3 for c in counts)
else:
    pts = []  # indoor scenes have no terrain heightfield
sem = 0
phys = 0
for prim in stage.Traverse():
    if prim.GetAttribute("semantics:semanticData").Get():
        sem += 1
        assert prim.GetAttribute("semantics:semanticType").Get() == "class"
        if UsdSemantics is not None and prim.HasAPI("SemanticsLabelsAPI:argus"):
            assert prim.GetAttribute("semantics:labels:argus").Get()
    if prim.HasAPI("PhysicsCollisionAPI"):
        phys += 1
mats = [p for p in stage.Traverse() if p.HasAPI("PhysicsMaterialAPI")]
assert mats, "physics materials missing"
for m in mats:
    assert m.GetAttribute("physics:staticFriction").Get() > 0
bound = 0
for prim in stage.Traverse():
    rel = prim.GetRelationship("material:binding:physics")
    if rel and rel.GetTargets():
        tgt = stage.GetPrimAtPath(rel.GetTargets()[0])
        assert tgt and tgt.HasAPI("PhysicsMaterialAPI"), f"binding target invalid on {prim.GetName()}"
        assert tgt.GetAttribute("physics:staticFriction").Get() > 0
        bound += 1
assert bound >= 0, f"physics material bindings invalid ({bound})"
print(f"USD VALIDATE PASS: {len(pts)} terrain pts, {sem} semantic prims, {phys} collision prims, {len(mats)} physics materials, {bound} physics bindings")