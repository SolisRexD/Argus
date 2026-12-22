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


- 2026-12-22（追加5）：**M2.1 收口完成**：5 项 P0 修复（depth/instance 翻转+对齐硬检、_grad X/Y、灯光+16-bit instance、MuJoCo quat+Isaac 物理绑定、git 卫生）+ GridNavMesh 小修；78 测试绿；lab-09 重跑 10 帧 Episode QA PASS（对齐 1.0、亮度 153）；Isaac usd_validate 2 绑定生效；MuJoCo 探针 0 err。可进入 M3。

- 2026-12-22（追加6）：**M3a 完成**：RFC-0003 落盘；WorldSpec 1.1（Socket/Light/Environment/open_vocab/tags/sockets/affordances/AssetRef 扩展，1.0 兼容）；TFTree（含 socket/光学系）；3D-DOM select；ArtLibrary 全量 176 项引用索引（室内命中 86、124 带 glTF 尺寸）validate 0 问题；Binder 等比缩放+bind_ref；通用 Prefab/LayoutSolver（贴边/朝向/附着/禁区/回溯/确定性）；BVH 近平面裁剪；AssetGeom 全栈（preview/blender 真 glTF 导入+mujoco/isaac fallback）；--bundle-assets；88 测试绿（78 旧零回归）。等评审后启动 M3b。

- 2026-12-22（追加7）：**M3b 完成**：indoor_layout/1.0 单/双层生成器（真实 CC0 glTF 装填+Proxy 留痕）、MultiFloorGridNavMesh（跨层 A*+脏区刷新）、OVON 采样+CLI、室内 QA 门禁、preview 室内叠加；lab-09 Blender 6 帧真 glTF 渲染 Episode QA PASS（0 废帧、可见性存在性 6/6）；Isaac 双世界 pxr 校验 PASS；97 测试绿。M3a.1=78b9903。


- 2026-12-22?????**M4a ? CPU ????**?ArtLibrary CATALOG_INDEX ?? 448 ????????
  ?363 CC0/85 GPL ????validate 0?urban_block/1.0 ????? + ???????/Lanelet2/???/QA PASS?
  24 ?? glTF ???PBR/HDRI ???UE5 ?? manifest/build/capture ?? EXR ????? py_compile ???
  lab-09 Blender 4.2.23 Cycles CPU 2 ? Episode QA PASS?0 ????? 1.0???? 2/2??? Mask 5/5??
  ?? 107 ?????? 0?M4a ????? UE/Blender?????? GPU/CUDA?M4b ? UE ??? GPU ???


- 2026-12-22?????**M4a.1 ????**?`.gitignore` ???????? `src/argus/datasets/`
  ?? exporters/exr/orthophoto??UE5 EditorActorSubsystem?Actor.tags???????? semantic PP
  ??????????? py_compile?ArtLibrary Wave 2 ?? 474 ??validate 0?
  Wave 2 ????? probe/???????????????? Binding+AssetRef???? 107 ?????
  ? CPU?????? GPU?
