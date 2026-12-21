from pathlib import Path
p = Path("E:/Argus/src/argus/adapters/isaacsim.py")
t = p.read_text("utf-8")
t = t.replace("        c, d = idx[1:, 1:].ravel(), e = idx[1:, :-1].ravel()",
              "        c = idx[1:, 1:].ravel()\n        e = idx[1:, :-1].ravel()")
p.write_text(t, "utf-8")
print("fixed")