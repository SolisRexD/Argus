# RFC-0004：城市 PCG、ArtLibrary PBR/HDRI 与 UE5 离线/真采集契约

- 状态：M4a 实施（纯 CPU 离线）；M4b 待本机 GPU 空闲后启动
- 日期：2026-12-22
- 前置：RFC-0001～0003，M3 封板 `78b9903 + f342e06`

## 0. 阶段边界与硬件红线
- **M4a**：总索引只读接入、WorldSpec 可选 PBR/HDRI 字段、`urban_block/1.0`、标准道路出口复用、
  UE5 编辑器构建/采集包的纯 Python `compile()`、EXR 深度协议、结构单测。不得启动本机 UE5、
  不得调用本机 GPU/CUDA。远程 Blender 冒烟只能使用 lab-09 Cycles CPU。
- **M4b**：本机 UE5 编辑器真构建、Interchange/GeometryScript 最终网格落地、World Partition 预热、
  同步 SceneCapture 渲染、EXR 实际导出、摄影级正射拼接与像素级真值 QA。M4a 的 `py_compile` 通过
  **不等于** UE 编辑器运行验收通过。

## 1. ArtLibrary 全品类引用协议
- 优先读取 `<root>/_catalog/CATALOG_INDEX.json`，不存在时沿用 M3 SOURCE/CLASSIFICATION/glTF 扫描。
- 每条资产保存 `${ARTLIBRARY_ROOT}` + 相对 POSIX 路径 + size + SHA256；注册不复制源库。
- 透传 category、primary_file、dimensions_m_xyz→dimensions_m、pivot_offset_m_xyz→pivot_offset、
  support_surfaces、sockets、affordances、open_vocab、confidence、verified_by_human、license_tier、
  tile_size_m_xy。模型主文件为 glTF/GLB 时生成 mesh_rel_path。
- `asset_catalog/1.2` 五类为 `model_3d / vegetation_3d / texture_pbr / hdri / decal`。
- **许可是硬边界**：内置 dev/release Binder 只接受规范化 `license_tier == "cc0"`，GPL 隔离项即使
  类别和词表完全匹配也不得命中。域可显式放宽 confidence，但不能放宽许可。
- 实施时源总索引实际为 **448 项**（209 model + 32 vegetation + 101 PBR + 44 HDRI + 62 decal；
  363 CC0 + 85 GPL），早于任务描述的 415/52；以源索引为真值，不裁剪资产凑旧计数。

## 2. IR 与 Blender PBR/HDRI 增量
- `Material` 可选新增 `metallic=0`、`uv_scale_m=(1,1)`、`pbr_asset_id=None`；旧 base_color、
  roughness、textures 语义不变。PBR 文件缺失时保留 base_color/roughness 回退。
- `Environment` 可选新增 `hdri_asset_id=None`、`sun_azimuth_deg=140`、`sun_elevation_deg=45`；
  原 sky/ambient/lights 不变。
- Blender 原语材质按 pbr_asset_id 挂 diff/rough/normal；rough/normal 使用 Non-Color，法线走 Normal Map。
  AssetGeom 保留 glTF 原材质。HDRI 使用 ShaderNodeTexEnvironment，无 HDRI 时使用原 sky + SUN。
- `--bundle-assets` 的引用集合 = AssetGeom ∪ material.pbr_asset_id ∪ environment.hdri_asset_id；
  仅复制这些目录，禁止全库复制/扫描。

## 3. `urban_block/1.0`
```text
UrbanBlock(blocks[], parcels[], building_lots[], roof_surfaces[])
CityBlock(block_id, polygon, parcel_ids[])
UrbanParcel(parcel_id, block_id, polygon, land_use=building|green|mixed)
BuildingLot(lot_id, parcel_id, polygon, podium_node, tower_node, height_m)
RoofSurface(node_ref, socket="top_surface", polygon, z)
```
- 宏观图为 `(V,E)` 多街区网格，可配置 nx/ny、block_size 和少量节点扰动。默认 2×2 街区、3×3 路口。
- 每条边派生双向车道，路口生成无掉头连接；同时填充标准 `road_network/1.0`，含车道宽度/限速、
  路口、闭合路牙、人行道、斑马线、停止线。M1 Lanelet2、三栅格 GeoTIFF、占据栅格、四硬门禁直接复用。
- 封闭街区扣除道路宽度得到 block；扣人行道缓冲后用最小旋转矩形（OBB）方向递归切分 parcel。
- 建筑 split grammar：parcel → 内退 podium → 退台 tower → 四段女儿墙；tower 暴露局部坐标
  `top_surface` support Socket，并在 roof_surfaces 记录世界多边形和 z。
- 植被/路障通过 M3a Binder.bind_ref 与 LayoutSolver 落位，禁区为真实建筑 footprint；fallback 仅作
  无匹配回退。城市局部显式允许 low confidence，但始终 CC0；每次决策写 provenance。
- Terrain-Road Carve 在全部 road/sidewalk/curb 下压 5–10 cm；M1 G1–G4 不得削弱。

## 4. UE5 离线适配器与能力协商
- 输出 `build/<world>/ue5/{world_spec.json,ue_manifest.json,build_ue_scene.py,capture_ue_episode.py,RUN_UE5.md}`；
  可选 assets 子集。适配器本身不 import unreal，所有模板必须 py_compile。
- **坐标铁律**：manifest 中每个位置只调用 `ir.transforms.position("ue5", t)`，旋转只调用
  `rotation("ue5", q)`。即位置 `(100x,-100y,100z)` cm、四元数 `(w,-qx,+qy,-qz)`；模板禁止二次换算。
- `choose_strategy(world,caps)` 缺失 custom_stencil / instance_rgb24 / depth_exr / interchange 时显式失败。
- 语义：CustomStencil uint8，背景 0、有效 1–249、运行时未匹配 unknown=250；PP Custom HLSL 将 stencil
  映射为 ontology RGB。实例：独立 RGB24 primitive data（避免 8-bit stencil 截断），背景 0。
- RenderTarget：RGB=RGBA8+sRGB；semantic/instance=RGBA8 linear；depth=R32f linear。
- Interchange 导入引用资产；ArtLibrary 文件名中的 `normal_gl/nor_gl` 标记绿通道翻转，
  `normal_dx/nor_dx` 不翻转；glTF 无显式标记按 OpenGL +Y 处理。
- M4b 仍须完成半透明 CustomDepth/Allow Custom Depth Writes、双线性/sRGB 分流、World Partition/HLOD
  预热、玩家隐藏、异步 tick 采集等编辑器实证，不在 M4a 虚构通过。

## 5. EXR 与 Episode / 摄影级正射
- `depth.format` 支持 `npy_float32` 与 `exr_float32`；两者都必须声明
  `semantics=z_buffer_meters|range_meters`、`invalid=nan`、`sky=nan`，深度单位始终米。
- 零重依赖读取器支持 scanline NONE/ZIPS/ZIP、R/Y 通道，返回左上原点 float32；不支持的压缩显式报错。
  Episode 完整性、NaN/Inf、深度-语义一致率、范围和 Oracle 可见性复核复用同一 QA。
- `argus.datasets.orthophoto.publish_photographic_ortho(rgb, transform, crs, dataset_dir, provenance)`
  是 M4b 拼接结果的发布边界：只接受已地理配准的 H×W×3 uint8 镶嵌图，写 `ortho.tif` 与
  `ortho_provenance.json`。semantic_ortho/dsm 继续严格共用 M1 仿射变换与 CRS。

## 6. M4a 验收门禁
1. M1–M3 行为测试零回归；新增全品类/CC0 隔离、跨层 OVON、urban 四门禁与导出、UE 坐标/策略/
   模板、EXR、HDRI/PBR 结构测试全绿。
2. 实际 ArtLibrary 导入数等于源 CATALOG_INDEX，validate 0 问题。
3. `worlds/urban_demo` generate→validate→preview→export→qa 全 PASS；UE5/Blender 编译包可复核。
4. 可选远程 lab-09 Cycles CPU 两帧真实冒烟；不占本机 GPU。
5. M4b 另需真 UE 场景、像素对齐 Mask/RGB、EXR 深度、ontology 一一对应、摄影级正射与 QA 报告。
