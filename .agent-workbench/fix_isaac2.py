from pathlib import Path
p = Path("E:/Argus/src/argus/adapters/isaacsim.py")
t = p.read_text("utf-8")
t = t.replace('        prepend apiSchemas = ["SemanticsAPI", "PhysicsCollisionAPI"]',
              '        prepend apiSchemas = ["SemanticsAPI", "PhysicsCollisionAPI", "SemanticsLabelsAPI:argus"]')
t = t.replace('        string semantics:semanticData = "terrain"',
              '        string semantics:semanticData = "terrain"\n'
              '        token[] semantics:labels:argus = ["class:terrain", "instance:terrain"]')
t = t.replace('            schemas = ["SemanticsAPI", "PhysicsCollisionAPI"]',
              '            schemas = ["SemanticsAPI", "PhysicsCollisionAPI", "SemanticsLabelsAPI:argus"]')
t = t.replace('            lines.append(f\'        custom int argus:instance_id = {n.semantic.instance_id}\')',
              '            lines.append(f\'        custom int argus:instance_id = {n.semantic.instance_id}\')\n'
              '            lines.append(f\'        token[] semantics:labels:argus = ["class:{n.semantic.cls}", "instance:{n.semantic.instance_id}"]\')')
p.write_text(t, "utf-8")
v = Path("E:/Argus/.agent-workbench/tools/usd_validate.py")
s = v.read_text("utf-8")
s = s.replace('from pxr import Usd, UsdGeom, UsdPhysics', 'from pxr import Usd, UsdGeom, UsdPhysics\ntry:\n    from pxr import UsdSemantics\nexcept ImportError:\n    UsdSemantics = None')
s = s.replace('    if prim.HasAPI("SemanticsAPI"):\n        sem += 1\n        assert prim.GetAttribute("semantics:semanticType").Get() == "class"\n        assert prim.GetAttribute("semantics:semanticData").Get()',
              '    if prim.GetAttribute("semantics:semanticData").Get():\n        sem += 1\n        assert prim.GetAttribute("semantics:semanticType").Get() == "class"\n        if UsdSemantics is not None and prim.HasAPI("SemanticsLabelsAPI:argus"):\n            assert prim.GetAttribute("semantics:labels:argus").Get()')
v.write_text(s, "utf-8")
print("patched adapter + validator")