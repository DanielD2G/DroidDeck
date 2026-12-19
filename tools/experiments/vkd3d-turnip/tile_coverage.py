"""Measure direct Turnip dispatches affected by turnip-tile.patch on A8xx."""

from collections import Counter
import json
from pathlib import Path
import sys


def tiled_plane(dispatch):
    x, y, z = dispatch["local"]
    nx, ny, nz = dispatch["groups"]
    return (not dispatch["unaligned"] and nx >= 4 and ny >= 4 and nz == 1 and
            x in (4, 8, 16) and y in (4, 8) and z == 1)


def report(profile):
    grids = profile["directDispatches"]
    total = sum(s["ns"] for s in profile["workloads"]["computeShaders"] if s["event"] == "compute")
    if total != sum(g["ns"] for g in grids):
        raise ValueError("incomplete direct dispatch coverage")
    frames = profile["frames"]
    affected = Counter()
    other = Counter()
    shapes = Counter()
    calls = Counter()
    for g in grids:
        if tiled_plane(g):
            affected[g["id"]] += g["ns"]
            calls[g["id"]] += g["calls"]
            shapes[tuple(g["local"]) + tuple(g["groups"])] += g["ns"]
        else:
            other[g["id"]] += g["ns"]

    def average(ns):
        return round(ns / frames / 1e6, 6)

    return dict(frames=frames, eligibleMs=average(sum(affected.values())),
                otherDirectMs=average(sum(other.values())),
                singleGroupMs=average(sum(g["ns"] for g in grids
                                          if not g["unaligned"] and tuple(g["groups"]) == (1, 1, 1))),
                eligibleGrids=[dict(local=shape[:3], groups=shape[3:], ms=average(ns))
                               for shape, ns in shapes.most_common()],
                eligibleShaders=[dict(id=h, calls=calls[h], ms=average(ns), usPerCall=round(ns / calls[h] / 1000, 4))
                                 for h, ns in affected.most_common()])


if __name__ == "__main__":
    print(json.dumps(report(json.loads(Path(sys.argv[1]).read_text())), indent=2))
