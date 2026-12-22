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


## M4a?2026-12-22?
- `assets.import_artlibrary`??? `_catalog/CATALOG_INDEX.json` ? `asset_catalog/1.2` ???????
  ? SOURCE/CLASSIFICATION ?????Binder ? dev/release ? license_tier=cc0 ???????
- `generators/urban.py`????? ? ?? road_network + urban_block/1.0?OBB parcel ???
  podium/tower/parapet/top_surface ?????M3a Binder + LayoutSolver ???????M1 carve/??/QA ???
- `adapters/ue5/`?`strategy.choose_strategy` ?? CustomStencil ???RGB24 ???R32f EXR ???
  Interchange ???????`UE5Adapter.compile/compile_capture` ????????????? ir.transforms?
- `datasets/exr.py`?? Python scanline NONE/ZIPS/ZIP R/Y float32 ???Episode NPY/EXR ????
- `datasets/orthophoto.py`?M4b ??? RGB ??? GeoTIFF+provenance ?????
- Blender ???? PBR diff/rough/normal ? HDRI?bundle ???? AssetGeom?PBR?HDRI?
- `qa/indoor.py`??????????????????????????`qa/episode.py` ?
  ?? Mask scope ????????????????????????????
- ?????`worlds/urban_demo`?`datasets/urban_demo`?`build/urban_demo/{ue5,blender,blender_capture}`?
  RFC-0004????? `verification/m4a_offline.json`?
