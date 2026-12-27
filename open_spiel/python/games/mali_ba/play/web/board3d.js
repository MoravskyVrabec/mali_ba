// 3D board for the Mali-Ba web client (three.js r160, vendored under vendor/).
//
// Draws a board model that index.html builds from the server's view, and reports
// clicks and hovers back by hex key ("x,y,z"). It knows nothing about the rules or
// the protocol. All colours and piece shapes live in theme3d.js.
//
// Camera (modelled on Tabletop Simulator):
//   right-drag          orbit and tilt
//   wheel               zoom towards the cursor
//   left-drag (a click without a drag still clicks), middle-drag, or shift + right-drag   pan
//   WASD / arrow keys   pan;  Q / E turn the view;  T top-down / back
//   touch: one finger pans, two fingers zoom and turn
// Left-click (or tap) on a hex or a piece is a click on that hex.
import * as THREE from "three";
import { OrbitControls } from "three/addons/OrbitControls.js";
import { CSS2DRenderer, CSS2DObject } from "three/addons/CSS2DRenderer.js";
import * as T from "./theme3d.js";

const SQ3 = Math.sqrt(3);
// Route lanes: each player's routes run a little to one side of the hex centres (by seat),
// so where two players' routes share hexes both colours show side by side. Returns the
// shifted line (two points per segment, with a short jog at each hex) and one bead
// position per hex. The side is taken from the segment's direction ignoring which way
// the route travels, so opposite-running routes still keep their own lanes.
function routeLanes(pts, d) {
  if (!d || pts.length < 2) return { line: pts, beads: pts };
  const line = [];
  for (let i = 0; i + 1 < pts.length; i++) {
    const [x0, y0] = pts[i], [x1, y1] = pts[i + 1];
    let dx = x1 - x0, dy = y1 - y0;
    if (dx < 0 || (dx === 0 && dy < 0)) { dx = -dx; dy = -dy; }
    const l = Math.hypot(dx, dy) || 1, nx = -dy / l * d, ny = dx / l * d;
    line.push([x0 + nx, y0 + ny], [x1 + nx, y1 + ny]);
  }
  const beads = pts.map((_, j) => {
    const a = line[Math.max(0, 2 * j - 1)], b = line[Math.min(line.length - 1, 2 * j)];
    return [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
  });
  return { line, beads };
}
const DEFAULT_TILT = 10 * Math.PI / 180;   // from straight down (10 degrees; 49 until 2026-12-22, then 24)
const TOP_TILT = 0.0001;

export function createBoard3D(container, opts) {
  const R = opts.R, TH = T.THEME;
  const px = h => [R * 1.5 * h[0], R * SQ3 * (h[1] - h[2]) / 2];          // same as the SVG view
  const parse = k => k.split(",").map(Number);
  const reduceMotion = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;

  // ---------- renderer, scene, camera ----------
  const renderer = new THREE.WebGLRenderer({ antialias: true });   // throws if WebGL is unavailable
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.domElement.style.display = "block";
  renderer.domElement.style.touchAction = "none";
  container.appendChild(renderer.domElement);
  const labels = new CSS2DRenderer();
  // isolation: CSS2DRenderer gives every label its own z-index; keep them all inside this
  // layer so page overlays (the game summary, menus) stay on top of every city name.
  Object.assign(labels.domElement.style, { position: "absolute", left: "0", top: "0", pointerEvents: "none", isolation: "isolate" });
  container.appendChild(labels.domElement);

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(TH.background);
  const camera = new THREE.PerspectiveCamera(40, 1, 5, 20000);   // near 5, not 1: depth precision for the thin layers
  const controls = new OrbitControls(camera, renderer.domElement);
  // Left-drag moves the board too (a click without a drag still clicks a hex: see pointerup).
  controls.mouseButtons = { LEFT: THREE.MOUSE.PAN, MIDDLE: THREE.MOUSE.PAN, RIGHT: THREE.MOUSE.ROTATE };
  controls.touches = { ONE: THREE.TOUCH.PAN, TWO: THREE.TOUCH.DOLLY_ROTATE };
  controls.enableDamping = true;
  controls.dampingFactor = 0.12;
  controls.zoomToCursor = true;
  controls.screenSpacePanning = false;          // pan across the table, not the screen
  controls.maxPolarAngle = 1.32;                // never below the table edge
  controls.minDistance = 40;
  controls.addEventListener("start", () => { tween = null; if (opts.onCameraStart) opts.onCameraStart(); });
  controls.addEventListener("change", () => { needs = true; });

  // Layers: static (table, board, tiles, labels) is built once per board config;
  // pieces only when the pieces change; regions on the toggle; overlay on every update.
  const gStatic = new THREE.Group(), gTiles = new THREE.Group(), gPieces = new THREE.Group(),
        gRegions = new THREE.Group(), gOverlay = new THREE.Group(), gLabels = new THREE.Group(),
        gCursor = new THREE.Group();     // pieces carried by the mouse pointer (see buildCursor)
  scene.add(gStatic, gTiles, gPieces, gRegions, gOverlay, gLabels, gCursor);
  gCursor.visible = false;

  let cfg = null, tiles = {}, labelEls = [], bounds = null, extent = 500;
  let model = null, piecesSig = null, regionsOn = null, hoverKey = null;
  let cursorSpec = null, cursorSig = null, lastPointer = null;
  let needs = true, raf = 0, active = false, tween = null, lastT = 0, savedView = null;
  const keys = new Set();

  // ---------- materials for tile states ----------
  const tileMat = (color, opacity) => new THREE.MeshLambertMaterial({ color, transparent: true, opacity, depthWrite: false });
  const M = {
    base: tileMat(TH.tile.color, TH.tile.opacity),
    playable: tileMat(TH.playable.color, TH.playable.opacity),
    hover: tileMat(TH.playable.hover, TH.playable.hoverOpacity),
    selected: tileMat(TH.selected.color, TH.selected.opacity),
    edge: new THREE.LineBasicMaterial({ color: TH.tile.edge, transparent: true, opacity: TH.tile.edgeOpacity }),
  };

  // ---------- static layer ----------
  function hexShape(r) {
    const s = new THREE.Shape();
    for (let i = 0; i < 6; i++) { const a = Math.PI / 3 * i; const x = r * Math.cos(a), y = -r * Math.sin(a);
      i ? s.lineTo(x, y) : s.moveTo(x, y); }
    s.closePath();
    return s;
  }
  function clear(g) {
    for (const c of [...g.children]) {
      g.remove(c);
      c.traverse(o => { if (o.userData.own && o.geometry) o.geometry.dispose(); });
    }
  }

  function setConfig(c) {
    if (c === cfg) return;
    cfg = c;
    for (const g of [gStatic, gTiles, gPieces, gRegions, gOverlay, gLabels]) clear(g);
    for (const o of [...scene.children]) if (o.isLight || o.isDirectionalLight) scene.remove(o);
    tiles = {}; piecesSig = null; regionsOn = null; labelEls = [];

    // Bounds of the hexes (what Fit shows) and of the board slab (the map, if any).
    const pts = cfg.valid_hexes.map(px);
    const xs = pts.map(p => p[0]), zs = pts.map(p => p[1]);
    const hb = { x0: Math.min(...xs) - R, x1: Math.max(...xs) + R, z0: Math.min(...zs) - R, z1: Math.max(...zs) + R };
    bounds = hb;
    let sb = { x0: hb.x0 - TH.boardMargin, x1: hb.x1 + TH.boardMargin, z0: hb.z0 - TH.boardMargin, z1: hb.z1 + TH.boardMargin };
    if (cfg.map_url && cfg.map_rect) { const [x, y, w, h] = cfg.map_rect; sb = { x0: x * R, x1: (x + w) * R, z0: y * R, z1: (y + h) * R }; }
    const cx = (sb.x0 + sb.x1) / 2, cz = (sb.z0 + sb.z1) / 2, w = sb.x1 - sb.x0, d = sb.z1 - sb.z0;
    extent = Math.max(w, d) * 0.75;
    controls.maxDistance = extent * 6;

    // table, board slab, map
    const table = new THREE.Mesh(new THREE.PlaneGeometry(extent * 14, extent * 14), new THREE.MeshLambertMaterial({ color: TH.table }));
    table.rotation.x = -Math.PI / 2; table.position.set(cx, -TH.boardThickness, cz); table.receiveShadow = true;
    const slab = new THREE.Mesh(new THREE.BoxGeometry(w, TH.boardThickness, d), new THREE.MeshLambertMaterial({ color: TH.boardEdge }));
    slab.position.set(cx, -TH.boardThickness / 2 - 0.5, cz);   // top well below the map: no z-fighting at a distance
    const topMat = new THREE.MeshBasicMaterial({ color: TH.boardPlain });
    if (cfg.map_url && cfg.map_rect) {
      topMat.color.set(0xffffff);
      new THREE.TextureLoader().load(cfg.map_url, tex => {
        tex.colorSpace = THREE.SRGBColorSpace;
        tex.anisotropy = renderer.capabilities.getMaxAnisotropy();
        topMat.map = tex; topMat.needsUpdate = true; needs = true;
      });
    }
    const top = new THREE.Mesh(new THREE.PlaneGeometry(w, d), topMat);   // unlit: the map keeps its colours
    top.rotation.x = -Math.PI / 2; top.position.set(cx, 0, cz);
    const shade = new THREE.Mesh(new THREE.PlaneGeometry(w, d), new THREE.ShadowMaterial({ opacity: TH.shadowOpacity, depthWrite: false }));
    shade.rotation.x = -Math.PI / 2; shade.position.set(cx, TH.tile.height + 0.05, cz); shade.receiveShadow = true; shade.renderOrder = 2;
    gStatic.add(table, slab, top, shade);
    const sun = T.lights(scene, extent);
    sun.position.add(new THREE.Vector3(cx, 0, cz)); sun.target.position.set(cx, 0, cz); scene.add(sun.target);

    // hex tiles (also the click targets)
    const tileGeo = new THREE.ExtrudeGeometry(hexShape(R * TH.tile.inset), { depth: TH.tile.height, bevelEnabled: false });
    tileGeo.rotateX(-Math.PI / 2);
    const edgeGeo = new THREE.EdgesGeometry(tileGeo);
    for (const h of cfg.valid_hexes) {
      const k = h.join(","), [x, z] = px(h);
      const m = new THREE.Mesh(tileGeo, M.base);
      m.position.set(x, 0.02, z); m.userData.hex = k; m.renderOrder = 1;
      m.add(new THREE.LineSegments(edgeGeo, M.edge));
      gTiles.add(m); tiles[k] = m;
    }

    // city names (HTML labels: crisp at any zoom)
    for (const c of cfg.cities || []) {
      const div = document.createElement("div");
      div.className = "city3d"; div.textContent = c.name;
      const o = new CSS2DObject(div);
      const [x, z] = px(c.location); o.position.set(x, 2, z);
      gLabels.add(o); labelEls.push(div);
    }
    fit(false);
    needs = true;
  }

  // ---------- pieces ----------
  function buildPieces(m) {
    clear(gPieces);
    const P = opts.playerColors, MC = opts.meepleColors;
    const at = (k, obj, dx, dz) => { const [x, z] = px(parse(k)); obj.position.set(x + dx, TH.tile.height, z + dz);
      obj.traverse(o => { o.userData.hex = k; }); gPieces.add(obj); };
    for (const [k, ms] of Object.entries(m.meeples || {})) {
      if (!tiles[k] || !ms.length) continue;
      const per = 5, sp = R * 0.23;
      ms.forEach((mc, i) => {
        const row = Math.floor(i / per), col = i % per, n = Math.min(per, ms.length - row * per);
        const o = T.makeMeeple(MC[mc] || "#999999", mc);
        o.rotation.y = ((i * 37 + k.length * 11) % 13 - 6) * 0.04;     // slightly irregular, like real pieces
        at(k, o, (col - (n - 1) / 2) * sp, R * 0.36 + row * sp);
      });
    }
    for (const [k, posts] of Object.entries(m.posts || {})) {
      if (!tiles[k]) continue;
      posts.forEach((p, i) => {
        const a = -Math.PI / 2 + 0.9 + i * 0.8, col = P[p.owner] || "#999999";
        at(k, p.type === 2 ? T.makeCenter(col) : T.makePost(col), Math.cos(a) * R * 0.66, Math.sin(a) * R * 0.66);
      });
    }
    for (const [k, owners] of Object.entries(m.tokens || {})) {
      if (!tiles[k]) continue;
      owners.forEach((o, i) => { const a = Math.PI + 0.6 + i * 0.7;
        at(k, T.makeToken(P[o] || "#999999"), Math.cos(a) * R * 0.6, Math.sin(a) * R * 0.6); });
    }
  }

  // ---------- regions ----------
  // Each hex gets its region's colour as a light fill and a full border just inside its
  // edge, so where two regions meet the two colours run side by side.
  function buildRegions() {
    clear(gRegions);
    const of = {};
    (cfg.regions || []).forEach((r, i) => r.hexes.forEach(h => { of[h.join(",")] = i; }));
    const RG = TH.region, mats = {}, fills = {};
    const colorOf = ri => opts.regionColors[ri % opts.regionColors.length];
    const matFor = c => mats[c] || (mats[c] = new THREE.MeshBasicMaterial({ color: c }));
    const fillFor = c => fills[c] || (fills[c] = new THREE.MeshBasicMaterial({ color: c, transparent: true,
      opacity: RG.fillOpacity, depthWrite: false }));
    const fillGeo = new THREE.ShapeGeometry(hexShape(R * TH.tile.inset)).rotateX(-Math.PI / 2);
    // Borders sit above the tallest (lifted) highlighted tile, so a highlight never
    // tints them: every hex of a region shows the same border colour.
    const y = 0.02 + TH.tile.height + Math.max(TH.playable.lift, TH.selected.lift) + RG.height / 2 + 0.1, k2 = RG.inset;
    for (const [k, ri] of Object.entries(of)) {
      const h = parse(k), [cx, cz] = px(h), col = colorOf(ri);
      if (!tiles[k]) continue;
      const fill = new THREE.Mesh(fillGeo, fillFor(col));
      fill.position.set(cx, TH.tile.height + 0.12, cz); fill.renderOrder = 3;
      fill.userData.own = true;   // shared geometry: disposing it more than once is harmless
      gRegions.add(fill);
      for (let e = 0; e < 6; e++) {
        const a0 = Math.PI / 3 * e, a1 = Math.PI / 3 * (e + 1);
        const x0 = cx + R * k2 * Math.cos(a0), z0 = cz + R * k2 * Math.sin(a0);
        const x1 = cx + R * k2 * Math.cos(a1), z1 = cz + R * k2 * Math.sin(a1);
        const len = Math.hypot(x1 - x0, z1 - z0) + RG.width * 0.58;   // overlap at the corners
        const bar = new THREE.Mesh(new THREE.BoxGeometry(len, RG.height, RG.width), matFor(col));
        bar.userData.own = true;
        bar.position.set((x0 + x1) / 2, y, (z0 + z1) / 2);
        bar.rotation.y = -Math.atan2(z1 - z0, x1 - x0);
        gRegions.add(bar);
      }
    }
  }

  // ---------- overlay: routes, rings, tile states ----------
  function buildOverlay(m) {
    clear(gOverlay);
    const wp = (k, lift) => { const [x, z] = px(typeof k === "string" ? parse(k) : k); return new THREE.Vector3(x, lift, z); };
    // Each player's routes in their own lane (routeLanes): shifted sideways by seat.
    const nSeats = (cfg.player_colors || []).length || 3;
    const route = (rt, lift, hover) => {
      const lane = routeLanes(rt.hexes.map(h => px(typeof h === "string" ? parse(h) : h)),
                              (rt.owner - (nSeats - 1) / 2) * R * TH.route.lane);
      const v3 = p => new THREE.Vector3(p[0], lift, p[1]);
      const g = T.makeRoute(lane.line.map(v3), opts.playerColors[rt.owner] || "#999999", hover, lane.beads.map(v3));
      g.traverse(o => { o.userData.own = true; }); gOverlay.add(g);
    };
    for (const rt of m.routes || []) route(rt, TH.route.lift, false);
    buildMarkers(m.markers || []);
    if (m.hoverRoute) route(m.hoverRoute, TH.route.lift + 1, true);
    const ring = (k, r, t) => { const o = T.makeRing(R * r, t); o.userData.own = true; o.position.copy(wp(k, TH.tile.height + 1.2)); gOverlay.add(o); };
    for (const k of m.filter || []) ring(k, 0.82, 0.9);
    if (m.hoverHex) ring(m.hoverHex, 0.86, 1.2);
  }
  // Route markers (index.html builds each tab's SVG): HTML labels above the centers,
  // rebuilt only when they change.
  let markersSig = null;
  const gMarkers = new THREE.Group(); scene.add(gMarkers);
  function buildMarkers(list) {
    const sig = JSON.stringify(list);
    if (sig === markersSig) return;
    markersSig = sig; clear(gMarkers);
    for (const mk of list) {
      const div = document.createElement("div");
      div.className = "mark3d"; div.innerHTML = mk.html;
      const o = new CSS2DObject(div), [x, z] = px(parse(mk.hex));
      o.position.set(x - R * 0.64, TH.tile.height + 2, z + R * 0.1);   // left of the hex, as in 2D
      gMarkers.add(o);
    }
    needs = true;
  }
  function paintTiles() {
    if (!model) return;
    const play = new Set(model.playable || []), sel = new Set(model.selected || []);
    for (const [k, t] of Object.entries(tiles)) {
      let mat = M.base, lift = 0;
      if (sel.has(k)) { mat = M.selected; lift = TH.selected.lift; }
      else if (play.has(k)) { mat = k === hoverKey ? M.hover : M.playable; lift = TH.playable.lift; }
      t.material = mat;
      t.scale.y = 1 + lift / TH.tile.height;
    }
    renderer.domElement.style.cursor = hoverKey && play.has(hoverKey) ? "pointer" : "";
    needs = true;
  }

  function update(m) {
    if (!cfg) return;
    model = m;
    const sig = JSON.stringify([m.meeples, m.posts, m.tokens]);
    if (sig !== piecesSig) { piecesSig = sig; buildPieces(m); }
    if (!!m.regions !== regionsOn) { regionsOn = !!m.regions; regionsOn ? buildRegions() : clear(gRegions); }
    for (const el of labelEls) el.classList.toggle("front", !!m.namesFront);
    const csig = JSON.stringify(m.cursor || null);
    if (csig !== cursorSig) { cursorSig = csig; buildCursor(m.cursor || null); }
    buildOverlay(m);
    paintTiles();
  }

  // ---------- pieces carried by the cursor ----------
  // spec: {kind: "meeples", meeples: [colour, ...]} (first = next to be dropped),
  //       {kind: "token", owner}, or {kind: "post", owner} (shown with a question mark).
  function buildCursor(spec) {
    clear(gCursor);
    cursorSpec = spec;
    if (!spec) return;
    const C = TH.carry, inner = new THREE.Group(), col = opts.playerColors[spec.owner] || "#999999";
    if (spec.kind === "meeples") {
      spec.meeples.forEach((mc, i) => {
        const row = Math.floor(i / C.perRow), c = i % C.perRow, n = Math.min(C.perRow, spec.meeples.length - row * C.perRow);
        const o = T.makeMeeple(opts.meepleColors[mc] || "#999999", mc);
        o.position.set((c - (n - 1) / 2) * C.spacing, 0, row * C.spacing * 1.1);
        inner.add(o);
      });
      inner.rotation.x = C.tilt;                 // tipped towards the viewer, as if held up
    } else if (spec.kind === "token") {
      inner.add(T.makeToken(col));
      inner.rotation.x = C.tilt;
    } else if (spec.kind === "post") {
      const post = T.makePost(col), q = T.makeQuestionMark();
      post.position.x = -3.2; q.position.set(4.6, -1, 0); q.userData.spin = true;
      inner.add(post, q);
    }
    inner.scale.setScalar(C.scale || 1);
    gCursor.add(inner);
    needs = true;
  }
  const ground = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0), groundHit = new THREE.Vector3();
  function stepCursor(now) {
    let show = !!(cursorSpec && lastPointer && active);
    if (show) {
      const r = renderer.domElement.getBoundingClientRect(), C = TH.carry;
      ndc.set(((lastPointer.x + C.offsetPx[0] - r.left) / r.width) * 2 - 1, -((lastPointer.y + C.offsetPx[1] - r.top) / r.height) * 2 + 1);
      ray.setFromCamera(ndc, camera);
      show = !!ray.ray.intersectPlane(ground, groundHit);
      if (show) {
        const t = now / 1000, bob = reduceMotion ? 0 : Math.sin(t * 2 * Math.PI / C.bobSeconds) * C.bob;
        gCursor.position.set(groundHit.x, TH.tile.height + C.lift + bob, groundHit.z);
        gCursor.rotation.y = azimuth();          // face the viewer
        gCursor.traverse(o => { if (o.userData.spin) o.rotation.y = reduceMotion ? 0 : Math.sin(t * 1.7) * 0.6; });
        needs = true;                            // animate while it shows
      }
    }
    if (show !== gCursor.visible) { gCursor.visible = show; needs = true; }
  }

  // ---------- picking ----------
  const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
  function pick(ev) {
    const r = renderer.domElement.getBoundingClientRect();
    ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
    ray.setFromCamera(ndc, camera);
    for (const hit of ray.intersectObjects([gPieces, gTiles], true)) {
      if (hit.object.userData.hex && hit.object.type !== "LineSegments") return hit.object.userData.hex;
    }
    return null;
  }
  let down = null;
  renderer.domElement.addEventListener("pointerdown", e => {
    if (e.button === 0) down = { x: e.clientX, y: e.clientY, id: e.pointerId };
  });
  renderer.domElement.addEventListener("pointerup", e => {
    if (!down || e.pointerId !== down.id) return;
    const moved = Math.hypot(e.clientX - down.x, e.clientY - down.y);
    down = null;
    if (moved > 6) return;                       // a drag, not a click
    const k = pick(e);
    if (k && opts.onClick) opts.onClick(k, e);
    else if (!k && opts.onClickNothing) opts.onClickNothing(e);
  });
  let pendingMove = null;
  renderer.domElement.addEventListener("pointermove", e => {
    if (e.pointerType !== "mouse") return;
    pendingMove = e; lastPointer = { x: e.clientX, y: e.clientY };
  });
  renderer.domElement.addEventListener("pointerleave", () => {
    pendingMove = null; lastPointer = null;
    if (hoverKey) { hoverKey = null; paintTiles(); }
  });
  function processHover() {
    if (!pendingMove) return;
    const k = pick(pendingMove); pendingMove = null;
    if (k !== hoverKey) { hoverKey = k; paintTiles(); if (k && opts.onHover) opts.onHover(k); }
  }

  // ---------- camera moves ----------
  // The closest camera, at this tilt and azimuth, that shows every hex: found by
  // projecting the corners of the hex area (perspective makes the near edge wider).
  const probe = new THREE.PerspectiveCamera();
  function viewFor(tilt, azimuth) {
    const b = bounds, target = new THREE.Vector3((b.x0 + b.x1) / 2, 0, (b.z0 + b.z1) / 2);
    const corners = [[b.x0, b.z0], [b.x1, b.z0], [b.x0, b.z1], [b.x1, b.z1]].map(([x, z]) => new THREE.Vector3(x, 0, z));
    probe.copy(camera);
    const posAt = d => new THREE.Vector3().setFromSphericalCoords(d, tilt, azimuth).add(target);
    const fits = d => {
      probe.position.copy(posAt(d)); probe.up.set(0, 1, 0);
      if (tilt < 0.01) probe.up.set(-Math.sin(azimuth), 0, -Math.cos(azimuth));   // straight down: keep "up" on screen
      probe.lookAt(target); probe.updateMatrixWorld();
      return corners.every(c => { const p = c.clone().project(probe); return Math.abs(p.x) < 0.95 && Math.abs(p.y) < 0.93 && p.z < 1; });
    };
    let lo = 10, hi = extent * 8;
    for (let i = 0; i < 40; i++) { const mid = (lo + hi) / 2; fits(mid) ? hi = mid : lo = mid; }
    return { pos: posAt(hi), target };
  }
  function flyTo(v, animate) {
    if (!animate || reduceMotion) { camera.position.copy(v.pos); controls.target.copy(v.target); controls.update(); needs = true; return; }
    tween = { t0: performance.now(), ms: 450, p0: camera.position.clone(), q0: controls.target.clone(), p1: v.pos, q1: v.target };
  }
  function azimuth() { return new THREE.Spherical().setFromVector3(camera.position.clone().sub(controls.target)).theta; }
  function tilt() { return new THREE.Spherical().setFromVector3(camera.position.clone().sub(controls.target)).phi; }
  // Fit & Center: back to the view the game starts with (starting tilt, north up, whole board).
  function fit(animate = true) { if (bounds) flyTo(viewFor(DEFAULT_TILT, 0), animate); savedView = null; }
  function topDown() {
    if (!bounds) return;
    if (tilt() < 0.05 && savedView) { flyTo(savedView, true); savedView = null; return; }   // T again: back
    savedView = { pos: camera.position.clone(), target: controls.target.clone() };
    const v = viewFor(TOP_TILT, azimuth());
    v.target.copy(controls.target); v.pos = new THREE.Vector3().setFromSphericalCoords(camera.position.distanceTo(controls.target) * 1.15, TOP_TILT, azimuth()).add(v.target);
    flyTo(v, true);
  }
  function zoomBy(f) {
    const off = camera.position.clone().sub(controls.target).multiplyScalar(f);
    const len = THREE.MathUtils.clamp(off.length(), controls.minDistance, controls.maxDistance);
    flyTo({ pos: controls.target.clone().add(off.setLength(len)), target: controls.target.clone() }, true);
  }
  function stepTween(now) {
    if (!tween) return;
    const t = Math.min(1, (now - tween.t0) / tween.ms), e = t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
    camera.position.lerpVectors(tween.p0, tween.p1, e);
    controls.target.lerpVectors(tween.q0, tween.q1, e);
    needs = true;
    if (t >= 1) tween = null;
  }
  // Keyboard: pan along the table relative to the view, Q/E turn, T top-down.
  const typing = () => { const a = document.activeElement; return a && /^(INPUT|SELECT|TEXTAREA)$/.test(a.tagName); };
  const PAN_KEYS = { w: [0, 1], arrowup: [0, 1], s: [0, -1], arrowdown: [0, -1], a: [-1, 0], arrowleft: [-1, 0], d: [1, 0], arrowright: [1, 0] };
  function onKeyDown(e) {
    if (!active || e.defaultPrevented || typing() || e.ctrlKey || e.metaKey || e.altKey || (opts.keysBlocked && opts.keysBlocked())) return;
    const k = e.key.toLowerCase();
    if (k === "t") { topDown(); e.preventDefault(); return; }
    if (PAN_KEYS[k] || k === "q" || k === "e") { keys.add(k); tween = null; e.preventDefault(); }
  }
  function onKeyUp(e) { keys.delete(e.key.toLowerCase()); }
  window.addEventListener("keydown", onKeyDown);
  window.addEventListener("keyup", onKeyUp);
  window.addEventListener("blur", () => keys.clear());
  function stepKeys(dt) {
    if (!keys.size) return;
    const dist = camera.position.distanceTo(controls.target);
    const fwd = controls.target.clone().sub(camera.position); fwd.y = 0;
    if (fwd.lengthSq() < 1e-6) fwd.set(-Math.sin(azimuth()), 0, -Math.cos(azimuth()));   // looking straight down
    fwd.normalize();
    const right = new THREE.Vector3().crossVectors(fwd, camera.up).normalize();
    let mx = 0, mz = 0;
    for (const k of keys) if (PAN_KEYS[k]) { mx += PAN_KEYS[k][0]; mz += PAN_KEYS[k][1]; }
    const move = right.multiplyScalar(mx).add(fwd.multiplyScalar(mz)).multiplyScalar(dist * 0.9 * dt);
    camera.position.add(move); controls.target.add(move);
    const turn = (keys.has("q") ? 1 : 0) - (keys.has("e") ? 1 : 0);
    if (turn) {
      const off = camera.position.clone().sub(controls.target).applyAxisAngle(new THREE.Vector3(0, 1, 0), turn * 1.4 * dt);
      camera.position.copy(controls.target).add(off);
    }
    needs = true;
  }

  // ---------- loop and sizing ----------
  function resize() {
    const w = container.clientWidth, h = container.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h, false);
    renderer.domElement.style.width = w + "px"; renderer.domElement.style.height = h + "px";
    labels.setSize(w, h);
    camera.aspect = w / h; camera.updateProjectionMatrix();
    needs = true;
  }
  new ResizeObserver(resize).observe(container);
  function loop(now) {
    raf = requestAnimationFrame(loop);
    const dt = Math.min(0.05, (now - (lastT || now)) / 1000); lastT = now;
    stepKeys(dt); stepTween(now);
    if (controls.update()) needs = true;
    processHover();
    stepCursor(now);
    if (needs) { needs = false; renderer.render(scene, camera); labels.render(scene, camera); }
  }
  function setActive(on) {
    if (on === active) return;
    active = on;
    if (on) { resize(); lastT = 0; needs = true; raf = requestAnimationFrame(loop); }
    else { cancelAnimationFrame(raf); keys.clear(); }
  }

  // Where a hex's centre is on screen (client pixels), e.g. to put a menu beside it.
  function screenOf(k) {
    const t = tiles[k];
    if (!t) return null;
    const r = renderer.domElement.getBoundingClientRect(), p = t.position.clone();
    p.y += TH.tile.height; p.project(camera);
    return { clientX: r.left + (p.x + 1) / 2 * r.width, clientY: r.top + (1 - p.y) / 2 * r.height };
  }

  return { setConfig, update, fit, topDown, zoomBy, setActive, screenOf,
           // for tests and debugging
           _debug: { scene, camera, controls, renderer, get tiles() { return tiles; }, pick, render: () => { renderer.render(scene, camera); labels.render(scene, camera); } } };
}
