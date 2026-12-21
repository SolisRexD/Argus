import mujoco, numpy as np, tempfile, os
d = tempfile.mkdtemp(); os.chdir(d)
nx, ny = 5, 3
h = np.tile(np.linspace(0,1,nx), (ny,1))
with open('t.bin','wb') as f:
    np.array([ny,nx], dtype=np.int32).tofile(f)
    h.ravel().astype(np.float32).tofile(f)
for base in (0.01, 0.5):
    s = mujoco.MjSpec()
    hf = s.add_hfield(); hf.name='t'; hf.size=[2,1,1,base]; hf.file='t.bin'; hf.content_type='raw'
    g = s.worldbody.add_geom(); g.type = mujoco.mjtGeom.mjGEOM_HFIELD; g.hfieldname='t'
    m = s.compile(); dd = mujoco.MjData(m); mujoco.mj_forward(m, dd)
    gid = np.zeros(1, np.int32)
    zs = []
    for x in (-2.,0.,2.):
        dist = mujoco.mj_ray(m, dd, np.array([x,0.,5.]), np.array([0.,0.,-1.]), np.ones(6,np.uint8), 1, -1, gid)
        zs.append(round(5-dist,3))
    print('base', base, 'z:', zs)