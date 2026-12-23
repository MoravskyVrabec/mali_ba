// The look of the 3D board: colours, materials, lights and piece shapes.
//
// board3d.js handles the camera, picking and layout and never decides how anything
// looks; it asks this file for meshes. To restyle the board, edit THEME or replace a
// make* function (for example with a loaded glTF model). Each make* function returns
// an Object3D standing on y = 0 and centred on x = z = 0, in board units (a hex has
// radius 20). Player and meeple colours come from index.html, so the 2D view, the
// sidebar and the 3D board always agree.
import * as THREE from "three";

export const THEME = {
  background: 0x2a2019,          // beyond the table
  table: 0x6e4b2e,               // table top (warm wood)
  boardEdge: 0x3e2a1b,           // sides of the board slab
  boardThickness: 5,
  boardMargin: 14,               // board slab beyond the hexes when there is no map
  boardPlain: 0xe9dcc0,          // board top when the server has no map image
  tile: { color: 0xf6efe0, opacity: 0.16, height: 0.8, inset: 0.96,
          edge: 0x4a3626, edgeOpacity: 0.5 },
  playable: { color: 0xf5cf63, opacity: 0.36, hover: 0xffd54a, hoverOpacity: 0.85, lift: 0.6 },
  selected: { color: 0xd9731a, opacity: 0.75, lift: 1.0 },
  ring: 0x1e150d,                // route-filter marks and the hovered move's hex
  shadowOpacity: 0.28,
  lights: {
    hemiSky: 0xfff3dc, hemiGround: 0x6e4b2e, hemiIntensity: 1.5,
    sun: 0xfff0d2, sunIntensity: 2.1, sunFrom: [-0.45, 1, 0.55],   // direction towards the sun
  },
  // lane: how far each seat's routes sit from the next seat's, in hex radii (so routes
  // sharing hexes show side by side).
  route: { radius: 0.9, lift: 7, opacity: 0.8, hoverRadius: 1.5, lane: 0.14 },
  // Show Regions: a border inside every hex (inset = fraction of the hex radius) and a
  // light fill, both in the region's colour.
  region: { width: 1.6, height: 0.3, inset: 0.88, fillOpacity: 0.22 },
  // Meeples that look metallic (indices into MEEPLE_RGB: silver, gold, bronze, copper).
  meepleMetal: { 2: 0.35, 5: 0.45, 7: 0.4, 8: 0.3 },
  meeplePose: "flat",            // "flat" (lying on the board) or "standing"
  centerCap: 0xf3ead8,           // the pale block on a trading center (the 2D white core)
  // Pieces carried by the cursor (meeples in hand during a mancala move; the post offered
  // by "place a trading post?"): screen offset from the pointer, height above the board,
  // size (1 = the pieces on the board), tilt towards the viewer, and the bobbing motion.
  carry: { offsetPx: [30, 48], lift: 9, scale: 1.5, tilt: 0.45, bob: 0.9, bobSeconds: 1.6, spacing: 4.3, perRow: 5 },
  question: 0x2b2118,            // the 3D question mark beside an offered post
};

// ---------- shared materials (one per colour) ----------
const _mats = new Map();
function mat(color, opts = {}) {
  const k = color + JSON.stringify(opts);
  if (!_mats.has(k)) _mats.set(k, new THREE.MeshStandardMaterial({ color, roughness: 0.55, metalness: 0.05, ...opts }));
  return _mats.get(k);
}
function darker(color, f) { return new THREE.Color(color).multiplyScalar(f).getHex(); }

function shadowed(obj) {
  obj.traverse(o => { if (o.isMesh) { o.castShadow = true; o.receiveShadow = true; } });
  return obj;
}

// ---------- geometries (built once) ----------
const GEO = {};
function meepleGeometry() {
  if (GEO.meeple) return GEO.meeple;
  // The classic meeple outline, width ~1.1 and height ~1.2 before scaling.
  const s = new THREE.Shape();
  s.moveTo(-0.5, 0); s.lineTo(-0.14, 0); s.lineTo(0, 0.28); s.lineTo(0.14, 0); s.lineTo(0.5, 0);
  s.lineTo(0.3, 0.5); s.lineTo(0.55, 0.62); s.quadraticCurveTo(0.64, 0.79, 0.45, 0.8);
  s.lineTo(0.108, 0.8); s.absarc(0, 0.98, 0.21, -1.03, Math.PI + 1.03, false);
  s.lineTo(-0.45, 0.8); s.quadraticCurveTo(-0.64, 0.79, -0.55, 0.62); s.lineTo(-0.3, 0.5); s.closePath();
  const g = new THREE.ExtrudeGeometry(s, { depth: 0.42, bevelEnabled: true, bevelThickness: 0.06,
                                           bevelSize: 0.05, bevelSegments: 2, curveSegments: 10 });
  g.translate(0, 0.05, -0.21);
  g.scale(3.2, 3.2, 3.2);
  if (THEME.meeplePose === "flat") {
    // Lying on its back, head towards the far (north) edge, centred on its own footprint.
    g.rotateX(-Math.PI / 2);
    g.computeBoundingBox();
    const b = g.boundingBox;
    g.translate(0, -b.min.y, -(b.min.z + b.max.z) / 2);
  }
  return (GEO.meeple = g);
}

// ---------- pieces ----------
export function makeMeeple(color, index) {
  const metal = THEME.meepleMetal[index] || 0;
  return shadowed(new THREE.Mesh(meepleGeometry(), mat(color, metal ? { metalness: metal, roughness: 0.4 } : {})));
}

// Trading post: a round hut in the player's colour.
export function makePost(color) {
  GEO.hutWall = GEO.hutWall || new THREE.CylinderGeometry(2.5, 2.7, 2.8, 18).translate(0, 1.4, 0);
  GEO.hutRoof = GEO.hutRoof || new THREE.ConeGeometry(3.3, 2.8, 18).translate(0, 2.8 + 1.4, 0);
  const g = new THREE.Group();
  g.add(new THREE.Mesh(GEO.hutWall, mat(color)));
  g.add(new THREE.Mesh(GEO.hutRoof, mat(darker(color, 0.78))));
  return shadowed(g);
}

// Trading center: a square building with a pale tower block on top.
export function makeCenter(color) {
  GEO.centerBody = GEO.centerBody || new THREE.BoxGeometry(6.6, 4.4, 6.6).translate(0, 2.2, 0);
  GEO.centerCap = GEO.centerCap || new THREE.BoxGeometry(2.6, 2.4, 2.6).translate(0, 4.4 + 1.2, 0);
  const g = new THREE.Group();
  g.add(new THREE.Mesh(GEO.centerBody, mat(color)));
  g.add(new THREE.Mesh(GEO.centerCap, mat(THEME.centerCap)));
  return shadowed(g);
}

// Player token: a thick disc with a lighter inset.
export function makeToken(color) {
  GEO.tokenBody = GEO.tokenBody || new THREE.CylinderGeometry(4, 4.2, 1.6, 32).translate(0, 0.8, 0);
  GEO.tokenTop = GEO.tokenTop || new THREE.CylinderGeometry(2.4, 2.4, 0.3, 32).translate(0, 1.6 + 0.15, 0);
  const g = new THREE.Group();
  g.add(new THREE.Mesh(GEO.tokenBody, mat(color)));
  g.add(new THREE.Mesh(GEO.tokenTop, mat(new THREE.Color(color).lerp(new THREE.Color(0xffffff), 0.35).getHex())));
  return shadowed(g);
}

// A 3D question mark (a tube hook and a ball), standing on y = 0, about 9 units tall.
export function makeQuestionMark(color = THEME.question) {
  if (!GEO.qHook) {
    const pts = [], r = 2.3, cy = 6.6;
    for (let a = 160; a >= -90; a -= 10) {              // the hook, from upper left round to below centre
      const t = a * Math.PI / 180;
      pts.push(new THREE.Vector3(r * Math.cos(t), cy + r * Math.sin(t), 0));
    }
    pts.push(new THREE.Vector3(0, cy - r - 0.9, 0), new THREE.Vector3(0, cy - r - 1.6, 0));   // the stem
    GEO.qHook = new THREE.TubeGeometry(new THREE.CatmullRomCurve3(pts), 48, 0.62, 10, false);
    GEO.qDot = new THREE.SphereGeometry(0.85, 18, 14).translate(0, 0.85, 0);
  }
  const m = mat(color, { roughness: 0.3, metalness: 0.1 });
  const g = new THREE.Group();
  g.add(new THREE.Mesh(GEO.qHook, m), new THREE.Mesh(GEO.qDot, m));
  return shadowed(g);
}

// A flat ring around a hex (route filter marks, the hovered move's hex).
export function makeRing(radius, thick) {
  const m = new THREE.Mesh(new THREE.TorusGeometry(radius, thick, 8, 48),
                           mat(THEME.ring, { roughness: 1 }));
  m.rotation.x = -Math.PI / 2;
  return m;
}

// A route through hex centres (points already in world space).
export function makeRoute(points, color, hover, beads = points) {
  const path = new THREE.CurvePath();
  for (let i = 1; i < points.length; i++) path.add(new THREE.LineCurve3(points[i - 1], points[i]));
  const r = hover ? THEME.route.hoverRadius : THEME.route.radius;
  const g = new THREE.Group();
  if (points.length > 1) {
    const tube = new THREE.TubeGeometry(path, Math.max(8, points.length * 8), r, 8, false);
    g.add(new THREE.Mesh(tube, hover ? mat(color) : mat(color, { transparent: true, opacity: THEME.route.opacity })));
  }
  for (const p of beads) {    // a bead at each hex (bigger on the hovered option)
    const b = new THREE.Mesh(new THREE.SphereGeometry(hover ? r * 2.4 : r * 1.4, 16, 12), mat(color));
    b.position.copy(p);
    g.add(b);
  }
  return g;
}

export function lights(scene, extent) {
  const L = THEME.lights;
  scene.add(new THREE.HemisphereLight(L.hemiSky, L.hemiGround, L.hemiIntensity));
  const sun = new THREE.DirectionalLight(L.sun, L.sunIntensity);
  sun.position.set(...L.sunFrom).normalize().multiplyScalar(extent * 2);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  const c = sun.shadow.camera;
  c.left = c.bottom = -extent; c.right = c.top = extent; c.near = 1; c.far = extent * 5;
  sun.shadow.bias = -0.0005;
  sun.shadow.normalBias = 0.4;
  scene.add(sun);
  return sun;
}
