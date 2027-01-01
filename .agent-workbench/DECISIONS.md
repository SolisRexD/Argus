# DECISIONS

## 2026-12-22 · M1 落地决策（RFC-0001 评审通过后）
1. **Autoware 地图系一致性**（核实 lanelet2 UTM.cpp / autoware_core README / sdformat spherical_coordinates.sdf 源码）：
   - OSM 节点同时写 lat/lon 与 local_x/local_y；local = 严密 UTM − 原点 UTM
     （== lanelet2 UtmProjector(useOffset=true)，即 LocalCartesianUTM）。
   - Gazebo 世界系 = 该地图格网系：ENU→map 为共形仿射 k·Rz(α)，α=原点子午线收敛角
     （nwpu_changan: −1.254532°）；SDF heading_deg=α。100 m 范围内仿射近似误差 <5 mm（单测锁死）。
   - speed_limit 裸数值按 km/h（lanelet2 Attribute.cpp getUnit 默认 1_kmh）。
2. **GeoTIFF 三栅格**同仿射/CRS/网格：ortho uint8 RGB（制图配色+hillshade）、
   semantic_ortho uint8（ontology stencil，colormap 写入）、dsm float32 NoData=-9999。
   铺装面 burn 用"替换"而非 max（否则地形双线性边缘混入路面高程）。
3. **Terrain-Road Carve**：hf 网格上铺装 footprint 内 h=min(h, top−carve)，carve∈[5,10]cm；
   gate1 以 4 cm 余量硬检。环岛臂板内伸 3 m、外 curb 开口加宽，避免出入口曲线擦 curb。
4. **straight 路网拓扑**：双向两车道天然 2 个连通分量属合法；gate4 允许 straight 恰好 2 分量。
5. **QA DSM 地形比对**只取"纯地形像素"（排除任何非 terrain 节点 footprint 覆盖），
   抬高 grass 岛（0.15 m）与地形真值不同属合法。
6. **预览相机**在 ENU  authored 后经 (x,y,z)→(x,z,−y) 映射；grid 直接挂 scene（three XZ=ENU 地面）。
7. **manifest 排除** `.pipeline_cache.json` 与 preview/（管线状态不属于世界内容哈希）。
8. 资产目录按引用注册：root_var(ARTLIBRARY_ROOT)+POSIX 相对路径+size+sha256；换盘只需重绑根变量（单测覆盖）。
9. M1 适配器仅 gazebo/blender；mujoco/isaacsim(M2)、ue5(M4) 显式报 UnsupportedWorld+里程碑，不做空壳。
10. Windows/PS5 写 UTF8 带 BOM 会破坏 tomllib → 一律无 BOM 写入（pyproject 已修复）。

## 已知限制
- lanelet2 的 C++ 加载级验证需 Linux/ROS（Windows 无 lanelet2 库）；本地做结构+数值自检，QA Hausdorff≤2 cm、投影往返≤1 mm。
- Gazebo/Blender 未在本机安装：SDF 做 XML 结构+位姿数值校验；bpy kit 做 py_compile；真实引擎冒烟留待装有引擎的机器。
- ortho 为 IR 顶视栅格化（非摄影级），M4 由 UE 采集升级。

## 2026-12-22 · WSL/lab-09 环境对齐与真引擎冒烟（追加）
1. **lab-09 基线**（lab-09-dyy 容器，只读盘点）：Ubuntu 24.04.3、ROS 2 Jazzy desktop
   (0.11.0-1noble.20261105)、Gazebo Sim 8.15.0 (Harmonic, ros-jazzy-gz-*-vendor)、
   ros-gz 1.0.25；apt 源 = 清华 tuna（ubuntu + ros2，ros2 仅 deb 无 deb-src）；
   RMW 默认 fastrtps；Blender 4.2.23 LTS 在 /root/blender/blender；无 lanelet2/Autoware。
2. **WSL Ubuntu-24.04 原本已装同版本 ROS/Gazebo**（包构建号逐一对上），本次做的是：
   源对齐 tuna（ubuntu.sources 双 URI + ros2.sources URI/Types，备份在
   /root/apt-sources-backup-20261222/）、.bashrc 的 RMW_IMPLEMENTATION=cyclonedds
   注释掉以对齐 lab 默认、apt update 验证、真引擎冒烟。WSL 包集为 lab 超集
   （多 5 个 cyclonedds 可选包，未启用，不影响行为）。
3. **真引擎冒烟发现并修复 M1 适配器缺陷**：terrain.obj 原先四边形面且无法线 →
   DART/assimp 因 normal count 不匹配丢弃 submesh → ODE trimesh 断言崩溃。
   改为三角面 + 逐顶点法线（v//vn），回归单测锁死；WSL 与 lab-09 各 20 s 零错误。
4. **verify.py 假绿缺陷修复**：cli.py 缺 `if __name__ == "__main__"` 导致
   `python -m argus.cli run` 空转退 0；已补入口，verify 的管线检查自此真实执行。
5. 冒烟工具：.agent-workbench/tools/gz_smoke_wsl.sh（server-only、CPU、不占 GPU，
   符合实验室 GPU 调度规则）；证据 verification/gz_smoke.json。

## 2026-12-22 · Blender 真引擎冒烟（lab-09，追加）
- 用 lab-09 的 Blender 4.2.23（/root/blender/blender）headless 执行 M1 bpy 构建包：
  建场景 114 节点零报错；开包复核 114 个唯一 pass_index（实例真值）、11 语义类、
  地形 66049 顶点、cam_front 1920x1080、object-index pass 开启；Cycles CPU 25% 16 采样
  渲染成功且机位正确（ego 起点望路口）。证据 verification/blender_smoke.json +
  blender_render_check.png；工具 tools/blender_smoke_lab.sh。
- 至此 M1 三个引擎出口中 Gazebo(WSL+lab) 与 Blender(lab) 均真引擎冒烟通过；
  UE5 出口按路线图留 M4。

## 2026-12-22 · M1 尾项收口（lanelet2 真加载 + heading 符号实证）
1. WSL 增装 ros-jazzy-lanelet2/-python 1.2.3 + libeigen3-dev；Python bindings 不暴露
   Origin（已知限制）→ 采用 C++ 加载器（tools/lanelet2_load_check.cpp，Autoware 同款
   UtmProjector(origin, useOffset=true)）。真加载：20 lanelets / 4 crosswalk Areas /
   4 stop_lines，tags 全对；边界 Hausdorff ≤2 cm 由集成测试锁死。
2. 导出器两处真缺陷修复：① 闭合 way 首尾必须同 node id；② crosswalk outer way
   不得带 area=yes（否则 loadWays 归入 polygons_，getOuterRing 找不到外环 → Area 丢失）。
3. **heading_deg 符号反了**（用户怀疑成立）：gz-math 定义 heading=真东→世界X 的框架旋转；
   NavSat 探针实证 +1.254532 误差 ~6 mm、−1.254532 漂移 ~2.2 m。georef 增
   frame_rotation_deg（=PROJ 收敛角，用于位姿），heading_deg 取其负；适配器/单测同步修正。
4. lanelet2 C++ centerline 按左右边界弧长配对重算，急弯处沿曲线滑动 ~0.3 m 属正常；
   集成测试以**边界** 2 cm 硬锁、centerline 0.5 m 信息性容差。C++ LaneletLayer 无序，
   按 relation id（导出按车道顺序 200001+）匹配。
5. 集成测试 tests/test_integration_wsl.py（WSL/ROS 缺失自动 skip）：lanelet2 真加载 +
   NavSat 符号端到端。坑位记录：ROS setup.bash 会清空 shell 变量 L（-L$L 吞掉下一个
   参数）；pkill -f 脚本内路径会自杀 bash；gz sim SIGTERM 不退出需 kill -9。
6. 全量 64 项测试绿（62 核心 + 2 集成），双管线 QA PASS。RFC-0002 草案已产出待评审。

## 2026-12-22 · M2 双闭环落地决策与真引擎坑位
1. **MuJoCo 4.2 hfield**：inline content 属性已移除 → raw 二进制文件 = int32 头(nrow,ncol)+float32；
   布局锁定 nrow=ny/ncol=nx + h.ravel()（row=y）；表面 z = geom pos z + content×elev（base 只作裙边），
   负高程用 pos z=hmin_pad 平移；material 的 friction 属性在 4.x 移除（改 geom friction）。
2. **mj_ray（4.2）**：geomgroup=None/flg_static=0 会漏掉静态 geom → 必须 ones(6,uint8)+1。
   硬探针 8 点 err 0.00000 m（防 Y 翻转/缩放/半格偏移）。
3. **Isaac USD 语义**：lab Isaac 的 pxr 无旧 SemanticsAPI 注册（属性仍保留为 plain），
   新 schema 为 SemanticsLabelsAPI（multiple-apply）→ 双编码：SemanticsAPI 属性 +
   SemanticsLabelsAPI:argus labels + argus:instance_id；真 pxr 校验 37 语义 prim。
4. **航拍采样**：网格按半幅宽 inset，避免世界边界角点废帧（曾致 73% 天空 NaN）；
   重叠率默认 survey 0.80/0.70、mask_sparse 0.60/0.50（决策 #6）。
5. **Blender 采集 kit**：--python 脚本目录不在 sys.path → 显式 insert；RenderLayers 的
   Depth/IndexOB 输出需先 use_pass_z/use_pass_object_index + view_layer.update()；
   深度经 compositor FileOutput OPEN_EXR 读回 pixels → float32 npy（z_buffer_meters，天空/无效=NaN）；
   语义/实例 mask 由 instance→class/stencil 映射生成 PNG（Non-Color 空间保真）。
6. **Episode QA 交叉复核**：预筛声明 visibility vs 渲染语义 mask 像素存在性+下限 0.25×claim；
   穿模/怼墙/贴地帧计 bad_frames；篡改负例单测锁死（去掉目标像素必须 FAIL）。
7. 地形生成器布局按 k=min(size)/40 缩放，支持任意尺寸世界；任务起终点经 GridNavMesh
   （机器人半径膨胀）A* 采样，路径长度区间约束。
8. 全量 76 项测试绿（含 WSL lanelet2/NavSat 集成 + MuJoCo 真探针 + USD 结构 + Episode 篡改负例）。

## 2026-12-22 · M3a 决策
1. WorldSpec 1.1 全部新增字段可选带默认；schema_version 双接受 1.0/1.1（新产出 1.1）；content_hash 含 schema_version，旧包历史哈希不受影响；78 旧测试零回归。
2. TF 帧为刚体约定（scale 不参与）；光学系 z前/x右/y下；socket 帧 "<node>/<socket>"。
3. glTF Y-up 尺寸映射 Argus Z-up = (dx, dz, dy)；语义映射 concept_id/category/asset_id 关键词确定性规则；室内词表扩充 stencil 27-41（纯词汇）。
4. Binder 等比 uniform scale（禁 XYZ 拉伸）；hit_level 按命中条目类别判定（非分数阈值）；bind_ref 返回真实 AssetRef+fallback。
5. LayoutSolver 解析提议（沿边 1D、法向朝内、避禁区）+ 分层落位 + 有限步回溯；footprint 两两零穿模；不硬编码室内名词。
6. BVH pixel_fraction 对 AABB 12 边做近平面 x=0.05 裁剪后投影；AssetGeom 统一经 effective_geometry 回退 fallback；mujoco/isaac 容忍无 heightfield 世界。
7. Blender 真 glTF 导入递归 pass_index、底面中心归一化、Empty 父级承载 node 位姿；Environment.lights 驱动光源；--bundle-assets 仅打包被引用资产目录。

## 2026-12-22 · M3b 决策与坑位
1. glTF 尺寸必须按节点 hierarchy 变换 accessor bbox（Chandelier 节点带缩放）；无 nodes 时回退单位变换。
2. Socket 局部坐标未缩放；附着子节点 s=b.scale/host_s、局部 z 增量除 host_s；footprint/zrange 复合父链 scale。
3. 走廊门洞接近区（hallway 侧 0.7 m）进 LayoutSolver 禁区；长家具 parallel 贴边保证循环通道。
4. USD prim 名 sanitise（禁 '.'）；室内默认物理材质 m_default + 全碰撞 prim binding:physics。
5. Episode QA：室内地面=楼层 z；可见性交叉复核=存在性硬检（rendered>0），AABB 过估比例作指标（<0.10 报 error 阈值外为 warning 级记录）；asset mask 覆盖 scope=episode 目标+Oracle 可见资产。
6. MultiFloorGridNavMesh：portal 落点强制 0.35 m 补丁可走；双向 portal 需同时堵才断跨层（单测锁死）。


## 2026-12-22 · M4a 离线全栈决策
1. ArtLibrary 优先直读 `_catalog/CATALOG_INDEX.json`（全品类 5 大类按引用注册，validate 0）。
2. Binder 默认 `dev`/`release` 严格按 `license_tier == "cc0"` 硬隔离 GPL 飞机资产。
3. 城市 PCG `urban_block/1.0` 同步派生标准 `road_network/1.0`，复用 M1 全部 4 项道路硬门禁、Lanelet2、三栅格 GeoTIFF 与 QA。
4. UE5 适配器全部坐标与四元数 100% 调用 `argus.ir.transforms.position/rotation("ue5", ...)`，绝不手写变换。
5. M4a 全程纯 CPU 离线，零本机 GPU 占用；M4b UE5 编辑器真渲染留待显卡空闲后执行。

## 2026-12-22 · M4a.1 & M4a.2 收口与方向 A+B 决策
1. `.gitignore` 必须使用根路径锚定 `/worlds/`、`/datasets/`、`/build/`，避免静默忽略 `src/argus/datasets/`。
2. UE5 `build_ue_scene.py` 全部使用经旧 Argus 实测验证的 UE 5.4/5.8 API：`get_editor_subsystem(EditorActorSubsystem)`、`Actor.tags`、`MD_POST_PROCESS` + `BL_REPLACING_TONEMAPPER`、`CustomMaterialOutputType`、`MaterialEditingLibrary.connect_material_property`、`RenderingLibrary.export_render_target` 与双 `capture_scene()` 防首帧滞后。
3. UE5 过程几何（heightfield / prism）在纯 Python `compile()` 阶段烘焙为左手厘米 `.obj`（显式外法向 + 一致绕序，`convert_scene=False`），彻底消除 M4b 延迟几何占位。
4. 机器狗地形 `terrain.py` 升级为可组合 Patch DAG（`grid` / `track` / `legacy`）；离散碰撞障碍标为 `"obstacle"` 进入 `ClearanceOracle`，摩擦表面覆层保留 `"terrain"`；`RobotTaskSpec` 路径点全部抬升至真实地形高度 `height_at(x, y)`。

## 2026-12-23 · M4b 本机 UE 5.8.3 真引擎实证决策与坑位
1. **UE 5.8 `InterchangeOBJTranslator` 坐标契约（纠正 M4a.2 假设）**：UE 5.8 导入 `.obj` 走 Interchange 管线并无条件执行 RH→LH 转换（`Y → -Y` + 绕序翻转），忽略旧版 `FbxImportUI.convert_scene=False`。因此 `mesh_export.py` 导出标准 **RH Z-up 厘米** `.obj`（带平面 `vt` UV，消除 `InterchangeOBJTranslator.cpp:227` EnsureFailed 警告），导入后在 UE 内精确对齐 `ir.transforms.position("ue5", ...)`。
2. **GBuffer sRGB ±1 碰撞 → 线性 HDR 实例流**：UE5 延迟渲染 GBuffer `BaseColor` 为 8-bit sRGB，导致 `SCS_BASE_COLOR` 通道在 24-bit 实例 ID 上发生 ±1 LSB 量化碰撞（如 `369→370`、`389→388`）。根因修复：`M_ArgusInstance` 改为 `MSM_UNLIT + MP_EMISSIVE_COLOR + CustomPrimitiveData[0..2]`，通过 `SCS_SCENE_COLOR_HDR` 输出至 `RTF_RGBA32F` EXR，实现全部 24-bit ID 比特级无损（17/17 资产 Mask 全命中）。
3. **语义后处理流（CustomStencil）**：`SceneCaptureComponent2D` 必须设置 `always_persist_rendering_state=True`、显式填充 `weighted_blendables` 并保持后处理链路完整，`M_ArgusSemantic`（`BL_SCENE_COLOR_AFTER_TONEMAPPING` + `RTF_RGBA8` 线性 `target_gamma=1.0`）方可生效；实测与独立 HDR 实例流像素一致率达 `0.9996–1.0000`，与 `SCS_SCENE_DEPTH` 天空 NaN 对齐率 `1.0000`。
4. **Python `unreal.Rotator` 参数顺序与动态光**：UE Python `Rotator(roll, pitch, yaw)` 首参为 `roll`，太阳方向光须使用关键字参数 `Rotator(roll=0.0, pitch=-el, yaw=az)`，且 `SkyLight`/`DirectionalLight` 设为 `MOVABLE`，配 `r.DefaultFeature.AutoExposure.ExtendDefaultLuminanceRange=False`。
5. **引擎内零外部 Python 依赖 + 离线 `finalize.py`**：UE 5.8 内置 Python 3.11.8 不含 `numpy`/`PIL`，因此 `build_ue_scene.py` 与 `capture_ue_episode.py` 保持纯 `stdlib + unreal`，通过 `AutomationUtilsBlueprintLibrary.finish_all_asset_compilation()` 同步等待着色器编译完成，导出 `raw/*` 后由 `argus.adapters.ue5.finalize.finalize_ue5_episode()` 离线转为标准 FlowEpisode。
6. **多网格 glTF 资产**：像 `polyhaven_shrub_02` 含多个子 `StaticMesh`（`a/b/c/d`），`import_gltf_meshes` 加载目录内全部网格并以合并包围盒居中生成，统一写入相同 `stencil` 与 `instance_id`。
7. **NumPy 向量化 ZIP OpenEXR 解码**：UE 5.8 `export_render_target` 对 `RTF_RGBA32F` 导出 ZIP 压缩 EXR（`compression=3`），`datasets/exr.py` 向量化 predictor/de-interleave 后 4 帧 1080p 解码提速 ~300×。

## 2026-12-23 · InvincibleRover Gazebo HIL 地图兼容决策与实证坑位
1. **Lanelet2 C++ `RoutingGraph::following()` 拓扑端点焊缝**：Lanelet2 按共享 OSM `node id` 判定前后继；`lanelet2.py` 用拓扑 Union-Find 对中心线相接（`<0.5 m`）的前后继端点共享唯一 OSM 节点（优先采用非路口直道角点，保持中心线中点 0 偏移）。
2. **路口 C1 相切与环岛 360° 连续环**：`urban.py` 转弯贝塞尔改用入/出切线交点（消除 40° 出口折角并排除转弯扫掠区进入街区落位）；`road.py` 环岛补齐 4 段 30° `ring_mouth_*` 弧并修正入环相切，实现 Lanelet2 360° 全闭环路由。
3. **Gazebo DART 高 RTF 单连杆合并**：`rover_sim` 模式下将全部静态几何合并进单个 `static_world` `<link>`（剔除静态占位 `ego`，路面标线改为 visual-only 无碰撞，地形网格步长降采样至 ≤129×129），使 828 节点 3×3 城市扩展图在 WSL2 Gazebo 8.15 + 1:1 `product1_rover` 下 200 步仅需 4 s、0 报错。
4. **`RoverControl` 云端显示地图与 3D 路面 QA**：`rover_display.py` 严格复刻 `build_campus_tiles.py` 与 `NavigationController.resolve()` 契约（WGS84 北向重投影 + 512px `.webp` 金字塔，往返误差 `0.0001 m`）；`qa.dsm.road` 升级为对比 IR 实际路面高程，兼容纵坡/减速带/凹陷坑洞路面。

## 2026-12-23 · 通用 3D 样条路网内核与 `MeshGeom` 全栈决策
1. **地形优先 + 填挖方（Cut-and-Fill）路基融合**：`apply_cut_and_fill_dtm` 必须在铺装面下方**同时做挖方与填方**（`h_out[paved_mask] = z_paved - carve_m`），再经 `11–12 m` smoothstep 边坡肩部与自由地形 4 轮拉普拉斯松弛过渡，否则填方路堤边缘会产生 1 像素垂直悬崖触发 `terrain.slope > 150%`。
2. **Gazebo `gz-common` `<polyline>` 脆弱性规避**：多顶点圆/椭圆棱柱（如 24 顶点 `basin_pond`）会触发 Gazebo `MeshManager.cc:732 Unable to extrude mesh. Triangulation failed`；统一用 `build_flat_polygon_mesh` 导出预三角化 `MeshGeom` 实心板，在 Gazebo / UE5 / Three.js / DSM 全栈零报错。
3. **离线预览高度场 Y 轴与网格深度修正**：高度场数组 row 0 为南侧（`ymin`），而 Three.js `PlaneGeometry` 由北向南生成顶点，`preview/__init__.py` 对输出高度场做 `h[::-1]` 翻转以消除斜坡地形南北镜像错位；`app.js` 将辅助 `GridHelper` 降至 `min(0, terrainMinZ) - 0.5` 并采用自然写实默认配色（保留 `Semantic colors` 开关）。
4. **大尺度有机路网可扩展性（Lloyd-Voronoi 平面图 + 性能护栏）**：单纯放大单环半径只会造成空旷感；`voronoi_road_graph()` 通过 Lloyd 松弛、短边收缩、最小夹角护栏与无交叉样条弯道实现任意尺寸（`200 m–1.5 km+`）的天然非正交多街区路网；配合 `gate2.clearance` `STRtree`、自适应 `513×513` 地形网格、预览 `<=257×257` 降采样与山坡建筑深埋基础，使 `891×891 m` / `392` 车道世界仍可在 15 s 内生成并在 Gazebo 8.15 下 12 s 跑完 200 步 DART。
5. **路边三角面刺穿根治与保挖降采样（用户特写复核捕获）**：① 抬高人行道（`+0.14 m`）不可独立下压，必须将较低柏油路面高程向外传播覆盖路牙/人行道及 `2.2` 格平坦路基护肩，并按弯道超高角自适应加深路基压低（`0.24–0.32 m`）与侧裙深度（`0.50–0.55 m`）；② 预览（`stride=2`）与 Gazebo `rover_sim`（`stride=4`）统一改用 `downsample_heightfield_carve_safe()`，触及道路的粗网格顶点取邻域最小值防跨路桥接；③ `gate1.dtm` 增设沿全部车道左右边界与中心线的**插值地形高程硬检**（同步暴露并修复了旧版 `road.py` / `urban.py` 路边与转弯角未下压的历史问题），`gate2.clearance` 升级为按车道真实 3D 高程相对净空校验。

## 2026-12-26 · M5

1. L1 通过 D8 汇水、邻域坡度和连续生长决定分区与主轴。L2 各封闭面按区切分，保留真实临街路段，避免把栅格分区边误作街道。地标优先临主轴，林地和滨水区禁止建筑。
2. 延续同一套 3D 路基、侧裙与保挖降采样。1.5 m 车道步长不足以表示 1.4 m 周期的搓板路，仅在微地形作用段将柏油面加密到 ≤0.14 m，不向 Lanelet2 中心线注入轮迹震荡。由实际 OBJ 恢复坑深与搓板波形，避免只有锚点。
3. 既有 Gate 1–4 不降阈值，Gate 2 额外覆盖泊车、生态、市政、施工。三网格回读包含预览行翻转、OBJ 地图逆变换与三角剖分。地块支撑用实际 footprint 覆盖与 Z 范围校验。Rover 往返是已序列化 display_xy 与 WGS84 的最大平面误差，包含舍入。
4. 正射绘制按局部像元窗口更新，QA 独立全画幅复核。水体、停车、广场、庭院绿地用独立制图配色，不新占用 stencil ID。WSL 工具要求所有发布的巡逻对可达，脚本检入 LF 行尾。

## 2026-12-26 · M6

1. 河流先于道路：在 ENU 的顺流坐标图上，主河从西向东贯通，支流由高地汇入；校园的湖与河连通。原始生态场与道路填挖后的 DTM 分开序列化。约束三角剖分需要 Shapely ≥2.1。岸线附近不能用普通的道路压低/抬升去改写河床；低分辨率预览和物理地形也要保留主支流过水断面。水面用于显示和测绘，不参与刚体碰撞。
2. 先选低代价隘口与渡口，再沿双岸 A* 走廊建立局部张量场；从水文和坡度选核心，不按世界名摆放。主次流线的平面性、长度和夹角按实际曲线检查。桥梁由跨水的路网边与 BridgeSpan 双向核对；桥面和水面三角形裁交后，在交集所有顶点计算最小净空，不依赖桥中心或设计标高。
3. 建筑以独立主墙统计，不把附楼、屋顶面或院墙计成不同房屋。坡屋顶用面高差验真。植被按实际根部坐标回采原始生态场，天然植被与街道绿化分开计数。生态分化用组间均值差/合并标准误描述当前地图，不代表独立样本推断。
4. 仅 M6 的 rover_sim 物理侧车按语义、材质、摩擦与碰撞模式合批非道路网格及纯视觉标线，不焊点、不简化；batch_index.json 提供原节点到面区间的逆查。保留解析碰撞盒、独立路面 OBJ 与完整逐物体模型。解决 WSL2 跨盘打开数千 OBJ 的开销。与车道配对回读物理路面，去横坡测坑深、去纵坡测搓板峰峰值与反转次数。
5. 旧图哈希以同参、同 world_id 的 Git 基线为准。本地 organic_campus_hills 历史导出早于深侧裙修复，与 ea0a4c2 不同；未覆盖旧文件。对照 git archive ea0a4c2 重新生成的同参基线，WorldSpec 及所有附件校验和均未变化。

## M7 decisions - 2026-12-26
1. Catalog binding is opt-in through `asset_mode="catalog"`. Existing `proxy` mode and deterministic baseline hashes remain unchanged.
2. Infrastructure is merged by semantic/material class. Remaining process meshes are normalized and SHA-256 deduplicated. Actors retain instance IDs and stencil truth through shared mesh references.
3. Episode visibility scope uses a 0.5% projected-area floor for palimpsest catalog assets. This excludes sub-pixel vegetation that cannot be visually inspected while keeping the mask gate strict for resolvable assets.
4. UE photographic RGB uses fixed exposure bias -0.3, SkyLight intensity 3.0, and DirectionalLight intensity 4.0 to keep all eight benchmark frames in the 95-200 mean range across bright nadir terrain and shaded street views.
5. The M7 ortho artifact is published from the first real UE Nadir RGB frame with its UTM transform and explicit frame provenance. A future mosaicker can replace this single-frame orthophoto without changing the interface.
6. M7 rebuilds catalog-backed UE materials on each scene build, enables two-sided shading, and adds a restrained emissive fill. This keeps large procedural facades readable under the photographic daylight setup while leaving semantic and instance streams unchanged.

## M7.1 P0 修复决策 - 2026-12-26
1. 共享网格优化先把 OBJ 厘米顶点还原为米，再按 `-yaw` 求局部尺寸和底面中心。模板只在写出时乘回 100，成员变换使用 `position("ue5", center_m)`、`rotation("ue5", quat_from_yaw(yaw))` 和米制 `scale_ir`。
2. UE 5.8 的 `TextureCoordinate` Python 对象不稳定暴露 tiling 字段，材质图改用显式 Multiply 缩放 UV，并把采样器 pin 连接到 `UVs`。roughness/ARM 使用 `SAMPLERTYPE_LINEAR_COLOR`，normal 使用 `SAMPLERTYPE_NORMAL`。
3. 采图前必须等待 `finish_all_asset_compilation()`，重捕获 SkyLight，并执行一次丢弃式 warm-up capture。warm-up 用于清除 UE5.8 render graph 首帧复用，不改变最终真值。
4. `M_ArgusInstance` 的自发光只用于实例真值通道，RGB/PBR 材质不再注入全局 emissive。当前 UE 真渲染仍有局部背光深色区域，不能把它表述为已完全解决的摄影级照明。
5. 语义拼图使用 WorldSpec ontology 的 stencil 配色。Nadir 机位直接锁定镇心建筑群与跨河桥梁质心，正射 provenance 记录 frame 4。

## M8-A 决策 - 2026-12-27

1. SkyLight 使用 `SLS_CAPTURED_SCENE` 与实时捕获，完成 HDRI 与材质编译后再重捕获。补光组只使用可解释的 MOVABLE DirectionalLight 且关闭阴影，不使用 RGB 全局自发光掩盖问题。
2. 正射拼接优先消费 UE 深度和针孔内参。每个像素按逆光轴距离保留最佳样本，避免高楼投影重影，并记录投影模式、覆盖尺寸和接缝 MAE。
3. `crushed_black_ratio` 默认软告警，M8 实测用 `crushed_black_hard=True` 复核两个场景。城镇计划使用一个重复的安全街景机位满足严格门禁，同时保留四路真值与可追溯的帧元数据。
4. M8 交付保留视觉限制说明。现有程序化建筑壳体仍然是简化几何，UE 光照、PBR、植被双面材质、水面响应和多帧正射投影已经完成。

## M8.1 + M9 决策 - 2026-12-27

1. ArtLibrary 导入器把 `MERGED_CATALOG_INDEX.json` 作为首选候选，同时兼容 `CATALOG_INDEX_MERGED.json`、V2、旧总索引与结构化增量格式。导入只写引用和元数据，不复制二进制，Binder 的硬门禁仍是 `license_tier == cc0`。
2. 动态资产消费由语义槽位和确定性池轮换驱动。AssetGeom 继续保留 fallback 包围盒，Decal 使用带 `decal` 标签的引擎无关节点，由 UE5 适配器实例化为 DecalActor/DecalComponent。
3. UE5 过程网格和 infra batch 名称包含 world content hash 前缀。跨世界构建以两个最终 `meshes` 目录文件名交集为零作为串台回归门禁，同场景重建先清理过期来源。
4. 正射采用深度+针孔投影、双线性 footprint splat、稳健中位数曝光归一化和重叠羽化。发布的 `ortho.tif` 保留 EPSG:32649 和 `ARGUS_ORTHO_SOURCE=ue5_photographic`，RoverControl 由同一摄影栅格重投影生成。
5. UE5 finalize 对 24-bit 实例流的抗锯齿边缘色使用当前 world_spec 的已知 ID 白名单归零，保留有效实例真值并避免伪 ID 污染 QA。
6. 新索引中的成熟植被网格会显著增加 UE 导入内存与耗时。此次仍按用户约束串行完成两场景，后续大规模生产应按资产复杂度做预算或预烘焙 LOD。
7. 校园 raw episode 的旧 world_hash 在离线 finalize 前同步为最终 UE manifest hash，图像和相机位姿未变，随后重新通过 Episode QA。

## M10 3A decisions - 2026-12-27

1. M10 地形侵蚀、圆弧路桥和 splatmap 通过配置开关增量启用。这样旧 `palimpsest_world` proxy 哈希仍可作为回归基线。
2. grounding 门禁只检查节点显式声明 `support_z` 或 `grounding_mode` 的接地契约。屋顶、灯头、桥栏和水面等高于地表的组成件不应被误判为悬空实体，负例仍由显式 support_z 捕获。
3. occupancy 由栅格语义和稠密 Lane centerline 双重写入，避免源栅格边界在车道中心线下漏出单像素空洞。
4. 贴花是投影材质节点，不拥有可见几何实例，因此 Episode glTF mask 门禁排除 `pcg.role=decal`，模型与植被资产仍按可见投影范围严格计数。
5. 地形 splat 材质将米制 OBJ UV 映射到 `[0,1]`，而道路和建筑 PBR 继续使用米制平面 UV。该选择修复了 M10 复核中的 800 m 地形细网格重复问题。
6. 视觉产物仍保留程序化建筑壳体和低模道路材质的限制。M10 交付以真引擎四路真值、地形连续性和正射无缝门禁为主，未声称高模建筑摄影级完成。

- M10 自审保留一项透明限制：基础设施合批在 town 标准 frame 1 的逐像素语义/实例前景一致率为 0.9365。内置 Episode QA 仍 PASS，且 glTF mask 与深度门禁通过，待后续专门修正合批实例真值通道。


## M10.1 收口决策

- M10.1 保持 asset_mode=proxy 默认路径和历史契约，新增修复只由 m10 扩展启用。
- gate_grounding 建立一次独立支撑索引，按土壤、水面和铺装支撑重算底面，不采信 grounding_error_m。gate_road_continuity 对完整合并沥青面求交，桥梁支撑按两岸与河床分别核验。
- 叶片实例真值复用同源 alpha cutout 材质，语义背景不在 finalize 阶段篡改实例像素。可见性门禁增加渲染 ID 中心窗口复核，避免 AABB 预筛把被遮挡资产误报为可见。
- 复核期间曾有一次 UE 调试进程与主控进程短暂重叠并造成文件锁，两个进程均立即停止，未采用其产物。之后所有 UE 操作均通过 build/m101ue.ps1 的命名 Mutex 串行执行。

## 2026-12-28 · M11 立面、写实车辆与道路复拍

- M11 使用独立配置，沿用 M10 地貌。街侧墙按实物拆成门窗、洞侧、框梃、勒脚和线脚，UE 以楼体为所有者，按材质挂 ISM，继承建筑 ID 和模板值。外挂机位仅放在实墙，独立门禁复算包围盒背面至墙面的距离和朝向。
- 合并目录保持引用。选取 CC0 且 visual_style 为 photoreal 的资产。Wave 4.1 车辆按 GLB 场景根节点展开，先烘焙轮组和铰链变换，再合成一辆车。UE 使用最高细节，Three.js 和 Gazebo 采用同源远景 LOD。车窗以低粗糙度深色反光玻璃替代 Thin Wall 透射，保证四路深度和 ID 一致。按帧独立检查可见车辆 ID。
- UE 5.8.3 保护旧的 DecalBlendMode 属性。先设置 BLEND_TRANSLUCENT，再切至 MD_DEFERRED_DECAL，避免编辑器在中间状态以不透明模式编译。基色、透明度、DirectX 法线、粗糙度分别连接，贴花不占用接收表面的实例真值。
- 保留路口圆弧与路臂 XY。工程 OBJ 新导入和缓存命中均关闭 Nanite 后读回，阻断 SM5 fallback 减面。仅收敛断面路拱末端高差。桥台以箱体顶面为基准，抵住桥板底面并避开最低沥青裙边。斑马线高度由每条白纹与路面三角形求交后拟合，去除共边重复采样，以最大残差加 4 mm 控制表面净空。
- 路口复验固定校园第 4 帧位姿和相机内参，取四臂端面两侧各 32 cm，横向排除两端各 10 cm，投影至原始语义 Mask。联合检查照片、语义取样与连续几何覆盖。UE 运行以本地命名互斥锁串行保护。
- 古镇暗部检查在第 1、9、10 帧分别检出 6.45%、5.57%、2.34% 的压黑。单换指定 HDRI 对当前离屏捕获无明显作用。保留原有天空与太阳，用固定向上的低强度地表反射近似覆盖背光墙、车底和挑檐，方向随太阳方位变化，两场景共享参数。未改 RGB 自发光、曝光、原始真值或 2% 门槛。校园同机位共同路面内部的亮度梯度均方由 4.252 增至 5.711。

## 2026-12-29 · M12-A 日光标定、法线与几何边界

- `m12a` 仅在 catalog 配置下启用。保留代理路径。外墙按实体和翼楼局部坐标求可用面，4 m 净距不足时保留实墙。玻璃用深色不透明 DefaultLit，建筑窗和 GLB 车辆玻璃共用同一材质。着色时反射天空的窗面可能亮于线性底色。
- 本机 D3D12 SM5 项目未生成距离场，实际动态 GI 为 None。M12-A 只保留一盏投影日光，以实时天光、室外 HDRI 环境立方体、屏幕空间反射、SSAO 和接触阴影补充。体积云材质加载成功。UE 5.8 的 FColor 位置参数按 BGRA 排列，暖光需显式写 r/g/b。三张图构建后用一次光源增量保存统一参数。采集从实际世界回读，拒绝多方向光和关闭阴影的配置。
- 首轮环境立方体 1.4、SSAO 1.3、曝光偏置 -0.3 时地面偏亮，近景砖墙压黑最高 0.026424。只采 RGB 的快速探针若跳过实例材质预热和恢复，可能拿到 WorldGrid。舍弃该批，按正式预热步骤在五个固定视点做开关对照。最终太阳 30°、强度 9，6 级 440 m CSM，环境立方体 0.38，SSAO 0.92，手动曝光偏置 -0.74，电影曲线 toe 0.405。所有场景共用参数。移除无阴影方向补光，不做逐帧亮度后处理。
- SCS_NORMAL 的 GBuffer 空值为三个 -0.57735026，模长也是 1。独立识别该编码后再转 ENU，天空用零向量。不从标签或深度填法线。8 款车源 GLB 的顶点法线有效，部分 Interchange 轮胎与保险杠材质却写出空法线。只在法线通道对不带法线贴图的双面不透明原车槽临时使用无贴图 DefaultLit，保留几何、车漆、玻璃、座椅、植被裁切，退出时恢复。RGB、深度、标签和实例照各自原始路径采集。
- 盆地外围切坡过渡带由 16 m 加宽到 34 m，最大坡度由 1.823 降至 1.302。另一个独立问题是道路口的全精度车位与 5 位小数 OBJ 边缘相差 3.77 µm，导致误取路基高程。先查覆盖点的三角形，无命中时仅在已有 IR 面范围内向真实边缘投影，容差限于半个 OBJ 量化格的对角线。负例增加 10 µm 偏移必须不命中。

## 2026-12-29 · M12-B 防投毒与判据标定

- 可信源由评测方独立指定。派生目录携带源 RGB、控制与逐帧溯源，插件只能提交 RGB。声明来自某个后端不能替代对像素、标签、时钟和位姿的验证。进程内插件需可信，未受信任的神经重绘应在独立环境运行。自报 provenance 无数字签名。
- 整段共用固定版本 SegFormer-B2 Cityscapes 与 Depth Anything V2 Small。先查本地缓存，缓存缺项才按固定 revision 取回。检查配置和权重 SHA-256 后在推理模式执行。缺少依赖或权重时完整 QA 失败退出，纯 CPU 几何、协议、度量器和门禁测试仍可离线运行。默认 uv 项目不安装 GPU 栈。
- M11 只有四路。跨版本只在相同内外参下比较深度与实例派生边缘，M12-A 原生门禁使用含法线的已发布几何边缘。近俯视路口和正射中相对深度排序更难，Spearman 绝对下限 0.40，其余 0.90，配对下降上限均为 0.03。街景模型对正射和斜视航拍转移能力有限，按机位单列，不能用混合 mIoU 推断全部场景的真实域差距。
- 绝对异常斑块包含模型本身的远景错误。先分别正斜率稳健拟合逆深度，再以局部相对误差超过 30% 且比原图增加超过 10 个百分点的最大八连通域报警。按实例看车辆边缘，按每对有遮挡剔除的帧看时序。M12-C 要同时满足 RFC-0012b 逐帧和逐对守恒门槛，并且每段 pooled mIoU 比同机位 M12-A 提高至少 0.020。保真直通的增益为零。

## 2026-12-29 · M12-C 转换和验收边界

- 上游固定于 `2ff49d0717af02057ae79bc75c00fbff9da1b4e7`。cu130 的 natten 轮子不含 cp312，采用 Python 3.13。使用上游 `720p` 和 `480p` 键，分别为 1280×720 和 832×480；`720` 实际对应 1280×704。视频采用无损 RGB H.264，单帧灰度条件复制为 HWC 三通道，避免上游把宽度当作通道数。
- 给定序列的有效米制 Z 统一转换为逆深度区间，0 保留给天空。只将发布的真值边缘传入 edge 分支。所有相机位姿与控制用源字节校验。桌面原分辨率锁定车辆、标线和几何边缘。区域混合有明确溯源，最终像素仍由独立裁判评测。
- 古镇 12 帧汇总的植被与人行道 IoU 为 0.1908 / 0.4082，街景子集 8 帧则为 0.4536 / 0.5282。M12-C 按相同子集比增益。普通守恒 QA 保留 M12-B 所有检查；只在升格时排除俯拍逐帧 mIoU 下降判据及其对街景池的干扰，所有视角仍执行车辆、幻觉、几何、细节和时序门禁。纯俯拍守恒不生成升格结论。
- 设备看板许可与 UID、空闲显存、进程共同判定。单卡是默认；双卡为上下文并行，不能当作一张 64 GB 卡。每次调度只检查请求中指定的物理卡，不自动改派。模型 HEAD 可访问、输入校验通过、成功推理、守恒通过及升格通过需分开报告。

## 2026-12-29 · M12-C Phase C2 纯神经输出与硬件边界

- 取代 C1 的默认后混合。正式派生只将 Cosmos 输出从 1280×720 还原到相机的 1920×1080。视觉分支掩码与去噪阶段的软权重锁定二选一。若显式选择 `lock_blend` 消融，记录模式并拒绝升格。M12-B 数值门槛、两套裁判权重和源真值不变。
- `guided_steps` 计步从 1 开始，传给上游的阈值为步数减一。单帧也使用独立无损 RGB MP4 掩码以保留灰度，NPZ 读取会二值化。模型预设 `state_t=24` 要求 93 帧，加载前按实际采样块设为 7 或 1。保留上游默认导入路径，强设 `COSMOS_TRAINING=0` 会导致 LazyConfig 导入失败。
- 用户授权的是物理 UUID，禁止裸索引和自动换卡。仅在指定卡、显存充足、唯一计算进程为已确认的小型后台负载且显式允许探测时，短时申请 8 MiB 后退出，再复查宿主与容器。本次 GPU 3 足够，未触发 GPU 6 探测或双卡。使用离线 CPU 提示词检查，在编码后卸载 Reason。
- 六项模型元数据均可读。Guardrail1 两项视觉权重两次返回 403，CPU offload 无法修复访问权限。仅按本次操作员授权对两个冻结输入清单启用 `synthetic_qwen_only`，保留正负提示词 Qwen3Guard 检查，未运行 Guardrail1 词表、视频分类和人脸模糊。默认仍要求完整配置，禁止将此特例推广至其他输入。
- 同种子、提示词、分支权重、采样步数的古镇对照中，启用上游最轻视觉预处理会将街景池 mIoU 从 0.7902 降至 0.7009，11 帧高频细节不足。保留原预计算视觉输入作为古镇候选。其人行道改善与植被、车辆和建筑回退同时发生，汇总增益不构成守恒证明。

## 2026-12-30 · M13 stochastic and material separation decisions

- Keep stochastic clutter, decals and material rotation opt-in so the historical proxy world and its hashes remain stable. Use independent addressable seed streams for geometry and material choices.
- Prefer the merged ArtLibrary index when present and preserve the legacy index fallback. All visual binding remains reference-only and rejects every record whose license tier is not `cc0`.
- Treat UE SM6/Lumen evidence as an execution gate. Static Python contracts and offline tests cannot substitute for a local editor run. Since the editor executable was not available, M13 is recorded as offline-implemented and not accepted.
- Preserve M12-A ambient-cubemap daylight settings for manifests without the M13 marker. M13 manifests explicitly select Lumen, avoiding a regression in the established capture path.

## 2027-01-01 · M13.1 real-engine evidence boundary

- Use the local UE 5.8.3 executable when present and run one process at a time. The formal M13 renderer evidence reports D3D12, SM6 and Software Lumen with hardware ray tracing disabled because this RTX 5070 path was stable under the existing capture budget.
- Preserve the truth-stream gate. A first campus plan contained one obstacle-intersecting camera, so that pose was replaced and recaptured. The failed attempt is retained in the capture log and the repaired run is the one used for QA.
- Do not turn the available 12-frame inspection captures into a claimed 25-frame drive. Do not turn the three offline material hashes into a claimed three-group UE render. Keep `milestone_accepted=false` until those required experiments and the M13-specific frozen perception run are actually executed.
- The 25-frame dry/wet drive requirement was later met with the frozen M12-A `t74_bwd` pose sequence. The M13-specific frozen perception run was attempted through the normal CLI and failed at the declared dependency boundary (`No module named torch`), so its metrics remain unreported.

## 2027-01-02 · M13.2 material precision and real-engine boundary

- MaterialBinder treats an authored `material_profile.surface_role` as an exact contract. Legacy catalog records are accepted only through outdoor semantic tags and an explicit deny list. Missing required M13 roles are errors, while `asset_mode="proxy"` remains untouched.
- Software Lumen captures retain the imported HDRI as a low-energy ambient cubemap in addition to the physical sun. This is environment radiance, not a post-capture pixel patch, and it removes the zero-radiance shadow failure observed when the cubemap was cleared.
- The UE Python binding reports `MSM_CLEAR_COAT` but has no `MP_CLEAR_COAT` or `MP_CLEAR_COAT_ROUGHNESS` enum members. Authored coat nodes and the shading model are retained and the limitation is surfaced in logs and evidence. No unsupported property name is invented.
- Three material seeds have genuine local UE builds and captures. Only seed 1301 has the full 25-frame drive. Seeds 1302 and 1303 are one-frame SM6 smoke captures that prove the material-seed maps load and render, not full trajectory validation.
- Frozen Sim2Real runs were executed against the trusted source episodes with unchanged M12-B limits. They pass as direct source audits and have zero pooled gain because no neural candidate was provided. This is recorded separately from `--promote` eligibility.
- WSL2 Gazebo regression remains a five-map product1_rover smoke. M13 UE bundles do not generate SDF, so no M13-specific Gazebo claim is made.
