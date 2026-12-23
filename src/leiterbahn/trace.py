"""The shortest way through copper from one pad to another, as a current could take it: along tracks, across pads and
pours, down vias. DRC says that two pads are joined; it does not say that the way is ten times as long as it has to be.

Found on a grid and then pulled tight, so it is a real way through the copper and never shorter than the true shortest
one. It says nothing of how wide the copper is.
"""
import heapq
import math

import shapely

FINE, COARSE = 0.05, 0.1            # mm: the grid; the coarse one where ways are long
LONG = 15.0                         # mm


def _tight(points, copper):
    """The points of a way left out that it does not need."""
    out, i = [points[0]], 0
    while i < len(points) - 1:
        low, high = i + 1, len(points) - 1          # (the farthest one in sight, by halves: near enough)
        while low < high:
            mid = (low + high + 1) // 2
            if copper.covers(shapely.LineString([points[i], points[mid]])):
                low = mid
            else:
                high = mid - 1
        out.append(points[low])
        i = low
    return out


def way(copper, barrels, starts, ends, most, vias=0):
    """(mm, vias, [(layer, points)]) of the shortest way with at most so many vias, or None if there is none within a
    box `most` round the start. copper: {layer: shape} of one net; barrels: [((x, y), layers, is it a via)];
    starts and ends: [(layer, (x, y))]."""
    step = FINE if most <= LONG else COARSE
    x0, y0 = min(p[0] for _, p in starts) - most, min(p[1] for _, p in starts) - most
    x1, y1 = max(p[0] for _, p in starts) + most, max(p[1] for _, p in starts) + most
    bounds = [s.bounds for s in copper.values() if not s.is_empty]
    if not bounds:
        return None
    x0, y0 = max(x0, min(b[0] for b in bounds)), max(y0, min(b[1] for b in bounds))
    x1, y1 = min(x1, max(b[2] for b in bounds)), min(y1, max(b[3] for b in bounds))
    nx, ny = int((x1 - x0) / step) + 2, int((y1 - y0) / step) + 2
    if nx < 3 or ny < 3:
        return None
    xs, ys = [x0 + i * step for i in range(nx)], [y0 + j * step for j in range(ny)]
    px, py = [x for _ in ys for x in xs], [y for y in ys for _ in xs]
    solid, inside = {}, {}
    for layer, shape in copper.items():
        shape = shape.buffer(1e-6)
        shapely.prepare(shape)
        solid[layer] = shape
        inside[layer] = shapely.contains_xy(shape, px, py).tolist()

    def cell(layer, p):
        """The cell in the copper nearest to a point, if there is one right there."""
        i, j = round((p[0] - x0) / step), round((p[1] - y0) / step)
        near = [((xs[a] - p[0]) ** 2 + (ys[b] - p[1]) ** 2, b * nx + a) for a in range(i - 1, i + 2) for b in
                range(j - 1, j + 2) if 0 <= a < nx and 0 <= b < ny and inside[layer][b * nx + a]]
        return min(near)[1] if near and layer in inside else None

    down = {}
    for p, layers, is_via in barrels:
        on = [(n, c) for n in layers if n in inside and (c := cell(n, p)) is not None]
        for n, c in on:
            down.setdefault((n, c), []).extend((m, d, int(is_via)) for m, d in on if m != n)
    goal = {(n, cell(n, p)) for n, p in ends if n in inside}
    marks = [p for _, p in ends]

    def left(c):
        return min(math.hypot(xs[c % nx] - p[0], ys[c // nx] - p[1]) for p in marks)

    queue, best, came = [], {}, {}
    for n, p in starts:
        c = cell(n, p) if n in inside else None
        if c is not None:
            best[n, c, 0] = 0.0
            queue.append((left(c), 0.0, n, c, 0))
    heapq.heapify(queue)
    around = [(a, b, step * math.hypot(a, b)) for a in (-1, 0, 1) for b in (-1, 0, 1) if a or b]
    while queue:
        _, g, n, c, v = heapq.heappop(queue)
        if g > best[n, c, v]:
            continue
        if (n, c) in goal:
            break
        i, j = c % nx, c // nx
        steps = [(n, c + b * nx + a, v, d) for a, b, d in around if 0 <= i + a < nx and 0 <= j + b < ny
                 and inside[n][c + b * nx + a]]
        steps += [(m, d, v + more, 0.0) for m, d, more in down.get((n, c), ()) if v + more <= vias]
        for m, d, w, more in steps:
            if g + more < best.get((m, d, w), math.inf) - 1e-12:
                best[m, d, w], came[m, d, w] = g + more, (n, c, v)
                heapq.heappush(queue, (g + more + left(d), g + more, m, d, w))
    else:
        return None
    at, runs = (n, c, v), []
    while at is not None:
        if not runs or runs[-1][0] != at[0]:
            runs.append((at[0], []))
        runs[-1][1].append((xs[at[1] % nx], ys[at[1] // nx]))
        at = came.get(at)
    runs = [(n, _tight(points, solid[n]) if len(points) > 1 else points) for n, points in runs]
    # (cells lie up to half a step beside the middles of the pads)
    long = sum(math.dist(p, q) for _, points in runs for p, q in zip(points, points[1:], strict=False))
    return long, v, [(n, points[::-1]) for n, points in runs[::-1]]
