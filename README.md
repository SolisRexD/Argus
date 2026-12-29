# Argus 2.0

Engine-agnostic synthetic world & simulation data factory.
Core IR (WorldSpec) -> validate / preview / compile (Blender, UE5, Gazebo, MuJoCo, Isaac Sim) -> export -> QA.

- Architecture: docs/rfc/RFC-0001-argus-2.0-architecture.md
- Quick start (Windows, uv):

```powershell
uv sync
uv run argus run configs/pipelines/road_demo.yaml
```

Milestone 1 vertical slice: procedural road test course -> WorldSpec IR ->
validation + three.js preview -> Gazebo SDF / Blender build kit ->
lanelet2_map.osm + map_projector_info.yaml + ortho/semantic/dsm GeoTIFF + occupancy grid -> QA report.

For RGB enhancement and paired audits, see [RFC 0012-B](docs/rfc/RFC-0012b-sim2real-anti-poisoning-qa-and-enhancer-contract.md).
It covers `argus enhance`, the optional frozen models for `argus qa --sim2real`, and the promotion thresholds.
