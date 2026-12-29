# RFC 0012-A · Daylight, four elevations and multimodal video

## Scope

The opt-in `m12a: true` catalog profile includes M10 and M11. It adds
`world.extensions.m12a` and a matching `ue_manifest.json` object named
`m12a`. Legacy worlds retain their previous serialization. CG generation
and capture run locally. Learned rendering is outside this milestone.

## Geometry and appearance

Use actual wall spans and a 4 m neighbour test to place recessed secondary
openings. Keep solid party walls, wrap the plinth and include courtyard
elevations. The M11 building owns each visible detail and its ID. Keep
boundaries out of circulation spaces. Fit approach stop bars to asphalt.
Use the same opaque `window_glass` finish for glazing and the vehicle slot.
Its linear RGB is (0.012, 0.016, 0.021), roughness 0.06 and specular 0.8.

Use a single shadow-casting sun at 30 degrees, a movable SkyLight, atmospheric
scattering, fog, contact shadows and occlusion. Lock exposure for every
sequence. Measure support in the actual off-screen RHI and report the active
features. Keep lighting, surface detail and tone mapping out of label passes.

## FlowEpisode

All five streams share frame indices, intrinsics and poses. The editor writes
`raw_files.normal` as an unfiltered float EXR from SCS_NORMAL. Record the
measured raw encoding in `episode_meta.normal`. Finalize writes signed unit
world normals in IR axes (RGB float32 EXR, +X east, +Y north, +Z up).
Zero is reserved for sky. Validate raw normals independently before any
normalization. Derive an 8-bit binary edge PNG from depth discontinuities,
normal angles and instance changes. Persist the contract in canonical
`meta.json` and standalone `episode_meta.json`.

`TrajectoryVideoSpec` uses kind `trajectory_video` and a fixed frame period.
The drive benchmark samples 25 ordered poses on a legal driving lane. Store
timestamps, lane and rate with the sequence. Ordinary still episodes have no
continuity constraint. Integrity and channel alignment apply to both.

## Reproducing a drive

Use a generated M12-A catalog world. Sampling returns one complete take
or an error. The sampler checks the directed lane speed, camera direction,
clearance between samples and the continuity of the full trajectory.

```powershell
$w = 'river_valley_town_800m_m12a'
uv run argus sample worlds/$w --kind trajectory_video --n 25 --out build/drive.json
uv run argus capture-kit worlds/$w build/drive.json --out build/drive --engine ue5 --bundle-assets
```

Run the generated `build_ue_scene.py` followed by `capture_ue_episode.py`
in the same UE project, one editor process at a time. An existing map
from the same build can serve multiple kits. Keep the map, world hash
and camera plan together. After capture, finalize outside the editor and
check the published episode against the world and task exports.

```powershell
uv run python -c "from argus.adapters.ue5.finalize import finalize_ue5_episode; finalize_ue5_episode('build/drive/ue5/episode','datasets/drive_episode')"
uv run argus qa worlds/$w datasets/$w --episode datasets/drive_episode
```

The three EXR channels R, G, B encode X, Y, Z in ENU order. UE's signed
GBuffer clear vector is (-0.57735026, -0.57735026, -0.57735026). Decode
it independently of depth and labels. The exported zero vector is
unambiguous. For each horizontal and vertical pixel pair, flag the nearer
valid pixel when the instance changes, the normal angle exceeds 35 degrees
or the depth step exceeds the larger of 0.18 m and 3% of near depth.
Sky boundaries use the foreground side. QA recomputes the edge image and
checks the video clock, sensor, ordered file paths and per-stream hashes.

## Acceptance

Add independent gates for eligible elevations, physical glass, normal
alignment and video continuity, including negative fixtures. Require zero
invalid frames, at least 0.995 depth, normal and foreground agreement per
frame, crushed blacks below 0.02 and passing semantic detail checks. Exercise
both established worlds and ridge basin with UE 5.8.3, three terrain grids,
Lanelet2 and the 1:1 rover in Gazebo DART. Keep large datasets outside Git.
