// The Looks panel: a look for each material, and one box that sets them all.
import * as THREE from "three";
import { LOOKS, applyShader, materialsOf, matcapsOf } from "./shaders.js";

const $ = (id) => document.getElementById(id);

// ctx: { viewer, source(), status(text, isError), changed(), opened() }
export function lookPanel(ctx) {
  const choices = new Map(); // material -> look id, only where it differs from the one for all
  const added = new Map(); // matcaps the user loaded: name -> picture
  const caps = () => new Map([...matcapsOf(ctx.source()?.meshes || []), ...added]);
  let all = "plain", busy = false, chosen = null;

  const options = (select, now) => {
    for (const l of LOOKS) select.add(new Option(l.label, l.id));
    for (const name of caps().keys()) select.add(new Option(`Matcap: ${name}`, `cap:${name}`));
    select.value = now;
  };

  function thumb(material) {
    const canvas = document.createElement("canvas"), at = canvas.getContext("2d");
    canvas.width = canvas.height = 34;
    const image = material.map?.image;
    if (image?.width) at.drawImage(image, 0, 0, 34, 34);
    else (at.fillStyle = material.color?.getStyle() || "#fff"), at.fillRect(0, 0, 34, 34);
    return canvas;
  }

  function show() {
    if ($("lookPanel").classList.contains("hidden")) return;
    const top = $("lookAll");
    top.length = 0;
    options(top, all);
    top.disabled = busy;
    $("lookBalls").replaceChildren(
      ...[...caps()].map(([name, url]) => {
        const ball = document.createElement("img");
        ball.src = url;
        ball.title = name;
        ball.onclick = () => {
          if (busy) return;
          if (!chosen) return panel.all(`cap:${name}`);
          choices.set(chosen, `cap:${name}`);
          paint(chosen);
        };
        return ball;
      }),
    );
    $("lookParts").replaceChildren(
      ...materialsOf(ctx.source()?.meshes || []).map((material) => {
        const row = document.createElement("div"), label = document.createElement("span"), select = document.createElement("select");
        row.className = "part" + (material === chosen ? " chosen" : "");
        label.textContent = label.title = material.name || "Unnamed";
        options(select, choices.get(material) || all);
        select.disabled = busy;
        select.onchange = () => {
          choices.set(material, select.value);
          paint(material);
        };
        row.append(thumb(material), label, select);
        row.onclick = (e) => {
          if (e.target === select) return;
          chosen = chosen === material ? null : material;
          show();
        };
        return row;
      }),
    );
    $("lookParts").querySelector(".chosen")?.scrollIntoView({ block: "nearest" });
  }

  async function paint(only) {
    const src = ctx.source();
    if (!src || busy) return;
    busy = true;
    show();
    ctx.status("Painting the look…");
    try {
      await applyShader(ctx.viewer.renderer, src.meshes, all, choices, only, added);
      ctx.changed();
      ctx.status("Look changed. Export or install to keep it.");
    } catch (e) {
      console.error(e);
      ctx.status(`The look couldn\'t be painted: ${e.message}`, true);
    } finally {
      busy = false;
      show();
    }
  }

  const panel = {
    // One look on everything, forgetting what was set per material.
    all(id) {
      all = id;
      choices.clear();
      return paint(null);
    },
    reset() {
      choices.clear();
      all = "plain";
      chosen = null;
      $("look").value = all;
      show();
    },
    close: () => $("lookPanel").classList.add("hidden"),
    toggle() {
      if (!$("lookPanel").classList.toggle("hidden")) ctx.opened(), show();
    },
  };
  $("lookAdd").onclick = () => $("lookFiles").click();
  $("lookFiles").onchange = async () => {
    for (const file of $("lookFiles").files) {
      const url = await new Promise((done) => {
        const reader = new FileReader();
        reader.onload = () => done(reader.result);
        reader.readAsDataURL(file);
      });
      added.set(file.name.replace(/\.[^.]+$/, ""), url);
    }
    $("lookFiles").value = "";
    show();
  };
  $("looks").onclick = panel.toggle;
  $("lookClose").onclick = panel.close;
  $("lookAll").onchange = () => {
    $("look").value = $("lookAll").value;
    panel.all($("lookAll").value);
  };

  // A click on the model finds its material in the list.
  let down = null;
  const view = ctx.viewer.container;
  view.addEventListener("pointerdown", (e) => (down = e.button === 0 ? [e.clientX, e.clientY] : null));
  view.addEventListener("pointerup", (e) => {
    if ($("lookPanel").classList.contains("hidden") || !down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 4) return;
    const box = view.getBoundingClientRect(), ray = new THREE.Raycaster(), viewer = ctx.viewer;
    ray.setFromCamera(new THREE.Vector2(((e.clientX - box.left) / box.width) * 2 - 1, 1 - ((e.clientY - box.top) / box.height) * 2), viewer.camera);
    const holder = viewer.fittedHolder.visible && viewer.fittedHolder.children.length ? viewer.fittedHolder : viewer.originalHolder;
    const hit = ray.intersectObject(holder, true).find((h) => h.object.isMesh && h.object.visible);
    if (!hit) return;
    const m = Array.isArray(hit.object.material) ? hit.object.material[hit.face?.materialIndex ?? 0] : hit.object.material;
    const all_ = materialsOf(ctx.source()?.meshes || []);
    chosen = all_.find((x) => x === m) || all_.find((x) => x.name === m?.name) || null;
    show();
  });
  return panel;
}
