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
const persp = new THREE.PerspectiveCamera(55, innerWidth / innerHeight, 0.1, 5000);
persp.position.copy(enu2three(cx + span * 0.6, cy - span * 0.6, span * 0.55));
persp.up.set(0, 1, 0);
const ortho = new THREE.OrthographicCamera(-span * 0.55 * innerWidth / innerHeight, span * 0.55 * innerWidth / innerHeight, span * 0.55, -span * 0.55, 0.1, 5000);
ortho.position.copy(enu2three(cx, cy, span * 2));
ortho.up.set(0, 0, -1); // north up
let camera = persp;
const controls = new OrbitControls(camera, renderer.domElement);
controls.target.copy(enu2three(cx, cy, 0));
controls.update();

const groups = { world: new THREE.Group(), lanes: new THREE.Group(), arrows: new THREE.Group(), obstacles: new THREE.Group() };
Object.values(groups).forEach(g => root.add(g));
const semanticMats = [], neutralMats = [];

function mat(cls) {
  const c = onto[cls] ? onto[cls].color : [200, 200, 200];
  const sm = new THREE.MeshLambertMaterial({ color: new THREE.Color(c[0] / 255, c[1] / 255, c[2] / 255) });
  const nm = new THREE.MeshLambertMaterial({ color: 0x9aa0a6 });
  semanticMats.push(sm); neutralMats.push(nm);
  return sm;
}
function place(mesh, n) {
  mesh.position.set(...n.t);
  if (n.s) mesh.scale.set(...n.s);
  const q = n.q; // wxyz
  mesh.quaternion.set(q[1], q[2], q[3], q[0]);
  mesh.userData.cls = n.cls;
  groups.world.add(mesh);
}
for (const n of P.nodes) {
  const g = n.geom;
  if (g.shape === 'box') {
    place(new THREE.Mesh(new THREE.BoxGeometry(...g.size), mat(n.cls)), n);
  } else if (g.shape === 'cylinder') {
    const m = new THREE.Mesh(new THREE.CylinderGeometry(g.radius, g.radius, g.height, 24), mat(n.cls));
    m.rotation.x = Math.PI / 2; // three cylinder axis Y -> local Z
    const holder = new THREE.Group(); holder.add(m);
    place(holder, n);
  } else if (g.shape === 'prism') {
    const shape = new THREE.Shape(g.polygon.map(p => new THREE.Vector2(p[0], p[1])));
    for (const h of (g.holes || [])) shape.holes.push(new THREE.Path(h.map(p => new THREE.Vector2(p[0], p[1]))));
    const geo = new THREE.ExtrudeGeometry(shape, { depth: g.height, bevelEnabled: false });
    place(new THREE.Mesh(geo, mat(n.cls)), n);
  }
}
if (P.heightfield) {
  const hf = P.heightfield;
  const geo = new THREE.PlaneGeometry(hf.size[0], hf.size[1], hf.cols - 1, hf.rows - 1);
  const pos = geo.attributes.position;
  for (let i = 0; i < hf.data.length; i++) pos.setZ(i, hf.data[i]);
  geo.computeVertexNormals();
  const m = new THREE.Mesh(geo, mat('grass'));
  place(m, { t: hf.t, q: [1, 0, 0, 0], cls: 'grass' });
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
grid.position.y = -0.35;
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
toggle('Lane boundaries (L yellow / R cyan)', groups.lanes);
toggle('Centerline direction arrows', groups.arrows);
toggle('Non-road obstacle envelopes', groups.obstacles);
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
const semCb = document.createElement('input'); semCb.type = 'checkbox'; semCb.checked = true;
semCb.onchange = () => {
  groups.world.traverse(o => { if (o.isMesh && o.userData.matPair) o.material = semCb.checked ? o.userData.matPair[0] : o.userData.matPair[1]; });
};
semLabel.append(semCb, 'Semantic colors'); ui.appendChild(semLabel);
// store material pairs
let mi = 0;
groups.world.traverse(o => { if (o.isMesh && o.material && semanticMats.includes(o.material)) { o.userData.matPair = [o.material, neutralMats[semanticMats.indexOf(o.material)]]; } });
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
