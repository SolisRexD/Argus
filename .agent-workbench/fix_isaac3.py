from pathlib import Path
p = Path("E:/Argus/src/argus/adapters/isaacsim.py")
t = p.read_text("utf-8")
broken = "        lines.append('        string semantics:semanticData = \"terrain\"\n        token[] semantics:labels:argus = [\"class:terrain\", \"instance:terrain\"]')"
fixed = "        lines.append('        string semantics:semanticData = \"terrain\"')\n        lines.append('        token[] semantics:labels:argus = [\"class:terrain\", \"instance:terrain\"]')"
assert broken in t, "broken pattern not found"
t = t.replace(broken, fixed)
p.write_text(t, "utf-8")
print("fixed")