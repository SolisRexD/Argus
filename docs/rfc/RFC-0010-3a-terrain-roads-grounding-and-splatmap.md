# RFC-0010 · 3A terrain, seamless road bridges, grounding, and splatmap

Status: accepted for M10

## Purpose
M10 makes terrain, road and bridge geometry, asset semantics, and grounding engine-independent IR contracts. Existing proxy defaults and M1–M9 schema behavior remain compatible.

## Contracts
- `HeightfieldGeom` may carry `splatmap_file` and `splat_channels`. The attachment is a float32 H×W×4 array with non-negative channels whose row-wise sum is 1. Channels are meadow_grass, forest_floor, wet_bank_pebble, steep_rock.
- Terrain generation is deterministic from seed and combines macro slope, ridges, iterative stream-power erosion, thermal relaxation, and curvature-aware bank profiles. The generated hydrology extension records erosion and bank asymmetry metrics.
- Road junctions expose closed asphalt, curb, sidewalk, and zebra geometry. Curved returns are sampled from tangent arcs. Bridges include deck thickness, abutments, wing walls, and piers and remain linked to the crossing edge.
- Outdoor asset references preserve ArtLibrary `pcg` metadata. Bindings filter by environment and role. Grounded nodes record `support_z`, `bottom_z`, and `grounding_error_m` in semantic attributes.
- UE5 consumes metre UVs and splatmap channels without an additional centimetre conversion. Preview consumers may ignore optional terrain attachments while preserving the base heightfield.
- QA gates are independent and fail on floating entities, open road returns, missing bridge structure, cross-domain assets, or insufficient rendered texture gradient.

## Compatibility
`worldspec/1.1` remains valid. New fields are optional and additive. `asset_mode="proxy"` stays the default. All engine adapters must ignore unknown optional extensions safely.

## Validation
M10 adds focused positive and negative tests for splat normalization, erosion determinism, bank asymmetry, road closure and bridge structure, pcg filtering, bottom grounding, UV units, and visual-frequency QA. Real UE5 validation remains single-process and serial.
