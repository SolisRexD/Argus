import rasterio, numpy as np
from PIL import Image
from pathlib import Path
ds = Path("datasets/road_demo")
with rasterio.open(ds / "ortho.tif") as f:
    Image.fromarray(f.read().transpose(1, 2, 0)).save(".agent-workbench/ortho_preview.png")
with rasterio.open(ds / "semantic_ortho.tif") as f:
    sem = f.read(1)
    cm = f.colormap(1)
rgb = np.zeros((*sem.shape, 3), np.uint8)
for s, c in cm.items():
    rgb[sem == s] = c[:3]
Image.fromarray(rgb).save(".agent-workbench/semantic_preview.png")
with rasterio.open(ds / "dsm.tif") as f:
    d = f.read(1)
g = ((d - d.min()) / (d.max() - d.min()) * 255).astype(np.uint8)
Image.fromarray(g).save(".agent-workbench/dsm_preview.png")
print("previews written")
