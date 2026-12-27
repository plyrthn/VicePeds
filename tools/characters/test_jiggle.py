"""python test_jiggle.py: the parts of jiggle.py that need no model."""
import jiggle as J


def main():
    assert J.smooth(-1) == 0 and J.smooth(2) == 1 and J.smooth(0.5) == 0.5
    pts = [(0.06, 0.2, 0.1), (0.06, 0.2, 0.02), (-0.06, 0.2, 0.3), (0.5, 0.2, 0.9)]
    assert J.furthest(pts, 1, 0.1, 0.3, 1) == (0.06, 0.2, 0.1)  # its own side, the body only
    assert J.furthest(pts, 1, 0.5, 0.6, 1) is None
    print("ok")


if __name__ == "__main__":
    main()
