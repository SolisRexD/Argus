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
