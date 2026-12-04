#!/usr/bin/env python3
"""Build static/home_field.json: where every job card sits in the signed-out pages' collage.

    python scripts/build_home_field.py            # write it
    python scripts/build_home_field.py --check    # fail if it is stale or the field has a gap

WHAT THE OWNER ASKED FOR (2026-12-04), in order, each one a layout this replaced:
  * three columns of cards drifting  -> "they're in a queue ... I don't want lines"
  * cards scattered, none touching   -> "too empty", "big gaps on the side where it's supposed
                                         to be job"
  * "random, but it should cover the entire page ... like a collage"
Without overlap those two cannot both hold: a packing with no overlap covers about two thirds
of the strip at best, and every attempt to fill the rest exactly (flexible widths, a skyline)
lined the cards up into rows or columns again. A collage overlaps, so this does, a little:

  1. CONTACT PACKING. Each card is tried against a random side of one already placed, at GAP,
     and of the first dozen spots that fit it takes the one with the most neighbours. Random,
     no lanes, about 0.6 of the strip.
  2. FILL THE HOLES. While an empty square wider than HOLE is left anywhere, a card is dropped
     onto it ON TOP of its neighbours, as it would be in a real collage, overlapping them only
     at an edge (never deeper than TUCK_H or TUCK_W) and never so much that a card underneath
     loses more than BURY of itself to everything laid over it.
  3. TILT. Every card turns up to TILT degrees either way, which is what makes it read as a
     collage and leaves no straight edge to line up with. The page brings a card to the front
     under the pointer, so one that is partly covered can always be read whole.

The strip wraps (the page draws it twice and drifts exactly one drawing), so every check is made
across the seam too. One fixed seed, so the file is the same on every machine; --check rebuilds
it and compares.
"""
import json
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "static", "home_field.json")

W = 1000             # the strip's width; a panel shows its left part (style.css THE JOB FIELD)
OVERHANG = 70        # a card may run this far past the right end, which no panel shows (a 1920
                     # screen's ends ~40 px short of it), so a slot there narrower than a card fills
H = 2200             # one drawing: taller than a 1440p panel, so no screen sees the whole loop
# The card's box, by size: the tallest each renders (two-line title, two-line facts), measured
# in the browser. "c" is compact -- no place or pay line -- which is what fits a patch too small
# for the others.
SIZE = {"l": (268, 186), "m": (230, 176), "s": (198, 170), "c": (206, 124)}
MIX = (("l", .24), ("m", .40), ("s", .26), ("c", .10))
GAP = 10             # between cards in the first pass
TUCK_H, TUCK_W = 44, 64   # a tuck is an edge: thinner than this one way or the other
TUCK = .2            # ... and no more than this share of the smaller card
BURY = .28           # no card is ever more than this much covered, by all its neighbours
HOLE = 48            # keep filling while an empty square wider than this is left
MAX_PATCH = 96       # and refuse a field that still has one wider than this: half a card
TILT = 2.0           # degrees, either way
BOB = 4              # px a card bobs from its spot
PX_PER_S = 13        # the drift
SEED = 1204
CELL = 8


def _inter(a, b):
    """Overlap (w, h) of two cards on the wrapping strip; (0, 0) when they do not touch."""
    best = (0, 0)
    dx = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    if dx <= 0:
        return best
    for s in (-H, 0, H):
        dy = min(a[1] + a[3], b[1] + s + b[3]) - max(a[1], b[1] + s)
        if dy > 0 and dx * dy > best[0] * best[1]:
            best = (dx, dy)
    return best


def _near(a, b, g):
    dx = max(a[0], b[0]) - min(a[0] + a[2], b[0] + b[2])
    if dx >= g:
        return False
    return any(max(a[1], b[1] + s) - min(a[1] + a[3], b[1] + s + b[3]) < g for s in (-H, 0, H))


def _contact(rnd):
    placed = []
    kinds = [k for k, _ in MIX]
    weights = [w for _, w in MIX]
    misses = 0
    while misses < 60:
        k = rnd.choices(kinds, weights)[0]
        w, h = SIZE[k]
        if not placed:
            placed.append((rnd.uniform(0, W - w), 0.0, w, h, k))
            continue
        fits = []
        for _ in range(300):
            p = rnd.choice(placed)
            side, r = rnd.randrange(4), GAP + rnd.uniform(0, 8)
            if side < 2:
                x = p[0] + p[2] + r if side == 0 else p[0] - w - r
                y = p[1] + rnd.uniform(-h * .6, p[3] * .6)
            else:
                x = p[0] + rnd.uniform(-w * .7, p[2] * .7)
                y = p[1] + p[3] + r if side == 2 else p[1] - h - r
            x = min(max(x, rnd.uniform(0, 8)), W - w - rnd.uniform(0, 8))
            c = (x, y % H, w, h, k)
            if not any(_near(c, q, GAP) for q in placed):
                fits.append(c)
                if len(fits) == 12:
                    break
        if not fits:
            misses += 1
            continue
        placed.append(max(fits, key=lambda c: sum(_near(c, q, GAP + 40) for q in placed)))
    return placed


def _grid(placed):
    """Covered cells of the strip, with the top of the next drawing below it so a hole across
    the seam is seen whole."""
    ny, nx = (H + 320) // CELL, W // CELL
    occ = [bytearray(nx) for _ in range(ny)]
    for (x, y, w, h, _k) in placed:
        for off in (-H, 0, H):
            r0, r1 = max(0, int((y + off) // CELL)), min(ny, int((y + off + h) // CELL) + 1)
            c0, c1 = max(0, int(x // CELL)), min(nx, int((x + w) // CELL) + 1)
            for r in range(r0, r1):
                occ[r][c0:c1] = b"\x01" * (c1 - c0)
    return occ, nx, ny


def biggest_hole(placed, margin=3):
    """(side in px, centre x, centre y) of the largest empty square on the strip."""
    occ, nx, ny = _grid(placed)
    best, at = 0, (0, 0)
    prev = [0] * nx
    for r in range(ny):
        cur = [0] * nx
        row = occ[r]
        for c in range(margin, nx):
            if not row[c]:
                cur[c] = 1 + min(prev[c], cur[c - 1], prev[c - 1])
                if cur[c] > best:
                    best, at = cur[c], (c, r)
        prev = cur
    side = best * CELL
    return side, (at[0] + 1) * CELL - side / 2, ((at[1] + 1) * CELL - side / 2) % H


def _tuck_ok(c, placed, covered):
    """May card c be laid here, over its neighbours' edges only? (total overlap, [(i, area)])"""
    ca = c[2] * c[3]
    mine = 0
    adds = []
    for i, p in enumerate(placed):
        dx, dy = _inter(c, p)
        if not dx:
            continue
        a = dx * dy
        if not (dy <= TUCK_H or dx <= TUCK_W) or a > TUCK * min(ca, p[2] * p[3]):
            return None
        if covered[i] + a > BURY * p[2] * p[3]:
            return None
        mine += a
        adds.append((i, a))
    return mine, adds


def _fill(placed, rnd):
    covered = [0.0] * len(placed)       # how much of each card lies under cards laid later
    blocked = []
    for _ in range(400):
        side, cx, cy = biggest_hole(placed + blocked)
        if side <= HOLE:
            break
        best = None
        for _ in range(240):
            k = rnd.choice(list(SIZE))       # any size: the smallest is what fits a small patch
            w, h = SIZE[k]
            x = min(max(0, cx - w / 2 + rnd.uniform(-w * .35, w * .35)), W - w + OVERHANG)
            y = (cy - h / 2 + rnd.uniform(-h * .35, h * .35)) % H
            c = (x, y, w, h, k)
            ok = _tuck_ok(c, placed, covered)
            if ok and (best is None or ok[0] < best[0][0]):
                best = (ok, c)
        if best is None:
            # Nothing can go here without burying a neighbour: leave it, and look elsewhere.
            blocked.append((cx - side / 2, cy - side / 2, side, side, "x"))
            continue
        (mine, adds), c = best
        for i, a in adds:
            covered[i] += a
        placed.append(c)
        covered.append(0.0)
    return placed


def build():
    rnd = random.Random(SEED)
    placed = _fill(_contact(rnd), rnd)
    cards = []
    for zi, (x, y, w, h, k) in enumerate(placed, 1):   # laid later, lies higher
        bd = rnd.uniform(6, 10)
        cards.append({"k": k, "x": int(x), "y": int(y), "w": w, "h": h,
                      "r": round(rnd.uniform(-TILT, TILT), 2), "z": zi,
                      "bd": round(bd, 1), "bdl": round(rnd.uniform(0, bd), 1),
                      "bx": round(rnd.uniform(-BOB + 1, BOB - 1)),
                      "by": rnd.choice((-1, 1)) * round(rnd.uniform(2, BOB))})
    cards.sort(key=lambda c: (c["y"], c["x"]))
    return {"w": W, "h": H, "dur": round(H / PX_PER_S), "cards": cards}


def problems(field):
    """What is wrong with a field: an empty patch, or a card buried under its neighbours."""
    cs = field["cards"]
    rects = [(c["x"], c["y"], c["w"], c["h"], c["k"]) for c in cs]
    out = []
    side = biggest_hole(rects)[0]
    if side > MAX_PATCH:
        out.append("an empty patch %d px across" % side)
    for i, a in enumerate(rects):
        cov = sum(_inter(a, b)[0] * _inter(a, b)[1] for j, b in enumerate(rects)
                  if cs[j]["z"] > cs[i]["z"])
        if cov > (BURY + .02) * a[2] * a[3]:
            out.append("card %d is %.0f%% covered" % (i, 100 * cov / (a[2] * a[3])))
    return out


def main():
    field = build()
    bad = problems(field)
    text = json.dumps(field, separators=(",", ":"), sort_keys=True) + "\n"
    if "--check" in sys.argv:
        try:
            with open(OUT, encoding="utf-8") as fh:
                same = fh.read() == text
        except OSError:
            same = False
        for b in bad:
            print("FAIL", b)
        if not same:
            print("FAIL static/home_field.json is stale: run python scripts/build_home_field.py")
        print("%d cards, biggest empty patch %d px" % (len(field["cards"]),
                                                       biggest_hole([(c["x"], c["y"], c["w"], c["h"], c["k"])
                                                                     for c in field["cards"]])[0]))
        sys.exit(1 if bad or not same else 0)
    if bad:
        print("refusing to write a field with problems:", bad)
        sys.exit(1)
    with open(OUT, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("wrote %s: %d cards on a %dx%d strip" % (os.path.relpath(OUT, ROOT), len(field["cards"]), W, H))


if __name__ == "__main__":
    main()
