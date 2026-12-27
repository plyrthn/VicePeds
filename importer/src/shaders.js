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
uniform sampler2D map, matcap;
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
      c = mix(c, with_, matcapAmount);
    }
    c += strength * pow(max(dot(m, normalize(vec3(0.3, 0.55, 0.9))), 0.0), power);
    c += rim * pow(1.0 - m.z, 3.0);
    c += glow * base.rgb;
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

// What the Unity material said, carried in the model file by tools/unity/build_glb.py.
async function fromPackage(material) {
  const said = material.userData || {};
  let matcap = null;
  if (said.matcap) {
    const image = new Image();
    // load events, not decode(): that one waits for ever while the window is in the background
    await new Promise((done) => {
      image.onload = () => done((matcap = texture(image)));
      image.onerror = done;
      image.src = said.matcap;
    });
  }
  return { shade: said.shade, glow: said.glow, matcap, mode: said.matcapMode, amount: said.matcapAmount };
}

export async function applyShader(renderer, meshes, id) {
  const look = LOOKS.find((l) => l.id === id) || LOOKS[0];
  const users = new Map(); // material -> [{ mesh, group }]
  for (const mesh of meshes) {
    const list = [].concat(mesh.material);
    list.forEach((m, i) => m && (users.get(m) || users.set(m, []).get(m)).push({ mesh, group: list.length > 1 ? i : -1 }));
  }
  const scene = new THREE.Scene(), camera = new THREE.Camera();
  for (const [material, parts] of users) {
    if (!originals.has(material)) originals.set(material, { map: material.map, normalMap: material.normalMap });
    const was = originals.get(material);
    if (material.map && material.map !== was.map) material.map.dispose();
    material.map = was.map;
    material.normalMap = look.flat ? null : was.normalMap;
    material.needsUpdate = true;
    const image = was.map?.image;
    if (look.id === "plain" || look.flat || !image?.width) continue;

    const own = look.id === "package" ? await fromPackage(material) : {};
    const [strength = 0, power = 1, rim = 0] = look.cap || [];
    const source = was.map.clone();
    source.colorSpace = THREE.NoColorSpace; // painted on the stored values, as they look
    source.needsUpdate = true;
    const uniforms = {
      map: { value: source }, matcap: { value: own.matcap }, hasMatcap: { value: own.matcap ? 1 : 0 }, matcapMode: { value: own.mode ?? 1 }, matcapAmount: { value: own.amount ?? 1 },
      tint: { value: new THREE.Vector3(1, 1, 1) }, shade: { value: new THREE.Vector3(...(own.shade || look.shade || [1, 1, 1])) },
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
    const map = was.map.clone();
    map.source = new THREE.Source(canvas);
    map.needsUpdate = true;
    material.map = map;
  }
}
