"""Runs in Blender: a .unitypackage in, the avatar as a .glb out, as the prefab shows it.
blender -b --factory-startup --disable-autoexec -P build_glb.py -- in.unitypackage out.glb [prefab guid]"""
import base64
import json
import os
import re
import struct
import sys
import tempfile

import bmesh
import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import package  # noqa: E402

BIGGEST = 2048  # the game's atlas is 2048
# see-through layers over the face: drawn solid, as the game draws everything, they would cover the eyes
OVERLAY = re.compile(r"eye.?shadow|highlight|overlay|emote|blush|tears?$|invisible", re.I)


def drop_slots(obj, slots):
    """Takes out the faces of the material slots in SLOTS."""
    if not slots:
        return
    mesh = bmesh.new()
    mesh.from_mesh(obj.data)
    bmesh.ops.delete(mesh, geom=[f for f in mesh.faces if f.material_index in slots], context="FACES")
    mesh.to_mesh(obj.data)
    mesh.free()


def say(kind, text):
    print(f"{kind} " + json.dumps({"text": text}), flush=True)


class Models:
    """Model files, each imported once."""

    def __init__(self, assets):
        self.assets, self.objects = assets, {}

    def load(self, guid):
        if guid not in self.objects:
            entry = self.assets[guid]
            if not entry["file"] or not entry["file"].endswith(".fbx"):
                raise package.Unreadable(f"{entry['path'] or guid} is not an FBX model (only FBX is read)")
            say("STEP", f"Reading {os.path.basename(entry['path'])}")
            before = set(bpy.data.objects)
            bpy.ops.import_scene.fbx(filepath=entry["file"], use_anim=False, ignore_leaf_bones=False)
            self.objects[guid] = [o for o in bpy.data.objects if o not in before]
        return self.objects[guid]

    def nodes(self, guid):
        """Unity's paths inside the model: objects, and the bones under an armature."""
        out = []

        def path_of(o):
            names = []
            while o:
                names.append(o.name.split(".00")[0])
                o = o.parent
            return "/".join(reversed(names))

        for o in self.load(guid):
            mesh = None
            if o.type == "MESH":
                mesh = "skinned" if o.find_armature() or o.data.shape_keys else "static"
            # Blender hangs a skinned mesh under its armature; in the file, and so in Unity, it stands beside it
            moved = o.type == "MESH" and o.parent and o.parent.type == "ARMATURE" and o.parent_type != "BONE"
            path = "/".join(p for p in (path_of(o.parent.parent), o.name.split(".00")[0]) if p) if moved else path_of(o)
            o["unity_path"] = path
            out.append({"path": path, "name": path.rpartition("/")[2], "mesh": mesh})
            if o.type == "ARMATURE":
                for b in o.data.bones:
                    names = [x.name for x in reversed([b, *b.parent_recursive])]
                    out.append({"path": "/".join([path, *names]), "name": b.name, "mesh": None})
        return out


def find_object(models, r, pkg):
    """The Blender mesh of one renderer."""
    meshes = [o for o in models.load(r["model"]) if o.type == "MESH"]
    if r["node"]:
        return next((o for o in meshes if o.get("unity_path") == r["node"]), None)
    # an unpacked renderer names its mesh by id
    for o in meshes:
        if package.xxh64(f"Type:Mesh->{o.name.split('.00')[0]}0".encode()) == r["mesh"]:
            return o
    return next((o for o in meshes if o.name.split(".00")[0] == r["name"]), None)


def image(path, colour):
    try:
        img = bpy.data.images.load(path, check_existing=True)
        if not img.size[0]:
            return None
    except RuntimeError:
        return None
    if max(img.size) > BIGGEST:
        k = BIGGEST / max(img.size)
        img.scale(max(1, int(img.size[0] * k)), max(1, int(img.size[1] * k)))
        img.pack()
    if not colour:
        img.colorspace_settings.name = "Non-Color"
    return img


def material(pkg, guid, made):
    if guid in made:
        return made[guid]
    info = pkg.material(guid) if guid in pkg.assets else None
    if not info:
        pkg.warn("A material isn't in the package: its part is left grey")
        made[guid] = None
        return None
    mat = bpy.data.materials.new(info["name"] or "material")
    mat.use_nodes = True
    mat.use_backface_culling = info["floats"].get("_Cull", 2) == 2
    tree = mat.node_tree
    bsdf = next(n for n in tree.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Roughness"].default_value = 0.8
    main = next((info["textures"][k] for k in ("_MainTex", "_BaseMap", "_BaseColorMap", "_MainTexture") if k in info["textures"]), None)
    tint = info["colors"].get("_Color", [1, 1, 1, 1])
    picture = main and image(main, True)
    if picture:
        tex = tree.nodes.new("ShaderNodeTexImage")
        tex.image = picture
        tree.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    else:
        bsdf.inputs["Base Color"].default_value = (*tint[:3], 1)
        if main:
            pkg.warn(f"{os.path.basename(main)} of {info['name']} can't be read")
    bumps = info["textures"].get("_BumpMap") or info["textures"].get("_NormalMap")
    picture = bumps and image(bumps, False)
    if picture:
        tex = tree.nodes.new("ShaderNodeTexImage")
        tex.image = picture
        normal = tree.nodes.new("ShaderNodeNormalMap")
        tree.links.new(tex.outputs["Color"], normal.inputs["Color"])
        tree.links.new(normal.outputs["Normal"], bsdf.inputs["Normal"])
    looks(mat, info)
    made[guid] = mat
    return mat


def looks(mat, info):
    """What the importer's "From its shader" look paints: lilToon's and Poiyomi's shadow colour, matcap and glow."""
    floats, colors, textures = info["floats"], info["colors"], info["textures"]
    shade = colors.get("_ShadowColor") or colors.get("_ShadowTint")
    if shade and (floats.get("_UseShadow") or floats.get("_ShadingEnabled")):
        mat["shade"] = shade[:3]
    if floats.get("_UseEmission") or floats.get("_EnableEmission"):
        mat["glow"] = [min(1.0, c) for c in colors.get("_EmissionColor", [0, 0, 0])[:3]]
    cap = textures.get("_MatCapTex") or textures.get("_Matcap")
    if cap and (floats.get("_UseMatCap") or floats.get("_MatcapEnable")):
        picture = image(cap, True)
        if picture:
            small = picture.copy()
            small.scale(256, 256)
            path = os.path.join(bpy.app.tempdir, "matcap.png")
            small.filepath_raw, small.file_format = path, "PNG"
            small.save()
            with open(path, "rb") as f:
                mat["matcap"] = "data:image/png;base64," + base64.b64encode(f.read()).decode()
            # lilToon's blend modes: 0 normal, 1 add, 2 screen, 3 multiply
            mat["matcapMode"] = int(floats.get("_MatCapBlendMode", 1 if floats.get("_MatcapAdd") else 3))
            tint = colors.get("_MatCapColor") or colors.get("_MatcapColor") or [1, 1, 1, 1]
            mat["matcapAmount"] = max(0.0, min(1.0, floats.get("_MatCapBlend", floats.get("_MatcapIntensity", 1)) * tint[3]))
            bpy.data.images.remove(small)


# VRChat's fifteen mouth shapes, in the order the descriptor lists them
VISEMES = "sil PP FF TH DD kk CH SS nn RR aa E ih oh ou".split()


def eyelid_index(settings):
    """Which shape of the eyelid mesh blinks: Unity writes the int list as hex, four bytes each, low byte first."""
    packed = settings.get("eyelidsBlendshapes")
    if isinstance(packed, str) and len(packed) >= 8:
        return int.from_bytes(bytes.fromhex(packed[:8]), "little", signed=True)
    return packed[0] if isinstance(packed, list) and packed else -1


def face_shapes(descriptor, objects):
    """{"vrc.blink" or "vrc.v_*": the avatar's own shape key}, as its descriptor says, else by name."""
    names = [k.name for o in objects.values() if o.data.shape_keys for k in o.data.shape_keys.key_blocks[1:]]
    said = descriptor.get("VisemeBlendShapes") or []
    out = {}
    for i, viseme in enumerate(VISEMES):
        own = said[i] if i < len(said) else None
        own = own if own in names else next((n for n in names if n.lower() == f"vrc.v_{viseme}".lower()), None)
        if own:
            out[f"vrc.v_{viseme.lower()}"] = {own: 1.0}
    settings = descriptor.get("customEyeLookSettings") or {}
    mesh = objects.get((settings.get("eyelidsSkinnedMesh") or {}).get("fileID"))
    index = eyelid_index(settings)
    if mesh and mesh.data.shape_keys and 0 <= index < len(mesh.data.shape_keys.key_blocks) - 1:
        out["vrc.blink"] = {mesh.data.shape_keys.key_blocks[index + 1].name: 1.0}
    else:
        own = next((n for n in names if re.fullmatch(r"(vrc\.)?(eye.?)?blink", n, re.I)), None)
        if own:
            out["vrc.blink"] = {own: 1.0}
    return out


def expressions(shapes, objects):
    """{"vrc.x_<clip>": {shape key: how much}} for the clips that pose shapes the avatar has."""
    names = {k.name for o in objects.values() if o.data.shape_keys for k in o.data.shape_keys.key_blocks[1:]}
    out = {}
    for clip, weights in shapes.items():
        mix = {k: w / 100 for k, w in weights.items() if k in names}
        name = "vrc.x_" + re.sub(r"\W+", "_", clip).strip("_")[:32]
        if mix and mix not in out.values() and len(out) < 24:
            out[name] = mix
    return out


def set_shapes(obj, weights, face):
    """The prefab's blend shape weights, baked into the mesh. Only the FACE shapes stay, for the blink and mouth."""
    keys = obj.data.shape_keys
    if not keys:
        return
    for i, key in enumerate(keys.key_blocks[1:]):
        w = weights[i] / 100 if i < len(weights) else 0
        key.slider_min, key.slider_max = min(key.slider_min, w), max(key.slider_max, w)
        key.value = w
    obj.active_shape_key_index = 0
    mixed = obj.shape_key_add(name="shown", from_mix=True)
    size = len(obj.data.vertices) * 3

    def read(key):
        values = [0.0] * size
        key.data.foreach_get("co", values)
        return values

    coords = read(mixed)
    moved = {}
    for name, mix in face.items():
        delta = None
        for own, amount in mix.items():
            key = keys.key_blocks.get(own)
            if key:
                part = [(a - b) * amount for a, b in zip(read(key), read(key.relative_key))]
                delta = part if delta is None else [a + b for a, b in zip(delta, part)]
        if delta and any(abs(d) > 1e-7 for d in delta):
            moved[name] = delta
    obj.shape_key_clear()
    obj.data.vertices.foreach_set("co", coords)
    if moved:
        obj.shape_key_add(name="Basis", from_mix=False)
        for name, delta in moved.items():
            key = obj.shape_key_add(name=name, from_mix=False)
            key.data.foreach_set("co", [c + d for c, d in zip(coords, delta)])
            key.value = 0  # or the export writes it switched on
    obj.data.update()


def one_armature(meshes):
    """Clothes with a skeleton of their own are moved onto the body's, matched by bone name as Modular Avatar does."""
    armatures = []
    for o in meshes:
        a = o.find_armature()
        if a and a not in armatures:
            armatures.append(a)
    if not armatures:
        return None
    main = max(armatures, key=lambda a: len(a.data.bones))
    for other in [a for a in armatures if a is not main]:
        to_main = main.matrix_world.inverted() @ other.matrix_world
        missing = [(b.name, b.parent.name if b.parent else None, to_main @ b.head_local, to_main @ b.tail_local,
                    (to_main @ b.matrix_local).to_3x3().normalized().col[2])
                   for b in other.data.bones if b.name not in main.data.bones]
        if missing:
            bpy.context.view_layer.objects.active = main
            bpy.ops.object.mode_set(mode="EDIT")
            for name, parent, head, tail, up in missing:
                bone = main.data.edit_bones.new(name)
                bone.head, bone.tail = head, tail
                bone.align_roll(up)
                if parent in main.data.edit_bones:
                    bone.parent = main.data.edit_bones[parent]
            bpy.ops.object.mode_set(mode="OBJECT")
        for o in meshes:
            for m in o.modifiers:
                if m.type == "ARMATURE" and m.object is other:
                    m.object = main
            if o.parent is other:
                world = o.matrix_world.copy()
                o.parent, o.matrix_world = main, world
    return main


def loose(obj, armature, hips, pkg):
    """A prop weighted only to bones outside the body: VRChat holds those with constraints, which don't come along."""
    if not armature or hips not in armature.data.bones:
        return False
    body = {hips} | {b.name for b in armature.data.bones[hips].children_recursive}
    used = {obj.vertex_groups[g.group].name for v in obj.data.vertices for g in v.groups if g.weight > 0.05}
    used &= {b.name for b in armature.data.bones}
    if not used or used & body:
        return False
    pkg.warn(f"{obj.name}: a prop that isn't attached to the body, so it's left out")
    bpy.data.objects.remove(obj, do_unlink=True)
    return True


def add_roles(path, roles):
    """Says which node is which humanoid bone, the way a VRM file does. The importer reads it."""
    data = open(path, "rb").read()
    length = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(data[20:20 + length])
    index = {n.get("name"): i for i, n in enumerate(doc.get("nodes", []))}
    bones = {role: {"node": index[bone]} for role, bone in roles.items() if bone in index}
    if not bones:
        return 0
    doc.setdefault("extensions", {})["VRMC_vrm"] = {"specVersion": "1.0", "humanoid": {"humanBones": bones}}
    doc.setdefault("extensionsUsed", []).append("VRMC_vrm")
    head = json.dumps(doc).encode()
    head += b" " * (-len(head) % 4)
    rest = data[20 + length:]
    with open(path, "wb") as f:
        f.write(struct.pack("<4sII", b"glTF", 2, 20 + len(head) + len(rest)) + struct.pack("<I4s", len(head), b"JSON") + head + rest)
    return len(bones)


def build(source, out, want, folder, parts=()):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    say("STEP", "Unpacking the package")
    assets = package.unpack(source, folder)
    models = Models(assets)
    pkg = package.Package(assets, models.nodes)
    found = pkg.avatars()
    if not found:
        raise package.Unreadable("no prefab or scene in this package has a VRChat avatar descriptor")
    guid = want if want in assets else found[0][0]
    say("STEP", f"Reading the avatar {os.path.basename(assets[guid]['path'])}")
    avatar = pkg.avatar(guid)

    keep, made, used, found_meshes = [], {}, set(), {}
    hidden_parts = sorted({r["name"] for r in avatar["renderers"] if not r["shown"] and r["model"] in assets})
    for r in avatar["renderers"]:
        if not r["shown"] and r["name"] not in parts:
            continue
        if not r["model"] or r["model"] not in assets:
            pkg.warn(f"{r['name']}: its mesh isn't a model file in the package, so it's left out")
            continue
        obj = find_object(models, r, pkg)
        if not obj:
            pkg.warn(f"{r['name']}: its mesh wasn't found in {assets[r['model']]['path']}")
            continue
        if obj in used:
            obj = obj.copy()
            obj.data = obj.data.copy()
            bpy.context.collection.objects.link(obj)
        used.add(obj)
        found_meshes[r["id"]] = obj
    face = face_shapes(avatar["descriptor"], found_meshes)
    if "vrc.blink" not in face:
        pkg.warn("No blink shape was found: the eyes won't blink")
    if not any(name.startswith("vrc.v_") for name in face):
        pkg.warn("No mouth shapes were found: the mouth won't follow your voice")
    shape_clips, switched = package.clips(assets)
    face.update(expressions(shape_clips, found_meshes))
    # what a clip switches, or the user turned on: tools/characters/parts.py makes a menu switch of the rigid ones
    marked = [found_meshes[r["id"]] for r in avatar["renderers"]
              if r["id"] in found_meshes and (r["name"] in switched or r["name"] in parts)]
    for r in avatar["renderers"]:
        obj = found_meshes.get(r["id"])
        if not obj:
            continue
        set_shapes(obj, r["weights"], face)
        if not obj.find_armature() and obj.parent_type != "BONE":
            pkg.warn(f"{r['name']} isn't attached to any bone (a prop held by a constraint or toggle), so it's left out")
            continue
        hidden = set()
        for i, slot in enumerate(obj.material_slots):
            own = slot.material.name.split(".00")[0] if slot.material else ""
            want = r["materials"][i] if i < len(r["materials"]) else None
            if want not in assets:
                want = pkg.material_by_name(own) if own else None
            info = want and pkg.material(want)
            name = info["name"] if info else own
            if OVERLAY.search(name) or (info and info["colors"].get("_Color", [1, 1, 1, 1])[3] < 0.05):
                hidden.add(i)
                pkg.warn(f"{name}: a see-through layer, left out")
                continue
            mat = material(pkg, want, made) if want else None
            if mat:
                slot.material = mat
            else:
                pkg.warn(f"{r['name']}: no material for {own or 'a slot'}, left plain")
        drop_slots(obj, hidden)
        keep.append(obj)
    if not keep:
        raise package.Unreadable("the avatar shows no meshes")

    main = one_armature(keep)
    roles = {}
    for r in avatar["renderers"]:
        if r["model"] in assets:
            for role, bone in pkg.humanoid(r["model"]).items():
                roles.setdefault(role, bone)
    keep = [o for o in keep if not loose(o, main, roles.get("hips"), pkg)]
    for o in keep:
        if o in marked:
            o.name = o.name[:56] + "~toggle"
    wanted = set(keep) | ({main} if main else set())
    for o in list(wanted):
        while o.parent:
            o = o.parent
            wanted.add(o)
    for o in [o for o in bpy.data.objects if o not in wanted]:
        bpy.data.objects.remove(o, do_unlink=True)

    say("STEP", "Writing the model")
    bpy.ops.export_scene.gltf(filepath=out, export_format="GLB", export_animations=False, export_morph=True, export_morph_normal=False,
                              export_image_format="AUTO", export_yup=True, export_extras=True)
    n = add_roles(out, roles)
    report = {"prefab": assets[guid]["path"], "avatars": [p for _, p in found], "meshes": sorted(o.name for o in keep),
              "materials": sorted(m.name for m in made.values() if m), "humanoidBones": n, "warnings": pkg.warnings, "physbones": avatar["physbones"], "hidden": hidden_parts,
              # breast bones are how a package says it wants the woman's skeleton
              "female": bool(main and any(re.search(r"breast|boob|bust|oppai|\u80f8|\u4e73", bone.name, re.I) for bone in main.data.bones))}
    with open(out + ".json", "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)
    for w in pkg.warnings:
        print("warning:", w)
    say("STEP", f"Done: {len(keep)} parts, {n} humanoid bones")


if __name__ == "__main__":
    args = sys.argv[sys.argv.index("--") + 1:]
    try:
        with tempfile.TemporaryDirectory() as temp:
            parts = json.loads(args[3]) if len(args) > 3 else []  # switched-off parts the user turned on
            build(args[0], args[1], args[2] if len(args) > 2 else None, temp, parts)
    except package.Unreadable as e:
        say("FAILED", str(e))
        sys.exit(1)
