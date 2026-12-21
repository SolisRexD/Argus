from pathlib import Path
p = Path("E:/Argus/src/argus/adapters/__init__.py")
t = p.read_text("utf-8")
t = t.replace("from .mujoco import MuJoCoAdapter", "from .mujoco import MuJoCoAdapter\nfrom .isaacsim import IsaacSimAdapter")
t = t.replace('"mujoco": MuJoCoAdapter}', '"mujoco": MuJoCoAdapter, "isaacsim": IsaacSimAdapter}')
t = t.replace('ROADMAP = {"isaacsim": "Milestone 2 (usda compile)", "ue5": "Milestone 4"}', 'ROADMAP = {"ue5": "Milestone 4"}')
p.write_text(t, "utf-8")
print("registry updated")