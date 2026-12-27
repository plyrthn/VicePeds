"""Reads a .unitypackage without Unity: unpacks it, reads Unity's YAML, and works out which renderers an avatar
prefab really shows, with their materials and blend shape weights. Standard library only."""
import json
import os
import re
import struct
import sys
import tarfile

WANTED = (".fbx", ".blend", ".asset", ".prefab", ".unity", ".mat", ".png", ".jpg", ".jpeg", ".tga", ".psd", ".tif", ".tiff", ".bmp", ".exr", ".dds", ".anim")
GUID = re.compile(r"^[0-9a-f]{32}$")
MOST_BYTES = 6 << 30
GAMEOBJECT, TRANSFORM, MESHRENDERER, MESHFILTER, SKINNED, BEHAVIOUR, INSTANCE, RECT = 1, 4, 23, 33, 137, 114, 1001, 224
MASK = 0x7FFFFFFFFFFFFFFF


class Unreadable(Exception):
    pass


# ---------- the package ----------
def unpack(path, folder):
    """{guid: {"path": name in the project, "file": where it is now or None, "meta": text}}. Nothing is written under a
    name the package chooses: every file is <guid><extension> in FOLDER."""
    found, total = {}, 0
    try:
        with tarfile.open(path, "r|gz") as tar:
            for member in tar:
                parts = member.name.removeprefix("./").split("/")
                if len(parts) != 2 or not GUID.match(parts[0]) or not member.isfile():
                    continue
                guid, kind = parts
                if kind not in ("asset", "asset.meta", "pathname"):
                    continue
                total += member.size
                if total > MOST_BYTES:
                    raise Unreadable("the package unpacks to more than 6 GB")
                entry = found.setdefault(guid, {"path": "", "file": None, "meta": ""})
                stream = tar.extractfile(member)
                if kind == "asset.meta":
                    entry["meta"] = stream.read().decode("utf-8", "replace")
                elif kind == "pathname":
                    entry["path"] = stream.read().decode("utf-8", "replace").split("\n")[0].strip()
                else:
                    # the name may come after the file: keep every asset, sort it out below
                    out = os.path.join(folder, guid)
                    with open(out, "wb") as f:
                        while chunk := stream.read(1 << 20):
                            f.write(chunk)
                    entry["file"] = out
    except (tarfile.TarError, OSError, EOFError) as e:
        raise Unreadable(f"it isn't a readable .unitypackage ({e})")
    for guid, entry in found.items():
        if not entry["file"]:
            continue
        ext = os.path.splitext(entry["path"])[1].lower()
        if ext in WANTED:
            os.replace(entry["file"], entry["file"] + ext)
            entry["file"] += ext
        else:
            os.remove(entry["file"])
            entry["file"] = None
    if not found:
        raise Unreadable("there is nothing in this package")
    return found


# ---------- Unity's YAML ----------
def scalar(s):
    s = s.strip()
    if s.startswith("{"):
        out = {}
        for part in s.strip("{}").split(","):
            k, sep, v = part.partition(":")
            if sep:
                out[k.strip()] = scalar(v)
        return out
    if s == "[]":
        return []
    if len(s) > 1 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1]
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d*\.\d+(e-?\d+)?", s):
        return float(s)
    return s


def lines_of(text):
    """(indent, text) with the values Unity wraps over several lines joined again."""
    out = []
    for raw in text.split("\n"):
        line = raw.rstrip()
        if not line:
            continue
        body = line.lstrip(" ")
        if out and (out[-1][1].count("{") > out[-1][1].count("}")
                    or (len(line) - len(body) > out[-1][0] and not body.startswith("- ") and not re.match(r"[^:{]+:(\s|$)", body))):
            out[-1][1] += " " + body
            continue
        out.append([len(line) - len(body), body])
    return out


def block(lines, i, indent):
    """The map or list that starts at lines[i], indented by INDENT. Returns (value, next line)."""
    if lines[i][1] == "-" or lines[i][1].startswith("- "):
        out = []
        while i < len(lines) and lines[i][0] == indent and (lines[i][1] == "-" or lines[i][1].startswith("- ")):
            rest = lines[i][1][2:]
            if re.match(r"[^:{\"']+:(\s|$)", rest):
                lines[i] = [indent + 2, rest]
                value, i = block(lines, i, indent + 2)
            else:
                value, i = scalar(rest), i + 1
            out.append(value)
        return out, i
    out = {}
    while i < len(lines) and lines[i][0] == indent and not lines[i][1].startswith("- "):
        key, _, rest = lines[i][1].partition(":")
        i += 1
        if rest.strip():
            out[key] = scalar(rest)
        elif i < len(lines) and (lines[i][0] > indent or (lines[i][0] == indent and lines[i][1].startswith("-"))):
            out[key], i = block(lines, i, lines[i][0])
        else:
            out[key] = ""
    return out, i


def documents(text):
    """{fileID: {"cls": class number, "stripped": bool, "data": {...}}} of a text asset."""
    if not text.startswith("%YAML"):
        raise Unreadable("an asset is saved as binary. In Unity: Edit > Project Settings > Editor > Asset Serialization: Force Text")
    out = {}
    for chunk in re.split(r"^--- !u!", text, flags=re.M)[1:]:
        head, _, body = chunk.partition("\n")
        m = re.match(r"(\d+) &(-?\d+)( stripped)?", head)
        if not m:
            continue
        lines = lines_of(body)
        data = {}
        if len(lines) > 1:
            data, _ = block(lines, 1, lines[1][0])
        out[int(m[2])] = {"cls": int(m[1]), "stripped": bool(m[3]), "data": data}
    return out


def clips(assets):
    """What the package's animation clips do: ({clip name: {blend shape: weight}} for faces, {names of the objects a clip
    switches on or off})."""
    shapes, switched = {}, set()
    for entry in sorted(assets.values(), key=lambda e: e["path"]):
        if not entry["file"] or not entry["path"].lower().endswith(".anim"):
            continue
        with open(entry["file"], encoding="utf-8", errors="replace") as f:
            found = documents(f.read())
        for doc in found.values():
            weights, toggles = {}, False
            for curve in doc["data"].get("m_FloatCurves") or []:
                attribute, keys = str(curve.get("attribute", "")), (curve.get("curve") or {}).get("m_Curve") or []
                if attribute == "m_IsActive":
                    toggles = True
                    switched.add(str(curve.get("path", "")).rpartition("/")[2])
                elif attribute.startswith("blendShape.") and keys:
                    value = keys[-1].get("value", 0)
                    if isinstance(value, (int, float)) and value:
                        weights[attribute.removeprefix("blendShape.")] = float(value)
            # an outfit's clip also sets shapes, to stop clipping: that is no expression
            if weights and not toggles:
                shapes[os.path.splitext(os.path.basename(entry["path"]))[0]] = weights
    return shapes, switched


# ---------- Unity's ids for what is inside a model file ----------
P1, P2, P3, P4, P5 = 11400714785074694791, 14029467366897019727, 1609587929392839161, 9650029242287828579, 2870177450012600261
M64 = (1 << 64) - 1


def _rot(x, r):
    return ((x << r) | (x >> (64 - r))) & M64


def _round(a, v):
    return (_rot((a + v * P2) & M64, 31) * P1) & M64


def xxh64(b):
    n, i = len(b), 0
    if n >= 32:
        v = [(P1 + P2) & M64, P2, 0, (-P1) & M64]
        while i <= n - 32:
            for k in range(4):
                v[k] = _round(v[k], struct.unpack_from("<Q", b, i)[0])
                i += 8
        h = (_rot(v[0], 1) + _rot(v[1], 7) + _rot(v[2], 12) + _rot(v[3], 18)) & M64
        for x in v:
            h = ((h ^ _round(0, x)) * P1 + P4) & M64
    else:
        h = P5
    h = (h + n) & M64
    while i <= n - 8:
        h = (_rot(h ^ _round(0, struct.unpack_from("<Q", b, i)[0]), 27) * P1 + P4) & M64
        i += 8
    if i <= n - 4:
        h = (_rot(h ^ (struct.unpack_from("<I", b, i)[0] * P1 & M64), 23) * P2 + P3) & M64
        i += 4
    while i < n:
        h = (_rot(h ^ (b[i] * P5 & M64), 11) * P1) & M64
        i += 1
    h = ((h ^ (h >> 33)) * P2) & M64
    h = ((h ^ (h >> 29)) * P3) & M64
    h ^= h >> 32
    return h - (1 << 64) if h >> 63 else h


def model_id(kind, path):
    """The fileID Unity gives a KIND ("GameObject", "Transform", ...) at PATH ("" for the root) inside a model file."""
    at = "//RootNode/root" + ("/" + path if path else "")
    if kind != "GameObject":
        at += "/" + kind
    return xxh64(f"Type:{kind}->{at}0".encode())


def model_objects(guid, nodes):
    """A model file as if it were a prefab. NODES: [{"path", "name", "mesh": None | "skinned" | "static"}]."""
    out = {}
    nodes = [{"path": "", "name": "", "mesh": None}] + [n for n in nodes if n["path"]]
    for n in nodes:
        path = n["path"]
        go, tr = model_id("GameObject", path), model_id("Transform", path)
        father = model_id("Transform", path.rpartition("/")[0]) if path else 0
        out[go] = {"cls": GAMEOBJECT, "data": {"m_Name": n["name"], "m_IsActive": 1}}
        out[tr] = {"cls": TRANSFORM, "data": {"m_GameObject": {"fileID": go}, "m_Father": {"fileID": father}}}
        if n["mesh"]:
            kind = "SkinnedMeshRenderer" if n["mesh"] == "skinned" else "MeshRenderer"
            out[model_id(kind, path)] = {"cls": SKINNED if n["mesh"] == "skinned" else MESHRENDERER,
                                        "data": {"m_GameObject": {"fileID": go}, "m_Enabled": 1, "model": guid, "node": path}}
    return out


# ---------- prefabs, variants and nested prefabs ----------
def assign(data, path, value):
    """data["a.Array.data[2].b"] = value, as a prefab's modification says it."""
    if path.endswith(".Array.size"):
        items = data
        for name in path.split(".")[:-2]:
            items = items.get(name) if isinstance(items, dict) else None
        if isinstance(items, list) and isinstance(value, int) and 0 <= value <= 4096:
            del items[value:]
            items.extend({} for _ in range(value - len(items)))
        return
    keys = re.findall(r"Array\.data\[(\d+)\]|([^.\[\]]+)", path)
    at = data
    for n, (index, name) in enumerate(keys):
        last = n == len(keys) - 1
        key = int(index) if index else name
        if isinstance(at, list):
            if not isinstance(key, int) or key > 4096:
                return
            at.extend({} for _ in range(key + 1 - len(at)))
        elif not isinstance(at, dict):
            return
        if last:
            at[key] = value
            return
        then_list = bool(keys[n + 1][0])
        here = at[key] if isinstance(at, list) else at.get(key)
        if not isinstance(here, list if then_list else dict):
            here = at[key] = [] if then_list else {}
        at = here


def remove(objects, ids):
    """Takes objects out, and with a GameObject its components and everything under it."""
    gone = set(ids)
    transforms = [(i, o["data"]) for i, o in objects.items() if o["cls"] in (TRANSFORM, RECT)]
    while True:
        dead = {i for i, d in transforms if d.get("m_GameObject", {}).get("fileID") in gone}
        more = {d.get("m_GameObject", {}).get("fileID") for _, d in transforms if d.get("m_Father", {}).get("fileID") in dead | gone}
        if more <= gone:
            break
        gone |= more
    for i in [i for i, o in objects.items() if i in gone or o["data"].get("m_GameObject", {}).get("fileID") in gone]:
        del objects[i]


def matrix(transform):
    """A Transform's local position, rotation and scale as one matrix."""
    def part(key, names, default):
        value = transform.get(key)
        value = value if isinstance(value, dict) else {}
        return [float(value[n]) if isinstance(value.get(n), (int, float)) else d for n, d in zip(names, default)]

    x, y, z, w = part("m_LocalRotation", "xyzw", (0.0, 0.0, 0.0, 1.0))
    scale = part("m_LocalScale", "xyz", (1.0, 1.0, 1.0))
    move = part("m_LocalPosition", "xyz", (0.0, 0.0, 0.0))
    turn = [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]
    return [[turn[r][c] * scale[c] for c in range(3)] + [move[r]] for r in range(3)] + [[0.0, 0.0, 0.0, 1.0]]


class Package:
    def __init__(self, assets, model_nodes):
        """MODEL_NODES(guid) -> the nodes of that model file (see model_objects)."""
        self.assets, self.model_nodes = assets, model_nodes
        self._docs, self._resolved = {}, {}
        self.warnings = []

    def ext(self, guid):
        return os.path.splitext(self.assets.get(guid, {}).get("path", ""))[1].lower()

    def docs(self, guid):
        if guid not in self._docs:
            entry = self.assets.get(guid)
            if not entry or not entry["file"]:
                return {}
            with open(entry["file"], "rb") as f:
                self._docs[guid] = documents(f.read().decode("utf-8", "replace"))
        return self._docs[guid]

    def warn(self, text):
        if text not in self.warnings:
            self.warnings.append(text)

    def is_avatar(self, guid, seen=()):
        """Whether a prefab or scene, or a prefab it is built from, holds a VRChat avatar descriptor."""
        for doc in self.docs(guid).values():
            if doc["cls"] == BEHAVIOUR and "ViewPosition" in doc["data"] and "lipSync" in doc["data"]:
                return True
            if doc["cls"] == INSTANCE:
                source = doc["data"].get("m_SourcePrefab", {}).get("guid")
                if source and source not in seen and self.ext(source) == ".prefab" and self.is_avatar(source, (*seen, guid)):
                    return True
        return False

    def avatars(self):
        out = []
        for guid, entry in self.assets.items():
            if self.ext(guid) in (".prefab", ".unity") and entry["file"]:
                try:
                    if self.is_avatar(guid):
                        out.append((guid, entry["path"]))
                except Unreadable as e:
                    self.warn(f"{entry['path']}: {e}")
        # the likeliest first: not a Quest or lite copy, not a backup, short path
        worse = re.compile(r"quest|android|lite|backup|checkpoint|snapshot|broken|old|test", re.I)
        return sorted(out, key=lambda a: (bool(worse.search(a[1])), a[1].count("/"), len(a[1]), a[1]))

    def resolve(self, guid, depth=0):
        """{fileID: {"cls", "data"}} of everything a prefab, scene or model file ends up containing."""
        if guid in self._resolved:
            return self._resolved[guid]
        if depth > 12:
            raise Unreadable("prefabs are nested too deeply")
        if guid not in self.assets:
            self.warn(f"A part comes from a file that isn't in the package ({guid}). Export with dependencies included.")
            return {}
        if self.ext(guid) not in (".prefab", ".unity"):
            out = model_objects(guid, self.model_nodes(guid))
            self._resolved[guid] = out
            return out
        docs = self.docs(guid)
        out = {i: {"cls": d["cls"], "data": d["data"]} for i, d in docs.items() if not d["stripped"] and d["cls"] != INSTANCE}
        clones = {}  # prefab instance id -> {id in the source: object}
        for pid, doc in docs.items():
            if doc["cls"] != INSTANCE:
                continue
            source = doc["data"].get("m_SourcePrefab", {}).get("guid")
            inner = {i: json.loads(json.dumps(o)) for i, o in self.resolve(source, depth + 1).items()} if source else {}
            change = doc["data"].get("m_Modification", {})
            missed = 0
            for mod in change.get("m_Modifications") or []:
                obj = inner.get(mod.get("target", {}).get("fileID"))
                if not obj:
                    missed += 1
                    continue
                ref = mod.get("objectReference") or {}
                assign(obj["data"], str(mod.get("propertyPath", "")), ref if ref.get("fileID") else mod.get("value", ""))
            if missed and self.ext(source) not in (".prefab", ".unity"):
                self.warn(f"{missed} prefab changes point at parts of {self.assets.get(source, {}).get('path', source)} that weren't found")
            remove(inner, [g.get("fileID") for g in (change.get("m_RemovedComponents") or []) + (change.get("m_RemovedGameObjects") or [])])
            parent = change.get("m_TransformParent") or {}
            ids = {sid: (pid ^ sid) & MASK for sid in inner}
            # a stripped object is this file's own name for one inside the instance
            for i, d in docs.items():
                if d["stripped"] and d["data"].get("m_PrefabInstance", {}).get("fileID") == pid:
                    sid = d["data"].get("m_CorrespondingSourceObject", {}).get("fileID")
                    if sid in ids:
                        ids[sid] = i
            for sid, obj in inner.items():
                data = obj["data"]
                for key in ("m_GameObject", "m_Father"):
                    ref = data.get(key)
                    if isinstance(ref, dict) and ref.get("fileID"):
                        ref["fileID"] = ids.get(ref["fileID"], ref["fileID"])
                if obj["cls"] in (TRANSFORM, RECT) and not data.get("m_Father", {}).get("fileID"):
                    data["m_Father"] = {"fileID": parent.get("fileID", 0)}
                out[ids[sid]] = obj
            clones[pid] = inner
        self._resolved[guid] = out
        return out

    # ---------- what the avatar shows ----------
    def avatar(self, guid):
        objects = self.resolve(guid)
        transform_of = {o["data"].get("m_GameObject", {}).get("fileID"): o for o in objects.values() if o["cls"] in (TRANSFORM, RECT)}

        def shown(go):
            seen = set()
            while go in objects and go not in seen:
                seen.add(go)
                data = objects[go]["data"]
                if str(data.get("m_IsActive", 1)) == "0" or data.get("m_TagString") == "EditorOnly":
                    return False
                father = transform_of.get(go, {}).get("data", {}).get("m_Father", {}).get("fileID")
                go = objects.get(father, {}).get("data", {}).get("m_GameObject", {}).get("fileID")
            return True

        filters = {o["data"].get("m_GameObject", {}).get("fileID"): o["data"] for o in objects.values() if o["cls"] == MESHFILTER}
        def name_of(ref):
            go = objects.get(ref.get("fileID") if isinstance(ref, dict) else None, {}).get("data", {}).get("m_GameObject", {})
            return objects.get(go.get("fileID"), {}).get("data", {}).get("m_Name", "")

        def father_of(go):
            ref = transform_of.get(go, {}).get("data", {}).get("m_Father", {}).get("fileID")
            return objects.get(ref, {}).get("data", {}).get("m_GameObject", {}).get("fileID")

        def chain(go):
            out = []
            while go in objects and go not in out:
                out.append(go)
                go = father_of(go)
            return out

        links = {}  # GameObject -> the humanoid bone VRCFury's Armature Link hangs it on
        for o in objects.values():
            refs = o["data"].get("references") if o["cls"] == BEHAVIOUR else None
            for ref in (refs.get("RefIds") or []) if isinstance(refs, dict) else []:
                kind, data = ref.get("type"), ref.get("data")
                if isinstance(kind, dict) and kind.get("class") == "ArmatureLink" and isinstance(data, dict):
                    to = data.get("linkTo") or [{}]
                    bone = to[0].get("bone") if isinstance(to, list) and isinstance(to[0], dict) else data.get("boneOnAvatar")
                    prop = (data.get("propBone") or {}).get("fileID")
                    if prop and isinstance(bone, int):
                        links[prop] = bone

        def world_of(up):
            world = [[float(r == c) for c in range(4)] for r in range(4)]
            for at in up:
                local = matrix(transform_of.get(at, {}).get("data", {}))
                world = [[sum(local[r][k] * world[k][c] for k in range(4)) for c in range(4)] for r in range(4)]
            return world

        def placing(go, node):
            """Where a part with a skeleton of its own is put: its model's place in the prefab (a Unity matrix), the
            names of what it sits under, and the humanoid bone it is linked to."""
            up = chain(go)
            root = min(len(node.split("/")) if node else 1, max(len(up) - 2, 0))
            link = next((bone for prop, bone in links.items() if set(up[root:]) & {prop} or up[root] in chain(prop)), None)
            return {"world": world_of(up[root:]), "link": link, "above": [objects[g]["data"].get("m_Name", "") for g in up[root + 1:-1]]}

        renderers, descriptor, physbones, swings = [], None, 0, []
        for oid, o in objects.items():
            data = o["data"]
            if o["cls"] == BEHAVIOUR and "ViewPosition" in data and "lipSync" in data:
                descriptor = data
            # a VRCPhysBone: the avatar has things that swing
            if o["cls"] == BEHAVIOUR and "pull" in data and "immobile" in data:
                physbones += 1
                own = data.get("m_GameObject", {}).get("fileID")
                root = data.get("rootTransform")
                at = objects.get(root.get("fileID") if isinstance(root, dict) else None, {}).get("data", {})
                at = at.get("m_GameObject", {}).get("fileID") or own
                if shown(own) and str(data.get("m_Enabled", 1)) != "0":
                    swing = {k: float(data[k]) for k in ("pull", "spring", "stiffness", "gravity", "immobile") if isinstance(data.get(k), (int, float))}
                    swings.append({"root": objects.get(at, {}).get("data", {}).get("m_Name", ""), **swing})
            if o["cls"] not in (SKINNED, MESHRENDERER):
                continue
            go = data.get("m_GameObject", {}).get("fileID")
            mesh = data.get("m_Mesh") or filters.get(go, {}).get("m_Mesh") or {}
            renderers.append({
                "id": oid,
                "name": objects.get(go, {}).get("data", {}).get("m_Name", ""),
                "shown": shown(go) and str(data.get("m_Enabled", 1)) != "0",
                "model": mesh.get("guid") or data.get("model"),  # a swapped mesh wins over the model's own
                "bones": [name_of(b) for b in data.get("m_Bones") or []],
                **placing(go, data.get("node")),
                "node": data.get("node"),
                "mesh": mesh.get("fileID"),
                "materials": [m.get("guid") if isinstance(m, dict) else None for m in data.get("m_Materials") or []],
                "weights": [float(w) if isinstance(w, (int, float)) else 0.0 for w in data.get("m_BlendShapeWeights") or []],
            })
        if not descriptor:
            raise Unreadable("no VRChat avatar descriptor was found in that prefab")
        return {"renderers": renderers, "descriptor": descriptor, "physbones": physbones, "swings": swings}

    # ---------- materials and model files ----------
    def material(self, guid):
        """{"name", "textures": {property: file}, "colors": {property: [r,g,b,a]}, "floats": {...}, "shader"}"""
        docs = self.docs(guid)
        data = next((d["data"] for d in docs.values() if d["cls"] == 21), None)
        if data is None:
            return None
        saved = data.get("m_SavedProperties", {})

        def pairs(key):
            out = {}
            for item in saved.get(key) or []:
                if "first" in item:
                    out[item["first"].get("name")] = item.get("second")
                else:
                    out.update(item)
            return out

        textures = {}
        for name, value in pairs("m_TexEnvs").items():
            g = (value or {}).get("m_Texture", {}).get("guid") if isinstance(value, dict) else None
            if g and self.assets.get(g, {}).get("file"):
                textures[name] = self.assets[g]["file"]
        colors = {k: [float(v.get(c, 1)) for c in "rgba"] for k, v in pairs("m_TexEnvs" if False else "m_Colors").items() if isinstance(v, dict)}
        floats = {k: float(v) for k, v in pairs("m_Floats").items() if isinstance(v, (int, float))}
        shader = self.assets.get(data.get("m_Shader", {}).get("guid"), {}).get("path", "")
        keywords = str(data.get("m_ShaderKeywords", "")) + str(data.get("m_ValidKeywords", ""))
        family = "liltoon" if "_lilToonVersion" in floats or "liltoon" in shader.lower() else \
            "poiyomi" if "poiyomi" in (shader + keywords).lower() or "_ShaderOptimizerEnabled" in floats else "other"
        return {"name": data.get("m_Name", ""), "textures": textures, "colors": colors, "floats": floats, "shader": family,
                "queue": data.get("m_CustomRenderQueue", -1)}

    def material_by_name(self, name):
        """For an empty slot: the package's material called like the model's own."""
        return next((g for g, a in self.assets.items() if a["file"] and os.path.basename(a["path"]).lower() == name.lower() + ".mat"), None)

    def humanoid(self, guid):
        """{VRM role: bone name} from a model file's own Unity avatar setup."""
        meta = self.assets.get(guid, {}).get("meta", "")
        out = {}
        for bone, human in re.findall(r"- boneName: (.+)\n\s+humanName: (.+)", meta):
            human = human.strip().strip("'\"")
            words = human.split()
            if len(words) == 3 and words[0] in ("Left", "Right"):  # "Left Thumb Proximal"
                finger, part = words[1], words[2]
                if finger == "Thumb":
                    part = {"Proximal": "Metacarpal", "Intermediate": "Proximal", "Distal": "Distal"}.get(part, part)
                role = words[0].lower() + finger + part
            else:
                role = human[:1].lower() + human[1:]
            out[role.replace(" ", "")] = bone.strip().strip("'\"")
        return out


def main(argv):
    """package.py --list FILE: the avatars inside, as one line of JSON."""
    import tempfile
    try:
        with tempfile.TemporaryDirectory() as folder:
            found = Package(unpack(argv[-1], folder), lambda guid: []).avatars()
            print(json.dumps({"avatars": [{"guid": g, "path": p} for g, p in found]} if found else
                             {"error": "No prefab or scene in this package has a VRChat avatar descriptor."}))
    except Unreadable as e:
        print(json.dumps({"error": str(e)}))


if __name__ == "__main__":
    main(sys.argv[1:])
