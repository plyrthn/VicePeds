"""python test_jiggle.py: the parts of jiggle.py that need no model."""
import jiggle as J


def main():
    assert J.smooth(-1) == 0 and J.smooth(2) == 1 and J.smooth(0.5) == 0.5
    pts = [(0.06, 0.2, 0.1), (0.06, 0.2, 0.02), (-0.06, 0.2, 0.3), (0.5, 0.2, 0.9)]
    assert J.furthest(pts, 1, 0.1, 0.3, 1) == (0.06, 0.2, 0.1)  # its own side, the body only
    assert J.furthest(pts, 1, 0.5, 0.6, 1) is None
    print("ok")


def test_tune():
    assert J.tune(190, 17, 1.5, None) == ("190 17 1.5", 1.0)  # no PhysBone: our own numbers
    assert J.tune(190, 17, 1.5, {"pull": 0.2, "spring": 0.2, "stiffness": 0.2, "gravity": 0.0})[0] == "190 17 1.5"
    soft = J.tune(190, 17, 1.5, {"pull": 0.05, "spring": 0.7, "immobile": 0.5})
    k, d, g = soft[0].split()
    assert int(k) < 190 and int(d) < 17 and soft[1] == 0.65, soft


if __name__ == "__main__":
    test_tune()
    main()
