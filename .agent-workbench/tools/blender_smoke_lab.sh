#!/usr/bin/env bash
# Blender 4.2 smoke of an Argus bpy build kit ON lab-09 (CPU only, no GPU).
# Prep:  scp -r build/<name>/blender lab-09-dyy:/tmp/argus_blender_smoke
# Run :  ssh lab-09-dyy "bash /tmp/blender_smoke_lab.sh /tmp/argus_blender_smoke"
# (copy this script to lab first, or pipe via base64 as done in session records)
set -e
DIR="${1:-/tmp/argus_blender_smoke}"
BL="${BLENDER:-/root/blender/blender}"
cd "$DIR"
timeout 180 "$BL" --background --python build_blender.py > build.log 2>&1
grep -q "\[argus\] saved" build.log || { tail -20 build.log; exit 1; }
timeout 120 "$BL" --background argus_world.blend --python-expr "
import bpy
m = [o for o in bpy.data.objects if o.type == 'MESH']
pi = {o.pass_index for o in m if o.pass_index > 0}
assert len(pi) == len(m), 'pass_index must be unique per instance'
assert bpy.context.scene.camera is not None
assert bpy.context.scene.view_layers[0].use_pass_object_index
print('VERIFY OK', len(m), 'meshes', len(pi), 'unique pass_index')
" > verify.log 2>&1
grep -q "VERIFY OK" verify.log || { tail -20 verify.log; exit 1; }
timeout 300 "$BL" --background argus_world.blend --python-expr "
import bpy
sc = bpy.context.scene
sc.render.resolution_percentage = 25; sc.cycles.samples = 16; sc.cycles.device = 'CPU'
sc.render.filepath = '$DIR/render_check.png'
bpy.ops.render.render(write_still=True)
" > render.log 2>&1
test -s render_check.png || { tail -20 render.log; exit 1; }
echo "PASS: build + semantic verify + CPU render (logs in $DIR)"