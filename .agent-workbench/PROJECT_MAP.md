# PROJECT_MAP (M1, 2026-12-22)

```
E:\Argus
├─ pyproject.toml / uv.lock        # uv + 清华镜像；extras 预留 blender/usd/mujoco
├─ configs/
│  ├─ ontology/core.yaml           # ontology.py 的导出视图（真值在 src/argus/ontology.py）
│  ├─ generators/road_demo.yaml    # 道路生成参数
│  └─ pipelines/{road_demo,roundabout_demo}.yaml
├─ src/argus/
│  ├─ ontology.py                  # 语义本体单一事实源（stencil 0=背景 250=unknown）
│  ├─ utils.py                     # seed 派生 / sha256 / atomic_write / 四元数数学
│  ├─ ir/
│  │  ├─ core.py                   # WorldSpec v1 (Pydantic v2, extra=forbid)
│  │  ├─ extensions.py             # road_network/1.0（M2+ 扩展在此追加）
│  │  ├─ transforms.py             # ★ 5 引擎 + three 变换锁死处（单测几何等价）
│  │  ├─ georef.py                 # ENU/WGS84/UTM、LocalCartesianUTM、收敛角、预设
│  │  ├─ geometry.py               # footprint / z-range / 高度场采样 / 车道边界
│  │  └─ io.py                     # 包落盘 + manifest + content_hash
│  ├─ generators/road.py           # straight/tee/cross/roundabout + Terrain-Road Carve
│  ├─ validators/__init__.py       # 4 硬门禁 gate1-4 + georef 往返
│  ├─ preview/                     # 静态 three.js（vendor 离线）+ build_preview
│  ├─ adapters/                    # base(能力协商) / gazebo(SDF+NavSat) / blender(bpy kit)
│  ├─ datasets/                    # export_world 编排；exporters/{lanelet2,geotiff,occupancy}
│  ├─ qa/__init__.py               # 独立复核 + JSON/HTML 报告
│  ├─ assets/__init__.py           # 引用式资产目录（root_var + rel + size + sha256）
│  ├─ pipeline.py                  # run 编排 + 指纹增量缓存
│  └─ cli.py                       # argus catalog/generate/validate/preview/compile/export/qa/run
├─ tests/                          # 61 项：变换/ georef / IR / 门禁负例 / 导出 / 适配器 / 预览 / 目录 / e2e
├─ worlds/ build/ datasets/        # 产物（gitignore）
└─ .agent-workbench/tools/verify.py  # 增量验证入口（缓存 verification/m1_cache.json）
```

关键接口：
- `GENERATORS[domain](params, seed, world_id) -> (WorldSpec, attachments, provenance)`
- `EngineAdapter.compile(world, world_dir, out_dir) -> {files, notes, run}`（纯 Python）
- `export_world(world, world_dir, out_dir, formats, gsd)`
- `validate_world(world, world_dir) -> [Finding]`；`run_qa(world_dir, dataset_dir) -> report`

## M2 新增模块（2026-12-22）
- src/argus/pcg/seeds.py：SeedTree/SeedStream，freeze_world/freeze_task 扫掠
- src/argus/catalog/binder.py：SemanticSlot + Binder（dev/release profile、Proxy 回退、provenance）
- src/argus/oracles/：heightfield / bvh(RayBackend Protocol+解析BVH) / clearance / frenet / navmesh(2.5D接口+GridNavMesh)
- src/argus/observers/：constraints(JSON Schema) / specs(StreetView/Aerial/RobotTask) / sampler / episode(FlowEpisode式)
- src/argus/generators/terrain.py：terrain_field/1.0 可组合地形 + attach_tasks
- src/argus/adapters/mujoco.py、isaacsim.py；blender/capture_template.py + compile_capture
- src/argus/qa/episode.py：Episode 完整性 + 可见性交叉复核 + 0 废帧
- CLI 新增：sample / capture-kit / qa --episode
- 交付：worlds/terrain_demo、build/terrain_demo/{mujoco,isaacsim}、datasets/road_demo_episode（10帧真渲染）

## M3a 新增（2026-12-22）
- ir/core.py 1.1：Socket/Light/Environment/Semantic.open_vocab+attributes/Node.tags+sockets+affordances/AssetRef.mesh_rel_path+dimensions_m+pivot_offset+front_axis
- ir/tf.py：TFTree.lookup_transform/transform_points（node/socket/sensor/optical 帧）
- ir/query.py：select 路径选择器（> 子级 / 空格后代 / class= tag= open_vocab~= socket=）
- ir/geometry.py：effective_geometry（AssetGeom→fallback）+ footprint/zrange 尊重 scale
- assets：gltf_dimensions/map_semantic/全量索引 1.1；catalog/binder：uniform scale + bind_ref
- pcg/prefab.py：Prefab/SubSlot/instantiate/socket_world_pose；pcg/layout.py：SupportSurface/LayoutSolver
- oracles/bvh：近平面裁剪 + AssetGeom + scale；preview/app.js：fallback + node.s
- adapters/blender：add_asset 真 glTF、Environment 光、_bundle；mujoco/isaac：AssetGeom+scale+无 hf 容忍
- CLI：compile/capture-kit --bundle-assets

## M3b 新增（2026-12-22）
- ir/extensions：Storey/Room/Opening/Portal/IndoorLayout
- generators/indoor：单/双层户型生成（墙分段+门洞+swing+灯光+家具装填）
- oracles/navmesh：MultiFloorGridNavMesh（2.5D+portal+invalidate_region）；Oracles.navmesh 懒加载
- observers/ovon：OVONEpisodeSpec+sample_ovon；CLI sample --kind ovon
- qa/indoor：室内硬门禁；qa/episode：资产 mask/存在性交叉复核
- preview：indoor 叠加（房间轮廓/portal/OVON 路径/天花板开关）
- adapters/isaacsim：prim sanitise+默认物理材质绑定；assets：节点感知 glTF 尺寸


## M4a / M4a.2 新增（2026-12-22）
- `assets.import_artlibrary`：优先读取 `_catalog/MERGED_CATALOG_INDEX.json`，并回退旧 `CATALOG_INDEX.json`（当前 551 项全品类按引用注册）；Binder 严格按 `license_tier == "cc0"` 隔离 GPL。
- `generators/urban.py`：多街区城市路网 `road_network/1.0` + `urban_block/1.0`（OBB 地块切分 + 轻建筑 Split Grammar + LayoutSolver/Binder 植被与街景）。
- `generators/terrain.py`：升级为可组合 Patch DAG（`grid` / `track` / `legacy`）+ 3D 贴地任务与 `ClearanceOracle` 障碍避让。
- `adapters/ue5/`：`mesh_export.py`（heightfield/prism 烘焙 RH Z-up cm OBJ + 平面 `vt` UV，对接 UE 5.8 Interchange 自动转 LH）、`strategy.py`（能力协商+法线绿通道翻转）、`build_ue_scene.py`（纯 stdlib+unreal，PBR/HDRI/多网格 glTF/3 套真值材质+同步着色器屏障）、`capture_ue_episode.py`（纯 stdlib+unreal，4 路同步采集）、`finalize.py`（离线将 UE5 raw PNG/EXR 转为标准 FlowEpisode）。
- `datasets/exr.py` & `datasets/orthophoto.py`：NumPy 向量化 scanline/ZIP OpenEXR float32 读取器 + M4b 摄影级正射 GeoTIFF 发布边界（已由 UE 5.8.3 实测验证）。
- **InvincibleRover Gazebo HIL 兼容扩展（2026-12-23）**：
  - `adapters/gazebo.py`：`--profile rover_sim`（`AssetGeom` 支持、单 `static_world` DART 优化、双档 `*_product1_{kinematic,lidar}.sdf` + `rover_sim_bundle.json`）；
  - `datasets/exporters/rover_display.py` & `rover_anchors.py`：`RoverControl` 云端 `display_map.json` + 512px `.webp` 瓦片金字塔 + `map_manifest.json` + `sim_scenario_anchors.json`（1:1 `product1` CAD 审计、出生点、巡逻路线、动态实体/地形干扰锚点）；
  - `configs/generators/rover_{campus_grid,narrow_roundabout,terrain_traversability}.yaml`：三类扩展测试地图预设；`.agent-workbench/tools/verify_rover_sim_wsl.sh`：WSL2 Lanelet2 + Gazebo 8.15 一键实证脚本。
- **通用地形耦合 3D 样条路网与 `MeshGeom` 全栈（2026-12-23）**：
  - `src/argus/pcg/spline_road.py`：领域无关 `TopographyField`、`voronoi_road_graph()`（Lloyd-Voronoi 任意尺度平面路网+地块提取）、Catmull-Rom 3D 贴地光滑、超高弯道扫掠、表面微地形/窄喉修饰器与填挖方 cut-and-fill DTM 融合内核；
  - `src/argus/generators/organic_road.py` + `configs/generators/organic_{campus_800m,alpine_valley_700m,campus_hills,mountain_pass}.yaml`：通用有机路网生成器（`voronoi_district` / `alpine_network` / `campus_network` / `mountain_serpentine` / `loop_with_spurs`）及紧凑/大尺度声明式预设；
  - `MeshGeom` 全栈贯通 `ir/{core,io,geometry}`、`validators`（`gate2.clearance` `STRtree` 加速）、`datasets/exporters/geotiff`、`qa`、`adapters/{gazebo,ue5}` 与 `preview`（自然默认配色 + 高度场 Y 翻转/降采样 + 谷底网格自适应），由 `tests/test_organic_road.py` 锁死。

## M5 · 因果五层 PCG（2026-12-26）

- `docs/rfc/RFC-0005-causal-hybrid-pcg.md`：坐标、各层契约、CLI 复现、验收口径。入口 `generators/causal_world.py`，参数在 `configs/generators/causal_*.yaml`。
- `pcg/causal_types.py` → `site_planner.plan_site` → `hybrid_road.build_hybrid_graph(..., split_zones=True)` → `site_grammar.generate_site_grammar` → `vignettes.generate_vignettes`。输入字段与节点 ID 不依赖引擎。
- `pcg/road_assembly.sweep_network` 在 L2 和 L3 之间执行，与 organic_road 共用 `spline_road`。返回 RoadScene（车道、网格、附件、填挖后 terrain_z）；finish 组装标准 WorldSpec。
- `qa/causal.py`：世界实测、三网格、物理路面和坐标回读。覆盖 `tests/test_{site_planner,hybrid_road,site_grammar,vignettes,causal_world}.py`。实测证据 `verification/m5_causal_pcg.json`。

## M6 · 水文地貌与叠层聚落（2026-12-26）

- 规则与契约：`docs/research/GEOGRAPHY_AND_URBAN_PCG_MANUAL.md`、`docs/rfc/RFC-0006-hydrology-tensor-palimpsest-pcg.md`；`pcg/causal_types.py` 的 BiomeGrid、HydrologyField、BridgeSpan、TensorEdge/Graph、LotParcel 不改变 M5 序列化。
- 入口 `generators/palimpsest_world.py`，预设 `configs/generators/{river_valley_town_800m,mountain_village_750m,palimpsest_campus_800m}.yaml`。生成顺序：`pcg/hydrology.build_hydrology` → `tensor_road.build_tensor_graph` → `road_assembly.sweep_network`（含桥面、栏杆）→ `hydrology.add_water` → `parcel_architecture.build_architecture` → `ecology_streetscape.populate_ecology`。输出标准 road_network + palimpsest 扩展。
- `ir/geometry.terrain_lod` 供离线预览及 Gazebo 共用；`preview/static/app.js` 按湿度/高程着色与实例化；`adapters/gazebo.py` 中 *_physics/meshes/batch_*.obj 与 batch_index.json 为紧凑静态包，road_*.obj 单独可测。
- `qa/palimpsest.py` 的 measure_palimpsest / check_palimpsest 接入 run_qa；`qa/water.measure_water` 核验水面与桥面，`qa/causal.measure_meshes` 和 measure_relief 支持物理 OBJ 复核。测试见 `tests/test_{hydrology,tensor_road,parcel_architecture,ecology_streetscape,palimpsest_world,water_clearance}.py`。复现命令、产物指纹及 WSL 日志证据见 `verification/m6_palimpsest_pcg.json`。

## M7 additions
- `src/argus/pcg/palimpsest_assets.py` provides strict CC0 catalog binding and fallback-aware `AssetGeom` creation.
- `src/argus/adapters/ue5/{__init__,mesh_export,strategy}.py` implement manifest 1.2 batching and normalized mesh deduplication.
- `src/argus/adapters/ue5/{build_ue_scene,capture_ue_episode,finalize}.py` implement shared UE imports, water material, large-world capture, and collage finalization.
- `configs/generators/{river_valley_town_800m_ue,palimpsest_campus_800m_ue}.yaml` are M7 catalog presets.
- `docs/rfc/RFC-0007-ue58-palimpsest-photoreal-capture.md` records the M7 contract.
- `tests/test_{palimpsest_catalog,ue5_large_scale,ue5_finalize_m7}.py` cover the new behavior.
- Verification artifacts are under `.agent-workbench/verification/m7_*`.

## M8-A additions

- `docs/rfc/RFC-0008-ue58-photoreal-lighting-and-ortho-mosaic.md` locks the UE 5.8 lighting, hard-normal roof, crushed-black gate, and multi-frame photographic orthophoto contract.
- `src/argus/adapters/ue5/{build_ue_scene,mesh_export,__init__}.py` add captured-scene lighting, shadowless hemisphere fills, flat-normal roof export, two-sided foliage materials, and water normal response.
- `src/argus/datasets/orthophoto.py` adds `mosaic_photographic_ortho()` with depth-pinhole projection and deterministic feather priority. `src/argus/datasets/exporters/rover_display.py` propagates photographic provenance into RoverControl map outputs.
- `src/argus/qa/episode.py` records `crushed_black_ratio` with soft and hard thresholds.
- `tests/test_ortho_mosaic.py`, `tests/test_ue5_m8_materials.py`, and the extended catalog tests cover the M8 behavior. Verification artifacts are under `.agent-workbench/verification/m8_*`.

## M8.1 + M9 additions

- `src/argus/assets/__init__.py` normalizes old, merged and incremental ArtLibrary indexes, preferring `MERGED_CATALOG_INDEX.json`.
- `src/argus/pcg/palimpsest_assets.py` provides deterministic full-pool CC0 SemanticSlot binding, mature vegetation, facade/waterfront props, vehicles, tagged decals, and dynamic PBR/HDRI rotation. `tests/test_m9_dynamic_assets.py` locks category and GPL behavior.
- `src/argus/adapters/ue5/__init__.py` content-addresses world assets. `build_ue_scene.py` consumes tagged decals as DecalActors and clears stale scene state. `tests/test_ue5_m9_content_address.py` locks cross-world isolation.
- `src/argus/datasets/orthophoto.py` uses continuous bilinear footprint splatting, exposure normalization, overlap feathering, and hole filling. `tests/test_m9_ortho_continuous.py` locks no-hole behavior for coarse source frames.
- `docs/rfc/RFC-0009-artlibrary-full-consumption-and-seamless-ue5.md` records the M8.1/M9 interfaces. Verification is under `.agent-workbench/verification/m9_*` and `.agent-workbench/verification/m9_artlibrary_ue58.json`.

## M10 3A additions

- `docs/rfc/RFC-0010-3a-terrain-roads-grounding-and-splatmap.md` defines opt-in terrain erosion, splat channels, road/bridge continuity, grounding and UE/preview contracts.
- `src/argus/pcg/hydrology.py` and `src/argus/pcg/road_assembly.py` implement M10 terrain and bridge geometry. `src/argus/qa/foundation.py` implements grounding, continuity, asset sanity and visual-fidelity gates.
- `src/argus/adapters/ue5/build_ue_scene.py` builds four-channel terrain splat materials with normalized metric UVs. `src/argus/datasets/exporters/occupancy.py` preserves lane centerline free space.
- `configs/generators/*_800m_m10.yaml` are the M10 catalog presets. Verification artifacts are under `.agent-workbench/verification/m10_*`.
- `tests/test_m10_{terrain_splat,roads,assets_grounding,foundation_qa}.py` and `tests/test_ue5_m10_render_contract.py` cover the M10 additions.


## M10.1 收口

- src/argus/qa/foundation.py 提供独立接地、路桥连续性、资产池和分语义纹理门禁。
- src/argus/adapters/ue5/build_ue_scene.py 提供叶片 alpha cutout、Nanite 面积保持、四层 splat 和水体材质。finalize.py 保持四路真值原样解码。
- tests/test_m10_grounding_independent.py、tests/test_m10_road_continuity_m101.py、tests/test_ue5_m101_material_contract.py 锁定负例与材质契约。
- .agent-workbench/verification/m10_1_closeout.json 和 m10_1_*.png 是最终实机证据。

## M11 入口

- docs/rfc/RFC-0011-cga-facade-vehicles-and-decals.md 与 configs/generators/*_800m_m11.yaml 定义流程。palimpsest_world 的默认 proxy 入口不变。
- pcg/parcel_architecture.py 生成街侧立面和插槽。pcg/palimpsest_assets.py 绑定室外挂件、贴花、写实车辆并约束树冠。pcg/road_assembly.py 和 spline_road.py 控制桥头净空和路拱。
- assets/vehicle.py 解析 GLB 层级和 LOD，adapters/ue5/vehicle.py 生成 UE 车辆，crosswalk.py 贴合路面。adapters/ue5/__init__.py 在编译时组织立面实例，build_ue_scene.py 负责投影材质、非 Nanite 工程网格和四路标注。adapters/gazebo.py 与 preview/ 使用共享低细节车辆几何。
- qa/foundation.py 独立检查路口、植被净距、门窗与实车。qa/episode.py 按帧核查车辆可见性。tests/test_m11_*.py 与 tests/test_ue5_m11_nanite_contract.py 覆盖负例和编辑器契约。复核数据见 verification/m11_facade_vehicles_decals.json 和 m11_*.png。

## 2026-12-29 · M12-A 四面立面、日光和连续采集

- 三份 `configs/generators/*_800m_m12a.yaml` 显式启用 catalog + M12-A。山脊盆地用 `landform: ridge_basin` 控制流域外围抬升，街区仍按 town 生成。地形、林地和路桥见 `pcg/hydrology.py`、`ecology_streetscape.py`、`road_assembly.py`。UE 的 `crosswalk.align_crosswalks` 同时拟合斑马线和停止线。
- `pcg/parcel_architecture.py::_secondary_facades` 按楼体、侧翼和退台各自的外墙平面放置构件。建筑实体统一持有实例 ID。独立检查在 `qa/all_side_facades.py` 和 `qa/physical_glass.py`，通过 `run_foundation_gates` 接入。
- `argus sample --kind trajectory_video --n 25` 调用 `observers/trajectory.py`。`UE5Adapter.compile_capture` 转换坐标并写入帧率和采集规格，`capture_ue_episode.py` 用同姿态输出五个缓冲。`datasets/exr.py` 处理多通道浮点 EXR，`datasets/controls.py` 定义 ENU 法线和几何边缘。`adapters/ue5/finalize.py` 输出 FlowEpisode 1.1。
- `observers/episode.validate_episode` 校验元数据与路径，`qa/episode.py` 检查逐像素对齐并复算边缘，`qa/video.py` 检查帧间轨迹、净距、时钟和六份栅格摘要。复现实例见 `docs/rfc/RFC-0012a-3a-lighting-allside-facade-and-multimodal-video.md`。

## 2026-12-29 · M12-B 增强与独立评测

- `src/argus/enhancers/backends.py` 定义 `EpisodeEnhancer`、整段帧迭代器、进程内注册表和 `argus.enhancers` 插件入口。内置 `identity` 与 `dryrun_grade`。同目录 `episode.py` 负责派生目录原子发布、`rgb_cg`、来源清单和独立比对，`cli.py` 提供 `argus enhance`。
- `argus qa WORLD DATASET --episode SOURCE --sim2real [--candidate DERIVED] [--promote]` 在 `DATASET/sim2real_qa.json` 记录门禁结果。总控 `qa/sim2real.py::EpisodeAudit` 从可信 CG 读取控制和位姿。几何边缘及遮挡重投影在 `sim2real_geometry.py`，公共标签、IoU 和相对逆深度残差在 `sim2real_perception.py`，冻结权重下载、哈希和推理在 `sim2real_models.py`。
- 本机有权重时，用带 CUDA torch 和 Transformers 的 Python 从仓库根目录执行 `.agent-workbench/tools/m12b_calibrate.py`。它以本地六段真采集为输入，执行两代标定、四段 identity 和五段负例，输出 `verification/m12b_sim2real_baseline.json` 与 `m12b_audit_collage.jpg`。无网测试见 `tests/test_m12b_*.py`。具体参数和粗类表见 `docs/rfc/RFC-0012b-sim2real-anti-poisoning-qa-and-enhancer-contract.md`。

## 2026-12-29 · M12-C 控制流、隔离推理与视角门禁

- `enhancers/conditioning.py` 将 EnhanceFrame 编成 visual、depth、edge、seg、lock 五路无损 PNG 和 `conditioning.json`。`cosmos_transfer.py` 管理天气预设、分支权重、去噪步数和执行证据。默认 `composite_mode=none` 仅用 Lanczos 还原模型 RGB 尺寸。`lock_blend` 只作消融，禁止升格。`episode.py` 保留真值、调度独立 QA、整段有限重试和原子发布。
- `enhancers/remote_worker.py` 仅上传条件和请求。SSH 调度方及 Linux 工作区共用纯标准库 `gpu_guard.py`。独立的 `workers/cosmos_transfer/` 下，`worker.py` 校验输入和固定上游版本、组织视频或独立静帧、检查设备并调度任务；`checkpoints.py` 固定四个分支和 VAE/Reason 版本；`runtime.py` 对接模型和输出，`smoke.py` 使用无 GPU 的上游真实读取器检查输入。不将远端模型依赖引入核心环境。
- `qa/sim2real.py` 按可信源 frame_kind 归类。报告同时提供 `regimes`、`promotion_scope`、`all_views_pooled_miou_gain`、坏帧和坏帧对。`--promote` 仅对街景池执行 +0.020 增益检查，纯俯拍只判守恒。
- `tools/m12c_prepare.py` 从两段 M12-A 真采集创建远端 CPU 输入，`tools/m12c_replay.py` 对 M12-B 保存的测量值重放门禁。接口与运行说明见 `docs/rfc/RFC-0012c-world-model-sim2real-enhancer.md`。
- C2 的 `workers/cosmos_transfer/probe.py` 仅对显式获准的 UUID 做短时 CUDA 探测，远程调度方在退出后复查宿主机和容器。`worker.py` 将软权重锁定图作为去噪条件或视觉分支掩码。`runtime.py` 设置时序压缩长度，在两次提示词编码之间释放 Reason 显存，按进程记录峰值。`.agent-workbench/tools/m12c_review.py` 从候选、源相机和冻结裁判重建两张 JPG。逐帧证据见 `verification/m12c_world_model_sim2real.json`。

## M13 additions

- `src/argus/pcg/stochastic.py` contains deterministic point-process and distribution samplers. `src/argus/qa/statistics.py` contains spatial and anti-periodicity diagnostics.
- `src/argus/catalog/material_binder.py` resolves abstract surface roles to CC0 PBR profiles. `src/argus/pcg/palimpsest_assets.py` records material provenance and keeps pool selection deterministic without hard-coded length cycles.
- `src/argus/pcg/vignettes.py` and `src/argus/pcg/ecology_streetscape.py` provide opt-in clustered clutter and causal road decals with clearance checks.
- `src/argus/adapters/ue5/build_ue_scene.py` and `capture_ue_episode.py` define the M13 SM6/Lumen and layered material runtime contract. `tests/test_m13_*.py` cover offline behavior.
- Evidence is stored in `.agent-workbench/verification/m13_lumen_materials_stochastic.json`. M13.2 local UE artifacts include current JPG review panels plus representative dry, wet and campus RGB PNGs. The evidence JSON records serial build and capture logs, five-stream Episode QA, frozen Sim2Real source audits, three seed render groups, the UE clear-coat binding limitation and the M13-specific Gazebo scope boundary.

- src/argus/catalog/legacy_defaults.py isolates pre-M13 asset IDs for historical catalog compatibility. M13 role binding itself has no concrete texture literals.
- `tests/test_m13_2_material_precision.py` locks exact outdoor surface-role matching, required CC0 PBR coverage and root-level dry/wet weather propagation. `capture_ue_episode.py` keeps a low-energy HDRI environment fill with Software Lumen to avoid zero-radiance shadow pixels while preserving the physical sun and truth streams.
