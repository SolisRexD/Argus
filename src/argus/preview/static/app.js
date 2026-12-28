// Argus 2.0 minimal IR previewer. Offline vendored three.js; no CDN.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

const P = JSON.parse(document.getElementById('payload').textContent);
const onto = P.ontology;
const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setSize(innerWidth, innerHeight);
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
document.body.appendChild(renderer.domElement);
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x14171c);
// root group: ENU (Z-up) -> three.js (Y-up) via Rx(-90deg)
const root = new THREE.Group();
root.rotation.x = -Math.PI / 2;
scene.add(root);
scene.add(new THREE.HemisphereLight(0xffffff, 0x445566, 1.1));
const sun = new THREE.DirectionalLight(0xffffff, 1.6);
sun.position.set(80, 120, 60);
scene.add(sun);

const [minx, miny, maxx, maxy] = P.bounds;
const cx = (minx + maxx) / 2, cy = (miny + maxy) / 2;
const span = Math.max(maxx - minx, maxy - miny);
// cameras are authored in ENU then mapped to three space: (x, y, z) -> (x, z, -y)
const enu2three = (x, y, z) => new THREE.Vector3(x, z, -y);
const farClip = Math.max(5000, span * 8);
const persp = new THREE.PerspectiveCamera(55, innerWidth / innerHeight, 0.2, farClip);
persp.position.copy(enu2three(cx + span * 0.55, cy - span * 0.55, span * 0.48));
persp.up.set(0, 1, 0);
const ortho = new THREE.OrthographicCamera(-span * 0.55 * innerWidth / innerHeight, span * 0.55 * innerWidth / innerHeight, span * 0.55, -span * 0.55, 0.2, farClip);
ortho.position.copy(enu2three(cx, cy, span * 2));
ortho.up.set(0, 0, -1); // north up
let camera = persp;
const controls = new OrbitControls(camera, renderer.domElement);
controls.target.copy(enu2three(cx, cy, 0));
controls.update();

const groups = { world: new THREE.Group(), lanes: new THREE.Group(), arrows: new THREE.Group(), obstacles: new THREE.Group() };
Object.values(groups).forEach(g => root.add(g));
const NATURAL_COLORS = {
  road: [54, 57, 64],
  sidewalk: [184, 180, 172],
  plaza: [198, 184, 166],
  parking: [68, 71, 75],
  curb_border: [152, 148, 140],
  road_marking: [240, 240, 236],
  crosswalk: [238, 238, 234],
  grass: [94, 142, 78],
  terrain: [110, 142, 86],
  building: [194, 182, 166],
  tree: [48, 108, 52],
  bush: [62, 124, 58],
  shrub: [84, 122, 50],
  rock: [123, 117, 110],
  vegetation: [56, 118, 54],
  lamp: [70, 78, 86],
  bench: [137, 86, 49],
  cone: [245, 75, 12],
  obstacle: [218, 104, 42],
  traffic_sign: [228, 190, 42],
  vehicle: [48, 102, 186],
  water: [48, 122, 168],
  prop: [148, 144, 138],
};

function makeMatSet(cls, tags = [], color = null) {
  const sc = onto[cls] ? onto[cls].color : [200, 200, 200];
  let nc = NATURAL_COLORS[cls] || sc;
  if (tags.includes('speed_bump')) nc = [235, 186, 26];
  else if (tags.includes('pothole')) nc = [26, 24, 24];
  else if (tags.includes('water') || tags.includes('pond')) nc = NATURAL_COLORS.water;
  // L3 slabs and L4 props keep their broad semantic class; tint only natural mode.
  else if (tags.includes('plaza')) nc = NATURAL_COLORS.plaza;
  else if (tags.includes('parking') && cls !== 'vehicle') nc = NATURAL_COLORS.parking;
  else if (tags.includes('courtyard_green')) nc = NATURAL_COLORS.grass;
  else if (tags.includes('shrub')) nc = NATURAL_COLORS.shrub;
  else if (tags.includes('rock')) nc = NATURAL_COLORS.rock;
  else if (tags.includes('cone')) nc = NATURAL_COLORS.cone;
  // Palette RGB triples are display values. Passing them as linear would wash
  // out slate, brick, dark pine needles and the individual vehicle paints.
  const surface = color ? new THREE.Color().setRGB(...color, THREE.SRGBColorSpace)
                        : new THREE.Color(nc[0] / 255, nc[1] / 255, nc[2] / 255);
  const nat = tags.includes('window_glass')
    ? new THREE.MeshStandardMaterial({color: surface, roughness: .1, side: THREE.DoubleSide})
    : new THREE.MeshLambertMaterial({ color: surface, side: THREE.DoubleSide,
    flatShading: !!color && (tags.includes('roof') || tags.includes('vegetation')) });
  const sem = new THREE.MeshLambertMaterial({ color: new THREE.Color(sc[0] / 255, sc[1] / 255, sc[2] / 255), side: THREE.DoubleSide });
  const neu = new THREE.MeshLambertMaterial({ color: 0x9aa0a6, side: THREE.DoubleSide });
  return { nat, sem, neu };
}
function place(mesh, n, mats) {
  mesh.position.set(...n.t);
  if (n.s) mesh.scale.set(...n.s);
  const q = n.q; // wxyz
  mesh.quaternion.set(q[1], q[2], q[3], q[0]);
  mesh.userData.cls = n.cls;
  if (mats) {
    mesh.traverse(o => { if (o.isMesh) o.userData.matSet = mats; });
  }
  groups.world.add(mesh);
}
// Thousands of R4/R6 parts, but only a few dozen palettes. Mesh vertices
// are already in world ENU; boxes retain their individual TRS via instancing.
const batches = new Map();
for (const n of P.nodes) {
  const shape = n.geom.shape;
  if (!n.color || (shape !== 'mesh' && shape !== 'box')) continue;
  const key = [shape, n.cls, ...n.color].join(':');
  if (!batches.has(key)) batches.set(key, []);
  batches.get(key).push(n);
}
const unit = new THREE.BoxGeometry();
for (const nodes of batches.values()) {
  const n = nodes[0];
  const mats = makeMatSet(n.cls, n.tags, n.color);
  let batch;
  if (n.geom.shape === 'box') {
    batch = new THREE.InstancedMesh(unit, mats.nat, nodes.length);
    const pose = new THREE.Object3D();
    nodes.forEach(({ geom, t, q, s }, i) => {
      pose.position.set(...t);
      pose.quaternion.set(q[1], q[2], q[3], q[0]);
      pose.scale.set(...geom.size).multiply(new THREE.Vector3(...s));
      pose.updateMatrix();
      batch.setMatrixAt(i, pose.matrix);
    });
  } else {
    const positions = new Float32Array(nodes.reduce((a, v) => a + v.geom.verts.length, 0));
    const indices = [];
    let offset = 0;
    for (const { geom } of nodes) {
      positions.set(geom.verts, offset);
      for (const index of geom.faces) indices.push(index + offset / 3);
      offset += geom.verts.length;
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    geo.setIndex(indices);
    geo.computeVertexNormals();
    batch = new THREE.Mesh(geo, mats.nat);
  }
  place(batch, {t: [0, 0, 0], q: [1, 0, 0, 0], cls: n.cls}, mats);
}
for (const n of P.nodes) {
  const g = n.geom;
  if (n.color && (g.shape === 'mesh' || g.shape === 'box')) continue;
  const mats = makeMatSet(n.cls, n.tags || [], n.color);
  if (g.shape === 'cylinder' && n.cls === 'tree' &&
      (n.tags.includes('street_tree') || n.tags.includes('ecology'))) {
    // Fit trunk and crown inside the conservative IR collision envelope.
    const tree = new THREE.Group();
    const trunk = new THREE.Mesh(new THREE.CylinderGeometry(.11, .16, g.height * .42, 7),
      new THREE.MeshLambertMaterial({color: 0x72553e}));
    trunk.rotation.x = Math.PI / 2;
    trunk.position.z = -.29 * g.height;
    const crown = new THREE.Mesh(new THREE.IcosahedronGeometry(1, 1), mats.nat);
    crown.scale.set(g.radius, g.radius, g.height * .34);
    crown.position.z = .16 * g.height;
    tree.add(trunk, crown);
    place(tree, n, mats);
    trunk.userData.matSet = {...mats, nat: trunk.material};
  } else if (g.shape === 'box' && n.tags.includes('rock')) {
    const rock = new THREE.Mesh(new THREE.DodecahedronGeometry(1), mats.nat);
    rock.geometry.scale(...g.size.map(v => v / 2));
    place(rock, n, mats);
  } else if (g.shape === 'box') {
    place(new THREE.Mesh(new THREE.BoxGeometry(...g.size), mats.nat), n, mats);
  } else if (g.shape === 'cylinder') {
    const top = n.tags.includes('cone') ? g.radius * .15 : g.radius;
    const m = new THREE.Mesh(new THREE.CylinderGeometry(top, g.radius, g.height, 16), mats.nat);
    m.rotation.x = Math.PI / 2; // three cylinder axis Y -> local Z
    const holder = new THREE.Group(); holder.add(m);
    place(holder, n, mats);
  } else if (g.shape === 'prism') {
    const shape = new THREE.Shape(g.polygon.map(p => new THREE.Vector2(p[0], p[1])));
    for (const h of (g.holes || [])) shape.holes.push(new THREE.Path(h.map(p => new THREE.Vector2(p[0], p[1]))));
    const geo = new THREE.ExtrudeGeometry(shape, { depth: g.height, bevelEnabled: false });
    place(new THREE.Mesh(geo, mats.nat), n, mats);
  } else if (g.shape === 'mesh') {
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(g.verts, 3));
    geo.setIndex(g.faces);
    geo.computeVertexNormals();
    place(new THREE.Mesh(geo, mats.nat), n, mats);
  }
}
let terrainMinZ = 0;
if (P.heightfield) {
  const hf = P.heightfield;
  const geo = new THREE.PlaneGeometry(hf.size[0], hf.size[1], hf.cols - 1, hf.rows - 1);
  const pos = geo.attributes.position;
  let zmin = Infinity, zmax = -Infinity;
  for (let i = 0; i < hf.data.length; i++) {
    const z = hf.data[i];
    pos.setZ(i, z);
    if (z < zmin) zmin = z;
    if (z > zmax) zmax = z;
  }
  terrainMinZ = isFinite(zmin) ? zmin : 0;
  geo.computeVertexNormals();
  // Subtle elevation tinting in natural mode so hills, ridges, and basins pop clearly.
  const cols = new Float32Array(hf.data.length * 3);
  const dz = Math.max(zmax - zmin, 0.5);
  const grass = new THREE.Color(0x9ca868), floodplain = new THREE.Color(0x529259);
  const forest = new THREE.Color(0x365f4c), scree = new THREE.Color(0x89837b);
  const tint = new THREE.Color();
  for (let i = 0; i < hf.data.length; i++) {
    const u = Math.max(0, Math.min(1, (hf.data[i] - zmin) / dz));
    if (hf.splat && hf.splat.length >= (i + 1) * 4) {
      // M10 channel order is meadow, forest floor, wet bank, steep rock.
      // Blend display colours directly from the normalized physical weights.
      const k = i * 4;
      tint.setRGB(0.43, 0.62, 0.29).multiplyScalar(hf.splat[k]);
      const forestTint = new THREE.Color(0.18, 0.34, 0.22).multiplyScalar(hf.splat[k + 1]);
      const wetTint = new THREE.Color(0.43, 0.39, 0.25).multiplyScalar(hf.splat[k + 2]);
      const rockTint = new THREE.Color(0.48, 0.45, 0.42).multiplyScalar(hf.splat[k + 3]);
      tint.add(forestTint).add(wetTint).add(rockTint).toArray(cols, i * 3);
      continue;
    }
    if (hf.moisture) {
      // Same north-first vertex order as the DTM. Expose dry, steep ridges
      // as scree rather than painting the entire upper third grey.
      const moisture = hf.moisture[i];
      const steep = 1 - geo.attributes.normal.getZ(i);
      tint.copy(grass).lerp(floodplain, moisture)
        .lerp(forest, THREE.MathUtils.smoothstep(u, .14, .84))
        .lerp(scree, (1 - moisture) * THREE.MathUtils.smoothstep(steep, .065, .18))
        .toArray(cols, i * 3);
      continue;
    }
    cols[i * 3 + 0] = 0.28 + 0.24 * u;
    cols[i * 3 + 1] = 0.48 + 0.14 * (1 - Math.abs(u - 0.45));
    cols[i * 3 + 2] = 0.24 + 0.08 * u;
  }
  geo.setAttribute('color', new THREE.BufferAttribute(cols, 3));
  const hfNat = new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide });
  const hfMats = { nat: hfNat, sem: makeMatSet('grass').sem, neu: makeMatSet('grass').neu };
  const m = new THREE.Mesh(geo, hfNat);
  place(m, { t: hf.t, q: [1, 0, 0, 0], cls: 'grass' }, hfMats);
}
// lane overlays
const leftMat = new THREE.LineBasicMaterial({ color: 0xffd24a });
const rightMat = new THREE.LineBasicMaterial({ color: 0x4ad2ff });
const centerMat = new THREE.LineBasicMaterial({ color: 0xff5a8a });
function line(pts, material, group, dz = 0.06) {
  const v = pts.map(p => new THREE.Vector3(p[0], p[1], (p[2] || 0) + dz));
  group.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(v), material));
}
for (const l of P.lanes) {
  line(l.left, leftMat, groups.lanes);
  line(l.right, rightMat, groups.lanes);
  line(l.centerline, centerMat, groups.lanes, 0.08);
  const pts = l.centerline;
  for (let i = 4; i < pts.length - 1; i += Math.max(4, Math.floor(pts.length / 6))) {
    const a = new THREE.Vector3(...pts[i]), b = new THREE.Vector3(...pts[Math.min(i + 1, pts.length - 1)]);
    const dir = b.clone().sub(a).normalize();
    if (dir.lengthSq() < 1e-6) continue;
    const cone = new THREE.Mesh(new THREE.ConeGeometry(0.35, 1.1, 8), new THREE.MeshBasicMaterial({ color: 0xff5a8a }));
    cone.position.copy(a).add(new THREE.Vector3(0, 0, 0.15));
    cone.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir);
    groups.arrows.add(cone);
  }
}
for (const o of P.obstacles) {
  const size = new THREE.Vector3(o.max[0] - o.min[0], o.max[1] - o.min[1], o.max[2] - o.min[2]);
  const box = new THREE.Box3(new THREE.Vector3(...o.min), new THREE.Vector3(...o.max));
  groups.obstacles.add(new THREE.Box3Helper(box, 0xff4040));
}
if (P.trajectory) line(P.trajectory, new THREE.LineBasicMaterial({ color: 0x7CFC00 }), groups.world, 0.4);
const grid = new THREE.GridHelper(span * 1.2, 24, 0x333a44, 0x232830);
grid.position.y = Math.min(0, terrainMinZ) - 0.5;
scene.add(grid); // three XZ plane == ENU ground plane

// UI
const ui = document.getElementById('ui');
function toggle(label, group, checked = true) {
  const el = document.createElement('label');
  const cb = document.createElement('input');
  cb.type = 'checkbox'; cb.checked = checked;
  group.visible = checked;
  cb.onchange = () => group.visible = cb.checked;
  el.append(cb, label); ui.appendChild(el);
}
toggle('Lane boundaries (L yellow / R cyan)', groups.lanes, !P.heightfield?.moisture);
toggle('Centerline direction arrows', groups.arrows, !P.heightfield?.moisture);
toggle('Non-road obstacle envelopes', groups.obstacles, false);
if (P.indoor) {
  const roomMat = new THREE.LineBasicMaterial({ color: 0x66ccff });
  for (const r of P.indoor.rooms) {
    const v = r.polygon.map(p => new THREE.Vector3(p[0], p[1], r.z + 0.03));
    v.push(v[0].clone());
    groups.world.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(v), roomMat));
  }
  const portalMat = new THREE.MeshBasicMaterial({ color: 0xffaa00 });
  for (const po of P.indoor.portals) {
    const m = new THREE.Mesh(new THREE.ConeGeometry(0.25, 0.6, 8), portalMat);
    m.position.set(po.x, po.y, po.z + 0.4);
    groups.world.add(m);
  }
  const pathMat = new THREE.LineBasicMaterial({ color: 0x00ff88 });
  for (const path of P.indoor.paths) {
    const v = path.map(p => new THREE.Vector3(p[0], p[1], p[2] + 0.05));
    groups.world.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(v), pathMat));
  }
  const ceilGroup = new THREE.Group();
  groups.world.add(ceilGroup);
  groups.world.children.forEach(o => {
    if (o.isMesh && o.userData.cls === 'ceiling') { ceilGroup.add(o); }
  });
  toggle('Ceilings', ceilGroup, false);
}
const semLabel = document.createElement('label');
const semCb = document.createElement('input'); semCb.type = 'checkbox'; semCb.checked = false;
semCb.onchange = () => {
  groups.world.traverse(o => { if (o.isMesh && o.userData.matSet) o.material = semCb.checked ? o.userData.matSet.sem : o.userData.matSet.nat; });
};
semLabel.append(semCb, 'Semantic colors'); ui.appendChild(semLabel);
const viewBtn = document.createElement('button');
let top = false;
viewBtn.textContent = 'Switch to top 2D view';
viewBtn.onclick = () => {
  top = !top;
  camera = top ? ortho : persp;
  controls.object = camera;
  controls.target.copy(enu2three(cx, cy, 0));
  controls.update();
  viewBtn.textContent = top ? 'Switch to 3D free view' : 'Switch to top 2D view';
};
ui.appendChild(viewBtn);
document.getElementById('info').textContent =
  `${P.meta.name} | seed ${P.meta.seed} | ${P.nodes.length} nodes | ${P.lanes.length} lanes | ENU metres, Z-up`;
addEventListener('resize', () => {
  renderer.setSize(innerWidth, innerHeight);
  persp.aspect = innerWidth / innerHeight; persp.updateProjectionMatrix();
  renderer.render(scene, camera);
});
renderer.setAnimationLoop(() => { controls.update(); renderer.render(scene, camera); });
