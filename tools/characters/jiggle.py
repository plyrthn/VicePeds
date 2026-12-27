"""Jiggle for any woman's character: moves part of the weight around the breasts, the seat and loose hair onto bones the
game leaves still, and writes the .rig file the plugin swings them with. Pure Python.

    python jiggle.py <character.glb, as the importer exports it> <out.glb> <out.rig>
"""
import json
import math
import os
import re
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "zdd"))
from gltf import Glb  # noqa: E402

ANCHORS = {"head": ("SKEL_Head", "EarJaw_L", "EarJaw_R", "BM_Head"),
           "chest": ("SKEL_Spine3", "SKEL_L_Clavicle", "SKEL_R_Clavicle", "SKEL_Spine3"),
           "hips": ("SKEL_Pelvis", "SKEL_L_Thigh", "SKEL_R_Thigh", "SKEL_Pelvis")}
HAIR = re.compile(r"hair|pony|ahoge|bangs|fringe|braid", re.I)
PACK = {5121: ("B", 1, 255), 5123: ("H", 2, 65535), 5126: ("f", 4, None)}


def smooth(x):
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


def rest_positions(glb):
    """{joint name: (position, 3x3 columns)} in the model's space, from the inverse bind matrices."""
    out = {}
    for skin in glb.json["skins"]:
        for joint, m in zip(skin["joints"], glb.accessor(skin["inverseBindMatrices"])):
            # column-major inverse of a rotation with one scale: its rows are the joint's own axes
            cols = [m[0:3], m[4:7], m[8:11]]
            scale = sum(x * x for x in cols[0]) or 1.0
            pos = tuple(-sum(c[k] * m[12 + k] for k in range(3)) / scale for c in cols)
            axes = [[c[j] / math.sqrt(scale) for c in cols] for j in range(3)]
            out[glb.nodes[joint].get("name")] = (pos, axes)
    return out


def furthest(points, side, low, high, front):
    """The middle of the outermost 3% of the points on one side, between two heights."""
    near = [p for p in points if p[0] * side > 0.02 and abs(p[0]) < 0.16 and low < p[1] < high]
    if not near:
        return None
    near.sort(key=lambda p: p[2] * front, reverse=True)
    top = near[: max(1, len(near) * 3 // 100)]
    return tuple(sum(p[i] for p in top) / len(top) for i in range(3))


def four(w):
    """The four largest of {joint: weight}, as glTF holds them."""
    best = sorted(w.items(), key=lambda x: -x[1])[:4]
    total = sum(x for _, x in best) or 1.0
    return [j for j, _ in best] + [0] * (4 - len(best)), [x / total for _, x in best] + [0.0] * (4 - len(best))


def write_weights(doc, data, attributes, rows):
    """Puts (joints, weights) rows back over a primitive's own."""
    for which, accessor in ((0, attributes["JOINTS_0"]), (1, attributes["WEIGHTS_0"])):
        a = doc["accessors"][accessor]
        view = doc["bufferViews"][a["bufferView"]]
        fmt, size, most = PACK[a["componentType"]]
        start = view.get("byteOffset", 0) + a.get("byteOffset", 0)
        stride = view.get("byteStride") or 4 * size
        for i, row in enumerate(rows):
            values = row[which]
            if which and most:
                values = [round(x * most) for x in values]
            struct.pack_into("<4" + fmt, data, start + stride * i, *values)


def save_glb(path, doc, data):
    head = json.dumps(doc).encode()
    head += b" " * (-len(head) % 4)
    data = bytes(data) + bytes(-len(data) % 4)
    with open(path, "wb") as f:
        f.write(struct.pack("<4sII", b"glTF", 2, 28 + len(head) + len(data)) + struct.pack("<I4s", len(head), b"JSON") + head)
        f.write(struct.pack("<I4s", len(data), b"BIN\0") + data)


def fmt(values):
    return " ".join(f"{x:.5f}" for x in values)


def anchor_line(rest, name):
    a, b, c, parent = ANCHORS[name]
    axes = rest[parent][1]
    game = [axes[0], [-x for x in axes[2]], axes[1]]  # the game's bone axes: the file's with y and z swapped round
    return f"anchor {name} {a} {b} {c} {fmt(rest[a][0] + rest[b][0] + rest[c][0])} {fmt([x for v in game for x in v])}"


def tune(stiff, damp, gravity, said):
    """One spring's numbers: ours, moved by how far the avatar's PhysBone is from VRChat's defaults (pull, spring and
    stiffness 0.2, gravity and immobile 0). Returns "stiffness damping gravity" and how much of the swing to show."""
    said = said or {}
    pull, bounce, stiffness = said.get("pull", 0.2), said.get("spring", 0.2), said.get("stiffness", 0.2)
    k = min(450.0, max(40.0, stiff * (0.5 + 2.5 * pull) * (1 + 0.5 * (stiffness - 0.2))))
    ratio = min(0.8, max(0.25, damp / (2 * math.sqrt(stiff)) + 0.6 * (0.2 - bounce)))  # low: bounces on and on
    g = min(8.0, max(-4.0, gravity + 6 * said.get("gravity", 0.0)))
    return f"{k:.0f} {2 * ratio * math.sqrt(k):.0f} {g:.1f}", 1 - 0.7 * said.get("immobile", 0.0)


def apply(source, out_glb, out_rig):
    glb = Glb(source)
    doc, data = glb.json, bytearray(glb.bin)
    said = next((m["extras"]["jiggle"] for m in doc.get("materials", []) if "jiggle" in m.get("extras", {})), {})
    rest = rest_positions(glb)
    need = [b for a in ANCHORS.values() for b in a] + ["PH_L_Breast", "PH_R_Breast", "PH_CarriableWaist"]
    missing = [b for b in need if b not in rest]
    if missing:
        raise ValueError(f"not the game's skeleton, it has no {missing[0]}")

    prims = []
    for node in doc["nodes"]:
        if "mesh" not in node or "skin" not in node:
            continue
        names = [doc["nodes"][j].get("name") for j in doc["skins"][node["skin"]]["joints"]]
        for p in doc["meshes"][node["mesh"]]["primitives"]:
            material = doc["materials"][p["material"]].get("name", "") if "material" in p else ""
            hair = bool(HAIR.search(material) or HAIR.search(node.get("name", "")))
            prims.append((p["attributes"], names, hair))

    body = [v for attributes, _, hair in prims if not hair for v in glb.accessor(attributes["POSITION"])]
    chest_y, hip_y, head_y = rest["PH_L_Breast"][0][1], rest["SKEL_Pelvis"][0][1], rest["SKEL_Head"][0][1]
    spots = []  # (bone, centre, radius, strength, which way it sticks out)
    for side, bone in ((1, "PH_L_Breast"), (-1, "PH_R_Breast")):
        centre = furthest(body, side, chest_y - 0.12, chest_y + 0.08, 1)
        if centre:
            spots.append((bone, side, centre, 0.095, 0.9, 1))
    for side in (1, -1):
        centre = furthest(body, side, hip_y - 0.14, hip_y + 0.06, -1)
        if centre:
            spots.append(("PH_CarriableWaist", side, centre, 0.13, 0.75, -1))

    done = set()
    for attributes, names, hair in prims:
        key = (attributes["JOINTS_0"], attributes["WEIGHTS_0"])
        if key in done:
            continue
        done.add(key)
        index = {n: i for i, n in enumerate(names)}
        points = glb.accessor(attributes["POSITION"])
        joints, weights = glb.accessor(attributes["JOINTS_0"]), glb.accessor(attributes["WEIGHTS_0"])
        new = []
        for v, js, ws in zip(points, joints, weights):
            w = {}
            for j, x in zip(js, ws):
                if x > 0:
                    w[j] = w.get(j, 0) + x
            if hair:
                bone = "EarRig_L_Side" if v[0] > 0 else "EarRig_R_Side"
                gives = [(bone, 0.9 * smooth((head_y + 0.07 - v[1]) / 0.22))]
            else:
                gives = [(bone, strength * smooth(1 - math.dist(v, centre) / radius))
                         for bone, side, centre, radius, strength, front in spots
                         if v[0] * side >= 0.004 and (v[2] - centre[2]) * front >= -radius * 0.9]
            for bone, amount in gives:
                if amount >= 0.004 and bone in index:
                    w = {j: x * (1 - amount) for j, x in w.items()}
                    w[index[bone]] = w.get(index[bone], 0) + amount
            new.append(four(w))
        write_weights(doc, data, attributes, new)

    save_glb(out_glb, doc, data)

    lines = ["# written by tools/characters/jiggle.py", *(anchor_line(rest, name) for name in ANCHORS)]
    for bone, side, centre, *_ in spots:
        if bone == "PH_CarriableWaist":
            continue
        numbers, shown = tune(190, 17, 1.5, said.get("breast"))
        lines.append(f"spring {bone} chest {fmt(centre)} {numbers} 0.022 {shown:.2f}")
    seat = [c for b, _, c, *_ in spots if b == "PH_CarriableWaist"]
    if seat:
        middle = (0.0, sum(c[1] for c in seat) / len(seat), sum(c[2] for c in seat) / len(seat))
        numbers, shown = tune(240, 20, 1.0, said.get("butt"))
        lines.append(f"spring PH_CarriableWaist hips {fmt(middle)} {numbers} 0.018 {shown:.2f}")
    if any(hair for _, _, hair in prims):
        for side, bone in ((1, "EarRig_L_Side"), (-1, "EarRig_R_Side")):
            numbers, shown = tune(90, 12, 1.5, said.get("hair"))
            lines.append(f"spring {bone} head {fmt((0.09 * side, head_y + 0.004, 0.03))} {numbers} 0.035 {shown:.2f}")
    with open(out_rig, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return sum(1 for line in lines if line.startswith("spring"))


if __name__ == "__main__":
    print(apply(*sys.argv[1:4]), "springs")
