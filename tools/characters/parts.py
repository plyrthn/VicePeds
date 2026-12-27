"""Props that can be hidden from the menu. A mesh marked "~toggle" (a clip of the avatar switches it) that hangs on one
bone alone is moved onto a spare child of that bone; the plugin hides it by shrinking the spare one. So there is one
switch a place (head, chest, back, each hand), and what deforms with the body can't be switched. Pure Python.
"""
import collections
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from jiggle import Glb, save_glb, write_weights  # noqa: E402

# a bone of the game's -> a child of it that the game leaves still
SPARE = {"SKEL_Head": "PH_Look", "SKEL_Spine6": "PH_CarriableChest", "SKEL_Spine5": "PH_BackpackPlayer",
         "SKEL_Spine4": "PH_RifleSupport", "SKEL_L_Hand": "PH_L_Hand", "SKEL_R_Hand": "PH_R_Hand",
         "SKEL_L_Clavicle": "PH_L_CarriableShoulder", "SKEL_R_Clavicle": "PH_R_CarriableShoulder"}
MARK = "~toggle"


def apply(source, out_glb, rig_path):
    """The names of the switches written; nothing is written when there are none."""
    glb = Glb(source)
    doc, data = glb.json, bytearray(glb.bin)
    found, done = collections.defaultdict(list), set()
    for node in doc["nodes"]:
        if "mesh" not in node or "skin" not in node:
            continue
        mesh = doc["meshes"][node["mesh"]]
        label = node.get("name", "") if MARK in node.get("name", "") else mesh.get("name", "")
        if MARK not in label:
            continue
        joints = [doc["nodes"][j].get("name") for j in doc["skins"][node["skin"]]["joints"]]
        used, total = collections.Counter(), 0
        for p in mesh["primitives"]:
            for js, ws in zip(glb.accessor(p["attributes"]["JOINTS_0"]), glb.accessor(p["attributes"]["WEIGHTS_0"])):
                weight, joint = max(zip(ws, js))
                total += 1
                if weight > 0.95:
                    used[joints[joint]] += 1
        if not used:
            continue
        bone, count = used.most_common(1)[0]
        spare = SPARE.get(bone)
        if count < 0.98 * total or spare not in joints:
            continue
        for p in mesh["primitives"]:
            key = p["attributes"]["WEIGHTS_0"]
            if key not in done:
                done.add(key)
                row = ([joints.index(spare), 0, 0, 0], [1.0, 0.0, 0.0, 0.0])
                write_weights(doc, data, p["attributes"], [row] * doc["accessors"][key]["count"])
        name = re.sub(r"\s+", "_", label.split(MARK)[0])
        if name not in found[spare]:
            found[spare].append(name)
    if not found:
        return []
    save_glb(out_glb, doc, data)
    lines = []
    if os.path.isfile(rig_path):
        with open(rig_path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    names = ["+".join(own)[:40] for own in found.values()]
    lines += [f"part {name} {bone}" for name, bone in zip(names, found)]
    with open(rig_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return names
