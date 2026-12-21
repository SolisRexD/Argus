# STATE

- 2026-12-22：RFC-0001 评审通过（5 决策 + 3 硬约束锁定）。
- 2026-12-22：**Milestone 1 完成**。61 项单测全绿；road_demo(cross,seed42) 与
  roundabout_demo(seed7) 两条端到端管线 QA PASS；增量验证入口
  `.agent-workbench/tools/verify.py`（缓存 verification/m1_cache.json）。
- 产物：worlds/{road_demo,roundabout_demo}（IR+preview）、build/*（gazebo SDF + blender kit）、
  datasets/*（lanelet2_map.osm + map_projector_info.yaml + ortho/semantic/dsm.tif + occupancy + qa_report）。
- catalog/catalog.json：ArtLibrary 前 25 项引用式注册，validate 0 问题。
- 下一步：M2（terrain_field + MuJoCo/Isaac + 目录全量导入）。
