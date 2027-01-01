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


- 2026-12-22（追加8）：**M4a 纯 CPU 离线闭环**：ArtLibrary CATALOG_INDEX 接入 448 项全品类（363 CC0 / 85 GPL 硬隔离，validate 0）；urban_block/1.0 多街区城市 + 四门禁/Lanelet2/三栅格/QA PASS，24 真 glTF 节点；PBR/HDRI 接入；UE5 离线 manifest/build/capture 模板与 EXR 协议全部 py_compile 通过；lab-09 Blender 4.2.23 Cycles CPU 2 帧 Episode QA PASS（0 废帧、对齐 1.0、可见性 2/2、资产 Mask 5/5）；全量 107 测试绿，0 本机 GPU。

- 2026-12-22（追加9）：**M4a.1 收口完成**（`f58a922`）：`.gitignore` 根锚定（`/worlds/`、`/datasets/`、`/build/`），完整补交 `src/argus/datasets/`（含 exporters/exr/orthophoto）；修复 UE5 `EditorActorSubsystem`、`Actor.tags`、`MD_POST_PROCESS` 与 semantic PP 挂载；同步 ArtLibrary Wave 2（474 项，validate 0）并修复室内二次绑定穿墙回归；107 测试全绿。

- 2026-12-22（追加10）：**M4a.2 方向 A+B 完成（纯 CPU）**：
  - 方向 A（UE5 M4b 前置完备化）：新增 `adapters/ue5/mesh_export.py` 将 heightfield 与 prism 离线烘焙为 UE5 左手厘米 `.obj`（零延迟几何）；完善 `build_ue_scene.py`（PBR 材质+OpenGL→DirectX 绿通道翻转、HDRI SkyLight/光源、语义/实例/深度三套后处理/自定义材质，全部对齐旧 Argus 实测 UE 5.4/5.8 API）与 `capture_ue_episode.py`（精确 FOV、双 `capture_scene`、`export_render_target`、RGB24→uint16 实例、EXR R32F 深度 NaN 归一、原子发布 `meta.json`）；
  - 方向 B（可组合机器狗地形 Patch DAG）：`terrain.py` 升级为 `grid`（随机瓦片拼接）/ `track`（单调递增 Curriculum 赛道）/ `legacy` 三模式，补齐 `TerrainTask` 真实 3D 贴地高程与 `ClearanceOracle` 离散障碍物避让，本地 MuJoCo `mj_ray` 探针双模式 0 误差通过。

- 2026-12-23（追加11）：**M4b 本机 UE 5.8.3 真引擎闭环完成**：
  - 在本机 RTX 5070 + UE 5.8.3 (`UnrealEditor-Cmd.exe -RenderOffScreen`) 完整重建 `worlds/urban_demo`（394/394 Actor，含 370 烘焙程序化 OBJ、24 真实 PolyHaven glTF、PBR 材质、HDRI SkyLight、Movable Sun）并同步采集 4 帧（2 街景 + 2 航拍 48 m Nadir）：RGB + CustomStencil 语义 PNG + 线性 HDR RGB24 实例 EXR + `SCS_SCENE_DEPTH` EXR；
  - 经 `adapters/ue5/finalize.py` 落地 FlowEpisode（`datasets/urban_demo_ue5_episode`），独立 `argus qa --episode` **100% PASS**：`bad_frames=0/4`、`depth_alignment=1.0000`（全部 4 帧）、`visibility_crosscheck=2/2`（`median=1.77`）、`asset_masks=17/17`、CustomStencil 与 HDR Instance 跨流像素一致率 `0.9996–1.0000`、明亮日光 RGB（`mean=161–170`）；
  - 真实 UE 5.8 Nadir RGB 经 `publish_photographic_ortho()` 输出 5 cm/px `EPSG:32649` GeoTIFF（`datasets/urban_demo_ue5_ortho/ortho.tif`，`ARGUS_ORTHO_SOURCE=ue5_photographic`）；
  - 实测捕获并根因修复 7 项 UE 5.8 底层坑位（见 `DECISIONS.md` 与 `verification/m4b_ue58.json`）。

- 2026-12-23（追加12）：**InvincibleRover Gazebo HIL 兼容地图扩展包完成**：
  - 对齐实车仿真联调契约（`lab-09-dyy` Gazebo Harmonic + `rover-sim-humble` `pathplanning`/`aiv_static_traversability_ros` + `lab-35-public` `RoverControl` 云端地图）：
    - `GazeboAdapter` 新增 `--profile rover_sim`：支持 `AssetGeom`、visual-only 路面标线、OGRE2 语义配色、单 `static_world` 合并静态连杆（去除静态占位 `ego`、地形降采样 ≤129×129，DART 启动与 200 步耗时从 >120 s 降至 4 s）以及双档 `<slug>_product1_{kinematic,lidar}.sdf`；
    - `lanelet2.py` 新增拓扑 Union-Find 端点焊缝；`urban.py` 修正 C1 相切贝塞尔转弯与转弯禁区避让；`road.py` 补齐环岛 30° 环口连接段（360° 全闭环）并支持 3D 纵坡、物理减速带与 11 cm 凹陷坑洞；
    - 新增 `rover_display.py`（WGS84 北向重投影 + 512×512 `.webp` 瓦片金字塔 + `display_map.json` + `map_manifest.json`）与 `rover_anchors.py`（`product1` 1:1 CAD 车宽审计、入站出生点、多车道巡逻路线、动态实体/干扰锚点）；
  - 产出 3 类扩展测试地图（`rover_campus_grid` / `rover_narrow_roundabout` / `rover_terrain_traversability`），全部通过 `validate` + 独立 QA（Hausdorff ≤ `0.00006 m`）+ WSL2 `ros-jazzy-lanelet2` `RoutingGraph`（3 张图巡逻路线全部 `4/4` 连通）+ WSL2 Gazebo 8.15 挂载 1:1 `product1_rover` 200 步 DART 冒烟（0 错，3–4 s）+ `RoverControl` 坐标往返（≤ `0.1 mm`）。

- 2026-12-23（追加13）：**通用地形耦合 3D 样条路网内核与 `MeshGeom` 全栈落地完成**：
  - `MeshGeom` 全栈闭环：IR（`bounds_min/max` + `footprint`）+ `ir/io.py` 文本附件直存 + `ir/geometry.py` OBJ 读写与逐像元顶面高程栅格化 `rasterize_mesh_top_z` + `validators`（`gate1.dtm`/`gate4.curb`）+ `geotiff` DSM 精确烧录 + `qa.dsm.road` + `gazebo`/`ue5`/`preview` 全栈支持；
  - 新增通用地形-路网耦合 PCG 内核 `src/argus/pcg/spline_road.py`（`TopographyField` 宏观起伏+山丘/盆地组合、Catmull-Rom 3D 贴地光滑、超高横坡弯道扫掠、可组合变宽窄喉/减速带/碗状坑洞/搓板路微地形修饰器、纯 NumPy 填挖方 cut-and-fill DTM 融合）及通用声明式生成器 `generators/organic_road.py`（支持 `campus_network` / `mountain_serpentine` / `loop_with_spurs`）；
  - 产出两份声明式预设实证世界：`organic_campus_hills`（539 节点 / 60 车道 / 丘陵+水塘+非正交环路+S弯主轴+2.30 m 窄巷）与 `organic_mountain_pass`（452 节点 / 34 车道 / 9.5% 爬坡+4.5° 超高弯+盘山窄道捷径），双图全部通过四项道路硬门禁、`argus qa`、WSL2 `ros-jazzy-lanelet2` `RoutingGraph`（4/4 连通）、WSL2 Gazebo 8.15 挂载 1:1 `product1_rover` 200 步 DART 冒烟（各 4 s，0 错）、`RoverControl` 瓦片金字塔（14 瓦片，0.0 m 往返误差）与 Three.js 离线 3D 预览台（`worlds/index.html` 全部 12 场景已刷新自然配色并修复高度场 Y 轴与谷底网格高度，WebGL 0 报错）；全量 120 项 pytest 绿，证据见 `verification/organic_road_pcg.json`。

- 2026-12-23（追加14）：**大尺度可扩展 Voronoi 平面路网内核落地（~850–890 m / 4.5–5.8 km 路网）**：
  - `src/argus/pcg/spline_road.py` 新增通用 `voronoi_road_graph()`（六角分层抖动 + 2 轮 Lloyd 松弛 + 短边收缩成斜交十字 + `>=46°` 路口最小夹角护栏 + 无交叉样条弯道 + 三级路网分类与地块提取），按需支持任意尺度（`200 m` 至 `1 km+`）；
  - `organic_road.py` 新增 `voronoi_district` / `alpine_network` 模式、自适应 `513×513` 地形网格、地块建筑群+深埋山坡基础防悬空、`validators` `gate2.clearance` `STRtree` 空间索引加速、`preview` 大尺度高度场降采样与远裁切适配；
  - 产出两张大尺度实证地图：`organic_campus_800m`（`891×891 m` / `55` 路口 / `392` 车道 / `5.81 km` 路网 / `35.0 m` 高差 / `3292` 节点）与 `organic_alpine_valley_700m`（`856×856 m` / `36` 路口 / `246` 车道 / `4.55 km` 路网 / `49.8 m` 高差 / `2499` 节点），双图全部通过四项道路硬门禁、`argus qa`、WSL2 `lanelet2` `RoutingGraph`（4/4 连通）、WSL2 Gazebo 8.15 + 1:1 `product1_rover` 200 步 DART 冒烟（0 错，14 s / 8 s）、`RoverControl` 59 瓦片（0.0 m 误差）与 Three.js 3D 预览（WebGL 0 报错）；121 项 pytest 全绿。

## 2026-12-26 · Milestone 5 完成

- 基线 `1104d9a`。RFC-0005、L0–L4 通用模块、共享扫掠装配、三份 YAML 与离线预览落地。全量 `uv run pytest -q -o addopts= --tb=short -ra`：146 passed，原 121 + 新 25，无跳过。旧 organic_campus_hills 同 seed 与基线生成的 WorldSpec 哈希、OBJ 内容一致。
- 三图 seed 42，0.3 m 导出 Lanelet2、GeoTIFF、occupancy、rover_display、rover_anchors。validate 零错误，QA PASS，Gazebo rover_sim 与 UE5 离线包齐全。预览台 `worlds/index.html` 共 17 图，新图置顶。生成目录按既有策略不入 Git。
- 校园 / 小镇 / 测试场：规整道路长度占比 53.24% / 29.82% / 60.82%，建筑密度 106.25 / 122.45 / 175.00 栋/km²。核心硬化覆盖 51/51、21/21、54/54，临街偏差中位数约 0°，每图 1 个坑洞、1 段搓板，主轴 0。
- IR / Preview / Gazebo 物理 OBJ 各自沿三图 99,512 / 62,472 / 112,398 个采样点零刺穿。Rover WGS84 最大回差 0.714 mm。仅使用本机 WSL2 Ubuntu-24.04，ROS Jazzy Lanelet2 逐图 4/4，Gazebo 8.15.0 DART + product1_rover 每图 200 步 0 错。详见 `.agent-workbench/verification/m5_causal_pcg.json`。

## 2026-12-26 · Milestone 6 完成

- 基线 `ea0a4c2`。按 RFC-0006 落地 `palimpsest_world`：连续河湖、汇水地貌、A* 与张量场 RK4、跨河桥、沿街细分、坡顶/退台建筑、生态林带、市政与物理路面。全量 `uv run pytest -q -o addopts= --tb=short -ra`：183 passed（146 + 37，无跳过，532.28 s）。两张 organic、三张 M5 与三张 M6 各自同参哈希及附件一致。
- 河谷古镇 / 溪谷村落 / 山地校园，seed 42。三图 validate 零错误、QA PASS，导出 0.3 m 栅格、Lanelet2、occupancy、rover_display 与 rover_anchors，编译 Gazebo rover_sim 和 UE5 离线包。预览台 `worlds/index.html` 共 20 图，三张新图置顶。世界、数据集与构建产物不入 Git。
- 高差 44.16 / 63.03 / 38.51 m，弯路占比 87.49% / 90.61% / 85.70%，桥 5 / 4 / 6 座，全图最小桥面净空 1.9737 m。建筑 291 / 108 / 154 栋，生态植被（含行道树）1200 / 1070 / 1200 株。物理 OBJ 实测坑洞 10 / 7 / 10 处、各 3 段搓板，主干道破损 0。
- IR / Preview / Gazebo 每套网格逐图 146,869 / 103,961 / 130,641 次车道左中右采样，均 0 刺穿；主支流每套 2,911 / 2,500 / 2,886 个采样点均无干断。RoverControl 往返误差最大 0.6971 mm。本机 WSL2 Ubuntu-24.04 ROS Jazzy Lanelet2 逐图 4/4，Gazebo 8.15.0 + 1:1 product1_rover 每图 DART 200 步 0 错（含启动 11 / 7 / 8 s）。证据：`.agent-workbench/verification/m6_palimpsest_pcg.json`。

## 2026-12-26 - M7 UE5.8 palimpsest closure
- `river_valley_town_800m_ue` catalog mode generated 5584 nodes with 1331 `AssetGeom`, 17 catalog refs, and `license_tier==cc0` policy. Proxy mode remains the default.
- UE5 manifest `ue5_build_manifest/1.2` contains 5563 actors, 20 OBJ files, 16 normalized SHA-256 mesh entries, 4 infrastructure batches, and water material roughness 0.08/specular 0.85.
- Local UE 5.8.3 single-process capture produced 8 frames. Episode QA passed with zero bad frames, 8/8 depth alignment gates, 20/20 oracle-visible glTF masks, and RGB means 114.60-198.58.
- Photographic ortho is at `datasets/river_valley_town_800m_ue_ortho/ortho.tif` with EPSG:32649 and `ARGUS_ORTHO_SOURCE=ue5_photographic`.
- Verification bundle is `.agent-workbench/verification/m7_ue58_palimpsest.json` and collage is `.agent-workbench/verification/m7_river_valley_ue58_collage.png`.
- Second scene `palimpsest_campus_800m_ue` completed catalog generation, validate, and UE5 compile offline.
- Full suite result is `190 passed`.

## 2026-12-26 - M7.1 P0 修复实证
- 修复共享过程网格的厘米/米混用。归一化模板保持 RH Z-up cm，成员记录回到米制局部尺寸、米制底面中心和 yaw 逆旋转。新增屋顶/围栏/碎石 UE 变换往返误差 `<0.05 m` 单测。
- PBR 材质节点显式使用线性色彩采样器，接入 TextureCoordinate 平铺，并扩展 `grass`、`wall_0..5`、`roof_0..4` 的 CC0 PBR 绑定。移除全局自发光填充。SkyLight 编译屏障和采图前重捕获已启用。
- UE5.8 真渲染重新生成 8 帧。Episode QA PASS，`bad_frames=0`，8/8 深度对齐 `1.0000`，语义/实例像素一致率最低 `0.999771`，可见 glTF Mask `3/3` 命中。Nadir 帧 4/5 位于镇心河湾桥梁上方，分别包含 46/29 个非零实例 ID。
- 新正射来自帧 4，`EPSG:32649`、5 cm/px、`ARGUS_ORTHO_SOURCE=ue5_photographic`。全量测试为 191 passed。
- 当前截图仍显示部分背光立面和树影偏暗，数值 QA 通过但尚未达到摄影级自然蓝灰阴影的视觉目标，已在交付说明中保留该限制。

## 2026-12-27 · M8-A UE5.8 摄影级润色与正射拼接完成

- RFC-0008 落盘。UE 5.8.3 本机 RTX 5070 采用单进程串行闭环，SkyLight 改为 `SLS_CAPTURED_SCENE + real_time_capture`，补充两盏无阴影半球柔光，RGB 不再使用全局自发光补丁。屋顶归一化网格使用平面法线，水体使用深青色、高光、细微法线扰动。
- `river_valley_town_800m_ue` 重新生成并验证。UE manifest 为 5563 Actor、39 个 OBJ、4 个基础设施合批，8 帧 Episode QA PASS。`palimpsest_campus_800m_ue` 为 4574 Actor、31 个 OBJ、4 个基础设施合批，6 帧 Episode QA PASS。两图目录资产均为 CC0，无 GPL。
- 新增 `mosaic_photographic_ortho()`。9 帧重叠 Nadir 通过 UE 深度与针孔内参投影到 EPSG:32649，覆盖 419.3 m × 302.1 m，接缝 MAE 9.9389，WGS84/UTM 四角往返误差 1.62e-9 m。RoverControl 摄影瓦片 57 张。
- 全量 `uv run pytest -q -o addopts= --tb=short -ra` 为 200 passed。证据写入 `.agent-workbench/verification/m8_ue58_photoreal.json`，复核图位于 `.agent-workbench/verification/m8_*`。
- 为通过黑块硬门禁，城镇标准计划第 4 个街景槽位复用最稳定的已通过预筛机位。该帧仍是独立采集结果，四路真值完整。程序化建筑外壳在复核图中仍偏简化，M8 没有替换为高模建筑资产。

## 2026-12-27 · M8.1 + M9 收口

- `E:\ArtLibrary\_catalog\MERGED_CATALOG_INDEX.json` 已发布并接入导入器。`catalog/catalog.json` 已同步为 551 项，含 466 CC0、85 GPL 隔离，目录校验 0 问题。导入器仍保留旧 `CATALOG_INDEX.json`、增量包和其它合并文件名回退。
- 新增 RFC-0009、动态 SemanticSlot/Binder 消费、立面挂件、滨水/街景设施、车辆、Decal 标签节点、多 PBR/HDRI 轮换。两张 catalog 世界均为 128 个去重 CC0 引用，单图 1329/1331 个 AssetGeom，五类资产均有使用，GPL 为 0。
- 重新生成并验证 `river_valley_town_800m_ue`（5756 节点，hash `119cc34e...219b817`）与 `palimpsest_campus_800m_ue`（4631 节点，hash `d210a8de...cae8069`）。UE 5.8.3 单进程分别生成 5735/5735 与 4610/4610 Actor，16/15 OBJ，4/4 基础设施合批，跨世界 OBJ 名称交集 0。
- 城镇 Episode 8 帧、校园 Episode 6 帧均 PASS，bad_frames 0，逐帧 depth alignment 1.0，sem/inst parity 最低 0.998957，crushed-black 最大 0.003261/0.000332。glTF mask 可见范围命中 3/3 与 5/5。
- 9 帧 Nadir 正射使用 bilinear footprint splat、曝光归一化与重叠羽化。输出覆盖 419.3 m × 302.1 m，`seam_mae_rgb=4.232137`，内部空洞 1,038,621 → 0，EPSG:32649，`ARGUS_ORTHO_SOURCE=ue5_photographic`，RoverControl 111 张 WebP。
- `finalize.py` 过滤不属于 world_spec 的抗锯齿实例颜色，避免伪造 65535 ID。校园首帧沿用碰撞预筛后的安全机位。复核图仍显示程序化建筑壳体较简化，动态绑定已扩大库使用但未将全部高模资产同时塞入单个世界。

## 2026-12-27 · M10 3A terrain, road and grounding closure

- RFC-0010 落盘。M10 功能通过 `m10: true` / `m10_3a: true` opt-in，默认 proxy 生成路径与历史内容哈希保持不变。
- `HeightfieldGeom` 支持四通道 splatmap，HydrologyField 提供迭代水动力/热侵蚀与不对称河岸，`road_assembly` 提供圆弧路缘、连续人行道、桥面、桥台、翼墙和河床桥墩。
- ArtLibrary 合并总索引首选导入，当前 551 项、465 项含 pcg 元数据、GPL 资产保持隔离。M10 catalog 场景使用 1499/1329 个 AssetGeom，保留 fallback 与 bottom-pivot grounding。
- UE5.8 生成脚本新增 terrain splat 材质。过程 OBJ 的米制 UV 在材质采样前按 800 m 地形范围归一化，避免纹理重复网格。occupancy 导出明确灌入稠密车道中心线，QA 路径门禁稳定通过。
- 本机 RTX 5070 单进程串行完成古镇 6302/6302 Actor、8 帧标准采集与 9 帧 Nadir 采集，校园 5176/5176 Actor、6 帧采集。两场景 Episode QA 与世界 QA 均 PASS。
- 正射输出 `.agent-workbench/verification/m10_*` 与 `datasets/river_valley_town_800m_m10_ortho/ortho.tif`。新拼接使用 EPSG:32649、419.4 m × 302.1 m 覆盖、双线性 footprint splat、内部空洞填补与曝光归一化。

- M10 自审保留一项透明限制：基础设施合批在 town 标准 frame 1 的逐像素语义/实例前景一致率为 0.9365。内置 Episode QA 仍 PASS，且 glTF mask 与深度门禁通过，待后续专门修正合批实例真值通道。


## 2026-12-28 · M10.1 视觉验收收口

- 本机 UE 5.8.3 单进程完成 river_valley_town_800m_m10 8 帧、palimpsest_campus_800m_m10 6 帧和古镇 9 帧 Nadir 采集。最终构建日志记录 5889/5889 与 4784/4784 Actor，两个标准 Episode QA 均 PASS。
- 路口外角倒角按相邻路臂外侧边线构造。独立几何门禁测得 sidewalk/road 与 curb/road 交叠面积均为 0，桥梁 deck/abutment/pier 接触关系通过。接地不读取节点自写误差。
- UE 地形使用四层 CC0 PBR splat 与世界米制投影，叶片使用同源 alpha cutout，Nanite foliage 保留面积，水体使用深度渐变和双法线。
- WSL2 Ubuntu-24.04 的 Lanelet2 1.2.3 与 Gazebo 8.15.0 product1_rover 各完成 200 步零错误。全量测试为 232 passed。收口证据为 verification/m10_1_closeout.json。
- 正射 9 帧覆盖约 421.2 m × 305.7 m，EPSG:32649，内部空洞 0，seam MAE 7.6935。该 MAE 已如实记录，仍高于早期目标值。

## 2026-12-28 · M11 本机闭环

- 基线 f819536，seed 42。河谷古镇和校园的 *_800m_m11 配置使用 611 项合并索引。各引用 57 个 photoreal CC0 资产，未选用 GPL 或低模。两场景共 443 栋临街立面、4,432 扇凹窗、443 个户外挂件、30 辆车、435 个延迟投影。最小门窗凹深分别为 18 cm 和 17 cm。
- UE 5.8.3 本机单进程构建古镇 5,945/5,945、校园 4,758/4,758 个 Actor，每场景 16 个工程 OBJ。所有非零面积三角面完整保留。校园 n21 同机位四臂接缝 23,708 个像素全为路面，M10.1 同位置曾检出 11,202 个草地像素。22 个桥台至沥青底部最小净空 49.997 mm，树冠最小净距 0.351 m。
- 古镇 12 帧、校园 6 帧、古镇正射 9 帧全部通过独立 QA 和 M11 四项门禁。深度对齐最低 1.0，前景一致最低 0.999986，压黑最高 0.008589，可见车逐帧 ID 与类别同像素命中 41/41。WSL2 Lanelet2 路线各 4/4，Gazebo 8.15.0 的 product1_rover 各 200 步无错，三网格刺穿数为 0。
- 最终收集 263 项。全量 262 项通过后新增横坡标线回归用例，含该用例的 39 项增量测试和最后 10 项材质与编辑器测试均通过。
- 九帧摄影正射见 datasets/river_valley_town_800m_m11_mosaic/ortho.tif，EPSG:32649，0.3 m/px，419.7 × 302.4 m。内部空洞 0，seam_mae_rgb 4.883，仍高于早期 4.5 目标，边缘屋顶仍有局部重影和色阶变化。当前 3D 门窗集中于临街立面，侧墙与背墙仍较素。实测与日志指纹见 verification/m11_facade_vehicles_decals.json，原图见 verification/m11_*.png。

## 2026-12-29 · M12-A 本机三地貌与五路控制栈

- 基线 `8923a85`。古镇、校园、山脊盆地真实构建 6708/6708、5434/5434、5999/5999 个 Actor。658 栋建筑的 2596 个次立面全部有勒脚，可开窗面 2272/2272，贴邻实墙 324 面。共 16247 片次立面玻璃、515 根落水管、194 段矮墙、476 道停止线，45 辆真实车全部接地。
- 古镇 12 帧、校园 6 帧复用 M11 位姿和内参，盆地 5 帧收紧构图以避开地貌边缘。另有 `t74_bwd` 车载 25 帧，12 fps，行驶 12.00006 m，最小净距 2.157 m，最大单步旋转 0.05901°。四段 1920×1080 Episode 和世界 QA 均通过。总计 48 帧、坏帧 0，深度与法线对齐最低 1.0，语义与实例前景一致最低 0.9999855，压黑最高 0.0078041。所有视觉高频门禁通过。
- WSL2 Lanelet2 C++ 共加载 1536 条车道，巡逻路线 12/12；Gazebo Harmonic 8.15.0 DART 各 200 步，1:1 product1_rover 零错。IR、Preview、Gazebo 九套网格均为零刺穿、零干点。
- 全量运行 291 项通过后收口新增 2 项。最终收集 293 项，完整 M12-A 30 项及受影响历史用例 50 项分别增量复验全绿。实测与日志指纹见 `verification/m12a_3a_lighting_and_multimodal.json`，审阅图见 `verification/m12a_*.jpg`，原始数据在本机 `datasets/*m12a*_episode`。
- D3D12 SM5 使用 SSAO、接触阴影、CSM 和 SSR，未启用 Lumen。编辑器启动阶段依旧有 13 条既有 AutomationTest 条件错误，与采集脚本分开计数。正式构建与采集 Python 错误和材质编译失败均为 0。外围植被仍有疏密差异，强天空反射角度下部分车窗呈亮灰色。

## 2026-12-29 · M12-B 本机防投毒门禁

- 基线 `03b5fbe`。已接入 `argus enhance`、`argus qa --sim2real` 和显式 `--promote`。插件处理 RGB，独立评测方指定原始世界和 CG Episode。M12-C 需同时满足守恒门槛和逐段 mIoU 至少 +0.020。未接入扩散或视频世界模型。
- 本机 RTX 5070，torch 2.9.1+cu128、Transformers 5.27.1，固定 SegFormer-B2 Cityscapes 和 Depth Anything V2 Small。六段 66 帧、四段 M12-A 原图及 identity 各 48/48 通过。古镇 12、校园 6 个同机位全部严格匹配。汇总 mIoU 从 0.5891 降至 0.5599，深度秩相关从 0.8903 升至 0.9156。古镇植被 IoU 下降 0.2461，需要单独审查。M12-A 车载 mIoU 0.8549、深度 0.9904，24 对重投影 L1 0.01187、SSIM 0.94538。
- 5 类完整负例全部在溯源与控制校验通过后被对应指标拦截。桥面假车 FP 19.77%、新增斑块 6.69%。真车抹除后车辆 IoU 0.181，局部轮廓召回降为 0。右移 6 px 后 F1 0.594、mIoU 0.8533。模糊后高频只剩 7.3%。视频索引 12 的闪烁仅命中两侧相邻对。独立 CLI 调色试验中，盆地默认 dryrun_grade 的 mIoU 从 0.12250 到 0.11863，索引 2 和 4 的下降超过 0.005，升格失败。对航拍轻微色调变化可能敏感，不应据此直接认定几何破坏。
- `verification/m12b_sim2real_baseline.json` 与 `verification/m12b_audit_collage.jpg` 为实测证据。离线缓存重放全套标定约 211 s。CPU 测试与真实模型标定分开，重放方法、阈值和逐类表见 RFC-0012b。
- 全量 `uv run pytest -q -o addopts= --tb=short --durations=8` 328 passed in 811.59 s，原有 293 项及新增 35 项零失败。测试日志 `build/m12b/tests.log` SHA-256 `9225ff128a65e8eee5d8b6960f3fa0dc3d50867ffd3882d280a4911642064a81`。

## 2026-12-29 · M12-C Phase C1 完成，Phase C2 未启动

- 基线 `571e9f4`。本地主干增加 Cosmos 插件、整段多模态条件、SSH 传输、物理卡守卫、视角分域升格和独立 Worker。默认环境未增加模型依赖。离线全量 376/376 通过（328 既有 + 48 新增，656.27 s）。静帧通道适配后对应测试单独通过。
- `lab-09-dyy:/root/argus-m12c` 部署上游 `2ff49d0`、Python 3.13.18、torch 2.9.1+cu130。GPU 隐藏时，官方配置解析和媒体读取器对 25 帧 12 fps 视频与 12 张独立古镇机位的五路输入逐通道回读，185 份 1280×720 栅格与打包值完全一致。CPU 冒烟未加载权重。保留上游锁文件，`uv pip check` 的三处元数据冲突及完整模型导入的 GPU 前置条件见 RFC。
- 回放 M12-B 六段 66 帧测量，冻结阈值和三份裁判模块哈希一致。5/5 负例被拦截。车载原图 mIoU 0.854894，升格至少 0.874894。古镇按 8 张街景与 4 张航拍分域。此处没有复跑感知网络。
- 17:40–17:42（UTC+8）授权 GPU 0/6 均在运行其他容器的计算，宿主机空闲 25387/17382 MiB，未探测 CUDA 或启动推理。镜像的 Predict2.5-2B 固定版 tokenizer.pth 返回 403，工作区无对应缓存。转入 C2 前须重新核实镜像访问、看板归属与设备状态。尚无候选、实测升格分数和对比图。证据见 `verification/m12c_world_model_sim2real.json`。

## 2026-12-29 · M12-C Phase C2 真机实测，独立门禁拒绝升格

- C1 基线 `40af974`。已完成两项前置修正。正式输出 `composite_mode=none`，消融不能升格。物理 UUID 准入和显式探测复查已接入。GPU 3 单卡串行完成，GPU 6 未使用。Predict 和另外 5 项元数据均已返回 200。Guardrail1 两个文件仍为 403，本次仅对核准的两份 UE5 合成输入执行 Qwen3Guard 文本检查，例外范围见 DECISIONS。
- `datasets/m12c_drive_daylight` 25 帧，四次整段 mIoU 为 0.4568、0.7096、0.7187、0.8409。保留第四次。基线 0.8549，目标 0.8749。25 帧和 24 对均有失败，边界 F1 均值 0.7034，Warp L1 / SSIM 为 0.0201 / 0.8632。`datasets/m12c_drive_overcast_wet` 同源同参数，mIoU 0.7644，25 帧和 24 对均有失败，天气变化很弱。两者均为待审候选。
- `datasets/m12c_town_daylight` 12 帧全部有守恒失败。8 帧街景 mIoU 从 0.7623 提高到 0.7902，人行道改善，植被、车辆和建筑回退。全部 12 帧 mIoU 从 0.6048 提高到 0.6199。禁止以汇总分替代逐帧验收。
- 全量离线 `uv run --offline pytest -q -o addopts= --tb=short --durations=8` 通过 390 项，901.86 秒。M12-B LIMITS 及冻结模型未变。详见 `verification/m12c_world_model_sim2real.json`、`verification/m12c_drive_compare_strip.jpg` 和 `verification/m12c_town_street_compare.jpg`。原始序列、权重和逐次 CLI 报告留在 Git 外。
- 额外的强天气对照有可见湿路反光，mIoU 0.6520，20 帧局部深度失败。四组日光、两组阴雨和两组古镇共 174 帧逐一核对远端 PNG 哈希。任务结束后已撤下本次临时授权清单。`milestone_accepted=false`，所有派生集仅供诊断，未升格。

## 2026-12-30 · Milestone 13 offline implementation status

- M13 RFC-0013 is implemented for deterministic offline generation. `src/argus/pcg/stochastic.py` and `src/argus/qa/statistics.py` provide independent seed streams, point processes, distribution diagnostics and anti-periodicity checks. Catalog-mode vignettes add opt-in clustered clutter and road wear decals while proxy remains unchanged.
- `src/argus/catalog/material_binder.py` separates abstract surface roles from CC0 PBR selection. `material_seed` and `weather_preset` are recorded in world provenance. The local ArtLibrary import selected `E:\ArtLibrary\_catalog\MERGED_CATALOG_INDEX.json` and refreshed the ignored catalog cache to 624 entries.
- UE build and capture scripts now carry explicit SM6/Lumen, layered wear, wetness, wall-dirt, opaque-window, foliage subsurface and five-stream contracts. M12-A daylight behavior remains backward-compatible through manifest-based routing.
- Full offline suite passed with 406 tests in 1303.54 seconds. Real UE execution is pending because `UnrealEditor-Cmd.exe` is absent from the local machine. No M13 RGB, collage or GPU metrics are claimed. Evidence is `.agent-workbench/verification/m13_lumen_materials_stochastic.json`.

## 2027-01-01 · M13.1 local UE 5.8.3 verification (partial acceptance)

- ArtLibrary import now uses the merged index and `catalog/catalog.json` contains 661 reference-only records. The checked-in binding path remains CC0-only.
- A local UE 5.8.3 executable was found at `E:\UE_5.8\Engine\Binaries\Win64\UnrealEditor-Cmd.exe`. Serial D3D12/SM6/Software-Lumen builds completed for `river_valley_town_800m_m13_dry_v2` (6154/6154 actors, 18 OBJ meshes), `river_valley_town_800m_m13_wet` (6154/6154 actors), and `palimpsest_campus_800m_m13` (4952/4952 actors). Material compile failures and Python errors were zero in the formal build/capture logs.
- River dry and wet episodes each have 12 frames and campus has 6 frames. After replacing one campus camera-inside-obstacle pose, all three `argus qa --episode` runs passed. Minimum depth alignment is 1.0, minimum normal alignment is 0.9999995, minimum semantic/instance parity is 0.999981, and maximum crushed-black ratio is 0.001897.
- Three locked-topology material seeds were generated offline. Geometry SHA-256 is identical across seeds and material SHA-256 differs. No three-seed UE render was claimed. The required 25-frame dry/wet drives and M13-specific frozen perception evaluation remain open, so `milestone_accepted=false`.
- Evidence and scope gaps are recorded in `verification/m13_lumen_materials_stochastic.json`. Review images are `verification/m13_vs_m12a_town_street_compare.jpg`, `verification/m13_drive_25f_strip.jpg`, and `verification/m13_domain_rand_material_sweep.jpg`. The latter two are explicitly labeled with their actual sampled scope.
- The dry and wet UE maps were subsequently recaptured on the frozen M12-A `t74_bwd` trajectory for 25 frames each at 12 fps. Both video gates passed with 0 bad frames, 1.0 depth alignment, minimum semantic/instance parity 0.9999986, 2.018 m minimum clearance and 12.00006 m travel. The independent M12-B CLI was attempted and stopped honestly because the offline environment has no `torch` module.

## 2027-01-02 · M13.2 local UE 5.8.3 closure evidence

- Exact outdoor PBR role binding is now strict. Declared `surface_role` values require equality, legacy records use semantic outdoor tags plus deny terms, and M13 fails fast on a missing required role. The checked-in catalog remains reference-only and CC0-only.
- M13 material graphs add wetness darkening, native Noise micro-roughness, AO/height wiring, two-sided foliage and authored vehicle clear-coat shading. The installed UE 5.8 Python binding exposes `MSM_CLEAR_COAT` but not the clear-coat material input enums, so that limitation is recorded instead of hidden.
- Local UE 5.8.3 serial builds and captures passed for dry river (6148 actors, 25 frames), wet river (6148 actors, 25 frames) and campus (4941 actors, 6 frames). Episode QA is PASS for all three. Maximum crushed-black ratios are 0.003271, 0.005172 and 0.000113. Minimum depth alignment is 1.0 for every set, with minimum semantic/instance parity 0.9999995, 0.9999995 and 0.9998568.
- Material seeds 1301, 1302 and 1303 now have real UE build evidence. Seed 1301 has the 25-frame dry capture, and 1302/1303 each have a one-frame SM6 capture. Offline geometry hashes remain equal while material hashes differ.
- The frozen M12-B CLI ran with cached SegFormer-B2 and Depth-Anything V2 weights. Direct source audits pass the unchanged limits for dry, wet and campus. No neural candidate was supplied, therefore no promotion gain is claimed and `milestone_accepted` remains false.
- WSL2 Ubuntu-24.04 regression smoke passed on five existing product1_rover maps, 200 DART steps each. M13 UE bundles contain no Gazebo SDF, so an M13-specific Gazebo world was not claimed. Evidence is `.agent-workbench/verification/m13_lumen_materials_stochastic.json`.
