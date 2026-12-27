"""Blink and mouth for a character that has VRChat's shapes (vrc.blink, vrc.v_*). The game's models have no blend shapes,
so the lids and lips are weighted onto face bones the game leaves still, and each shape becomes a move of those bones,
written to the .rig file. Pure Python.

    python face.py <character.glb, as the importer exports it> <out.glb> <rig file, added to if it is there>
"""
import math
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from jiggle import ANCHORS, Glb, anchor_line, four, fmt, rest_positions, save_glb, smooth, write_weights  # noqa: E402

LIDS = ("PH_Hat", "PH_Headphone")  # left, right
MOUTH = ("PH_Head", "PH_GlassesRoot", "PH_ScubaMask", "EarRig_L_Canal", "EarRig_R_Canal")
SHAPE = re.compile(r"vrc\.(blink|v_|x_)")
HEAD = "SKEL_Head"


def solve(matrix, columns):
    """X in matrix @ X = columns, for a small square matrix. columns is a list of rows."""
    n = len(matrix)
    rows = [list(matrix[i]) + list(columns[i]) for i in range(n)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(rows[r][c]))
        rows[c], rows[p] = rows[p], rows[c]
        for r in range(n):
            if r != c and rows[r][c]:
                k = rows[r][c] / rows[c][c]
                rows[r] = [a - k * b for a, b in zip(rows[r], rows[c])]
    return [[x / rows[i][i] for x in rows[i][n:]] for i in range(n)]


def moves(weights, deltas, ridge=0.02, limit=0.03):
    """The move of each bone that best makes every vertex go where its shape sends it (ridge least squares).
    weights: one row of bone weights a vertex. deltas: one flat row (x y z a shape) a vertex."""
    k, n = len(weights[0]), len(deltas[0])
    gram = [[ridge if i == j else 0.0 for j in range(k)] for i in range(k)]
    right = [[0.0] * n for _ in range(k)]
    for w, d in zip(weights, deltas):
        on = [i for i in range(k) if w[i]]
        for i in on:
            for j in on:
                gram[i][j] += w[i] * w[j]
            right[i] = [a + w[i] * b for a, b in zip(right[i], d)]
    return [[min(limit, max(-limit, x)) for x in row] for row in solve(gram, right)]


def mouth_weights(deltas, budget):
    """Weights over the mouth bones and their moves, solved by turns: at most two bones a vertex, never more in
    total than the vertex's share of the head."""
    k = len(MOUTH)
    size = [math.hypot(*d) for d in deltas]
    order = sorted(range(len(deltas)), key=lambda i: -size[i])
    centres = [deltas[i] for i in order[:: max(1, len(order) // 40)][:k]]
    centres += [deltas[order[0]]] * (k - len(centres))
    for _ in range(12):
        near = [min(range(k), key=lambda c: math.dist(d, centres[c])) for d in deltas]
        for c in range(k):
            own = [d for d, n in zip(deltas, near) if n == c]
            if own:
                centres[c] = [sum(column) / len(own) for column in zip(*own)]
    weights = [[budget[i] if c == near[i] else 0.0 for c in range(k)] for i in range(len(deltas))]
    for _ in range(12):
        bones = moves(weights, deltas, limit=0.02)
        gram = [[sum(a * b for a, b in zip(bones[i], bones[j])) + (0.004 ** 2 if i == j else 0) for j in range(k)] for i in range(k)]
        for v, d in enumerate(deltas):
            h = [sum(a * b for a, b in zip(bones[i], d)) for i in range(k)]
            w = weights[v][:]
            for _ in range(20):  # non-negative least squares, one coordinate at a time
                for i in range(k):
                    w[i] = max(0.0, (h[i] - sum(gram[i][j] * w[j] for j in range(k) if j != i)) / gram[i][i])
            keep = sorted(range(k), key=lambda i: -w[i])[:2]
            total = sum(w[i] for i in keep)
            scale = min(1.0, budget[v] / total) if total else 0.0
            weights[v] = [w[i] * scale if i in keep else 0.0 for i in range(k)]
    return weights


def apply(source, out_glb, rig_path):
    """How many shapes went into the rig. 0, and nothing written, when the model has none."""
    glb = Glb(source)
    doc, data = glb.json, bytearray(glb.bin)
    drivers = [*LIDS, *MOUTH]
    prims, names, done = [], [], set()
    for node in doc["nodes"]:
        if "mesh" not in node or "skin" not in node:
            continue
        mesh = doc["meshes"][node["mesh"]]
        targets = mesh.get("extras", {}).get("targetNames", [])
        if not any(SHAPE.match(t) for t in targets):
            continue
        joints = [doc["nodes"][j].get("name") for j in doc["skins"][node["skin"]]["joints"]]
        for p in mesh["primitives"]:
            key = p["attributes"]["WEIGHTS_0"]
            if key in done:
                continue
            done.add(key)
            shapes = {t: glb.accessor(x["POSITION"]) for t, x in zip(targets, p.get("targets", [])) if SHAPE.match(t)}
            names += [t for t in shapes if t not in names]
            prims.append((p["attributes"], joints, shapes))
    if not prims:
        return 0
    rest = rest_positions(glb)
    need = [*ANCHORS["head"][:3], *drivers]
    missing = [b for b in need if b not in prims[0][1]] + [b for b in ANCHORS["head"] if b not in rest]
    if missing:
        raise ValueError(f"not the game's skeleton, it has no {missing[0]}")

    mouth = [n for n in names if n.startswith("vrc.v_")]
    posed = [n for n in names if n.startswith("vrc.x_")]  # expressions: fitted to the weights the others made
    extra = []  # one a vertex, beside verts: the expressions' deltas
    verts = []  # one a vertex: {bone: weight}, x, blink delta, mouth deltas
    for attributes, joints, shapes in prims:
        points = glb.accessor(attributes["POSITION"])
        rows = zip(glb.accessor(attributes["JOINTS_0"]), glb.accessor(attributes["WEIGHTS_0"]))
        none = [(0.0, 0.0, 0.0)] * len(points)
        for i, (js, ws) in enumerate(rows):
            w = {}
            for j, x in zip(js, ws):
                if x > 0:
                    name = HEAD if "EyeLid" in joints[j] else joints[j]
                    w[name] = w.get(name, 0) + x
            verts.append((w, points[i][0], list(shapes.get("vrc.blink", none)[i]),
                          [c for n in mouth for c in shapes.get(n, none)[i]]))
            extra.append([shapes.get(n, none)[i] for n in posed])
    # a clip that mostly moves the body (a size slider, say) is no expression
    faces = []
    for s, name in enumerate(posed):
        on_head = total = 0.0
        for v, moved_by in zip(verts, extra):
            size = math.hypot(*moved_by[s])
            total += size
            on_head += size if v[0].get(HEAD, 0) > 0.05 else 0.0
        if total and on_head >= total / 2:
            faces.append((s, name))

    # lids: how far a vertex goes in a blink, against most of the others
    blink = [math.hypot(*v[2]) for v in verts]
    moved = sorted(b for b in blink if b > 1e-4)
    most = moved[len(moved) * 4 // 5] if moved else 1.0
    for (w, x, _, _), size in zip(verts, blink):
        share = smooth(size / most) if size > 1e-4 else 0.0
        head = w.get(HEAD, 0)
        if head * share >= 0.004:
            bone = LIDS[0 if x > 0 else 1]
            w[HEAD], w[bone] = head * (1 - share), head * share
    if mouth:
        act = [i for i, v in enumerate(verts)
               if blink[i] < 1e-4 and v[0].get(HEAD, 0) > 0.05 and max(math.hypot(*v[3][s:s + 3]) for s in range(0, len(v[3]), 3)) > 4e-4]
        if act:
            found = mouth_weights([verts[i][3] for i in act], [verts[i][0][HEAD] for i in act])
            for i, row in zip(act, found):
                w = verts[i][0]
                w[HEAD] = max(0.0, w[HEAD] - sum(row))
                for bone, amount in zip(MOUTH, row):
                    if amount > 0.004:
                        w[bone] = amount

    # weights back into the file, then each shape as the bones' moves, fitted to the weights as written
    at, final = 0, []
    for attributes, joints, _ in prims:
        index = {n: i for i, n in enumerate(joints)}
        count = doc["accessors"][attributes["WEIGHTS_0"]]["count"]
        rows = [four({index[n]: x for n, x in v[0].items() if n in index and x > 0}) for v in verts[at:at + count]]
        write_weights(doc, data, attributes, rows)
        for js, ws in rows:
            own = {joints[j]: x for j, x in zip(js, ws) if x > 0}
            final.append([own.get(d, 0.0) for d in drivers])
        at += count
    shapes = []
    for name, columns, deltas in ([("vrc.blink", range(len(LIDS)), [v[2] for v in verts])] if "vrc.blink" in names else []) + [
            (n, range(len(LIDS), len(drivers)), [v[3][s * 3:s * 3 + 3] for v in verts]) for s, n in enumerate(mouth)] + [
            (n, range(len(drivers)), [list(moved_by[s]) for moved_by in extra]) for s, n in faces]:
        rows = [i for i, d in enumerate(deltas) if math.hypot(*d) > 1e-5 or any(final[i][c] > 0.05 for c in columns)]
        whole = [[0.0] * 3 for _ in drivers]
        if rows:
            # expressions reach verts the bones barely hold: held tighter, or they throw the bones centimetres about
            tight = {"ridge": 0.3, "limit": 0.012} if name.startswith("vrc.x_") else {}
            for c, move in zip(columns, moves([[final[i][c] for c in columns] for i in rows], [deltas[i] for i in rows], **tight)):
                whole[c] = move
        if not name.startswith("vrc.x_") or max(math.hypot(*move) for move in whole) > 0.0005:
            shapes.append((name, whole))  # an expression the bones can't show at all is left off the menu
    save_glb(out_glb, doc, data)

    lines = []
    if os.path.isfile(rig_path):
        with open(rig_path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    if not any(line.startswith("anchor head ") for line in lines):
        lines.append(anchor_line(rest, "head"))
    lines += [f"driver {d}" for d in drivers]
    lines += [f"shape {name} {fmt([x for move in whole for x in move])}" for name, whole in shapes]
    with open(rig_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return len(shapes)


if __name__ == "__main__":
    print(apply(*sys.argv[1:4]), "shapes")
