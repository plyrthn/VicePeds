"""Checks that build.fit_part keeps cutting until the points fit: python test_fit.py"""
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build  # noqa: E402

asked = []


def fake(body, hair, most, new, head):
    asked.append(most)
    return SimpleNamespace(positions=range(min(most, body) * 3 // 4))


build.reduce.fit = fake
failed = 0


def check(what, ok):
    global failed
    print(("ok   " if ok else "FAIL ") + what)
    failed += not ok


c = build.fit_part(40000, None, 46000, None)
check("a model that fits is cut once, to the limit asked for", asked == [46000] and len(c.positions) == 30000)
asked.clear()
c = build.fit_part(60000, None, 46000, None)
check("too many points asks for fewer triangles until they fit", len(asked) > 1 and len(c.positions) <= build.MOST_POINTS)
check("and does not cut far more than needed", len(c.positions) > build.MOST_POINTS * 9 // 10)
raise SystemExit(failed > 0)