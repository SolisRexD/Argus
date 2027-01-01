# RFC-0013 · Stochastic PCG, layered materials and UE 5.8 Lumen

## Scope

M13 keeps the engine-independent IR and all five truth streams unchanged. Geometry, material assignment, weather and clutter receive independent deterministic streams. `asset_mode="proxy"` remains the default and its world hashes remain stable. Catalog mode may consume CC0 `material_profile` records and photoreal props from the merged ArtLibrary index.

## Stochastic API

`argus.pcg.stochastic` exposes `SeedTree`, deterministic `uniform`, `truncated_normal`, `lognormal`, `beta`, `dirichlet_multinomial`, `zipf`, `inhomogeneous_poisson`, and `neyman_scott`. Point-process functions accept a callable intensity, a bounding box and a child stream. They return stable `(x, y)` records and never touch global RNG state. `argus.qa.statistics` exposes `clark_evans_r`, `lag_autocorrelation`, `shannon_entropy`, `periodicity_score` and deterministic distribution summaries. QA thresholds are diagnostics for catalog worlds and do not alter proxy generation.

## Material contract

Generators emit abstract `surface_role`, `wear_profile`, `biome`, `material_seed`, `physical_tile_size_m`, `ao`, `height` and optional `wetness` metadata. `MaterialBinder` resolves a `material_profile` from `MERGED_CATALOG_INDEX.json` when present, then falls back to the checked-in catalog semantic map. It filters `license_tier == "cc0"` and `visual_style == "photoreal"` for visual assets. Geometry does not contain concrete texture IDs. A fixed topology seed and two material seeds must produce identical geometry hashes and different material hashes.

The required roles are `road_asphalt`, `sidewalk_paver`, `curb_stone`, `roof_tile`, `roof_flat`, `wall_plaster`, `wall_brick`, `metal`, `wood`, `grass`, `decal` and `water`. Missing AO or height is represented explicitly as `None` and is never silently promoted to a different role. Special optical surfaces such as glass and water may use procedural material parameters.

## Clutter and wear

Street objects use an inhomogeneous Poisson process along functional bands. Garbage, crates, planters and undergrowth use a Neyman-Scott parent-child process. Parents are anchors such as entrances, tree pits and barriers. Every emitted node is checked against lane and pedestrian clearance and its support plane. A rejected sample is discarded deterministically. Road decals use braking distance and curb distance intensity fields. Wall leaks use a wall-foot intensity field. These nodes carry semantic and instance IDs as ordinary IR nodes.

## UE material and renderer contract

UE materials are generated from a layered master. Macro world noise spans 15–30 m. Micro variation controls roughness and color. AO and height are connected when present. Wetness is a scalar physical parameter that darkens porous albedo and reduces roughness through macro noise. Wall dirt is blended over the lowest 0.8 m. Windows remain opaque for stable truth and receive procedural interior value variation and a 0.06 roughness glass-like reflection. Foliage materials are two-sided and use green-channel cutout and subsurface leaf color.

Procedural road, curb, sidewalk, water, terrain and CGA meshes have Nanite disabled unless a future capture explicitly proves a lossless fallback. The builder must set D3D12 SM6, Lumen GI and reflections in the target map, wait for compilation, and record RHI, feature level and Lumen state. If the runtime does not report SM6 and Lumen enabled, the build fails. The capture path verifies RGB, depth, normal, semantic, instance and edge shapes and checks the same frame index across all streams. It never changes CustomStencil or instance CPD semantics.

## Verification

`tests/test_m13_*` cover deterministic point processes, Clark-Evans and anti-periodicity, material/geometry separation, CC0-only binding, zero lane intrusion, layered material parameters, SM6/Lumen configuration and five-stream alignment. The final evidence file records source index fingerprint, geometry/material hashes, statistical scores, UE logs, five-stream alignment, Lanelet2/Gazebo results, frozen M12-B scores and any unmet thresholds. No M13 result may relax `src/argus/qa/sim2real.py::LIMITS`.

## M13 implementation record

- The ArtLibrary publisher exposes `_catalog/MERGED_CATALOG_INDEX.json`. The importer selected it ahead of the legacy index and refreshed the ignored local `catalog/catalog.json` to 661 referenced records. The catalog remains reference-only and the binding path filters `license_tier == "cc0"`.
- `SeedTree`-addressable NumPy samplers and `qa.statistics` provide deterministic inhomogeneous Poisson, Neyman-Scott, distribution, Clark-Evans and anti-periodicity diagnostics. `proxy` generation remains opt-out for all M13 clutter and material rotation.
- `MaterialBinder` resolves abstract surface roles and keeps `material_seed` separate from geometry. M13 catalog provenance records physical tile size, channels, wear profile, weather and seed. Street vignettes use clustered clutter and secondary-road wear decals with clearance and collision-free IR nodes.
- UE adapter changes are static and engine-compatible. The build script emits the SM6/Lumen and layered-wear contract, and the capture script preserves the M12-A profile while selecting Lumen only for an M13 manifest. Five truth streams plus published edge alignment are recorded in the manifest.
- Targeted offline validation completed with 17 M13 contract tests and 35 M12-B tests passing. The full-suite result is recorded separately after the M13.1 source changes.
- M13.2 was exercised on the local `E:\UE_5.8\Engine\Binaries\Win64\UnrealEditor-Cmd.exe` with one serial UE process per build or capture. The rebuilt dry river, wet river and campus maps reported 6148/6148, 6148/6148 and 4941/4941 spawned actors with zero material-compile and Python errors. The capture logs report 25, 25 and 6 frames respectively on D3D12/SM6/Software-Lumen.
- A low-energy imported HDRI ambient fill is retained alongside the physical sun and Software Lumen. This avoids zero-radiance pixels in deep shadow without touching RGB after capture. Episode QA now passes for all three sets. The dry and wet 25-frame episodes have maximum crushed-black ratios 0.003271 and 0.005172, depth alignment 1.0, and semantic/instance parity 0.9999995. Campus has 0.000113 crushed-black, depth alignment 1.0 and parity 0.9998568.
- Three material seeds have true local UE evidence. Seed 1301 is the 25-frame dry group, while seeds 1302 and 1303 each have a serial build and one-frame SM6 capture. The locked-topology offline hashes remain geometry-equal and material-distinct.
- The frozen M12-B CLI ran with the cached SegFormer-B2 and Depth-Anything V2 weights. Direct source audits pass the unchanged limits for dry, wet and campus, but `promotion_eligible=false` because no neural candidate was supplied. The reports and model hashes are copied into the verification JSON without claiming a neural-domain gain.
- WSL2 Ubuntu-24.04 regression smoke completed on five existing product1_rover maps with 200 DART steps and zero filtered errors. M13 UE bundles do not contain Gazebo SDF, so no M13-specific Gazebo scene is claimed.
- Real-engine evidence is in `.agent-workbench/verification/m13_lumen_materials_stochastic.json`. `milestone_accepted` remains false because the installed UE Python binding exposes `MSM_CLEAR_COAT` but no `MP_CLEAR_COAT` or `MP_CLEAR_COAT_ROUGHNESS` pins, and this turn audited the source episodes rather than producing a neural enhanced candidate.
