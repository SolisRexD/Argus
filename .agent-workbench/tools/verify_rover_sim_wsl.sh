#!/usr/bin/env bash
set -eo pipefail
source /opt/ros/jazzy/setup.bash
set -u

if [ "$#" -gt 0 ]; then
  MAPS=("$@")
else
  MAPS=("rover_campus_grid" "rover_narrow_roundabout" "rover_terrain_traversability" "organic_campus_hills" "organic_mountain_pass")
fi
ROVER_MODELS="${ROVER_MODELS:-/mnt/c/Users/16585/.gemini/antigravity/brain/c2c568cb-cae5-403a-8ac4-dce641fa11a2/scratch/sim_m2}"
test -s "$ROVER_MODELS/product1_rover/model.sdf"
echo "Gazebo $(gz sim --versions) / $(dpkg-query -W ros-jazzy-lanelet2)"

echo "=== 1. WSL2 Lanelet2 RoutingGraph Verification ==="
python3 - "${MAPS[@]}" << 'PY'
import json, pathlib, sys, yaml
import lanelet2

for name in sys.argv[1:]:
    ds = pathlib.Path(f"/mnt/e/Argus/datasets/{name}")
    orig = yaml.safe_load((ds / "map_projector_info.yaml").read_text())["map_origin"]
    proj = lanelet2.projection.UtmProjector(
        lanelet2.io.Origin(orig["latitude"], orig["longitude"], orig.get("altitude", 0.0))
    )
    lmap = lanelet2.io.load(str(ds / "lanelet2_map.osm"), proj)
    rules = lanelet2.traffic_rules.create(
        lanelet2.traffic_rules.Locations.Germany,
        lanelet2.traffic_rules.Participants.Vehicle,
    )
    graph = lanelet2.routing.RoutingGraph(lmap, rules)
    lanes = [l for l in lmap.laneletLayer if rules.canPass(l)]
    fedges = sum(len(graph.following(l, False)) for l in lanes)
    anc = json.loads((ds / "sim_scenario_anchors.json").read_text())
    ok = 0
    for rt in anc["patrol_routes"]:
        s_l = lmap.laneletLayer[rt["start_lanelet_id"]]
        g_l = lmap.laneletLayer[rt["goal_lanelet_id"]]
        if graph.getRoute(s_l, g_l) is not None:
            ok += 1
    nr = len(anc["patrol_routes"])
    print(f"LANELET2_OK {name:30s} lanes={len(lanes):3d} following_edges={fedges:3d} areas={len(lmap.areaLayer):2d} patrol_routed={ok}/{nr}")
    assert len(lanes) > 0 and fedges > 0, f"no routing edges on {name}"
    assert ok == nr and nr > 0, f"incomplete patrol connectivity on {name}: {ok}/{nr}"
PY

echo "=== 2. WSL2 Gazebo Harmonic 8.15 DART Physics Smoke (1:1 product1_rover) ==="
for name in "${MAPS[@]}"; do
  GZ_DIR="/mnt/e/Argus/build/${name}/gazebo"
  SDF="${GZ_DIR}/${name}_product1_kinematic.sdf"
  LOG="/tmp/gz_${name}.log"
  grep -q 'model://product1_rover<' "$SDF"
  grep -q 'type="dart"' "$SDF"
  t0=$(date +%s)
  timeout 90 env GZ_SIM_RESOURCE_PATH="${GZ_DIR}:${ROVER_MODELS}" gz sim -v 3 -s -r --iterations 200 "${SDF}" > "${LOG}" 2>&1 || { tail -n 25 "$LOG"; exit 1; }
  t1=$(date +%s)
  ERRS=$(grep -iE '(\[Err(or)?\]|Unable to find|Error parsing|Abort|Segmentation)' "${LOG}" | grep -vE 'libEGL|ALSA|pulse' || true)
  if [ -n "${ERRS}" ]; then
    echo "GZ_FAIL ${name}:"
    echo "${ERRS}" | head -n 15
    exit 1
  fi
  echo "GZ_PASS ${name} (0 errors, 200 DART steps with 1:1 product1_rover in $((t1 - t0))s)"
done
