# RFC-0002：广义程序化生成内核与统一观测器（Generalized PCG & Observers）

- 状态：**待评审**（评审通过前不写 M2 业务代码）
- 日期：2026-12-22
- 前置：RFC-0001（M1 已验收：62+2 项测试、Gazebo/Blender/lanelet2/NavSat 真引擎闭环）
- 目标：把**世界拓扑、资产落位、观测位姿、任务采样**统一到一套引擎无关骨架，
  M2 地形 / M3 室内+OVON / M4 UE 采集只增领域插件，不重复造轮子。

## 0. 原则

1. IR 仍是唯一真值；四个新模块全部纯 Python，只消费 `WorldSpec` + Oracles，不 import 引擎。
2. 确定性优先：一切随机性来自**分层种子树**的路径化流；任何产物可凭 seed path 复现。
3. 声明式约束（借鉴 Scenic 的空间约束采样思想），但**不引入新 DSL/重依赖**：
   约束是 JSON 可序列化的 Python 对象，采样器做拒绝采样 + Oracle 预筛。
4. 预筛在进引擎前完成：废帧（穿模/怼墙/占比不足/净空不够）在纯 Python 层淘汰，
   引擎只渲染合格位姿；QA 复核预筛声明与渲染真值一致。

## 1. 分层确定性种子树 `argus/pcg/seeds.py`

```
root_seed
├─ topology      # 路网/户型/地形特征图结构
├─ placement     # 资产落位、家具/障碍摆放
├─ observer      # 相机/航线/任务起终点采样
└─ randomization # 光照、材质、纹理、天气等外观扰动
```

- `SeedTree(root)`；`tree.stream("topology").derive("junction", i)` → 子种子 =
  `sha256(canonical([root, "topology", "junction", i]))` 截断（继承 M1 `derived_seed` 的哈希派生，但路径化、可寻址、可序列化）。
- 流内再分子流（如 observer → streetview / aerial / task），深度不限。
- **两种批量扫掠模式**（核心需求）：
  - `freeze_world`：topology+placement 流固定 → 世界内容哈希不变；扫 observer/randomization
    批量出观测位姿/光照变体。Episode meta 记录 observer seed path，世界包不重复生成。
  - `freeze_task`：observer 约束 spec + task 流固定；扫 topology 批量出世界；
    任务 spec 哈希不变，保证"同一任务规则跨世界"的可比性。
- 序列化：`provenance.json` 增 `seed_tree: {root, streams: {path: seed}}`；
  Episode `meta.json` 记录所用 stream path + spec hash → 全链路复现。
- **M1 兼容**：road 生成器现有 `derived_seed("road", seed, kind)` 保留为默认路径
  （M1 golden 哈希不变）；新域一律走种子树；road 生成器可选接受 `seed_tree` 参数（决策点 1）。

## 2. 抽象语义槽位绑定器 `argus/catalog/binder.py`

生成器**只声明槽位，不写模型路径**：

```jsonc
SemanticSlot {
  "slot_id": "tree_03",
  "semantic_class": "tree",              // ontology 类
  "open_vocab": ["tree", "oak", "foliage"],  // OVON 开放词表标签（M3 复用）
  "size_range_m": {"x": [0.8, 2.8], "y": [0.8, 2.8], "z": [3.0, 6.0]},
  "clearance_class": "vehicle_3p5",      // 净空/物理等级（Oracle 谓词键）
  "physics_grade": {"friction": [0.5, 0.9], "body": "static"},
  "license": "cc0_or_registered",        // 许可证要求
  "support": "terrain|floor|wall|ceiling",
  "constraints": [ /* 观测器同款约束对象，如 DistanceTo(road, min=1.2) */ ]
}
```

- `Binder.bind(slot, catalog, rng)` → `AssetBinding{asset_id, root_var, rel_path,
  content_hash, scale, pivot_fix}` 或 **`ProxyBinding{bbox primitive + semantic + physics}`**。
  无匹配/许可证不符/质量不足 → 自动 Proxy 回退（带包围盒），**绝不硬编码路径、绝不空槽**。
- 匹配序：ontology 类精确 → open_vocab 标签重叠打分 → 尺寸区间_fit → 许可证过滤 →
  质量门（决策点 3）→ 约束预检（ClearanceOracle）。
- 归一化契约：目录资产已按 ArtLibrary 规范米制化（底面轴心、+X 前）；Binder 只施加
  `scale = target_bbox / source_bbox` 并写入 IR AssetRef；Proxy 尺寸取槽位区间中值。
- 复现：provenance 记录 `slot → binding hash` 与 catalog 快照哈希；同 seed+同目录快照 → 同绑定。

## 3. 纯 Python 空间查询神谕层 `argus/oracles/`

一次构建、毫秒级查询、全 IR ENU 米制；QA 与采样器共用同一几何真值源。

| Oracle | 接口 | 实现要点 |
|---|---|---|
| `HeightFieldOracle` | `height(x,y)`, `normal(x,y)`, `slope_deg(x,y)`, `roughness(x,y,win)` | 高度场双线性 + 梯度缓存；粗糙度=窗口内去平面残差 std |
| `BVHRaycastOracle` | `raycast(o,d)→hit(node,dist,pt,n)`, `occluded(a,b)`, `pixel_fraction(node,cam)` | 节点 AABB 建 BVH；box/cylinder/prism 解析求交，mesh 附件三角 BVH（决策点 2）；像素占比=投影 bbox 面积/像幅（预筛用，渲染后 QA 复核） |
| `ClearanceOracle` | `distance_to(point, classes, z_range)`, `road_clearance(point)` | shapely STRtree footprint + z-range 过滤 |
| `RoadFrenetOracle` | `to_frenet(x,y)→(lane,s,d)`, `to_cart(lane,s,d)`, `route_s(lanes)` | 中心线弧长参数化 + 最近段投影 + 横向符号 |
| `NavMeshOracle`（抽象，M3 实现） | `walkable(p)`, `path(a,b)`, `sample_free(rng,region)` | 接口现在锁定；M3 用细栅格 A*（决策点 7） |

- `Oracles(world, world_dir)` 懒加载聚合入口；M1 validators 的几何检查逐步改调 Oracle（单一真值）。

## 4. 统一声明式观测器与任务采样器 `argus/observers/`

**约束对象**（JSON 可序列化，Scenic 式声明）：`Region(polygon|corridor)`、
`DistanceTo(class|node, min, max)`、`Clearance(min)`、`HeightAGL(min,max)`、
`Orientation(yaw/pitch 范围)`、`Visibility(target, min_pixel_fraction)`、
`NotOccluded`、`SurfaceSlope(max)`、`Overlap(forward, side)`（航拍）。

`ObserverSampler.sample(spec, oracles, seed_stream, n, max_tries)` →
`[ObserverPose{t, r_quat, sensor_id, scores}]` + 拒绝统计；确定性、可复现、预筛废帧=0 进引擎。

内置 spec：
- **StreetViewSpec**（M2 闭环 A / M4 街景）：RoadFrenet 走廊 (s 范围, d 偏移)、
  HeightAGL 1.5–2.5 m、pitch 范围、目标类覆盖与 `Visibility` 占比、Clearance≥0.5 m。
- **AerialSpec**（M2 闭环 A / M4 航拍）：区域 polygon → lawnmower/orbit 航线；
  `alt_agl = GSD × fx_px`；间距 = 幅宽×(1−overlap)（默认前向 0.7/旁向 0.6，决策点 6）；
  屋顶净空 = BVH 最高命中 + 裕量；正射 −90° 或倾斜区间。
- **RobotTaskSpec**（M2 机器狗）：起/终点采样于可通行坡面（slope/ clearance 约束）、
  难度走廊（curriculum level → 坡度/台阶上限）、路径存在性（NavMesh/走廊检查）。
- **OVONEpisodeSpec**（M3）= RobotTaskSpec + open_vocab 目标（Binder 槽位）+
  目标可见性约束 + 起终点测地距离区间 → 直接产 OVON Episode。

**Episode 落盘（FlowEpisode v1 骨架，M1 已借鉴 writer/validator 分离）**：
`meta.json` 原子发布（world_hash、seed paths、spec hash、内外参、streams）+
`frames.jsonl`（逐帧位姿+真值文件引用）+ rgb/semantic/instance/depth；
`argus qa` 增 episode 检查：位姿↔spec 约束复核、mask id ⊆ ontology、深度 NaN/范围、
`Visibility` 声明 vs 渲染 mask 实测占比、0 穿模帧。

**引擎采集桥**：Adapter 增可选 `capture` 能力。Blender 先行（bpy 逐位姿渲染：
RGB + pass_index 实例 mask + 语义材质 mask + Z-pass 深度 + 外参写入 frames）；
UE M4 走 stencil 双流。观测位姿引擎无关，采集包消费同一 Episode spec。

## 5. 与 M2/M3/M4 的衔接

- **M2 闭环 A**：StreetView+Aerial spec 作用于 M1 道路世界（freeze_world 扫 observer）；
  lab-09 Blender 4.2 多帧渲染冒烟；Oracle 预筛统计进 QA。
- **M2 闭环 B**：terrain_field 生成器用种子树 topology/placement；HeightFieldOracle
  驱动 curriculum 与 RobotTaskSpec；MuJoCo MJCF（hfield+摩擦/刚度场）真步进冒烟；
  Isaac `.usda` compile（语义+物理），有 pxr 则真校验否则 schema+结构单测。
- **M3**：Binder 家具槽位 + NavMeshOracle 实现 + OVONEpisodeSpec；Blender 采集复用闭环 A 桥。
- **M4**：同一 Aerial/StreetView spec → UE stencil 采集；摄影级 ortho 替换 M1 栅格 ortho。

## 6. 关键决策点（请拍板）

1. **种子树迁移**：M1 road 保留 legacy 种子路径为默认（推荐，golden 不变）vs 全量迁移（哈希变）。
2. **BVH 实现**：零依赖解析 BVH（推荐，延续 M1 最小依赖）vs trimesh 可选 extra。
3. **Binder 质量门**：CLASSIFICATION confidence≥medium + 许可证过滤（推荐）vs 仅 verified_by_human。
4. **约束语言**：Python 对象 + JSON Schema（推荐，无新 DSL）vs 引入 Scenic 依赖。
5. **深度格式**：M2 用 NPY float32（推荐，零依赖）vs EXR（OpenEXR 依赖，M4 可选）。
6. **航拍重叠率默认**：前向 0.7 / 旁向 0.6（WebODM 习惯）确认或改。
7. **NavMeshOracle M3 实现**：细栅格 A*（推荐，零依赖）vs 三角 navmesh。

## 7. M2 验收预告

- 闭环 A：Episode QA 全绿；lab-09 Blender 多帧 RGB+语义+实例+深度+外参；预筛 0 穿模废帧。
- 闭环 B：curriculum 分级地形；MuJoCo 真物理步进冒烟；Isaac usda schema/结构锁死（有 pxr 则真校验）。
- 种子扫掠单测：freeze_world 扫观测 → 世界哈希不变；freeze_task 扫拓扑 → 任务 spec 哈希不变。
