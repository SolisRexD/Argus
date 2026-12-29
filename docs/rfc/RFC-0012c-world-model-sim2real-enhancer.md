# RFC 0012-C · Cosmos Transfer and view-specific Sim2Real promotion

## Trust and scope

Keep the existing FlowEpisode, EpisodeEnhancer and immutable source contracts.
Only an isolated Linux worker loads Cosmos. The desktop stages lossless PNG
controls and validates returned RGB. The separate M12-B evaluator reads
source controls and judges every candidate independently. A job, an accepted
render and a promoted episode are three distinct outcomes.

## Conditioning v1

`conditioning.pack_conditions(frames, directory, *, width=1280, height=720)`
consumes EnhanceFrame values and returns a JSON-compatible dict, also saved
as `conditioning.json` at the directory root. Required fields are
`schema="argus_conditions/1"`, `frame_count`, `fps`, `temporal` (bool),
`source_size=[w,h]`, `size=[w,h]`, `depth_range`, `resampling` and
`sha256` (POSIX relative path to digest). Each control is
`{visual,depth,edge,seg,lock}/frame_0000.png` at inference size.
Visual and seg are RGB, the others are 8-bit L. A fixed sequence-wide
inverse-metre interval excludes sky. Edge comes from the published geometric
raster. Seg uses a stable label palette. Lock 255 protects vehicles, markings
and contours, lower values permit more change on vegetation and sidewalks.
Use an explicit class policy. Preserve normal, instance and pose truths in the
derivative even where the model has no corresponding branch. No RGB Canny.
`restore_rgb(image, source_size)` returns RGB at exact source size. The
default `composite_mode="none"` publishes that neural result directly.
Still views are independent samples. A video is one ordered sequence.

## SSH worker v1

Use independent UUID job directories below /root/argus-m12c/jobs.
Each job contains `input/conditioning.json` and the control directories,
`request.json` and, on success, `output/frame_0000.png` etc. Invoke
`.venv/bin/python worker.py --job jobs/HEX` from the workspace root.
Request keys are `schema="argus_cosmos/1"`, `gpu_uuids` (ordered list),
`num_gpus`, `seed`, `preset`, `prompt`, `control_weights`
(visual, depth, edge, seg), `composite_mode`, `probe_gpu_uuids`,
`guardrail_mode`, `num_steps`, `guidance` and `attempt` (zero based).
The optional `guided_steps` counts initial spatially guided denoising steps.
With guided sampling, `visual_blur` can request the upstream visual
augmentor (`very_low`, `low` or `medium`). The default `none` passes
precomputed RGB. Only the visual branch may derive its input internally.
Always supply depth, segmentation and geometric edges from the source.
Return `worker_result.json` with `schema="argus_cosmos_result/1"`,
`status="ok"`, `frame_count`, `sha256` keyed by output basename,
and `provenance` including `model_id`, `checkpoints` (filename to SHA-256),
`gpu_uuids`, `num_gpus`, `size`, `seed`, `prompt`, `control_weights`
and `elapsed_s`. Errors have `status="error"`, `code` and sanitized
`message`, and nonzero exit status. Never publish partial results.
Use a fresh job per attempt. Retry the entire clip after an independent
conservation rejection, increase structural conditioning and retain the
attempt history. Installation and dry checks run without GPU visibility.
No credentials in messages, results or logs.

## Hardware guard

Require full operator-authorized physical UUIDs, one device by default.
Use the configured order and reject duplicates. Verify host and container memory, UUID and process
occupancy before dispatch. Recheck on the worker just before launching
inference under exclusive per-device locks. Reject missing visibility,
ambiguous ownership, insufficient memory or active compute. No automatic
switch to an unapproved device. Set NO_PROXY on every SSH hop.
The worker uses HF_ENDPOINT=https://hf-mirror.com and the existing Hub
client credential store. Never read or forward credentials explicitly.

## Promotion

Trust source camera metadata only. Apply M12-B LIMITS unchanged to every
frame and adjacent pair, including hallucination and vehicle checks.
Keep all measured scores. Exclude overhead views from the street mIoU
promotion pool and the Cityscapes frame mIoU drop veto, preserving every
other test. Explicitly identify nadir, oblique, and overhead junction
captures. Unknown views default to street. Pool only street confusion
counts for the +0.020 gate, including drive. Report each regime and
applicable checks, plus a separate all-view score. An overhead-only pass
certifies conservation without a street-domain gain claim.


## Implementation

The isolated worker uses [Cosmos-Transfer2.5 at 2ff49d0](https://github.com/nvidia-cosmos/cosmos-transfer2.5/tree/2ff49d0717af02057ae79bc75c00fbff9da1b4e7).
Its upstream Python 3.13 / cu130 lock selects Blackwell-capable torch.
Keep the upstream checkout at `/root/argus-m12c/upstream` and the uv project
environment at `/root/argus-m12c/.venv`. Run `uv sync --frozen --no-dev
--extra cu130 --python 3.13` from the checkout with
`UV_PROJECT_ENVIRONMENT=/root/argus-m12c/.venv`. Install the matching
`workers/cosmos_transfer/*.py` and `src/argus/enhancers/gpu_guard.py`
beside the checkout. All Python dependencies of the rendering model belong
to this isolated environment. The desktop continues to load the existing
M12-B judge environment only when independent QA is requested.

The Hub client uses its existing login implicitly. Metadata preflight runs
`CUDA_VISIBLE_DEVICES='' HF_ENDPOINT=https://hf-mirror.com .venv/bin/python
checkpoints.py` without loading weights. Four [Transfer](https://huggingface.co/nvidia/Cosmos-Transfer2.5-2B)
files, [Predict](https://huggingface.co/nvidia/Cosmos-Predict2.5-2B)
`tokenizer.pth`, and [Reason](https://huggingface.co/nvidia/Cosmos-Reason1-7B)
are pinned to the upstream registry in `checkpoints.py`. A response to HEAD
proves metadata access only. A successful job records hashes computed on
actual model files. Downstream guardrail model availability, GPU kernels
and peak memory still require a real render.

### Colour, timing and conditioning

Use `720p` for 1280 × 720 and `480p` for 832 × 480. The other upstream
keys `720` and `480` address different shapes. Keep the source order.
Encode temporal inputs with lossless libx264rgb in MP4. The 25-frame drive
forms a single 4k+1 sample. Submit unrelated camera views as separate
single-frame samples and replicate L into RGB where the reader expects
HWC. Each branch gets its own precomputed raster. With zero guided steps
the visual branch uses the lock image as its upstream binary mask (>127).
With positive `guided_steps`, the full visual input goes to that branch.
Supply the original soft lock values as lossless RGB MP4 to the upstream
`guided_generation_mask`. Its inclusive threshold is `guided_steps - 1`.
Cosmos conditions its velocity prediction on spatially weighted noisy
latents during these steps. The final step is always unguided. Each still
gets its own one-frame mask. NPZ would binarize nonzero weights.

The worker defaults to full upstream guardrails and writes the output
tensor to PNG before lossy preview encoding. The C2-only exception
`synthetic_qwen_only` requires an approved conditioning manifest SHA-256
on the worker, verified hashes of all five streams and pure neural output.
It runs Qwen3Guard on both prompts on CPU, skipping the unavailable
Guardrail1 blocklist, video classification and face blurring. Record
each component in provenance. Remove the temporary allowlist after C2.

Use a sequence-wide inverse-depth interval over all valid native pixels.
Code 0 is sky. Map the finite range to 1–255 or a constant plane to 128.
Depth and segmentation use nearest-neighbour resizing. Max-pool geometry
and retention rasters before reducing resolution so thin features survive.
Lanczos restores model RGB to source dimensions. For official candidates,
the mask only conditions the model. No source pixels are composited.
The optional `lock_blend` ablation applies the source mask at native size,
with byte values 255 for vehicles, markings and published contours, 160
for road, 96 for other objects, 64 for sky, and 32 for vegetation and
sidewalk. Both options and each attempt identify the mode. A mixed result
is ineligible and explicitly fails `--promote` regardless of score.

### Safety, retries and decisions

Host and container each report physical UUID, free memory and active
processes from the system management binary. The policy requires at least
28,000 MiB free per selected GPU and no remaining compute jobs. Graphics
entries must match across host and container. A probe needs a separate
opt-in, `probe_gpu_uuids`, restricted to selected devices. Only a single
recognized lab background process up to 1280 MiB can trigger the bounded
8 MiB CUDA allocation. Verify the CUDA UUID, release the context and
repeat both scans without any further probe. Reject an unrelated job,
an unrecognized process, a failed probe or a non-yielding load. Apply it before
upload, after upload, before fetching files, and under worker locks at
launch. The optional two-rank path uses torchrun context parallelism.
Each rank retains model weights. Do not assume a single pooled 64 GiB
address space. Guardrail CPU placement and eviction of the Reason encoder
between prompt encodes reduce simultaneous residency. The admission check
is independent of the lab scheduler. An operator must also verify the live
workbench assignment before a job. Do not start a CUDA probe on a busy GPU.

`max_retries` defaults to zero. With a positive value up to three, supply
`world_dir` and use the evaluator environment on the desktop. On a failed
conservation audit, the next whole-clip branch weight is
`1 - (1 - initial) * 0.6 ** attempt`. Keep the seed and conditioning fixed,
including all geometry. Record each failed audit. Exhaustion aborts atomic
publication. Network, integrity, access and GPU refusal never trigger a
redraw. An explicit independent `--promote` call remains required.

Plain QA retains all M12-B checks. With promotion requested, only the
per-frame mIoU drop test and the street gain pool exclude the aerial
regime. Vehicle IoU, vehicle contours, high-confidence road false
positives and all physical checks still apply. An aerial-only result has
`promotion_scope="conservation_only"`, null street gain and
`promotion_eligible=false`. Compare street-only deltas to the corresponding
M12-A subset. The reported .1908 vegetation and .4082 sidewalk references
are pooled over all twelve town cameras, including four aerial views.

### Command flow

For a cleared device, place its one physical UUID in the allowed list.
Explicitly request two devices only when both have been assigned. Set
`NO_PROXY=127.0.0.1,localhost,10.13.0.9` for all SSH and SCP operations.

```powershell
$env:NO_PROXY = '127.0.0.1,localhost,10.13.0.9'
$src = 'datasets/river_valley_town_800m_m12a_drive_episode'
$world = 'worlds/river_valley_town_800m_m12a'
$opts = @{ allowed_gpu_uuids = @($assignedUuid); preset = 'daylight_natural'
           num_gpus = 1; width = 1280; height = 720; max_retries = 1
           composite_mode = 'none'; guidance = 3; num_steps = 35
           world_dir = $world } | ConvertTo-Json -Compress
argus enhance $src --backend cosmos_transfer --out datasets/m12c_drive --seed 42 --options $opts
argus qa $world build/m12c/daylight --sim2real --episode $src --candidate datasets/m12c_drive --promote
```

Run a separate `overcast_wet` derivative and a town derivative using
`datasets/river_valley_town_800m_m12a_episode`. Use plain conservation QA
on those two. Independently inspect the road, building and vehicle IoUs
before release. Keep raw RGB and model files out of the repository.

For C1, `.agent-workbench/tools/m12c_prepare.py` only transfers controls.
Run `.venv/bin/python worker.py --job jobs/HEX --prepare-only` on each
uploaded job and `.venv/bin/python smoke.py jobs/HEX ...` with no GPU
visible. Preparation never creates candidate RGB, provenance or a passing
render result.

### Phase C1 deployment record, 2026-12-29

The isolated installation used Python 3.13.18 and torch 2.9.1+cu130.
Five slow release downloads were staged separately via a GitHub proxy.
Their hashes matched the upstream lock before local installation. The
official lock overrides NumPy to 2.3.4 and cuDNN to 9.21.1.3. Megatron
declares NumPy <2 and torch declares cuDNN 9.13.0.50. The workspace
provides cosmos-oss 1.5.0 despite a 0.1.0 requirement. These are three
open metadata conflicts in `uv pip check`. Retain the tested checkout
until the first hardware trial establishes runtime compatibility.

The worker supplies the default model key explicitly because upstream
validates the key before applying field defaults. The CPU check parsed
all four control branches and decoded all five streams without sample
differences. FlashAttention's extension imports, but upstream Qwen
requires a visible GPU in its availability check. Kernel execution,
offload, peak memory, the two-rank path and model output remain untested.
Both physical cards were in use by other tenants. The mirror returned
HTTP 403 for the pinned Predict tokenizer. Recheck access through the
authorized Hub account before reserving resources. No candidate or
promotion decision exists for this run.

### Phase C2 hardware trial, 2026-12-29

All six pinned model metadata checks on the mirror returned HTTP 200,
including the Predict tokenizer. The ten weight digests in the evidence
cover four Transfer files, the tokenizer, four Reason shards and Qwen3Guard.
Two checks of the Guardrail1 video classifier and face blur weights returned
403. Offload cannot resolve repository permissions. The operator approved
the limited synthetic exception above for exactly the two input manifests.
No full Guardrail1 result is claimed.

Two startup failures preceded sampling. The pinned configuration imports
LazyConfig from a trainer module even during inference. Keep the upstream
import default. The multi-control preset assumes 93 frames. Before
freezing the model config, set `state_t = 1 + (chunk - 1) // 4` and
check the tokenizer inverse. Use seven latent time steps for the drive
and one per still. Evict Reason after prompt encoding and reuse the
embeddings within the job. No training is run.

All trials use physical GPU 3 alone at 1280 × 720, with request seed 42
and upstream sampling seed 670487. M12-B runs separately on the local
RTX 5070 at source resolution. The JSON records per-frame vetoes, all 24
adjacent pairs per drive, class confusion counts, source fingerprints,
and executed parameters for the selected candidates and rejected trials.

#### Frozen judge results

The four whole daylight takes scored 0.4568, 0.7096, 0.7187 and 0.8409
pooled six-class mIoU, versus 0.8549 for the source and 0.8749 required
for promotion. Retain the fourth take in `datasets/m12c_drive_daylight`
for inspection. It also had the best temporal consistency and boundary
F1 among the four takes. All 25 frames failed boundary F1, 23 lost
too much high-frequency detail, 14 failed an individual vehicle contour
check and all 24 pairs failed warp SSIM. Mean Depth Anything Spearman
0.9906 coexists with seven local excess-depth violations.

The matched weather pair uses 26 steps, guidance 4, 16 guided steps,
`very_low` native visual preprocessing and visual / edge / depth / seg
weights of 0.64 / 0.22 / 0.11 / 0.03. The two conditioning manifests
are identical. Changing just the prompt produced an average channel
difference of 2.56 out of 255. The road mean changed from 123.37 to
122.85, with little visible wet reflection. Wet mIoU fell to 0.7644.
A small RGB difference can accompany large class changes.

On the town, the precomputed visual branch with 22 steps, guidance 1,
13 guided steps and weights 0.78 / 0.14 / 0.06 / 0.02 gave 0.6199
over all 12 views and 0.7902 over eight street views. The street baseline
is 0.7623. Sidewalk IoU rose from 0.5282 to 0.7913 while vegetation fell
from 0.4536 to 0.2788. Building and vehicle lost 0.0323 and 0.0229.
Enabling only the native `very_low` visual augmentor reduced street
mIoU to 0.7009. Both takes failed conservation. All derivatives remain
inspection-only. Do not use them as labeled training examples.

The separate weather stress test increased guidance to 6, used medium
native blur and reduced visual weight to 0.40. It produced more apparent
road reflections, but mIoU fell to 0.6520 and 20 frames failed the local
depth check. The fourth image column shows this tradeoff. The worker
allowlist was retired after all eight jobs. All 174 inference PNGs were
verified against the worker output digests. No GPU 6 probe or two-rank
execution was needed. The two-rank path remains unverified on hardware.
