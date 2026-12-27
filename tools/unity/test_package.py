"""python test_package.py: the reader, on a small made-up package."""
import io
import os
import tarfile
import tempfile

import mesh
import package as P

FBX, PREFAB = "a" * 32, "b" * 32


def doc(cls, i, name, body):
    return f"--- !u!{cls} &{i}\n{name}:\n{body}"


def main():
    # ids Unity really gave to these paths
    assert P.model_id("GameObject", "") == 919132149155446097
    assert P.model_id("Transform", "") == -8679921383154817045
    assert P.model_id("Transform", "Armature") == 8879528566716807029
    assert P.model_id("GameObject", "Armature/Hips") == 827075974287967996

    body, hat = P.model_id("SkinnedMeshRenderer", "Body"), P.model_id("SkinnedMeshRenderer", "Hat")
    mods = "".join(f"    - target: {{fileID: {t}, guid: {FBX},\n        type: 3}}\n      propertyPath: {p}\n      value: {v}\n      objectReference: {{fileID: 0}}\n"
                   for t, p, v in [(body, "m_BlendShapeWeights.Array.data[1]", 50), (body, "m_Materials.Array.size", 1)])
    prefab = "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n" + doc(
        1001, 100, "PrefabInstance",
        "  m_Modification:\n    m_TransformParent: {fileID: 0}\n    m_Modifications:\n" + mods +
        f"    m_RemovedGameObjects:\n    - {{fileID: {P.model_id('GameObject', 'Hat')}, guid: {FBX}, type: 3}}\n"
        f"  m_SourcePrefab: {{fileID: 100100000, guid: {FBX}, type: 3}}\n") + doc(
        114, 200, "MonoBehaviour", "  ViewPosition: {x: 0, y: 1.5, z: 0.1}\n  lipSync: 3\n")
    with tempfile.TemporaryDirectory() as folder:
        package = os.path.join(folder, "t.unitypackage")
        with tarfile.open(package, "w:gz") as tar:
            for guid, path, data in [(FBX, "Assets/a.fbx", b"x"), (PREFAB, "Assets/../../evil.prefab", prefab.encode())]:
                for name, content in [("asset", data), ("pathname", path.encode())]:
                    info = tarfile.TarInfo(f"{guid}/{name}")
                    info.size = len(content)
                    tar.addfile(info, io.BytesIO(content))
        out = os.path.join(folder, "out")
        os.mkdir(out)
        assets = P.unpack(package, out)
        assert sorted(os.listdir(out)) == [FBX + ".fbx", PREFAB + ".prefab"]  # never the package's own names
        nodes = [{"path": n, "name": n, "mesh": "skinned"} for n in ("Body", "Hat")]
        pkg = P.Package(assets, lambda guid: nodes)
        assert [g for g, _ in pkg.avatars()] == [PREFAB]
        r = pkg.avatar(PREFAB)["renderers"]
        assert [x["name"] for x in r] == ["Body"], r  # the hat was removed, renderer and all
        assert r[0]["weights"] == [0.0, 50.0] and r[0]["shown"] and hat
    print("ok")


def test_clips():
    """A clip that poses shapes is an expression; one that switches an object is a toggle, whatever shapes it sets."""
    head = "%YAML 1.1\n--- !u!74 &7400000\nAnimationClip:\n  m_Name: c\n  m_FloatCurves:\n"
    curve = ("  - serializedVersion: 2\n    curve:\n      serializedVersion: 2\n      m_Curve:\n"
             "      - serializedVersion: 3\n        time: 0\n        value: %d\n    attribute: %s\n    path: %s\n")
    with tempfile.TemporaryDirectory() as folder:
        assets = {}
        for guid, name, body in (("a", "Smile", curve % (100, "blendShape.smile", "Body")),
                                 ("b", "HatOn", curve % (1, "m_IsActive", "Head/Hat") + curve % (50, "blendShape.hair", "Body"))):
            path = os.path.join(folder, guid + ".anim")
            with open(path, "w", encoding="utf-8") as f:
                f.write(head + body)
            assets[guid] = {"path": f"Assets/{name}.anim", "file": path}
        shapes, switched = P.clips(assets)
    assert shapes == {"Smile": {"smile": 100.0}}, shapes
    assert switched == {"Hat"}, switched


def test_mesh():
    """One triangle of a mesh saved as .asset: positions, its one shape and its indices come back."""
    import struct
    points = struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0).hex()
    text = ("Mesh:\n  m_SubMeshes:\n  - serializedVersion: 2\n    firstByte: 0\n    indexCount: 3\n    topology: 0\n    baseVertex: 0\n"
            "  m_Shapes:\n    vertices:\n    - vertex: {x: 0, y: 0, z: 2}\n      normal: {x: 0, y: 0, z: 0}\n      tangent: {x: 0, y: 0, z: 0}\n      index: 1\n"
            "    shapes:\n    - firstVertex: 0\n      vertexCount: 1\n      hasNormals: 0\n"
            "    channels:\n    - name: up\n      nameHash: 1\n      frameIndex: 0\n      frameCount: 1\n"
            "  m_BindPose: []\n  m_IndexFormat: 0\n  m_IndexBuffer: 000001000200\n  m_VertexData:\n    m_VertexCount: 3\n    m_Channels:\n"
            "    - stream: 0\n      offset: 0\n      format: 0\n      dimension: 3\n"
            f"    _typelessdata: {points}\n  m_CompressedMesh:\n")
    got = mesh.read(text)
    assert got["positions"][1] == (1, 0, 0) and got["submeshes"] == [[(0, 1, 2)]], got
    assert got["shapes"] == [("up", {1: (0, 0, 2)})], got["shapes"]


if __name__ == "__main__":
    test_mesh()
    test_clips()
    main()
