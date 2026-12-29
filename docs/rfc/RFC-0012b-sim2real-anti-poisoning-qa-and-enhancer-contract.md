# RFC 0012-B · Independent Sim2Real audit and RGB enhancement

Accepted for M12-B on 2026-12-29. The calibration population is the M11 and
M12-A outdoor captures at 1920 × 1080. The M12-C decision unit is a complete
episode with the same cameras and frame order as its trusted CG source.

## Run the two stages

```powershell
$src = 'datasets/river_valley_town_800m_m12a_drive_episode'
$world = 'worlds/river_valley_town_800m_m12a'
argus enhance $src --backend identity --out build/drive_identity
argus qa $world build/audit --episode $src --sim2real
argus qa $world build/audit_identity --episode $src --sim2real --candidate build/drive_identity
```

The last two commands write `sim2real_qa.json` under their respective output
directories. A failure returns a nonzero exit status. Use `--promote` on a
candidate to enforce the additional M12-C gain requirement. Without
`--sim2real`, the original export and episode QA remain unchanged.
The trusted source must already have passed the ordinary episode QA. Keep
it read-only in the evaluator's environment. Select it independently of
the generator and retain the source fingerprint in the release record.

The core environment and tests need no torch installation, credentials or
network. Full neural audits require a separate judge environment with Argus
installed, torch with the local CUDA runtime, Transformers, huggingface_hub
and safetensors. The measured versions were Python 3.13, torch 2.9.1+cu128,
Transformers 5.27.1, huggingface_hub 2.8.0 and safetensors 0.8.0.
Use a dedicated environment with that PyTorch build already installed.

```powershell
python -m pip install -e . transformers==5.27.1 huggingface_hub==2.8.0 safetensors==0.8.0
$env:HF_ENDPOINT = 'https://hf-mirror.com'  # optional, before first load
# After the first successful audit, optionally set HF_HUB_OFFLINE=1.
```

`qa/sim2real_models.py` looks in the local Hub cache first, fetches missing
files at immutable revisions only when allowed, verifies both config and
weight SHA-256 digests and loads named local architectures with frozen
parameters in eval and inference mode. A missing judge or bad digest
cannot produce a PASS. Model files stay out of Git. The evidence records
the exact revisions, digests, device and preprocessing.

## Trust boundary and backend API

The enhancer consumes a FlowEpisode with RGB, optional controls and poses.
A registered `EpisodeEnhancer` has `model_id`, `model_version` and
`enhance(frames, *, seed, control_weights, options)`. It sees ordered
`EnhanceFrame` values with a detached RGB image, encoded control bytes,
frame metadata and episode metadata. It can buffer a temporal window.
Yield one `EnhancedFrame(index, rgb, retries=0)` for each source frame.
The driver owns paths, labels and publication. Install an
`argus.enhancers` entry point pointing to a zero-argument factory, or call
`register_backend(name, instance)` in process. The two built-ins are
`identity` and `dryrun_grade`. The latter takes `--options` JSON with
`gain` and `gamma`. Control weights are a JSON object keyed by available
streams, e.g. `--control-weights '{"depth":0.8,"edge":1.0}'`.

The driver stages a new sibling directory, copies the original RGB to
`rgb_cg/`, and preserves every control, pose, timestamp and metadata file.
It updates the RGB hash in the derivative frame record where present.
`enhance_provenance.json` records backend, model, version, options, seed,
control weights, source and derived digests, elapsed milliseconds and
retry counts per frame. Publication follows independent verification and
uses a directory rename. Existing destinations and nested paths are rejected.

The QA process has no dependency on the selected plugin. Treat an installed
Python backend as executable code and run untrusted generators separately.
Provenance records consistency with the supplied source. It cannot
authenticate the author. Recompute file digests, compare manifests and use only source
labels, camera parameters, order and file references. A candidate may not
declare its own scores, thresholds, valid pixels or cached predictions.
Decoded pixel equality permits reuse of the source measurement within the
same audit. Re-evaluate each changed frame and both adjacent pairs.

## Four measurements

1. Compute fixed-contrast RGB gradients after mild smoothing and suppress
   non-maxima. Recall and precision use symmetric Euclidean 2 px bands.
   The M12-A target is the published depth, normal and instance edge map.
   The separate `common_*` columns use depth and instance discontinuities
   on both generations because M11 lacks normals. Vehicle ROIs require at
   least 1,024 vehicle pixels and 64 geometric edge pixels per instance.
   High frequency is the mean absolute luminance deviation from the four
   nearest neighbours, in 8-bit levels.
2. [Depth Anything V2 Small](https://huggingface.co/depth-anything/Depth-Anything-V2-Small-hf)
   uses 924 × 518 input. Compare predicted relative disparity and inverse
   metric Z by Spearman correlation with mid-ranks on all finite positive
   foreground depths. Fit a positive affine transform robustly by Huber
   reweighting. Divide absolute residual by the larger of inverse Z and
   10% of median inverse Z. Report the largest 8-connected component above
   30% and the largest component also exceeding the separately aligned
   CG residual by more than 10 percentage points. Both denominators are
   the full valid foreground. This isolates new occluders from persistent
   monocular errors on distant buildings.
3. [SegFormer-B2 Cityscapes](https://huggingface.co/nvidia/segformer-b2-finetuned-cityscapes-1024-1024)
   uses 1536 × 864 input. Both judges receive ImageNet-normalized RGB.
   Restore logits and inverse depth bilinearly to the native grid before
   scoring. Sum the confusion matrices before computing pooled IoUs. Only
   empty unions are omitted. An unmapped prediction still counts as a miss
   on a mapped GT pixel. The separate mean of frame mIoUs is diagnostic.
   FP is the fraction of road pixels predicted as vehicles at confidence
   ≥ 0.8. The exterior UE background stencil 0 denotes sky here.

| Common class | Argus stencils | Cityscapes train IDs |
|---|---|---|
| road | 2, 12, 24, 25 | 0 |
| sidewalk | 3, 4 | 1 |
| building | 5, 37, 38, 39 | 2 |
| vehicle | 6 | 13–18 |
| vegetation | 15–19 | 8, 9 |
| sky | 0, 7 | 10 |

4. For declared trajectory video, unproject pixel centres along IR +X
   using metric optical-axis depth. Transform by both camera poses, then
   sample the next RGB bilinearly. Reject out-of-frame projections, sky
   and footprints where any contributing depth differs by more than
   max(0.08 m, 2% Z). Report RGB L1 divided by 255, visible-support-weighted
   8 × 8 luminance SSIM and worst 32 × 32 tile L1 with ≥256 valid samples.
   Unrelated still cameras never form fabricated video pairs.

## M12-C release thresholds

Every relevant test must hold for every individual frame or adjacent pair.
Averages cannot cancel a damaged frame. All differences use the matching
source view or pair. Limits are owned by `qa/sim2real.py`.

| Metric | Hard requirement |
|---|---|
| Geometric edge recall | ≥ 0.74 and drop ≤ 0.05 |
| Boundary F1 | ≥ 0.73 and drop ≤ 0.05. Legacy depth/ID-only diagnostic floor 0.50 |
| Vehicle edge recall | Drop ≤ 0.15 per supported instance |
| High frequency | ≥ 65% of source and ≥ 0.50 levels |
| Depth Spearman | ≥ 0.90 and drop ≤ 0.03. For near-planar nadir and junction close-ups the absolute floor is 0.40 with the same drop bound |
| Largest new depth anomaly | ≤ 0.005 of valid foreground |
| Frame mIoU and vehicle IoU | Drops ≤ 0.005 and ≤ 0.08 respectively |
| Road vehicle FP | ≤ 0.02 absolute and increase ≤ 0.003 |
| Visible warp support | ≥ 0.50 |
| Warp L1 | ≤ 0.025 and increase ≤ 0.008 |
| Warp SSIM | ≥ 0.90 and drop ≤ 0.035 |
| Worst tile L1 | Increase ≤ 0.12 |
| Promotion | All controls verified, published geometric edges, all checks above and pooled mIoU gain ≥ 0.020 absolute per episode |

Identity can pass conservation with zero gain. It always fails promotion.
Use the same frozen pair on all four M12-A episodes without selecting
favourable frames. Report results by view family. The street-trained judge
has weak aerial transfer, and the larger depth rank uncertainty in nearly
planar views motivates their separate absolute floor. Scores measure task
transfer under a frozen proxy. They cannot prove safety against arbitrary
edits or quantify all aspects of visual realism.

## Frozen calibration results

The two town sets match on all 12 camera poses and intrinsics, and both
campus sets match on all six. The last two columns use the common depth
and instance definition. The full per-frame and per-pair data are in
[`m12b_sim2real_baseline.json`](../../.agent-workbench/verification/m12b_sim2real_baseline.json).

| Source | n | Road | Walk | Building | Vehicle | Vegetation | Sky | mIoU | Depth ρ | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| M11 town | 12 | .4367 | .4899 | .6640 | .8982 | .4369 | .9815 | .6512 | .9257 | .9107 | .7028 |
| M12-A town | 12 | .4315 | .4082 | .6878 | .9294 | .1908 | .9812 | .6048 | .9501 | .8598 | .6090 |
| M11 campus | 6 | .1783 | .2120 | .3447 | .0046 | .4215 | .9943 | .3592 | .8196 | .9083 | .7615 |
| M12-A campus | 6 | .1940 | .1435 | .3746 | .0043 | .3313 | .9832 | .3385 | .8468 | .8624 | .7325 |
| M12-A basin | 5 | .1654 | .0279 | .2771 | .0025 | .2621 | .0000 | .1225 | .9960 | .8342 | .7473 |
| M12-A drive | 25 | .9123 | .7907 | .9286 | .9325 | .5961 | .9692 | .8549 | .9904 | .8704 | .6200 |

Across the 18 paired views, pooled mIoU went from .5891 to .5599 and
depth ρ from .8903 to .9156. The ten street views scored .8234 and .7580.
The eight overhead and junction views scored .1264 and .1109. The largest
town loss was vegetation, down .2461. Both building IoUs improved.
M12-A native boundary F1 was .8374, .8674, .8799 and .8048 for town,
campus, basin and drive. Clean drive L1 was .01187 and SSIM .94538 over
24 adjacent pairs, with .6571 mean visible support.

### Controlled edits

Each edit changes exactly one RGB in a full derivative with valid controls
and provenance. Indices are zero-based. The
[diagnostic image](../../.agent-workbench/verification/m12b_audit_collage.jpg)
shows unmodified GT beside each changed view.

| Single edit | Measured alarm |
|---|---|
| Bridge 03, car cut from 01 | Road vehicle FP 19.77%, largest new depth anomaly 6.69% |
| Town 01, remove vehicles | Vehicle IoU .975 → .181, vehicle 48919 edge recall .826 → 0 |
| Town 01, shift right 6 px | Boundary F1 .807 → .594, mIoU .8613 → .8533 |
| Town 01, Gaussian blur 8 px | Boundary F1 .807 → .003, high frequency retained 7.3% |
| Drive 12, add 75 RGB levels | Only 11→12 and 12→13 failed, L1 .2861 and .2991, SSIM .8282 and .8202 |

All 48 original M12-A frames and their identity copies passed. In a separate
CLI check the default `dryrun_grade` reduced basin mIoU from .12250 to
.11863 and failed the per-frame mIoU check at indices 2 and 4. This
demonstrates sensitivity to mild colour changes on aerial views. A
conservation failure warrants review even when there is no geometric edit.
The five calibration cases provide no held-out estimate of recall.

### Reproduction on the calibration workstation

The base GPU interpreter and the uv project share a Python 3.13 ABI.
To use the existing local judge packages without changing either installation,
run these commands in a fresh PowerShell session from the repository root.

```powershell
$env:PYTHONPATH = "$PWD\.venv\Lib\site-packages;$(python -m site --user-site);D:\NVIDIA\Lib\site-packages"
$env:HF_HUB_OFFLINE = '1'
uv run python .agent-workbench/tools/m12b_calibrate.py
```

The script builds temporary derivatives, verifies the requested alarm codes,
rejects unexpected affected frames and removes temporary data. The default
`uv run pytest -q` exercises the same five decisions on controlled offline
fixtures with deterministic responses. It never needs the original captures.
