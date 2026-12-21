from pathlib import Path
p = Path("E:/Argus/src/argus/adapters/blender/capture_template.py")
t = p.read_text("utf-8")
t = t.replace('scene.view_layers[0].use_pass_object_index = True\nscene.use_nodes = True',
              'scene.view_layers[0].use_pass_object_index = True\nscene.view_layers[0].use_pass_z = True\nscene.use_nodes = True\nbpy.context.view_layer.update()')
p.write_text(t, "utf-8")
print("fixed")