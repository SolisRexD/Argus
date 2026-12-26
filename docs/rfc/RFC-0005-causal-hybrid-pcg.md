# RFC-0005 Causal Hybrid PCG

状态：Milestone 5 已实施。本文定义五层因果程序化生成管线，兼容现有
`WorldSpec`、`road_network/1.0`、`MeshGeom`、`TopographyField`、四项道路硬门禁与
`rover_sim` 出口。

## 1. 设计目标

M5 将宏观地貌水文、场地功能分区、规整与有机混合路网、场地硬化与沿街建筑文法、
语义微叙事集群串成单一确定性管线。每层只消费上一层的结构化结果，核心实现位于
`src/argus/pcg/`，不导入仿真引擎模块。

所有坐标使用 Argus IR 的右手 ENU、Z-up、米制。多边形使用 XY 平面，角度以弧度存储。
Node 的前向轴约定仍为 +X，路网边的 `control_points` 按行驶方向排列。

## 2. 五层契约

### L0 地貌与水文

输入为 `TopographyField` 与确定性 seed。采样坡度、汇水势和高程，输出地形附件与
`SiteProfile` 所约束的网格。低洼连续区域提供湖盆候选，平坦连通区域提供核心区候选。
L0 不生成道路、建筑或资产。

### L1 场地选址与分区

`site_planner.py` 输出 `SitePlan`。计划包含四类 `ZoneType`，主轴原点与方向、入口锚点、
湖盆多边形以及每个分区的面积、平均坡度和高程统计。分区顺序与面积由地形统计和
`SiteProfile` 决定，不绑定具体地理坐标。

### L2 混合骨架路网

`hybrid_road.py` 消费 `SitePlan`，在 `core_ordered` 使用主轴和街区网格，在缓坡和山脊
使用地形顺势的有机边。边界端口通过无交叉平面连接。输出 `HybridGraph` 与
`DistrictParcel`，并继续投影成标准 `RoadNetwork`，因此 M1 Lanelet2、GeoTIFF、occupancy、
四项硬门禁与 M4/M4.1 适配器仍复用现有出口。

道路语义为 `boulevard`、`core_street`、`arterial`、`terraced_lane`、`narrow_alley`。
坑洞和搓板路只能由后两类道路承载。减速带只允许出现在核心入口、广场前或斑马线前。

### L3 场地硬化与沿街院落文法

`site_grammar.py` 先生成 plaza、parking、院落铺装、滨水步道和水体，再生成建筑。
建筑朝向由 `DistrictParcel.fronting_yaw` 决定，使用退线和深埋基础适应坡地，避免悬空。
四套文法为 `plaza_landmark`、`courtyard_quad`、`terraced_cluster`、`park_woodland`。
输出 Node、硬化面、建筑 socket 和 `VignetteAnchor`。

### L4 语义微叙事

`vignettes.py` 使用 proxy 或 CC0 catalog 模式。核心道路按规范间距布置路灯、长椅和
行道树。次路可放置 roadwork 集群，parking anchor 生成 60–80% 占位率且带轻微偏航，
坡地和湖畔生成乔木、中层树、灌木与散石的生态组合。每个集群都必须经过道路净空检查。

## 3. 共享数据模型

`pcg/causal_types.py` 定义 `SiteProfile`、`ZoneType`、`SitePlan`、`DistrictParcel`、
`HybridGraph` 与 `VignetteAnchor`。模型禁止额外字段，节点和边引用在模型级校验，所有
多边形和范围字段带最小长度或数值不变量。

## 4. 生成器与出口

`generators/causal_world.py` 注册 `GENERATORS["causal_world"]`，提供三份配置
`causal_campus_800m`、`causal_hilltown_700m`、`causal_proving_ground_600m`。
生成器继续使用 `spline_road.py` 的 3D 扫掠、cut-and-fill DTM、MeshGeom 和保挖降采样。
输出标准 `road_network/1.0`，并在 `extensions` 中保存因果计划、混合图和分区统计。

Gazebo `rover_sim` 继续作为 M5 的真引擎出口。WSL2 Ubuntu-24.04 负责 Lanelet2 C++/
RoutingGraph 加载与 Gazebo Harmonic 8.15 DART 200 步冒烟。远程 lab-09 不参与 M5 验证。

## 5. 验收指标

- 三个预设全部 `validate` 无 error，`run_qa` PASS，IR/preview/Gazebo 网格边界刺穿率为 0。
- WSL2 Lanelet2 三图巡逻连通 `4/4`，Gazebo 200 步无错误，RoverControl WGS84 往返误差小于
  0.001 m。
- 核心建筑与主临街道路夹角偏差中位数小于 5°。
- 每图存在 plaza 与 parking，核心建筑落在硬化面或院落内。
- pothole/washboard 只出现在次路或窄巷，boulevard 数量为 0。
- 三个预设在分区占比、规整街网占比和建筑密度上可量化区分。
- 既有测试全部保持通过，新增测试覆盖确定性、几何、净空、出口和秩序指标。

## 6. 实现与复现约定

- 配置 `profile.extent_m` 是完整边长，`center_xy` 是场地中心。地貌特征的 `offset` 与 `radii` 以边长为单位，振幅为米。各层使用 SeedTree 分支，替换资产不会推进路网随机流。
- L1 在格心采样，以 D8 最陡下降累积汇水面积，结合局部相对高差、坡度和低程选择连片湖盆，再按邻域平坦度生长核心，余下坡面分为缓坡和山脊。面积比例为目标，实际分区由四邻域可达性和格网取整决定。湖盆是用地，不是水动力模拟。
- L2 主轴朝向湖盆，平坝面积决定街格数量。外环沿法向采样偏移，用动态规划最小化填挖、坡度、穿越湖盆的代价和相邻偏移变化。端口保留直线切向。控制线与重采样曲线分别做平面性检查。若场地无法满足硬尺寸则报错。先提取封闭面，再裁到功能区，临街边取自原路段，不取分区切线。
- L3 先扣除实际扫掠后的道路、人行道和路口净空。可用地块内沿街拟合支承面，按高程极值下埋基础，优先选择临主轴地块放地标。L4 用空间桶和完整包络检查，施工组整体提交，停车/长椅使用支承面标高，林地使用填挖后的地形。catalog 模式仅允许有有效尺寸的 CC0 glTF/GLB，未命中保留代理。
- `WorldSpec.extensions` 新增 `site_plan`、`hybrid_graph`、`perimeter_parcels` 和 `vignette_anchors`。道路出口仍读 `road_network`。建筑通过 `semantic.attributes.parcel_id/support_id` 关联地块与铺装。微地形的物理真值在 OBJ 顶面，附带无碰撞语义锚点，入口减速带的锚点标签沿用 `speed_bump`。
- 规整占比按主轴和核心街道的样条长度除以全网单线长度计算。建筑密度按主实体数除以完整场地 km²，退台与女儿墙不重复计数。方向偏差由世界旋转与来源街段直接计算，按 180° 周期折叠。三套地形均以车道原始点加每 0.5 m 重采样，取双线性与实际三角插值的较高值比较路面标高。

```powershell
$m = 'causal_campus_800m' # 另两套：causal_hilltown_700m / causal_proving_ground_600m
uv run argus generate causal_world --config configs/generators/$m.yaml --seed 42 --out worlds/$m
uv run argus validate worlds/$m
uv run argus export worlds/$m --out datasets/$m --formats lanelet2,geotiff,occupancy,rover_display,rover_anchors --gsd 0.3
uv run argus qa worlds/$m datasets/$m
uv run argus compile worlds/$m --engine gazebo --profile rover_sim --out build/$m
uv run argus compile worlds/$m --engine ue5 --out build/$m
uv run argus preview worlds/$m --build-only
wsl -d Ubuntu-24.04 -- bash .agent-workbench/tools/verify_rover_sim_wsl.sh $m
```

可通过 WSL 环境变量 `ROVER_MODELS` 指定本机模型根目录。仿真只运行无 GUI 的 kinematic 世界，验证 DART 和真实车辆插件加载与步进，不声称完成自动巡航。UE5 仅编译离线包。
