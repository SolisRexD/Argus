# RFC-0008：UE 5.8.3 摄影级终极润色与多帧正射镶嵌

状态：实施中（Milestone 8-A）

本 RFC 在 M7 的四路真值闭环之上，解决无头 UE5 场景背光死黑、坡屋顶法线圆鼓和单帧正射覆盖不足，并为两个 800 m 级 `palimpsest_world` 场景提供摄影级多帧正射与 RoverControl 底图出口。

## 1. 不变量

1. `asset_mode="proxy"` 仍为默认路径，M1–M7 的确定性与 191 项既有测试保持不变。
2. 目录资产必须来自 `catalog/catalog.json` 且 `license_tier == "cc0"`。UE 构建不得访问远程实验室或修改外部 ArtLibrary。
3. `build_ue_scene.py` 与 `capture_ue_episode.py` 继续只依赖 `stdlib + unreal`。真值流仍是 RGB、CustomStencil 语义、HDR RGB24 实例和深度 EXR。
4. 本机 UE5 构建与采集严格单进程串行。CPU 生成、镶嵌和测试可并行。

## 2. UE5.8 摄影级照明规格

SkyLight 使用 `MOVABLE`、`SLS_CAPTURED_SCENE`、`real_time_capture=True`，与 `SkyAtmosphere` 配合。不得同时使用实时捕获和 `SLS_SPECIFIED_CUBEMAP`。保留自然日光 DirectionalLight，方向固定使用 `Rotator(roll=0.0, pitch=-el, yaw=az)`。

新增两个不投射阴影的 MOVABLE 半球补光源。`Argus_SkyFill_Cool` 位于太阳反方位 `az + 180°`，pitch 为 `-50°`，颜色为浅天蓝 `(184,214,255)`，强度 `1.6`。`Argus_GroundBounce_Warm` 位于 `az + 90°`，pitch 为 `-25°`，颜色为暖地反 `(220,208,185)`，强度 `0.75`。补光只参与真实光照，不向 RGB/PBR 材质注入自发光。

RGB 暗部门禁定义为非天空像素中 `mean(R,G,B) < 12` 的比例。硬验收要求两个场景每帧 `crushed_black_ratio < 0.02`。

## 3. 几何与材质

双坡和四坡屋顶导出为逐面独立顶点并写入平面法线，保持 RH Z-up 厘米 OBJ 和平面 UV。共享网格成员的 UE 变换必须能逆向恢复原始 IR AABB，最大误差小于 `0.05 m`。

PBR 纹理按 `uv_scale_m` 在世界空间或等价显式 UV 图中平铺。水面使用深青绿基色、低粗糙度、高反射和细微高频法线。glTF 叶片材质启用双面渲染，植被始终使用等比缩放。

## 4. 多帧摄影正射契约

`mosaic_photographic_ortho(frames, out_dir, gsd_m=0.10, crs=...)` 接收重叠 Nadir 帧。每个帧至少包含 RGB、相机内外参和地面参考高程，允许使用深度 EXR。实现将帧投影到统一 UTM 栅格，以距光轴中心的反比权重羽化重叠区，优先保留近 Nadir 中心像素。

输出 `ortho.tif` 的 GeoTIFF 标签为 `ARGUS_ORTHO_SOURCE=ue5_photographic_mosaic`。provenance JSON 必须包含 `frame_count`、覆盖范围、GSD、CRS、输入帧和 `seam_mae_rgb`。摄影正射可直接进入 RoverControl 的 WGS84 WebP 瓦片金字塔。

## 5. Episode QA 扩展

`qa_episode()` 输出 `crushed_black_ratio`，默认记录软告警，并接受可配置上限。M8 场景调用时使用 `0.02` 硬门禁。已有深度对齐、语义/实例一致性、可见性和坏帧门禁保持不变。

## 6. M8-A 验收

- `river_valley_town_800m_ue` 输出 8 帧标准 Episode 与至少 9 帧重叠 Nadir 网格，正射覆盖不小于 `200 m × 200 m`。
- `palimpsest_campus_800m_ue` 输出 6 帧标准 Episode。
- 两个场景所有帧 `bad_frames=0`、深度对齐至少 `0.995`、语义/实例一致率至少 `0.99`、可见 glTF Mask 全部命中，且 `crushed_black_ratio < 0.02`。
- 多帧正射为 EPSG:32649 摄影镶嵌 GeoTIFF，并成功输出摄影级 RoverControl 瓦片。WGS84 往返误差小于 1 mm。
- 全量测试、指标、耗时和复核 PNG 写入 `.agent-workbench/verification/m8_ue58_photoreal.json`。
