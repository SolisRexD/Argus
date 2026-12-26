# RFC-0007：M6 大尺度场景 ArtLibrary CC0 升格与 UE 5.8.3 摄影级真值闭环

状态：实施中（Milestone 7）

本 RFC 将 M6 的 `palimpsest_world` 扩展为可选的摄影级资产模式，并把 800 m 级场景接入本机 Unreal Engine 5.8.3 真构建、四路真值采集和摄影级正射发布。默认 `asset_mode="proxy"` 保持不变。`asset_mode="catalog"` 是显式增量模式，只允许使用 `catalog/catalog.json` 中 `license_tier == "cc0"` 的真实资产。

## 1. 不变量

1. 既有 M1–M6 生成器、默认参数、世界哈希和 183 项测试保持不变。
2. 资产绑定通过 `Binder` 完成，GPL 资产在 `dev` 与 `release` 模式均硬隔离。不存在的 `asset_id` 必须显式报错。
3. 过程 OBJ 保持 M4b 契约，使用 RH Z-up 厘米、平面 `vt` UV。UE 5.8 Interchange 导入时负责转换到 LH。
4. UE5 运行脚本只依赖 `stdlib + unreal`。材质、光源、实例流、语义流、深度流和着色器同步屏障沿用 M4b 已实证实现。
5. 本机 RTX 5070 上 UE 编辑器构建与采集只允许单进程串行执行。纯 CPU 生成、编译包准备和单测可以并行。

## 2. `ue_manifest/1.2` 增量字段

`ue_manifest.json` 保持顶层 `schema_version: "ue_manifest/1.1"` 的读取兼容性。M7 场景写出 `schema_version: "ue_manifest/1.2"`，新增字段如下。

```json
{
  "schema_version": "ue_manifest/1.2",
  "mesh_dedup": {
    "algorithm": "sha256-normalized-obj",
    "meshes": {
      "mesh_key": {
        "path": "meshes/mesh_0001.obj",
        "sha256": "...",
        "source_node_ids": ["..."],
        "vertex_count": 0,
        "face_count": 0
      }
    },
    "node_to_mesh_key": {"node_id": "mesh_key"}
  },
  "infra_batches": [
    {
      "batch_id": "infra_road_asphalt",
      "semantic_class": "road",
      "material": "road_asphalt",
      "mesh_path": "meshes/infra_road_asphalt.obj",
      "instance_ids": ["node_id_1", "node_id_2"],
      "source_node_ids": ["node_id_1", "node_id_2"]
    }
  ],
  "water_material": {
    "base_color": [0.05, 0.32, 0.38],
    "roughness": 0.08,
    "specular": 0.85,
    "metallic": 0.0,
    "uv_scale_m": 8.0
  }
}
```

`mesh_dedup` 只复用几何内容，不合并实例真值。每个原始节点仍保留自己的 `instance_id`、语义类别和 stencil。`infra_batches` 只允许静态背景设施，默认包括 `road`、`curb_border`、`sidewalk`、`crosswalk`、`road_marking` 和 `water`。建筑、桥梁、栏杆、车辆及 ArtLibrary `AssetGeom` 不进入合批。`water_material` 只描述水面材质参数，不改变 IR 的水体几何。

## 3. 资产与材质约定

目录绑定使用真实 CC0 Poly Haven 资产。植被、岩石、路灯、路障、消防栓和户外家具通过 `AssetGeom` 进入场景，并保留包围盒 `AssetRef.fallback`，以便 Preview、BVH 和非 UE 适配器继续工作。汽车继续使用带 PBR 车漆和深色车窗的程序化多部件车体，因为当前目录没有 CC0 汽车模型。

道路、铺装、墙体和坡地材质使用真实 CC0 `texture_pbr`，环境使用真实 CC0 `hdri_asset_id`。`--bundle-assets` 只复制 manifest 实际引用的资产目录。

## 4. 真值采集协议

每帧同步输出 RGB、CustomStencil 语义、线性 HDR RGB24 实例 EXR 和 `SCS_SCENE_DEPTH` 深度 EXR。实例材质继续使用 `M_ArgusInstance` 的 `MSM_UNLIT + MP_EMISSIVE_COLOR + CustomPrimitiveData[0..2]`，语义材质继续使用 `M_ArgusSemantic`、`always_persist_rendering_state=True` 与 `weighted_blendables`。光源使用 `MOVABLE` SkyLight 和 DirectionalLight，方向构造固定为 `unreal.Rotator(roll=0.0, pitch=-el, yaw=az)`。

标杆场景输出 8 帧，包含 4 帧地面/桥头街景、2 帧倾斜航拍和 2 帧高空 Nadir。离线 `finalize.py` 负责生成标准 FlowEpisode 与 2×4 RGB/语义/实例/深度巡检拼图。

## 5. M7 验收门槛

- `asset_mode="catalog"` 真实 CC0 `AssetGeom` 至少 500 个，GPL 泄漏为 0。
- 既有 183 项测试零回归，代理模式世界哈希不变。
- 标杆场景 `meshes/*.obj` 不超过 80 个，UE5 Actor 生成率 100%。
- 8 帧 Episode QA 全部通过，`bad_frames == 0`，深度对齐与语义/实例一致性达到项目硬门槛。
- 摄影级正射为合法 `EPSG:32649` GeoTIFF，并带 `ARGUS_ORTHO_SOURCE=ue5_photographic` 与 provenance JSON。
- 所有指标、耗时、资产导入数、逐帧真值指标和截图路径写入 `.agent-workbench/verification/m7_ue58_palimpsest.json`。
