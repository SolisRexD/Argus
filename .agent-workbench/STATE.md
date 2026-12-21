# STATE

- 2026-12-22：RFC-0001 评审通过（5 决策 + 3 硬约束锁定）。
- 2026-12-22：**Milestone 1 完成**。61 项单测全绿；road_demo(cross,seed42) 与
  roundabout_demo(seed7) 两条端到端管线 QA PASS；增量验证入口
  `.agent-workbench/tools/verify.py`（缓存 verification/m1_cache.json）。
- 产物：worlds/{road_demo,roundabout_demo}（IR+preview）、build/*（gazebo SDF + blender kit）、
  datasets/*（lanelet2_map.osm + map_projector_info.yaml + ortho/semantic/dsm.tif + occupancy + qa_report）。
- catalog/catalog.json：ArtLibrary 前 25 项引用式注册，validate 0 问题。
- 下一步：M2（terrain_field + MuJoCo/Isaac + 目录全量导入）。

- 2026-12-22（追加）：WSL Ubuntu-24.04 与 lab-09 环境对齐完成（源/RMW/版本），
  Gazebo 8.15.0 真引擎冒烟 WSL+lab 双 PASS；修复 terrain.obj 法线缺陷与 verify 假绿；
  62 项单测全绿。Blender 4.2.23 仅 lab-09 有（/root/blender/blender），WSL 未装（不在本次范围）。

- 2026-12-22（追加2）：lab-09 Blender 4.2.23 冒烟 PASS（build+语义复核+CPU 渲染）。**M1 全部验收完成**，等待用户下一步指示。


- 2026-12-22（追加3）：M1 尾项收口完成（lanelet2 C++ 真加载 + heading 符号实证修正 + 2 项 WSL 集成测试，64 测试绿）。RFC-0002 草案待评审；M2 业务代码未动。


- 2026-12-22（追加4）：**M2 双闭环完成**。通用内核（seeds/binder/oracles/observers+episode）落地；闭环A：10帧 Blender 真渲染 Episode QA PASS（0废帧、6可见性交叉复核全过）；闭环B：terrain_field+MuJoCo mj_ray 探针 err 0.00000 m + Isaac usda 真 pxr 校验 PASS。76 测试绿。等待下一步指示。

