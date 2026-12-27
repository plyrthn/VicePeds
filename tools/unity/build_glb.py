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
from mathutils import Matrix, Vector
import numpy
from mathutils.bvhtree import BVHTree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mesh  # noqa: E402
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


def blend_as_fbx(path):
    """Unity reads a .blend by having Blender write it out as FBX, so do the same."""
    with bpy.data.libraries.load(path) as (source, loaded):
        loaded.objects = source.objects
    objects = [o for o in loaded.objects if o and o.type in ("MESH", "ARMATURE", "EMPTY")]
    for o in objects:
        bpy.context.scene.collection.objects.link(o)
    bpy.ops.object.select_all(action="DESELECT")
    for o in objects:
        o.hide_set(False)
        o.select_set(True)
    out = path + ".fbx"
    bpy.ops.export_scene.fbx(filepath=out, use_selection=True, bake_anim=False, add_leaf_bones=False)
    for o in [o for o in loaded.objects if o]:
        bpy.data.objects.remove(o, do_unlink=True)
    bpy.data.orphans_purge(do_recursive=True)  # or the import renames everything to name.001
    return out


class Models:
    """Model files, each imported once."""

    def __init__(self, assets):
        self.assets, self.objects = assets, {}

    def load(self, guid):
        if guid not in self.objects:
            entry = self.assets[guid]
            file = entry["file"] or ""
            if not file.endswith((".fbx", ".blend")):
                # one odd accessory must not stop the whole avatar
                say("STEP", f"Skipping {entry['path'] or guid}: only FBX and Blender models are read")
                self.objects[guid] = []
                return []
            say("STEP", f"Reading {os.path.basename(entry['path'])}")
            if file.endswith(".blend"):
                file = blend_as_fbx(file)
            before = set(bpy.data.objects)
            bpy.ops.import_scene.fbx(filepath=file, use_anim=False, ignore_leaf_bones=False)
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


def asset_mesh(assets, r, pkg):
    """A mesh saved as a Unity .asset, hung on whichever loaded skeleton has its bones."""
    path = assets[r["model"]]["file"]
    if not path:
        return None
    say("STEP", f"Reading {os.path.basename(assets[r['model']]['path'])}")
    with open(path, encoding="utf-8", errors="replace") as f:
        data = mesh.read(f.read())
    armatures = [o for o in bpy.data.objects if o.type == "ARMATURE"]
    if not data or not armatures or not data["joints"]:
        return None
    # a prefab that only changes some of a model's bones leaves the rest unnamed here
    bones = (r["bones"] + [""] * len(data["bindposes"]))[:len(data["bindposes"])]
    armature = max(armatures, key=lambda a: (sum(b in a.data.bones for b in bones), len(a.data.bones)))
    # where the mesh's space lies in Blender's: fit each bone's place in the bind pose onto the loaded bone
    origins = [numpy.linalg.inv(numpy.array(m).reshape(4, 4))[:3, 3] for m in data["bindposes"]]
    pairs = [(p, armature.matrix_world @ armature.data.bones[b].head_local)
             for b, p in zip(bones, origins) if b in armature.data.bones]
    if len(pairs) < 4:
        return None
    ours = numpy.array([[*p, 1] for p, _ in pairs])
    theirs = numpy.array([list(q) for _, q in pairs])
    use = numpy.ones(len(pairs), bool)
    for _ in range(4):  # bones that were moved in the prefab don't get a say
        fit, _, rank, _ = numpy.linalg.lstsq(ours[use], theirs[use], rcond=None)
        off = numpy.linalg.norm(ours @ fit - theirs, axis=1)
        use = off <= max(0.005, float(numpy.median(off)) * 3)
    if rank < 4:
        return None
    linear, shift = fit[:3].T, fit[3]
    if numpy.median(off) > 0.02:
        pkg.warn(f"{r['name']}: its bones don't line up well with the skeleton, check how it sits")

    # an unnamed bone is the one that sits where its bind pose says
    heads = numpy.array([list(armature.matrix_world @ b.head_local) for b in armature.data.bones])
    for i, name in enumerate(bones):
        if not name:
            bones[i] = armature.data.bones[int(numpy.linalg.norm(heads - (linear @ origins[i] + shift), axis=1).argmin())].name
    positions = numpy.array(data["positions"]) @ linear.T + shift
    triangles = [(t, i) for i, part in enumerate(data["submeshes"]) for t in part if len(set(t)) == 3]
    faces = numpy.array([t for t, _ in triangles])
    normals = None
    if data["normals"]:
        normals = numpy.array(data["normals"]) @ numpy.linalg.inv(linear)
        normals /= numpy.maximum(numpy.linalg.norm(normals, axis=1), 1e-12)[:, None]
        # the two engines wind faces their own way: turn them until they agree with the normals
        a, b, c = (positions[faces[:, k]] for k in range(3))
        if (numpy.cross(b - a, c - a) * normals[faces[:, 0]]).sum(axis=1).mean() < 0:
            faces = faces[:, ::-1]
    me = bpy.data.meshes.new(r["name"])
    me.from_pydata(positions.tolist(), [], faces.tolist())
    for _ in data["submeshes"]:
        me.materials.append(None)
    me.polygons.foreach_set("material_index", [i for _, i in triangles])
    if data["uvs"]:
        layer = me.uv_layers.new(name="UVMap")
        uvs = data["uvs"]
        layer.data.foreach_set("uv", [x for loop in me.loops for x in uvs[loop.vertex_index]])
    if normals is not None:
        me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
        me.normals_split_custom_set_from_vertices(normals.tolist())
    obj = bpy.data.objects.new(r["name"], me)
    bpy.context.scene.collection.objects.link(obj)
    groups = {}
    for v, (joints, weights) in enumerate(zip(data["joints"], data["weights"])):
        for joint, weight in zip(joints, weights):
            name = bones[int(joint)] if int(joint) < len(bones) else ""
            if weight > 0 and name:
                if name not in groups:
                    groups[name] = obj.vertex_groups.new(name=name)
                groups[name].add([v], weight, "ADD")
    obj.parent = armature
    obj.matrix_parent_inverse = armature.matrix_world.inverted()
    obj.modifiers.new("Armature", "ARMATURE").object = armature
    if data["shapes"]:
        obj.shape_key_add(name="Basis", from_mix=False)
        for name, offsets in data["shapes"]:
            key = obj.shape_key_add(name=name, from_mix=False)
            coords = positions.copy()
            if offsets:
                index = [i for i in offsets if i < len(coords)]
                coords[index] += numpy.array([offsets[i] for i in index]) @ linear.T
            key.data.foreach_set("co", coords.ravel().tolist())
    return obj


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
    cap = info["textures"].get("_Matcap")
    # a logo whose matcap replaces the colour outright: its picture never shows, the matcap is its colour
    if (cap and logo(info) and masked(info) and info["floats"].get("_MatcapEnable") and info["floats"].get("_MatcapReplace", 0) >= 0.9
            and image(cap, True)):
        small = image(cap, True).copy()
        small.scale(64, 64)
        pixels = numpy.array(small.pixels[:]).reshape(64, 64, 4)[32:52, 20:44, :3].mean(axis=(0, 1))  # its face, above the middle
        bpy.data.images.remove(small)
        picture, main = None, None
        tint = [float(c) ** 2.2 for c in pixels] + [1.0]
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
    looks(mat, info, pkg.assets)
    made[guid] = mat
    return mat


def masked(info):
    """The alpha mask that cuts this material's shape out, if it has one."""
    floats = info["floats"]
    if floats.get("_Mode", floats.get("_TransparentMode", 0)) and floats.get("_MainAlphaMaskMode", floats.get("_AlphaMaskMode", 0)):
        return info["textures"].get("_AlphaMask")
    return None


def cut(obj, shapes):
    """The game draws everything solid, so a cut-out layer is cut into the geometry. SHAPES: {slot: (mask file, the material's numbers)}."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    uv = bm.loops.layers.uv.active
    for slot, (file, floats) in shapes.items():
        picture = image(file, False)
        if not uv or not picture:
            continue
        width, height = picture.size
        pixels = numpy.array(picture.pixels[:], dtype=numpy.float32).reshape(height, width, picture.channels)[:, :, 0]

        if floats.get("_AlphaMaskInvert"):
            pixels = 1 - pixels
        pixels = pixels + floats.get("_AlphaMaskValue", 0)
        cutoff = floats.get("_Cutoff", 0.5)

        def shows(at):
            return pixels[int(at.y % 1 * (height - 1)), int(at.x % 1 * (width - 1))] >= cutoff

        spread = numpy.random.default_rng(0).random((40, 2))  # points tried inside each face

        def crossed(face):
            corners = [loop[uv].uv for loop in face.loops]
            seen = {shows(c) for c in corners}
            for k in range(1, len(corners) - 1):
                for u, v in spread:
                    u, v = (1 - u, 1 - v) if u + v > 1 else (u, v)
                    seen.add(shows(corners[0] + (corners[k] - corners[0]) * u + (corners[k + 1] - corners[0]) * v))
            return len(seen) > 1

        start = len(bm.faces)
        for _ in range(9):
            # only along the mask's own edge: the rest of the layer stays as coarse as it was
            edges = list({loop.edge for f in bm.faces if f.material_index == slot and crossed(f) for loop in f.loops
                          if (loop[uv].uv - loop.link_loop_next[uv].uv).length > 0.003})
            if not edges or len(bm.faces) - start > 30000:
                break
            bmesh.ops.subdivide_edges(bm, edges=edges, cuts=1, use_grid_fill=True)

        gone = [f for f in bm.faces if f.material_index == slot
                and not shows(sum((l[uv].uv for l in f.loops), Vector((0, 0))) / len(f.loops))]
        bmesh.ops.delete(bm, geom=gone, context="FACES")
        # a hair's width out, so it doesn't fight the layer it lies on
        bm.normal_update()
        for v in {v for f in bm.faces if f.material_index == slot for v in f.verts}:
            out = v.normal * 0.002 / max(obj.matrix_world.to_scale())
            for layer in bm.verts.layers.shape.values():
                v[layer] += out
            v.co += out
    bm.to_mesh(obj.data)
    bm.free()


def cull(meshes, main, head):
    """Takes out skin and cloth that lies right under another layer: hidden anyway, and it pokes through in motion."""
    above = {head} | {b.name for b in main.data.bones[head].children_recursive} if head in main.data.bones else set()
    on_head, trees, world = {}, {}, {}
    for o in meshes:
        groups = [g.name for g in o.vertex_groups]
        on_head[o] = [bool(v.groups) and groups[max(v.groups, key=lambda g: g.weight).group] in above for v in o.data.vertices]
        world[o] = [o.matrix_world @ v.co for v in o.data.vertices]
        faces = [list(p.vertices) for p in o.data.polygons if not all(on_head[o][i] for i in p.vertices)]
        if faces:
            trees[o] = BVHTree.FromPolygons(world[o], faces)
    gone = {}
    for o in meshes:
        turn = o.matrix_world.to_3x3().inverted().transposed()
        covered = []
        for i, v in enumerate(o.data.vertices):
            out = (turn @ v.normal).normalized()
            covered.append(not on_head[o][i] and any(
                tree.ray_cast(world[o][i] + out * 0.0003, out, 0.015)[0] for other, tree in trees.items() if other is not o))
        # one ring in from the edge of what is covered, so no hole shows at a hem
        near = list(covered)
        for p in o.data.polygons:
            if not all(covered[i] for i in p.vertices):
                for i in p.vertices:
                    near[i] = False
        gone[o] = [p.index for p in o.data.polygons if all(near[i] for i in p.vertices)]
    for o, faces in gone.items():
        if faces:
            bm = bmesh.new()
            bm.from_mesh(o.data)
            bm.faces.ensure_lookup_table()
            bmesh.ops.delete(bm, geom=[bm.faces[i] for i in faces], context="FACES")
            bm.to_mesh(o.data)
            bm.free()
    return sum(map(len, gone.values()))


def logo(info):
    """A mask that keeps only a little of its layer draws a logo or a decal, not a garment."""
    picture = image(masked(info), False) if masked(info) else None
    if not picture:
        return False
    small = picture.copy()
    small.scale(128, 128)
    values = numpy.array(small.pixels[:]).reshape(128, 128, 4)[:, :, 0]
    bpy.data.images.remove(small)
    if info["floats"].get("_AlphaMaskInvert"):
        values = 1 - values
    return (values + info["floats"].get("_AlphaMaskValue", 0) >= info["floats"].get("_Cutoff", 0.5)).mean() < 0.3


def data_url(picture, size):
    small = picture.copy()
    small.scale(size, size)
    path = os.path.join(bpy.app.tempdir, "look.png")
    small.filepath_raw, small.file_format = path, "PNG"
    small.save()
    bpy.data.images.remove(small)
    with open(path, "rb") as f:
        return "data:image/png;base64," + base64.b64encode(f.read()).decode()


def looks(mat, info, assets_of):
    """What the importer's "From its shader" look paints: lilToon's and Poiyomi's shadow colour, matcap and glow."""
    floats, colors, textures = info["floats"], info["colors"], info["textures"]
    shade = colors.get("_ShadowColor") or colors.get("_ShadowTint")
    if shade and (floats.get("_UseShadow") or floats.get("_ShadingEnabled")):
        mat["shade"] = shade[:3]
    if floats.get("_UseEmission") or floats.get("_EnableEmission"):
        strength = floats.get("_EmissionStrength", 1)
        glow = [min(1.0, c * strength) for c in colors.get("_EmissionColor", [0, 0, 0])[:3]]
        if any(glow):
            mat["glow"] = glow
            where = textures.get("_EmissionMask") or textures.get("_EmissionBlendMask")
            picture = where and image(where, False)
            if picture:
                mat["glowMask"] = data_url(picture, 512)
    cap = textures.get("_MatCapTex") or textures.get("_Matcap")
    if cap and (floats.get("_UseMatCap") or floats.get("_MatcapEnable")):
        picture = image(cap, True)
        if picture:
            mat["matcap"] = data_url(picture, 256)
            mat["matcapName"] = os.path.splitext(os.path.basename(cap))[0]
            for guid, asset in assets_of.items():  # the file in the package is named by id: show the project's name
                if asset["file"] == cap:
                    mat["matcapName"] = os.path.splitext(os.path.basename(asset["path"]))[0]
            # lilToon's blend modes: 0 normal, 1 add, 2 screen, 3 multiply. Poiyomi says each as an amount.
            replace, add, multiply = (floats.get(k, 0) for k in ("_MatcapReplace", "_MatcapAdd", "_MatcapMultiply"))
            if "_MatCapBlendMode" in floats:
                mode, amount = int(floats["_MatCapBlendMode"]), floats.get("_MatCapBlend", 1)
            elif replace >= 0.5:
                mode, amount = 0, replace
            else:
                mode, amount = (1, add) if add else (3, multiply) if multiply else (0, replace)
            tint = colors.get("_MatCapColor") or colors.get("_MatcapColor") or [1, 1, 1, 1]
            mat["matcapMode"], mat["matcapAmount"] = mode, max(0.0, min(1.0, amount * tint[3]))
            where = textures.get("_MatcapMask") or textures.get("_MatCapBlendMask")
            picture = where and image(where, False)
            if picture:
                mat["matcapMask"] = data_url(picture, 512)
                mat["matcapMaskInvert"] = bool(floats.get("_MatcapMaskInvert"))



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


# which of the plugin's springs a PhysBone chain speaks for, by the name of its root bone
JIGGLES = {"breast": re.compile(r"breast|boob|bust|oppai|\u80f8|\u4e73", re.I),
           "butt": re.compile(r"(?<!\w)butt|glute|bum(?![a-z])|\u5c3b", re.I),
           "hair": re.compile(r"hair|pony|ahoge|bangs|fringe|braid|\u9aea|\u9aee", re.I)}


def jiggle_settings(swings):
    """{"breast" | "butt" | "hair": the middle value of each PhysBone setting of the chains that belong there}."""
    out = {}
    for part, name in JIGGLES.items():
        mine = [s for s in swings if name.search(s["root"])]
        if mine:
            keys = {k for s in mine for k in s if k != "root"}
            out[part] = {k: sorted(s[k] for s in mine if k in s)[sum(k in s for s in mine) // 2] for k in keys}
    return out


def fits(other, main):
    """An outfit's skeleton shares the body's bones by name and place. A pet or a gadget may only share names."""
    shared = [(b, main.data.bones[b.name]) for b in other.data.bones if b.name in main.data.bones]
    close = sum((other.matrix_world @ a.head_local - main.matrix_world @ b.head_local).length < 0.15 for a, b in shared)
    return close > 0 and close * 2 >= len(shared)


# HumanBodyBones numbers to the role names a model's avatar setup uses
HUMAN = {0: "hips", 7: "spine", 8: "chest", 9: "neck", 10: "head", 11: "leftShoulder", 12: "rightShoulder",
         13: "leftUpperArm", 14: "rightUpperArm", 15: "leftLowerArm", 16: "rightLowerArm", 17: "leftHand", 18: "rightHand",
         1: "leftUpperLeg", 2: "rightUpperLeg", 3: "leftLowerLeg", 4: "rightLowerLeg", 5: "leftFoot", 6: "rightFoot", 54: "upperChest"}


def hang(parts, main, roles, pkg):
    """Hair, glasses and props with no skeleton in common with the body: put them where the prefab shows them and tie
    them to the bone they are linked to or sit under. PARTS: {mesh object: its renderer}."""
    to_blender = Matrix(((-1, 0, 0, 0), (0, 0, -1, 0), (0, 1, 0, 0), (0, 0, 0, 1)))
    hung, placed = [], {}
    for obj, r in parts.items():
        armature = obj.find_armature()
        if armature is main or (armature and fits(armature, main)) or (not armature and obj.parent_type == "BONE"):
            continue
        bone = roles.get(HUMAN.get(r["link"])) or next((n for n in r["above"] if n in main.data.bones), None)
        if not bone or bone not in main.data.bones:
            continue
        place = to_blender @ Matrix(r["world"]) @ to_blender.inverted()
        if armature and armature not in placed:
            # a file modelled at head height, put under the head, would count that height twice
            middle = sum((obj.matrix_world @ Vector(c) for c in obj.bound_box), Vector()) / 8
            target = main.matrix_world @ main.data.bones[bone].head_local
            if (place @ middle - target).length > 0.6:
                place = place @ Matrix.Translation(-armature.matrix_world.translation)
            placed[armature] = (bone, place)
            armature.matrix_world = place @ armature.matrix_world  # its meshes follow
            for b in list(armature.data.bones):
                if b.name in main.data.bones:
                    b.name = f"{armature.name[:20]}_{b.name}"[:63]  # its vertex groups follow
            bpy.context.view_layer.update()
        world = obj.matrix_world.copy() if armature else place @ obj.matrix_world
        obj.parent = None
        obj.data.transform(world, shape_keys=True)
        if world.determinant() < 0:
            obj.data.flip_normals()
        obj.matrix_world = Matrix()
        if not armature:
            obj.vertex_groups.clear()
            obj.vertex_groups.new(name=bone).add(range(len(obj.data.vertices)), 1.0, "REPLACE")
            obj.modifiers.new("Armature", "ARMATURE").object = main
        obj.parent = armature or main
        obj.matrix_parent_inverse = obj.parent.matrix_world.inverted()
        hung.append(obj)
    bpy.context.view_layer.update()
    return hung, {a: bone for a, (bone, _) in placed.items()}


def one_armature(meshes, pkg, hanging={}):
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
        if other not in hanging and not fits(other, main):
            for o in [o for o in meshes if o.find_armature() is other]:
                pkg.warn(f"{o.name}: it has a skeleton of its own that doesn't match the body's, so it's left out")
                meshes.remove(o)
            continue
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
                if parent and parent in main.data.edit_bones:
                    bone.parent = main.data.edit_bones[parent]
                elif other in hanging:
                    bone.parent = main.data.edit_bones[hanging[other]]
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
        saved = assets[r["model"]]["path"].lower().endswith(".asset")
        obj = asset_mesh(assets, r, pkg) if saved else find_object(models, r, pkg)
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
        hidden, shapes = set(), {}
        filled = {p.material_index for p in obj.data.polygons}
        for i, slot in enumerate(obj.material_slots):
            if i not in filled:
                continue  # an empty slot: nothing to colour, nothing to warn about
            own = slot.material.name.split(".00")[0] if slot.material else ""
            want = r["materials"][i] if i < len(r["materials"]) else None
            if want not in assets:
                want = pkg.material_by_name(own) if own else None
            info = want and pkg.material(want)
            name = info["name"] if info else own
            # drawn after everything else and with no picture of its own: a lens or an effect, not a surface
            glass = info and info["queue"] >= 3000 and "_MainTex" not in info["textures"]
            if OVERLAY.search(name) or glass or (info and info["colors"].get("_Color", [1, 1, 1, 1])[3] < 0.05):
                hidden.add(i)
                pkg.warn(f"{name}: a see-through layer, left out")
                continue
            if info and masked(info):
                shapes[i] = (masked(info), info["floats"])
            mat = material(pkg, want, made) if want else None
            if mat:
                slot.material = mat
            else:
                pkg.warn(f"{r['name']}: no material for {own or 'a slot'}, left plain")
        cut(obj, shapes)
        drop_slots(obj, hidden)
        keep.append(obj)
    if not keep:
        raise package.Unreadable("the avatar shows no meshes")

    parts_of = {found_meshes[r["id"]]: r for r in avatar["renderers"] if found_meshes.get(r["id"]) in keep}
    roles = {}
    for r in avatar["renderers"]:
        if r["model"] in assets:
            for role, bone in pkg.humanoid(r["model"]).items():
                roles.setdefault(role, bone)
    skeletons = [a for a in (o.find_armature() for o in keep) if a]
    hanging = {}
    if skeletons:
        _, hanging = hang(parts_of, max(skeletons, key=lambda a: len(a.data.bones)), roles, pkg)
    for o in [o for o in keep if not o.find_armature() and o.parent_type != "BONE"]:
        pkg.warn(f"{parts_of[o]['name']} isn't attached to any bone (a prop held by a constraint or toggle), so it's left out")
        keep.remove(o)
    bpy.context.view_layer.update()
    for o in [o for o in keep if max(o.dimensions) > 2.5]:  # a stage or a world effect, not something worn
        pkg.warn(f"{parts_of[o]['name']} is far bigger than a person, so it's left out")
        keep.remove(o)
    main = one_armature(keep, pkg, hanging)
    keep = [o for o in keep if not loose(o, main, roles.get("hips"), pkg)]
    if main:
        say("STEP", "Cutting what is hidden under other layers")
        say("STEP", f"{cull(keep, main, roles.get('head'))} hidden faces cut")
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

    swings = jiggle_settings(avatar["swings"])
    if swings:
        for m in made.values():  # on the materials, as those come through the importer into the game's build
            if m:
                m["jiggle"] = swings
    say("STEP", "Writing the model")
    bpy.ops.export_scene.gltf(filepath=out, export_format="GLB", export_animations=False, export_morph=True, export_morph_normal=False,
                              export_image_format="AUTO", export_yup=True, export_extras=True)
    n = add_roles(out, roles)
    report = {"prefab": assets[guid]["path"], "avatars": [p for _, p in found], "meshes": sorted(o.name for o in keep),
              "materials": sorted(m.name for m in made.values() if m), "humanoidBones": n, "warnings": pkg.warnings, "physbones": avatar["physbones"], "jiggle": swings, "hidden": hidden_parts,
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
