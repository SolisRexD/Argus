from pathlib import Path
p = Path("E:/Argus/src/argus/observers/sampler.py")
t = p.read_text("utf-8")
old = """        minx, miny, maxx, maxy = poly.bounds
        # roof clearance over whole region"""
new = """        minx, miny, maxx, maxy = poly.bounds
        # inset by half footprint so every frame is fully inside the world
        minx += foot_w / 2; maxx -= foot_w / 2
        miny += foot_h / 2; maxy -= foot_h / 2
        # roof clearance over whole region"""
assert old in t
t = t.replace(old, new)
p.write_text(t, "utf-8")
q = Path("E:/Argus/src/argus/qa/episode.py")
s = q.read_text("utf-8")
old2 = """        if set(np.unique(inst)) - {0} > set(inst2 for inst2 in range(1, 100000)):
            pass"""
new2 = """        known = {n.semantic.instance_id for n in world.nodes if n.semantic is not None}
        unknown = set(int(v) for v in np.unique(inst)) - {0} - known
        if unknown:
            add("episode.instance_ids", False, f"frame {fr['frame_idx']}: unknown instance ids {sorted(unknown)[:5]}")"""
assert old2 in s
s = s.replace(old2, new2)
q.write_text(s, "utf-8")
print("fixed sampler inset + qa instance check")