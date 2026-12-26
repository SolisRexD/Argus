# RFC-0006 · 河谷与聚落叠层 PCG

依据 [地理地貌与聚落手册](../research/GEOGRAPHY_AND_URBAN_PCG_MANUAL.md) R1–R6。主张：水系先于坡面，通道先于核心，街道先于地籍，建筑与生态竞争同一块土地。随机流只决定可行解内的选择。禁止均匀泡沫、居中四辐外环、整块巨盒、光秃平坡与孤立水片/随机灾害。

## 契约（引擎无关）

所有模块接受同一 cfg 字典和整数 seed（各自派生随机流），不根据 world_id 分支。主题 theme=town/village/campus；开发基准 seed=42，extent_m=800/750/800，river_width_m=18/8/16，relief_m=36/55/32，lake=false/false/true，tributaries=1。范围为以原点为中心的正方形，米制 ENU，弧度，row 0 为南。接口位于 pcg/causal_types.py，旧图模型不增加序列化字段。

1. hydrology.build_hydrology(cfg, seed) → HydrologyField。主河沿 +X 贯通（Y 可偏移、转折）；支流从高处汇入，xyz 含水位，宽度为全宽。主河波长 10–14W、曲折度 1.15–1.45，漫滩 3–6W、阶地抬高 1.2–2.8 m，汇水与脊状山体耦合；湖必须与河相接。hydrology.add_water(scene, field) 追加真实连续水面 MeshGeom，语义 prop，tag water，无碰撞。field.grid 提供同轴原始 elevation/slope/water_dist（岸外米、水内0）/moisture/catchment；另有水体几何 field.water（Shapely），供禁建。水面优先于路基，桥下保留河床。
2. tensor_road.build_tensor_graph(field, cfg, seed) → TensorGraph。低缓隘口 → 各向异性 A* 干道、渡口与双岸滨水路 → 偏心核心 → 局部格网、岸线、等高线张量的 RK4 主次积分 → 打断、吸附、剪枝、封闭面。每个 TensorEdge 直接供 sweep_network；过河边 is_bridge 且 bridges 有对应记录（同一边可有多跨）。坡损只在 street/narrow_lane，每边至多一处，坑中心在 -0.52 倍半路宽。平面网络须在实际样条上成立。
3. 生成器调用 road_assembly.sweep_network(graph.nodes, graph.edges, field, cfg, bounds=field.grid.bounds, refine_relief=True, bridges=graph.bridges)。桥上 0.95 m 栏、桥下净空≥1.5 m、河床不抬不挖。其后 add_water；保留场景中的真实 edge_geoms、terrain_z 和 attachments。
4. parcel_architecture.build_architecture(scene, field, graph, cfg, seed) → list[LotParcel]。直接向 scene 添加节点/屋顶 OBJ；graph.blocks 为道路中心线闭合环。取真实沿街切向、道路红线与退线，递归切分，剔除道路/河湖与陡坡。每栋独立建筑一个 lot（主墙 building_id，tag building_body，+X 平行街道；附属体不重复计数）；立面及屋顶材质以颜色区分。独立硬化广场 tag plaza。高度为不含埋深的实际高度，街宽为双向车行道+两侧路缘及人行道+两侧退线。
5. ecology_streetscape.populate_ecology(scene, field, graph, lots, cfg, seed) → None。读取已经占用的几何，避让水面、路口、道路、建筑；先设施、成组泊车和施工，再按四维生态位团簇与自疏。每株仅一个节点 tag vegetation 与 riparian/broadleaf/conifer 之一（可用 MeshGeom，semantic.attributes["xy"] 为根部 ENU xy）；不含岩石。车辆 tag parked，attributes["size_class"]，材质表示车漆。施工 tag roadwork。C/D 统一用 scene.extra_materials（dict[str,Material]，生成器初始化，finish 后合并）；用 scene.add_box/add_mesh_node/add_cyl 保证实例号唯一。
6. 生成器 palimpsest_world 组装标准 road_network，新增 extensions["palimpsest"]={theme,hydrology,graph,lots}；hydrology=field.publish(scene.attachments)，graph=graph.publish()，lots 为 JSON 模型列表。原始生物群落栅格独立存 NPY，不与最终填挖 DTM 混淆。Preview 同一采样步长翻行传 moisture。预览、正射、Gazebo 和 UE5 消费同一份 IR；旧生成器和门禁不变。

## 验收口径

- 独立 QA 回读 IR 与附件，不信任生成器计数。水系贯通、滨水非桥路距岸 ≤25 m、桥面实际净空、地形高差 ≥20/35/18 m。核心偏移随种子变化；非直线按弧长加权（样条偏离端点弦 ≥0.5 m），比例 ≥60/85/40%。单连通、无死端、无交叉、边长 ≥38 m，夹角 ≥42°。
- 镇/校园每有楼街区平均 ≥3 栋；临街偏差中位 <4°，高度标准差 >1.5 m，坡屋顶与退台平顶并存。H/W 中位镇 [0.625,1]、村 [0.25,0.5]、校园 [1/2.2,1/1.2]。植被 ≥450、生态位组间距离/高程/坡度分化与泊车尺寸/漆色多样。次路 ≥6 坑深 0.08–0.12 m、≥2 搓板峰峰值 ≥0.05 m，加密步长 ≤0.14 m；主干零破损。
- seed 42 三图 generate → validate → export（lanelet2,geotiff,occupancy,rover_display,rover_anchors，0.3 m）→ qa → compile（rover_sim、UE5 离线）→ preview。沿每车道左中右独立回读 IR、Preview、Gazebo OBJ 检查双线性和三角面，零刺穿。RoverControl 回差 <1 mm。本机 Ubuntu-24.04 Lanelet2 路由 4/4，Gazebo 8.15 product1_rover DART 200 步零错误，证据入 verification/m6_palimpsest_pcg.json。
