# RFC-0009

## M9 contract

M9 keeps `asset_mode="proxy"` as the deterministic default and upgrades only the catalog path. ArtLibrary is read by reference through a merged `CATALOG_INDEX.json` when available. An older total index and source metadata fallback remain supported. Every selected asset must carry `license_tier == "cc0"` before it reaches WorldSpec.

M8.1 adds content-addressed UE5 package names. Every generated OBJ, infrastructure batch, water mesh, and decal mesh is keyed by world content hash plus mesh content hash. A world rebuild may overwrite its own package, while two worlds in one UE project never share package paths accidentally.

`mosaic_photographic_ortho()` uses splat-free continuous resampling. Source pixels are rasterized into the target grid with bilinear footprint coverage and weighted overlap feathering. RGB exposure is normalized to a common robust luminance before blending. The output remains EPSG:32649 with `ARGUS_ORTHO_SOURCE=ue5_photographic_mosaic` and explicit provenance.

WorldSpec catalog mode may bind mature vegetation, facade attachments, waterfront props, vehicles, decals, PBR textures, and HDRI environments through SemanticSlot rules. These nodes remain engine independent. UE5 may consume model nodes as StaticMeshActors and decals as DecalActors. Proxy mode and prior world hashes remain unchanged.

Acceptance evidence includes cross-world package-name disjointness, no holes in a coarse-source synthetic mosaic, seam MAE below 4.5 for the benchmark mosaic, at least 60 unique CC0 assets across both catalog worlds, at least one decal, zero GPL assets, two-scene Episode QA, and full pytest.
