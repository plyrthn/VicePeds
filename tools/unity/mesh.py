"""Reads a mesh Unity saved as its own .asset (text serialisation), which is what mesh tools and decimators leave
behind instead of an FBX. Standard library only."""
import re
import struct

# m_Channels formats: (struct code, what to divide by)
FORMATS = {0: ("f", 1), 1: ("e", 1), 2: ("B", 255), 3: ("b", 127), 4: ("H", 65535), 5: ("h", 32767),
           6: ("B", 1), 7: ("b", 1), 8: ("H", 1), 9: ("h", 1), 10: ("I", 1), 11: ("i", 1)}
POSITION, NORMAL, UV, WEIGHTS, JOINTS = 0, 1, 4, 12, 13
NUMBER = r"(-?[\d.eE+-]+|-?Infinity|NaN)"


def section(text, start, end):
    i = text.find(start)
    if i < 0:
        return ""
    j = text.find(end, i + len(start)) if end else -1
    return text[i:j if j >= 0 else len(text)]


def number(text, name):
    m = re.search(rf"\b{name}: (\d+)", text)
    return int(m[1]) if m else 0


def read(text):
    """{"positions", "normals", "uvs", "weights", "joints", "submeshes": [[triangle]], "bindposes": [16 floats],
    "shapes": [(name, {vertex: offset})]}, or None if this asset is no mesh that can be read."""
    if not re.search(r"^Mesh:", text, re.M) or number(text, "m_MeshCompression"):
        return None
    vertex_data = section(text, "\n  m_VertexData:", "\n  m_CompressedMesh:")
    count = number(vertex_data, "m_VertexCount")
    channels = [tuple(map(int, m)) for m in re.findall(
        r"- stream: (\d+)\s+offset: (\d+)\s+format: (\d+)\s+dimension: (\d+)", vertex_data)]
    typeless = re.search(r"_typelessdata: ([0-9a-f]+)", vertex_data)
    indices = re.search(r"\n  m_IndexBuffer: ([0-9a-f]+)", text)
    if not count or not typeless or not indices:
        return None
    data = bytes.fromhex(typeless[1])
    sizes = [struct.calcsize(FORMATS.get(f, ("f",))[0]) for _, _, f, _ in channels]
    streams, at = {}, 0
    for stream in sorted({c[0] for c in channels if c[3]}):
        stride = max(c[1] + sizes[i] * (c[3] & 0xF) for i, c in enumerate(channels) if c[0] == stream and c[3])
        streams[stream] = (at, stride)
        at = (at + stride * count + 15) & ~15

    def values(channel):
        if channel >= len(channels) or not channels[channel][3]:
            return []
        stream, offset, kind, dimension = channels[channel]
        code, divide = FORMATS[kind]
        start, stride = streams[stream]
        layout = f"<{dimension & 0xF}{code}"
        out = [struct.unpack_from(layout, data, start + offset + stride * v) for v in range(count)]
        return [tuple(x / divide for x in row) for row in out] if divide != 1 else out

    wide = number(text, "m_IndexFormat") == 1
    size, buffer = 4 if wide else 2, bytes.fromhex(indices[1])
    flat = struct.unpack(f"<{len(buffer) // size}{'I' if wide else 'H'}", buffer)
    submeshes = []
    for part in re.split(r"\n  - serializedVersion: \d+", section(text, "\n  m_SubMeshes:", "\n  m_Shapes:"))[1:]:
        first, total, base = number(part, "firstByte") // size, number(part, "indexCount"), number(part, "baseVertex")
        here = [i + base for i in flat[first:first + total]]
        # only triangle lists (topology 0)
        submeshes.append([] if number(part, "topology") else [tuple(here[i:i + 3]) for i in range(0, len(here) - 2, 3)])

    bindposes = []
    for part in re.split(r"\n  - (?=e00:)", section(text, "\n  m_BindPose:", "\n  m_BoneNameHashes:"))[1:]:
        found = dict(re.findall(rf"e(\d\d): {NUMBER}", part))
        bindposes.append([float(found[f"{r}{c}"]) for r in range(4) for c in range(4)])

    blend = section(text, "\n  m_Shapes:", "\n  m_BindPose:")
    moved = [((float(x), float(y), float(z)), int(i)) for x, y, z, i in re.findall(
        rf"- vertex: {{x: {NUMBER}, y: {NUMBER}, z: {NUMBER}}}\s+normal: {{[^}}]*}}\s+tangent: {{[^}}]*}}\s+index: (\d+)", blend)]
    frames = [(int(a), int(b)) for a, b in re.findall(r"- firstVertex: (\d+)\s+vertexCount: (\d+)\s+hasNormals", blend)]
    shapes = []
    for name, first, total in re.findall(r"- name: (.*)\n\s+nameHash: \d+\s+frameIndex: (\d+)\s+frameCount: (\d+)", blend):
        first_vertex, vertex_count = frames[int(first) + int(total) - 1]  # the last frame is the shape at full
        offsets = {i: offset for offset, i in moved[first_vertex:first_vertex + vertex_count]}
        shapes.append((name.strip().strip("\"'"), offsets))

    joints, weights = values(JOINTS), values(WEIGHTS)
    if joints and not weights:  # one bone a vertex
        weights = [(1.0,)] * count
    return {"positions": [v[:3] for v in values(POSITION)], "normals": [v[:3] for v in values(NORMAL)],
            "uvs": [v[:2] for v in values(UV)], "weights": weights, "joints": joints,
            "submeshes": submeshes, "bindposes": bindposes, "shapes": shapes}
