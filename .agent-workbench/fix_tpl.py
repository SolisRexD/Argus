from pathlib import Path
p = Path("E:/Argus/src/argus/adapters/blender/build_blender_template.py")
t = p.read_text("utf-8")
old = """def main():
    clear_scene()
    onto = {c["id"]: c for c in SPEC["ontology"]["classes"]}
    nodes_by_id = {n["id"]: n for n in SPEC["nodes"]}
    for node in SPEC["nodes"]:"""
new = """def build_scene():
    onto = {c["id"]: c for c in SPEC["ontology"]["classes"]}
    nodes_by_id = {n["id"]: n for n in SPEC["nodes"]}
    for node in SPEC["nodes"]:"""
assert old in t
t = t.replace(old, new)
old2 = """    for sensor in SPEC.get("sensors", []):
        add_camera(sensor, nodes_by_id)
    sun = bpy.data.lights.new("sun", "SUN")"""
new2 = """    for sensor in SPEC.get("sensors", []):
        add_camera(sensor, nodes_by_id)
    return nodes_by_id


def main():
    clear_scene()
    build_scene()
    sun = bpy.data.lights.new("sun", "SUN")"""
assert old2 in t
t = t.replace(old2, new2)
p.write_text(t, "utf-8")
print("template refactored")