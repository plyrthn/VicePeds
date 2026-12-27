"""python test_face.py: the parts of face.py that need no model."""
import face as F


def main():
    # two bones, each with its own vertex, plus one shared half and half: the moves come back as they were made
    weights = [[1.0, 0.0], [0.0, 1.0], [0.5, 0.5]]
    deltas = [[0.01, 0, 0], [0, 0.02, 0], [0.005, 0.01, 0]]
    a, b = F.moves(weights, deltas, ridge=1e-9)
    assert abs(a[0] - 0.01) < 1e-6 and abs(b[1] - 0.02) < 1e-6 and abs(a[1]) < 1e-6
    # lips that go up and lips that go down, with no more than the head's share to give
    deltas = [[0, 0.01, 0]] * 20 + [[0, -0.01, 0]] * 20
    weights = F.mouth_weights(deltas, [0.8] * 40)
    assert all(sum(w) <= 0.8 + 1e-9 and sum(1 for x in w if x) <= 2 for w in weights)
    bones = F.moves(weights, deltas, limit=0.02)
    made = [sum(w * bone[1] for w, bone in zip(row, bones)) for row in weights]
    assert made[0] > 0.007 and made[-1] < -0.007, (made[0], made[-1])
    print("ok")


if __name__ == "__main__":
    main()
