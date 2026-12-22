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


## 2026-12-22 ? M4a ???????
1. ArtLibrary ????? 448 ??209 model/32 vegetation/101 PBR/44 HDRI/62 decal?85 GPL??
   ? CATALOG_INDEX ??????????? 415 ?????????????? SHA256?validate 0?
2. ?? Binder ? CC0 ??? license_tier ????? "CC0 1.0" vs "CC0 1.0 Universal"
   ???????????GPL ??????????????????????? confidence=low?
3. ??????? XYZ ??????????????????????????????????
4. UE5 ??????? RGB24???? 8-bit CustomStencil?????/??????????
   ir.transforms?M4a py_compile ??? M4b ????????
5. Blender PBR RNA ? Roughness/Metallic ??? `.default_value`?lab-09 Cycles CPU ?????????
   ?? Episode?bad_frames=0?depth/semantic=1.0?????? 2/2????? Mask 5/5?
6. ???????? living ??????????QA ?????????????????????
   Episode ???? scope ??? + ?????????? frustum ??????????????
7. M4a ??????? UE5/Blender?????? GPU/CUDA??? Blender ?? Cycles CPU?


## 2026-12-22 ? M4a.1 ??
1. `.gitignore` ????????????`/worlds/`?`/datasets/`?`/build/`??????
   `src/argus/datasets/` ???????? clone ?????????? exporters ?????
2. UE Python Actor ???? `get_editor_subsystem(EditorActorSubsystem)`???/??????
   Actor.tags????????? editor property??????? MD_POST_PROCESS?semantic capture
   ???????? M_ArgusSemantic??????????
3. ArtLibrary Wave 2 ??? 474 ??389 CC0/85 GPL??validate 0?
4. ????? probe binding ?????????????? footprint ????????Wave 2
   ???????????/????????????????? slot_id=probe?
