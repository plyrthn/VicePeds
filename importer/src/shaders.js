// Shader looks. The game draws every custom character with one cloth material, so a toon or matcap shader can't go
// with the model. It can be painted into the colour image instead: each look is drawn in UV space on the GPU, shown at
// once, and exported and installed with the model. "As exported" puts the images back.
import * as THREE from "three";

export const LOOKS = [
  { id: "plain", label: "As exported" },
  { id: "package", label: "From its shader (shadow colour, matcap, glow)" },
  { id: "toon", label: "Toon shadows", shade: [0.72, 0.62, 0.72] },
  { id: "gloss", label: "Soft shine", cap: [0.55, 24, 0.0] },
  { id: "latex", label: "Latex", shade: [0.6, 0.55, 0.65], cap: [0.9, 90, 0.12] },
  { id: "metal", label: "Metal", metal: 1, cap: [0.8, 40, 0.25] },
  { id: "flat", label: "Flat (no surface bumps)", flat: true },
];

const VERTEX = `
varying vec2 vUv; varying vec3 vNormal;
void main() {
  vUv = uv;
  vNormal = normalize(mat3(modelMatrix) * normal);
  gl_Position = vec4(uv * 2.0 - 1.0, 0.0, 1.0);
}`;
// Painted light comes from the front and above, the same from behind, so a turned back isn't left black.
const FRAGMENT = `
uniform sampler2D map, matcap, capMask, glowMask;
uniform float capMasked, capInvert, glowMasked;
uniform vec3 tint, shade, glow;
uniform float useShade, hasMatcap, matcapMode, matcapAmount, strength, power, rim, metal, painting;
varying vec2 vUv; varying vec3 vNormal;
void main() {
  vec4 base = texture2D(map, vUv);
  vec3 c = base.rgb * tint;
  if (painting > 0.5) {
    vec3 n = normalize(vNormal);
    vec3 m = vec3(n.x, n.y, abs(n.z));
    float lit = dot(m, normalize(vec3(0.35, 0.6, 0.72)));
    c *= mix(vec3(1.0), shade, useShade * (1.0 - smoothstep(0.30, 0.42, lit)));
    if (metal > 0.5) c *= 0.45 + 0.9 * smoothstep(-0.2, 0.9, sin(n.y * 7.0 + n.x * 3.0) * 0.5 + m.z * 0.6);
    if (hasMatcap > 0.5) {
      vec3 cap = texture2D(matcap, vec2(n.x, -n.y) * 0.49 + 0.5).rgb;
      vec3 with_ = matcapMode < 0.5 ? cap : matcapMode < 1.5 ? c + cap : matcapMode < 2.5 ? c + cap - c * cap : c * cap;
      float where = capMasked > 0.5 ? texture2D(capMask, vUv).r : 1.0;
      if (capInvert > 0.5) where = 1.0 - where;
      c = mix(c, with_, matcapAmount * where);
    }
    c += strength * pow(max(dot(m, normalize(vec3(0.3, 0.55, 0.9))), 0.0), power);
    c += rim * pow(1.0 - m.z, 3.0);
    c += glow * base.rgb * (glowMasked > 0.5 ? texture2D(glowMask, vUv).r : 1.0);
  }
  gl_FragColor = vec4(c, base.a);
}`;

const originals = new WeakMap(); // material -> { map, normalMap }

function texture(image) {
  const t = new THREE.Texture(image);
  t.colorSpace = THREE.NoColorSpace;
  t.flipY = false;
  t.needsUpdate = true;
  return t;
}

async function load(url) {
  if (!url) return null;
  const image = new Image();
  // load events, not decode(): that one waits for ever while the window is in the background
  return new Promise((done) => {
    image.onload = () => done(texture(image));
    image.onerror = () => done(null);
    image.src = url;
  });
}

// What the Unity material said, carried in the model file by tools/unity/build_glb.py.
async function fromPackage(material) {
  const said = material.userData || {};
  return {
    shade: said.shade, glow: said.glow, mode: said.matcapMode, amount: said.matcapAmount, invert: said.matcapMaskInvert,
    matcap: await load(said.matcap), capMask: await load(said.matcapMask), glowMask: await load(said.glowMask),
  };
}

// The matcaps the model came with: name -> picture.
export function matcapsOf(meshes) {
  const found = new Map();
  for (const mesh of meshes)
    for (const m of [].concat(mesh.material)) if (m?.userData?.matcap) found.set(m.userData.matcapName || m.name, m.userData.matcap);
  return found;
}

export function materialsOf(meshes) {
  return [...new Set(meshes.flatMap((mesh) => [].concat(mesh.material)).filter(Boolean))];
}

// A part with no picture of its own still takes a look: it is painted on its plain colour.
function plainPicture(color) {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 512;
  const at = canvas.getContext("2d");
  at.fillStyle = color ? color.getStyle() : "#ffffff";
  at.fillRect(0, 0, 512, 512);
  const t = new THREE.CanvasTexture(canvas);
  t.colorSpace = THREE.SRGBColorSpace;
  t.flipY = false;
  return t;
}

// ID: the look for everything. CHOICES: material -> its own look id, or "cap:<matcap name>". ONLY: repaint just this one.
export async function applyShader(renderer, meshes, id, choices = new Map(), only = null, added = new Map()) {
  const users = new Map(); // material -> [{ mesh, group }]
  for (const mesh of meshes) {
    const list = [].concat(mesh.material);
    list.forEach((m, i) => m && (users.get(m) || users.set(m, []).get(m)).push({ mesh, group: list.length > 1 ? i : -1 }));
  }
  const caps = new Map([...matcapsOf(meshes), ...added]);
  const scene = new THREE.Scene(), camera = new THREE.Camera();
  for (const [material, parts] of users) {
    if (only && material !== only) continue;
    const choice = choices.get(material) || id;
    const cap = choice.startsWith("cap:") ? caps.get(choice.slice(4)) : null;
    const look = LOOKS.find((l) => l.id === choice) || (cap ? { id: "cap" } : LOOKS[0]);
    if (!originals.has(material)) originals.set(material, { map: material.map, normalMap: material.normalMap, color: material.color?.clone() });
    const was = originals.get(material);
    if (material.map && material.map !== was.map) material.map.dispose();
    material.map = was.map;
    if (was.color) material.color.copy(was.color);
    material.normalMap = look.flat ? null : was.normalMap;
    material.needsUpdate = true;
    if (look.id === "plain" || look.flat) continue;
    const base = was.map?.image?.width ? was.map : plainPicture(was.color);
    const image = base.image;

    const own = look.id === "package" ? await fromPackage(material) : cap ? { matcap: await load(cap), mode: 0 } : {};
    const [strength = 0, power = 1, rim = 0] = look.cap || [];
    const source = base.clone();
    source.colorSpace = THREE.NoColorSpace; // painted on the stored values, as they look
    source.needsUpdate = true;
    const uniforms = {
      map: { value: source }, matcap: { value: own.matcap }, hasMatcap: { value: own.matcap ? 1 : 0 }, matcapMode: { value: own.mode ?? 1 }, matcapAmount: { value: own.amount ?? 1 },
      tint: { value: new THREE.Vector3(1, 1, 1) }, shade: { value: new THREE.Vector3(...(own.shade || look.shade || [1, 1, 1])) },
      capMask: { value: own.capMask }, capMasked: { value: own.capMask ? 1 : 0 }, capInvert: { value: own.invert ? 1 : 0 },
      glowMask: { value: own.glowMask }, glowMasked: { value: own.glowMask ? 1 : 0 },
      glow: { value: new THREE.Vector3(...(own.glow || [0, 0, 0])) }, useShade: { value: own.shade || look.shade ? 1 : 0 },
      strength: { value: strength }, power: { value: power }, rim: { value: rim }, metal: { value: look.metal || 0 }, painting: { value: 0 },
    };
    const paint = (painting) =>
      new THREE.ShaderMaterial({ uniforms: { ...uniforms, painting: { value: painting } }, vertexShader: VERTEX, fragmentShader: FRAGMENT, side: THREE.DoubleSide, depthTest: false, depthWrite: false });
    const target = new THREE.WebGLRenderTarget(image.width, image.height, { depthBuffer: false });
    // First the whole image as it was, so the gaps between the pieces aren't left empty.
    const whole = new THREE.BufferGeometry();
    whole.setAttribute("position", new THREE.Float32BufferAttribute(new Float32Array(9), 3));
    whole.setAttribute("normal", new THREE.Float32BufferAttribute([0, 0, 1, 0, 0, 1, 0, 0, 1], 3));
    whole.setAttribute("uv", new THREE.Float32BufferAttribute([0, 0, 2, 0, 0, 2], 2));
    const under = new THREE.Mesh(whole, paint(0));
    under.frustumCulled = false;
    scene.add(under);
    const before = renderer.getRenderTarget(), clearing = renderer.autoClear;
    renderer.setRenderTarget(target);
    renderer.autoClear = false;
    renderer.render(scene, camera);
    scene.remove(under);
    for (const { mesh, group } of parts) {
      const geometry = new THREE.BufferGeometry();
      for (const name of ["position", "normal", "uv"]) geometry.setAttribute(name, mesh.geometry.attributes[name]);
      if (!geometry.attributes.uv || !geometry.attributes.normal) continue;
      const g = group >= 0 ? mesh.geometry.groups.find((x) => x.materialIndex === group) : null;
      geometry.setIndex(mesh.geometry.index);
      if (g) geometry.setDrawRange(g.start, g.count);
      const piece = new THREE.Mesh(geometry, paint(1));
      piece.frustumCulled = false;
      mesh.updateWorldMatrix(true, false);
      piece.matrixAutoUpdate = false;
      piece.matrix.copy(mesh.matrixWorld);
      scene.add(piece);
      renderer.render(scene, camera);
      scene.remove(piece);
      piece.material.dispose();
    }
    const pixels = new Uint8ClampedArray(image.width * image.height * 4);
    renderer.readRenderTargetPixels(target, 0, 0, image.width, image.height, pixels);
    renderer.setRenderTarget(before);
    renderer.autoClear = clearing;
    target.dispose();
    source.dispose();
    const canvas = document.createElement("canvas");
    canvas.width = image.width;
    canvas.height = image.height;
    canvas.getContext("2d").putImageData(new ImageData(pixels, image.width, image.height), 0, 0);
    const map = base.clone();
    map.source = new THREE.Source(canvas);
    map.needsUpdate = true;
    material.map = map;
    if (!was.map && material.color) material.color.set(0xffffff);
  }
}
