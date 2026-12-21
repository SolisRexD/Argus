# RFC-0001：Argus 2.0 —— 引擎无关的合成世界与仿真数据工厂架构设计

- 状态：**待评审**（未写任何业务代码）
- 日期：2026-12-22
- 范围：`E:\Argus` 全新仓库；三处本机参考源仅只读调研，未做任何修改

---

## 0. 参考源盘点结论（第 1 步产出）

### 0.1 旧 Argus（`D:\Study\Code\Python\UE\cv\Argus`）

结构：`argus_core`（无 UE 依赖的模型/规划/数据集逻辑）+ `argus_backends/ue` + `scripts/argus_components`（UE 编辑器内组件）+ 大量 docs/plans/validation 记录。

**值得继承的核心逻辑：**

| 模块 | 可复用内容 |
|---|---|
| `argus_core/model/annotation.py` + `planning/strategies.py` | **标注规则模型 + 能力协商规划器**：`AnnotationRule`（target_type = component / material_slot / instance / proxy；render_policy 区分"可见但不标注"）与 `BackendCapabilities` → `choose_strategy()` 纯函数决策（DIRECT_* / REQUIRES_SPLIT / UNSUPPORTED / NOOP）。这是旧版最好的解耦设计，直接升级为 2.0 各 EngineAdapter 的能力协商机制 |
| `scripts/argus_components/post_process.py` | **Stencil→颜色 PP 材质自动构建**：读 semantic_classes 表 → 生成 Custom HLSL 映射 → SceneTexture:CustomStencil → Emissive；RGB/MASK 双 RenderTarget（RGBA8 sRGB vs linear 分开）；半透明物体须开 Render CustomDepth Pass + Allow Custom Depth Writes 的坑位记录 |
| `argus_core/semantics/auto_stencil.py` | **运行时语义兜底推断**：curated 规则优先 → 别名 CSV（semantic_class, stencil, aliases）关键词归一化匹配 → unmatched 落 unknown(250)；采集器/灯光等 actor 的 IGNORE 列表；背景恒为 stencil 0 |
| `argus_core/dataset.py` | **可复现数据集机制**：`derived_seed()`（sha256 fingerprint 派生子种子）、源码 manifest 哈希、`atomic_json` 原子写、按 base-layout 分组的 train/val/test 划分（防同布局泄漏）、spec 严格校验 |
| `config/pipeline_citysample.json` + docs/research、plans | **CitySample/World Partition 实战经验**：双流 SceneCapture2D 同步、流送 warmup/HLOD loading range、FastGeo transformer 开关、玩家隐藏+流送源抬升、异步 Job 采集需编辑器持续 tick。这些是 M4 UE 适配器的直接知识储备 |
| `scripts/argus_components/pcg_generation.py` 等 | PCG seed 重建、真实实例清单（instance manifest）导出思路 |

**必须彻底重构的耦合/硬编码：**
- `argus_core/dataset.py` 名义上引擎无关，实际坐标全用 **UE 厘米**、场景元素直接面向 UE PCG 图（`/Game/Argus/PCG/...` 路径硬编码）——2.0 中生成器只输出米制 IR，绝不出现引擎路径；
- 语义体系以松散 CSV 为中心、无 Schema 强校验——2.0 用 Pydantic v2 Ontology 单一事实源，CSV 只作为导出视图；
- 采集运行时与 UE 编辑器会话/玩家控制深度纠缠（runtime_session/runtime_control 巨组件）——2.0 拆为"编译期纯 Python + 引擎内薄运行时"；
- `scripts/common.py` 兼容门面、`citysample_argus_integration.py`（35KB 单文件）这类大杂烩不再存在；
- CitySample 专属配置混入通用 pipeline 配置——2.0 领域参数全部进 Domain Extension 与领域生成器配置。

### 0.2 EagleHound（`E:\EagleHound`，仅看数据收集模块）

数据收集模块定位为 **`eaglehound/recorder/`（FlowEpisode v1）**；另参考 `sim/mujoco/`（配置驱动的 MJCF 房间 + 能力声明 + 落位碰撞检查），流式推理主业务未触碰。

**值得继承：**
- **Episode 落盘协议**：`meta.json + events.jsonl + video_<cam>.mp4 / frames/index.jsonl`；meta 声明 streams（camera/audio/action/proprio），事件类型 frame/action/proprio/text/marker，JSON Schema draft 2020-12 逐条校验；
- **写入器工程模式**（`writer.py`）：有界队列 + 单写线程异步编码、提交时 deepcopy 快照、`.events.sqlite` 日志兜底、**成功才发布 meta.json**（失败目录天然不可用）、微秒级 pts 单调性强制；
- **独立校验器**（`validation.py`）：与写入器完全分离，校验 t_ms 单调、frame_idx 连续、pts 与媒体实际时长漂移、未声明流、分辨率一致性——这正是 `argus/qa` 的设计范式：**导出物自证 + 第三方复核**；
- `sim/mujoco`：scene XML + config JSON + capabilities 描述、`_place()` 先碰撞检查再落位——MuJoCo 适配器冒烟测试的现成参照。

**重构点**：FlowEpisode 面向"流式经验流"，2.0 采集是"确定性仿真快照序列"，保留其落盘/校验骨架，事件模型换成相机内外参+逐帧真值引用（见 §7.4）。

### 0.3 ArtLibrary（`E:\ArtLibrary`）

**值得继承：**
- **三文件资产元数据规范**：`SOURCE.json`（作者/原始页/许可证+证据文件/文件 URL+MD5+SHA-256/源尺寸 mm 与目标尺寸 m/源坐标系与 UE 目标坐标系/import 注意事项）、`CLASSIFICATION.json`（粗分类+置信度+`verified_by_human`，明确"机器粗分类≠物种级真值"）、`SIMULATION.json`（schema：geometry 原始/归一化尺寸、datum_normalized/scale_verified、physics evidence∈{publisher,measured,reference,estimated,unknown}+confidence、semantics、placement.programmatic_ready、**quality 状态机** candidate→downloaded→source_verified→geometry_normalized→simulation_tagged→engine_validated→production_ready/restricted/rejected）；
- **尺度与朝向规范**（`SCALE_AND_ORIENTATION.md`）：米制 X×Y×Z；UE 左手 +X 前 +Y 右 +Z 上、1m=100uu；道具 pivot 底部中心、模块化建筑底部角点、底面贴 Z=0；glTF Y-up 右手需转换验证；
- **采集 Agent 纪律**（AGENTS.md + tools）：事实源优先级（原始发布页>API>本地元数据>二手摘要）、受限内容（Epic/Fab/Megascans）与 CC0 库物理隔离、`_incoming` 暂存区+断点续采（PENDING_RETRIES）+批次数量/容量/时间预算+官方 MD5 与本地 SHA-256 双校验、许可证不明只进候选区、采集脚本只用官方 API（Poly Haven / ambientCG）；
- 现成存量：数百个 Poly Haven 模型/PBR/HDRI + ambientCG 贴花，可作为 2.0 目录的首批导入源（只读引用，不搬文件）。

**重构点**：目录真值是 CSV 大表（LIBRARY_MANIFEST/UE_IMPORT_CATALOG）+ 一次性批次脚本（flightgear/aircraft 专用逻辑散落 `_incoming`）——2.0 以 per-asset JSON 为单一事实源，目录索引（SQLite/JSON）由工具重建；采集源做成通用 source 插件而非一批一个脚本。

---

## 1. 目标与非目标

**目标**：一套 `Core IR + Domain Extensions` 驱动的六阶段管线，同一份 WorldSpec 可编译到 Blender / UE5 / Gazebo Harmonic / MuJoCo / Isaac Sim，并导出自动驾驶、具身导航、足式 RL、航拍遥感四类任务数据；全程确定性可复现、纯 Python 可校验可预览、QA 闭环。

**非目标（首版不做）**：实时仿真调度/训练框架本体；流式推理（EagleHound 主业务）；摄影级真实感渲染自研（交给引擎）；资产站点的账号态爬取。

---

## 2. 总体架构与数据流

```
 configs(YAML)+seed        Asset Catalog(本地标准资产库)
        │                        │
        ▼                        ▼
 [G] generators ──────► WorldSpec IR (world_spec.json + attachments/)
                                 │
                 ┌───────────────┼──────────────────┐
                 ▼               ▼                  ▼
          [V] validators    [P] preview        [C] adapters(compile)
          纯Python校验      three.js秒开        原生工程/构建包
                 │               │                  │
                 └──── 通过 ─────┘        [C'] adapters(build/run, 引擎内薄运行时)
                                                    │ 采集
                                                    ▼
                                          Capture Episode(§7.4)
                                                    │
                                             [E] datasets/exporters
                                     lanelet2/GeoTIFF/OVON/COCO/EXR/...
                                                    │
                                             [Q] qa ── 报告+可视化
```

关键决策：
1. **IR 是唯一真值**。生成器、校验器、预览器、导出器（几何类）只依赖 IR；引擎只在"需要渲染/物理"的阶段介入。
2. **适配器两段式**：`compile`（纯 Python，输出原生工程/构建包：SDF、MJCF、USD、.blend 生成脚本、UE Python 脚本包）与 `build/run`（可选，探测到引擎安装后以子进程/引擎内 Python 执行）。核心包永不 import `unreal/bpy/pxr`。
3. **能力协商**（继承旧 Argus strategies）：每个 Adapter 声明 `Capabilities`（实例级标注、材质槽标注、高度场、语义写入方式…），编译前 planner 判定 DIRECT / REQUIRES_SPLIT / UNSUPPORTED 并给出原因，不支持的组合显式报错而非静默降级。
4. **插件化**：generators / adapters / exporters 经 `pyproject` entry-points（`argus.generators` 等）注册，第三方包可扩展，仓库内插件与核心同样走该接口。

---

## 3. 目录结构

```
E:\Argus\
├─ pyproject.toml               # src 布局；extras: preview/geo/mujoco/blender/usd/dev
├─ README.md
├─ docs\
│  ├─ rfc\RFC-0001-...md        # 本文
│  └─ guides\                   # 后续操作指南
├─ configs\
│  ├─ ontology\core.yaml        # 核心语义本体（类名/stencil/颜色/父子关系）
│  ├─ pipelines\*.yaml          # 端到端管线配置（generate→validate→compile→export→qa）
│  └─ generators\*.yaml         # 各领域生成参数样例
├─ src\argus\
│  ├─ ir\                       # ★ Core IR：core.py georef.py transforms.py io.py
│  │  └─ extensions\            #   road_network.py indoor_layout.py terrain_field.py aerial_flight.py
│  ├─ assets\                   # Stage1：schema.py catalog.py normalize.py
│  │  └─ sources\               #   polyhaven.py ambientcg.py artlibrary.py(只读导入)
│  ├─ generators\               # Stage2：base.py + road\ indoor\ terrain\ urban\
│  ├─ validators\               # Stage3a：geometry clearance connectivity semantics heightfield ontology
│  ├─ preview\                  # Stage3b：build.py + static\(vendored three.js) + templates\
│  ├─ adapters\                 # Stage4：base.py(Capabilities/EngineAdapter)
│  │  ├─ gazebo\  blender\  mujoco\  isaacsim\  ue5\
│  ├─ datasets\                 # Stage5：episode.py(writer) exporters\{lanelet2,geotiff,occupancy,ovon,coco,depth,camera}
│  ├─ qa\                       # Stage6：checks\ report.py
│  ├─ utils\                    # seed/hash/atomic_fs/path
│  └─ cli.py                    # argus 入口
├─ tests\                       # 单测 + golden 文件 + 垂直切片集成测试
├─ worlds\                      # 生成的 WorldSpec 包（gitignore）
├─ datasets\                    # 导出数据集（gitignore）
└─ .agent-workbench\            # 工程记录/验证缓存（业务不依赖）
```

---

## 4. CLI 设计

```
argus catalog import-artlibrary <path> [--link]   # 只读扫描注册（默认引用不复制）
argus catalog fetch --source polyhaven --kinds model,texture --max-assets N --max-mb M
argus catalog validate | list [--query semantic=vehicle]
argus generate <domain> --config c.yaml --seed 42 --out worlds\w001
argus validate worlds\w001 [--strict] [--json report.json]
argus preview worlds\w001 [--port 8020] [--no-browser]
argus compile worlds\w001 --engine gazebo|blender|mujoco|isaacsim|ue5 --out build\w001
argus build  build\w001 [--run-capture]           # 可选：需本机引擎，子进程执行
argus export worlds\w001 --format lanelet2,geotiff,occupancy [--out datasets\d001]
argus export-episode <episode_dir> --format coco,depth,camera   # 引擎采集物→训练格式
argus qa datasets\d001 --world worlds\w001 [--report qa_report.html]
argus run configs\pipelines\road_demo.yaml        # 端到端一键：上述步骤编排+指纹增量跳过
```

约定：所有路径 `pathlib.Path`；所有命令可 `--json` 输出机器可读结果；退出码区分 校验失败(2)/环境缺失(3)/内部错误(1)。

---

## 5. Core IR：WorldSpec v1 草案

Pydantic v2 模型 + 导出 JSON Schema（draft 2020-12）。文件包：

```
worlds\w001\
├─ world_spec.json        # 主文件（下述结构）
├─ attachments\           # 二进制/大几何：heightfield_*.f32.npy、mesh_*.glb、polyline_*.json
├─ provenance.json        # 生成器版本/配置哈希/seed/目录快照哈希（不参与内容哈希）
└─ manifest.json          # 逐文件 SHA-256（继承旧 Argus + ArtLibrary 做法）
```

### 5.1 顶层

```jsonc
{
  "schema_version": "worldspec/1.0",
  "meta": {
    "id": "w001", "name": "road_demo",
    "units": "m", "handedness": "right", "up_axis": "Z",
    "world_frame": "ENU",                       // 局部东-北-天，原点即 georef.origin
    "generator": {"name": "argus.road", "version": "0.1.0", "seed": 42,
                   "params_hash": "sha256:..."}
  },
  "georef": {                                  // 可选；自动驾驶/航拍域必填
    "origin_wgs84": {"lat": 31.2304, "lon": 121.4737, "alt_m": 4.0},
    "utm": {"zone": 51, "north": true}, "epsg": 32651
  },
  "ontology": {
    "classes": [
      {"id": "road", "stencil": 2, "color": [128,64,128], "parent": "surface"},
      {"id": "vehicle", "stencil": 6, "color": [0,0,142], "parent": "object"}
      // stencil 0 恒为 background/unlabeled，250 恒为 unknown（继承旧 Argus 约定）
    ]
  },
  "assets": [                                   // 外部资产引用（可空：M1 全程序化几何）
    {"asset_id": "polyhaven_alarm_clock_01", "catalog": "E:/ArtLibrary",
     "content_hash": "sha256:...", "fallback": {"kind": "box", "size": [0.23,0.17,0.17]}}
  ],
  "materials": [{"id": "asphalt_01", "base_color": [0.2,0.2,0.2], "roughness": 0.9,
                  "textures": {"albedo": "attachments/...", "normal": "...", "arm": "..."}}],
  "nodes": [ /* 场景图，见 5.2 */ ],
  "sensors": [ /* 见 5.3 */ ],
  "trajectories": [ /* 见 5.3 */ ],
  "extensions": {
    "road_network": {"schema_version": "road_network/1.0", "...": "见 5.4"}
  }
}
```

### 5.2 场景图节点（Node）

```jsonc
{
  "id": "curb_0007",                  // 全包唯一，稳定可复现
  "parent": "root",                  // 树形；变换为父相对
  "transform": {"t": [12.0, 3.5, 0.0], "r_quat": [1,0,0,0], "s": [1,1,1]},
  "geometry": {                      // 三选一
    "kind": "primitive", "shape": "box", "size": [0.4, 80.0, 0.15]
    // | {"kind":"asset", "asset_id":"..."}
    // | {"kind":"mesh", "file":"attachments/mesh_x.glb"}
    // | {"kind":"heightfield", "file":"attachments/hf.f32.npy",
    //    "resolution":0.5, "size":[100,100], "origin":[-50,-50,0]}
  },
  "semantic": {"class": "curb_border", "instance_id": 1007},
  "physics": {"body": "static", "collision": "convex_hull",
               "friction": 0.9, "restitution": 0.0},
  "material": "asphalt_01"
}
```

约定：节点局部系 **+X 前、+Y 左、+Z 上（右手）**；yaw 从 +X 起逆时针；资产入库时已归一化到该约定（继承 ArtLibrary 规范并统一到 IR）。

### 5.3 传感器与轨迹

```jsonc
"sensors": [{"id":"cam_front","kind":"camera","rate_hz":10,
  "intrinsics":{"model":"pinhole","width":1920,"height":1080,"fx":960,"fy":960,"cx":960,"cy":540},
  "mount":{"parent_node":"ego","t":[1.5,0,1.2],"r_quat":[...]},
  "streams":["rgb","depth","semantic","instance"]}],
"trajectories": [{"id":"loop_a","kind":"polyline","waypoints":[
  {"t_s":0.0,"pose":{"t":[0,0,0],"r_quat":[...]},"speed_mps":8.0}]}]
```

### 5.4 四个 Domain Extensions（字段草案）

**road_network/1.0**（自动驾驶测试场）
```jsonc
{"lanes":[{"id":"L1","centerline":[[x,y,z],...],"width_m":3.5,"speed_limit_mps":13.9,
           "type":"driving","successors":["L2"],"predecessors":[],
           "left_neighbor":"L3","right_neighbor":null,"node_refs":["road_seg_1"]}],
 "junctions":[{"id":"J1","kind":"cross|roundabout","polygon":[[x,y],...],
               "roundabout":{"center":[x,y],"radius_m":18,"entries":["L5","L7"]},
               "conflicts":[["L2","L9"]]}],
 "curbs":["node:..."], "sidewalks":["node:..."],
 "markings":[{"kind":"solid|dashed|crosswalk","polyline":[...],"node_ref":"..."}],
 "signs_lights":[{"node_ref":"...","asset_id":"...","regulatory":"stop|speed_30|signal"}],
 "obstacles":[{"node_ref":"...","static":true}],
 "lanelet2":{"projector":"TransverseMercator","hints":{}}}
```

**indoor_layout/1.0**（室内装潢与具身导航）
```jsonc
{"storeys":[{"id":"F1","elevation_m":0,"height_m":2.8}],
 "rooms":[{"id":"living","storey":"F1","footprint":[[x,y],...],"kind":"living_room"}],
 "walls_openings":[{"wall_nodes":[...],"opening":{"kind":"door|window","width_m":0.9,"height_m":2.1,"sill_m":0}}],
 "furniture":[{"node_ref":"...","room":"living","placement":"floor|wall|ceiling"}],
 "navigation":{"navmesh_file":"attachments/navmesh.glb","agent":{"radius_m":0.3,"height_m":1.2}},
 "ovon":[{"task_id":"t1","target_category":"chair","start_pose":{...},"goal_instance_ids":[...],
          "viewpoints":[{"sensor":"cam_front","pose":{...}}]}]}
```

**terrain_field/1.0**（足式复杂地形）
```jsonc
{"base":{"heightfield":"attachments/hf.f32.npy","resolution_m":0.05,"size_m":[20,20]},
 "features":[{"kind":"slope","grade":0.35,"polygon":[...]},
             {"kind":"stairs","step_h_m":0.16,"step_d_m":0.28,"n":8,"origin":[x,y],"yaw":0},
             {"kind":"stepping_stones","spacing_m":0.45,"heights_m":[...]},
             {"kind":"gap","width_m":0.6,"polygon":[...]},
             {"kind":"rubble","density":0.4,"size_range_m":[0.1,0.4]}],
 "friction_zones":[{"polygon":[...],"mu":0.4,"label":"gravel"}],
 "difficulty":{"level":3,"curriculum_params":{...}},
 "spawn_zones":[{"polygon":[...],"robot":"quadruped"}]}
```

**aerial_flight/1.0**（城市航拍）
```jsonc
{"area_polygon":[[x,y],...],
 "flights":[{"id":"f1","trajectory":"loop_a","altitude_agl_m":80,
             "gimbal_pitch_deg":-90,"speed_mps":10,
             "capture":{"trigger":"distance","interval_m":15,"overlap":0.7}}],
 "gsd_target_m":0.05,
 "outputs":{"ortho":true,"dsm":true,"semantic_mask":true,"instance_mask":true}}
```

---

## 6. 引擎坐标系 / 单位 / 资产格式对照表

IR 基准：**右手、Z-up、ENU、米、节点 +X 前**。

| 引擎 | 手性/轴向 | 单位 | IR→引擎位置变换 | 旋转 | 原生场景格式 | 资产格式路径 | 语义标注机制 |
|---|---|---|---|---|---|---|---|
| Blender (bpy) | 右手 Z-up | m | 恒等 | 恒等（资产 glTF Y-up 由导入器转） | .blend（bpy 脚本生成） | glTF/GLB→bpy 导入；USD 可选 | 逐物体 pass_index / 材质 ID → Cycles AOV |
| UE5 | **左手** Z-up，+X前 +Y右 | **cm** | `(x,y,z)→(100x, −100y, 100z)`（镜像 Y） | `q=(w,x,y,z)→(w,−x,+y,−z)`；yaw_ue=−yaw_ir | .umap（编辑器 Python 构建包） | glTF/FBX→Interchange 导入 uasset | **CustomDepth/Stencil + PP 材质**（重构旧 Argus），stencil 由 IR ontology 直派 |
| Gazebo Harmonic | 右手 Z-up (ENU) | m | 恒等 | 恒等 | SDF 1.10 (sdformat14) world | GLB/DAE/OBJ（mesh uri） | 语义靠 label 组件/插件（首版：导出语义元数据伴随文件） |
| MuJoCo | 右手 Z-up | m | 恒等 | 恒等（quat wxyz 同序） | MJCF | STL/OBJ（米制）；heightfield 原生 | geom 命名+id 映射表（渲染分割用 seg id） |
| Isaac Sim (USD) | 右手，**设 upAxis=Z** | m（metersPerUnit=1） | 恒等 | 恒等 | .usd/.usda | USD 原生；glTF→USD 转换 | USD Semantics schema + Replicator annotator |
| （预览 three.js） | 右手 **Y-up** | m | `(x,y,z)→(x,z,−y)` | 绕 X −90° | — | GLB 直载 | 语义色块按 ontology.color |

所有变换集中在 `ir/transforms.py`，每个引擎一组**往返单元测试**（已知位姿 golden 用例 + 手性行列式断言），杜绝各适配器私写转换。

---

## 7. 关键机制

### 7.1 确定性与溯源（继承旧 dataset.py + ArtLibrary）
- 子种子派生：`sha256(json([purpose, *parts]))` 截断派生（layout/pcg/camera/split 各自独立流）；
- `world_spec.json` 内容哈希不含时间戳；易变信息进 `provenance.json`；
- 数据集 split 按 layout 组哈希划分，同布局所有变体同组，防泄漏；
- 全部落盘走 `atomic_write`（tmp→rename），manifest 记录逐文件 SHA-256。

### 7.2 校验器清单（Stage3，零引擎依赖）
Schema/本体完备性（每个可见节点有语义类、stencil 唯一、颜色唯一）；几何合法性（NaN/负尺寸/退化多边形）；AABB+精确碰撞抽查（trimesh/shapely，穿模与净空侵入，如路牙高度、门洞净宽、机器人 spawn 区无碰撞）；路网连通性（车道图可达性、junction 冲突表一致）；导航连通性（navmesh 上 start→goal A*）；高度场连续性（坡度/台阶边缘梯度阈值）；georef 往返精度。输出结构化报告（severity: error/warning/info），`--strict` 时 warning 亦失败。

### 7.3 预览器（Stage3）
`argus preview` 把 IR 编译为静态 HTML：vendored three.js（一次性入库，无 npm 运行时依赖）+ 内嵌 IR JSON；渲染 primitive/GLB/heightfield、语义色开关、车道中心线/冲突区、相机轨迹与视锥、OVON start/goal、摩擦分区热力；本地 `http.server` 秒开。目标是"送引擎前 10 秒肉眼确认"，不追求真实感。

### 7.4 采集 Episode 格式（继承 FlowEpisode 骨架）
```
episode_dir\
├─ meta.json          # 最后原子发布：world_hash、engine、sensor 内外参、streams、seed
├─ frames.jsonl       # 每帧：frame_idx、t_s、pose(世界系)、sensor_id、各流文件相对路径
├─ rgb\*.png  depth\*.exr|npy  semantic\*.png  instance\*.png
└─ journal.sqlite     # 写入过程日志（异常中断可诊断；无 meta.json 即无效集）
```
写入器：有界队列+单写线程（borrow writer.py）；校验器独立实现（borrow validation.py）：帧索引连续、位姿与轨迹一致性、深度 NaN/范围、mask 与 ontology 颜色/ID 合法、分辨率一致。

### 7.5 QA 检查矩阵（Stage6）
| 任务 | 检查 |
|---|---|
| 通用 | manifest 哈希、meta↔frames↔媒体三方一致、深度 NaN 比例与近远裁剪、mask 边缘 vs RGB 边缘对齐（梯度相关性） |
| 道路 | lanelet2 中心线 vs IR Hausdorff 距离 < 2cm；georef 投影往返 < 1mm；projector_info 与 osm 一致；occupancy 上采样路径可通行 |
| GeoTIFF | DSM vs IR 高度场逐像素误差；ortho 地理变换与 GSD；CRS 正确 |
| OVON | 每任务 goal 类别存在且 navmesh 可达、最短路径长度分布合理 |
| 地形 | MJCF/USD 加载冒烟 + 摩擦分区落点采样 mu 一致 |
输出 HTML 报告（缩略图叠加、误差直方图、逐项 PASS/FAIL），机器可读 JSON 同步产出。

### 7.6 资产目录（Stage1）
- Schema 继承 ArtLibrary 三件套并合并为单一 `asset.json`（source/classification/simulation 三段+quality 状态机），per-asset JSON 为真值，索引 SQLite 由 `catalog validate` 重建；
- `import-artlibrary`：只读扫描 `E:\ArtLibrary`，按引用注册（记录绝对路径+SHA-256，不复制 1.5TB 库）；打包 world 时才按需拷贝/转换所用资产；
- 采集源插件（polyhaven/ambientCG 官方 API）：继承 `_incoming` 暂存、双哈希校验、预算与重试队列、许可证证据强制；国内网络下支持镜像/代理配置与断点续采；
- 生成器资产解析：语义查询目录 → 命中且 quality≥geometry_normalized 才用 → 否则回退参数化 primitive（保证 M1 无外部资产也能全链路跑通）。

---

## 8. 分阶段实施路线图

### Milestone 1 —— 核心框架 + 第一条完整垂直切片（自动驾驶测试场）
范围：仓库骨架/CLI/插件机制；Core IR + road_network 扩展 + transforms + georef；校验器（schema/几何/穿模/路网连通）；three.js 预览器；`road` 生成器（直路/十字/T 口/环岛/路牙/人行道/标志/障碍物，seed+随机化）；导出器：`lanelet2_map.osm + map_projector_info.yaml`（pyproj WGS84/UTM）、`ortho.tif + dsm.tif`（rasterio；**首版 ortho 为 IR 顶视语义/材质正射栅格化，非摄影级**，DSM 来自高度场+物体高度）、ROS 格式 occupancy grid（PNG+YAML）；适配器：Gazebo SDF world + Blender 构建脚本（bpy 可选执行）；QA 基础报告；`argus run road_demo.yaml` 一键端到端。
**验收**：固定 seed 两次生成内容哈希一致；校验/预览通过；lanelet2 XML 结构与投影数值自检通过（Windows 无 lanelet2 C++ 库，加载级验证留待 Linux/ROS 侧）；GeoTIFF 用 rasterio 重开断言 CRS/仿射/高程；SDF 用 sdformat 文本 schema 校验、Blender 脚本在有 bpy 环境冒烟；QA 报告全绿；pytest 覆盖 transforms 往返/生成确定性/导出一致性。

### Milestone 2 —— 机器狗复杂地形（MuJoCo / Isaac Sim）
terrain_field 扩展 + `terrain` 生成器（斜坡/台阶/乱石/梅花桩/沟壑/摩擦分区，难度课程参数）；MuJoCo 适配器（MJCF heightfield + 分区摩擦 geom）与 Isaac 适配器（usd-core 生成 USD + 语义 schema）；地形专用校验（连续性/坡度/落足点）；QA：两引擎加载冒烟 + 随机策略 rollout 不爆炸；`catalog import-artlibrary` 只读导入 + 目录索引/校验（乱石/植被等开始引用真实资产）。
**验收**：同一 IR 在 MuJoCo 与 Isaac USD 中地形高程一致（采样比对）；摩擦分区落点 mu 正确；RL 冒烟脚本可跑。

### Milestone 3 —— 室内装潢 + OVON（Blender 采集）
indoor_layout 扩展 + `indoor` 生成器（户型/墙洞/家具摆放约束求解，净空校验）；navmesh 生成与导航连通校验；OVON 任务导出；Blender  headless 采集（RGB-D + pass_index 语义/实例）走 Episode 格式；COCO/Depth/Camera 导出器 + mask 对齐 QA。
**验收**：每任务 goal 可达；Blender 采集的语义 mask 与 IR 真值投影一致（重投影 IoU 阈值）；OVON JSON 通过 schema 与可达性双重校验。

### Milestone 4 —— UE5 城市航拍 + 重构版 Stencil 采集 + 统一采集 Agent
ue5 适配器：IR→编辑器 Python 构建包（Interchange 资产导入、位姿/语义 stencil 由 ontology 直派 + 别名兜底）、PP 材质构建器与双流 SceneCapture（继承旧 Argus 全部坑位知识）、World Partition 流送 warmup；aerial_flight 扩展 + `urban` 生成器 + 航线采集；COCO/EXR/内外参导出与航拍 QA；资产采集 Agent 定型（source 插件 + 预算/重试/许可证纪律，Poly Haven/ambientCG 国内镜像友好）。
**验收**：固定航线采集的 mask stencil 与 IR ontology 一一对应；mask/RGB 边缘对齐 QA 通过；CitySample 场景可复用同一采集运行时（作为额外回归场景）。

每个 Milestone 结束更新 `.agent-workbench/`（PROJECT_MAP/DECISIONS/验证缓存），建立增量验证入口，避免重复全量验证。

---

## 9. 依赖与环境

- Python ≥ 3.11；核心：pydantic v2、numpy、shapely、pyproj、rasterio、trimesh、typer、pyyaml、jinja2；QA 加 matplotlib；预览零额外依赖（vendored three.js）。
- extras：`mujoco`（mujoco）、`blender`（bpy wheel，py3.11 对应版本）、`usd`（usd-core）；UE/Isaac 用其自带 Python 子进程，核心包不装其依赖。
- 安装默认走清华 PyPI 镜像（`pip config` 或 `uv --index-url`），文档给出国内镜像命令；Windows 全程 `pathlib`，CI 本地 pytest 即可。
- lanelet2 C++/ROS 侧验证在 Windows 不可行 → 结构+数值自检在本地，加载级验证提供 Linux/容器脚本（不阻塞 M1）。

## 10. 开放问题（请评审拍板）

1. **M1 ortho 非摄影级**（IR 顶视栅格化）是否可接受？摄影级 ortho 建议放 M4 由 UE 顶视采集产出。
2. georef 原点默认值：示例配置用上海某坐标（可改），正式测试场是否需要指定真实地点？
3. 预览器选 **静态 three.js**（推荐：零重依赖、秒开、可离线）还是 Viser（Python 交互更强但依赖重）？
4. 资产目录默认**按引用注册 ArtLibrary**（不复制）是否符合预期？
5. Python 包管理用 **uv**（推荐，锁文件+镜像友好）还是纯 pip+venv？
