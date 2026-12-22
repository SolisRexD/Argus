# RFC-0003：WorldSpec 1.1（3D-DOM / TF / Socket / Environment）与室内 / OVON 契约

- 状态：M3a 实施中（通用内核，零室内耦合）；M3b 契约待 M3a 验收后启动
- 日期：2026-12-22
- 前置：RFC-0001（M1）、RFC-0002（M2/M2.1 封板 7e22a3d）

## 0. 两阶段解耦原则
- **M3a 只升级通用内核**：IR 1.1、TF 树、3D-DOM 查询、全量资产索引、等比 Binder、
  通用 Prefab/LayoutSolver、BVH 近平面裁剪、AssetGeom 跨预览/适配器。不写任何室内名词逻辑。
- **M3b 才引入领域**：indoor_layout/1.0、MultiFloorGridNavMesh（2.5D + 脏区刷新）、
  OVONEpisodeSpec、真 glTF 渲染闭环。领域代码只消费 M3a 内核接口。

## 1. WorldSpec 1.1 增量（向后兼容红线）
- 全部新增字段**可选带默认**；`schema_version` 接受 "worldspec/1.0" | "worldspec/1.1"（新产出 1.1）。
  旧世界包加载零回归；content_hash 含 schema_version，旧包历史哈希不受新字段影响。
- `Socket(name, t, r_quat, kind=attach|support|grasp|portal, polygon=None)`：节点局部系附着点；
  support 带 polygon 描述支撑面（LayoutSolver 消费）。
- `Light(id, kind=directional|point|area, t, r_quat, color, energy, size=None)`；
  `Environment(sky, ambient, lights=[])`；`WorldSpec.environment` 可选。
- `Semantic.open_vocab: list[str]`、`Semantic.attributes: dict`（OVON 开放词表真值）。
- `Node.tags / sockets / affordances`（可选）。
- `AssetRef.mesh_rel_path / dimensions_m / pivot_offset / front_axis="+X"`。
- 本体词表扩充（纯词汇，非逻辑）：furniture/table/chair/lamp/sofa/bed/cabinet/shelf/rug/
  appliance/door/window/wall/floor/ceiling（stencil 27–41，颜色唯一）。

## 2. TF 树（`ir/tf.py`，借鉴 ROS tf2）
- 帧集合：所有 Node id、`"<node_id>/<socket_name>"`、Sensor 挂载系 `"<sensor_id>"`
  与光学系 `"<sensor_id>_optical"`（z 前 / x 右 / y 下）。
- `TFTree(world).lookup_transform(target, source) -> (t, q)`：source 系坐标 → target 系；
  `transform_points(target, source, pts)`。帧变换含父链复合；scale 不参与 TF（文档约定刚体帧）。
- 门禁单测：root→floor→room→table→mug 非平凡旋转任意互查往返误差 < 1e-9 m。

## 3. 3D-DOM 查询（`ir/query.py`，零重依赖）
- `select(world, expr=None, *, cls, open_vocab, tag, parent, ancestor, has_socket)`。
- 路径选择器：`"room[tag=living] > [class=furniture] > [open_vocab~=lamp]"`；
  `>` 直接子级、空格后代；属性 `class=`、`tag=`、`open_vocab~=`（包含）、`socket=`。
- 正/负例单测锁死语义。

## 4. 资产索引与 Binder
- `import_artlibrary` 全量引用注册（不复制）：SOURCE + CLASSIFICATION + 纯 Python 解析主
  .gltf POSITION accessor min/max → `dimensions_m`（glTF Y-up → Argus Z-up = (dx, dz, dy)）、
  `mesh_rel_path`；concept_id/publisher_category/asset_id 确定性映射 semantic_class/open_vocab/tags；
  confidence/verified_by_human 透传。`catalog validate` 0 问题。
- Binder：先 size_range_m 过滤/打分，再**等比 uniform scale**（禁 XYZ 独立拉伸）；
  返回真实 AssetRef（含 fallback 包围盒）+ provenance（命中级别/Proxy/scale）。

## 5. 通用中观 PCG（`pcg/prefab.py` / `pcg/layout.py`）
- Prefab：声明式节点组 + SubSlot（挂父局部坐标或命名 Socket）；实例化为真实 parent 层级树，
  父平移/旋转全组相对位姿不变（单测锁死）。
- LayoutSolver：SupportSurface(polygon, z, forbidden) + 约束 Edge/AgainstEdge（沿边 1D 解析提议、
  法向朝内、避禁区）、Facing、OnSupport(socket)、KeepClear；解析提议 + 分层落位 + 有限步回溯；
  真实 footprint 两两零穿模；确定性复现单测。不硬编码室内名词。

## 6. BVH / AssetGeom 跨栈
- `pixel_fraction`：AABB 12 边对相机近平面 x=0.05 裁剪后投影（修复跨平面大物体误判 0）。
- AnalyticBackend / preview / blender / mujoco / isaac 全支持 AssetGeom：
  无本地网格时回退 AssetRef.fallback；有 .gltf/.glb 时 Blender 真导入并递归设
  pass_index=instance_id、底面中心归一化；尊重 node.transform.s 与父链。
- `compile / compile_capture --bundle-assets`：仅打包当前世界引用资产目录到 build/.../assets/。
- Environment.lights 驱动 Blender 光源（无则默认 SUN）。

## 7. M3b 契约（预告，M3a 不实现）
- `indoor_layout/1.0`：storeys/rooms/walls_openings/furniture/placements；单双层户型生成器
  消费 Prefab + LayoutSolver + Binder；门洞禁区进 KeepClear。
- `MultiFloorGridNavMesh`：floor_id 层 + portal（楼梯/门）连接；局部脏区刷新（家具移动只重算受影响格）；
  实现 NavMeshOracle 2.5D 签名。
- `OVONEpisodeSpec`：open_vocab 目标 + 可见性/测地距离约束 → Episode（复用 M2 协议与 QA 交叉复核）。
- 闭环：lab-09 Blender 真 glTF 多帧渲染 + Isaac USD pxr 校验（复用 M2 工具链）。
- 验收门禁：78+ 旧测试零回归；TF/DOM/Prefab/Layout/BVH/AssetGeom 新单测全绿；
  全量索引 validate 0 问题；M3b 另加户型连通/净空/ OVON 可达门禁。
