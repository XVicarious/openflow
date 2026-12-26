#!/usr/bin/env python3
"""Audit a master Flow levels file (.json / .jsonl / .gz) for exact,
color-relabeled, and D4+color-orbit duplicates, and optionally split into FLPK packs."""

from __future__ import annotations

import argparse
import gzip
import json
from collections import defaultdict
from pathlib import Path

Coord = tuple[int, int]
Grid = list[list[int]]


def load_levels(path: Path) -> list[dict]:
    opener = gzip.open if path.name.lower().endswith(".gz") else open
    name = path.name.lower()
    if name.endswith(".jsonl") or name.endswith(".jsonl.gz"):
        out = []
        with opener(path, "rt", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
        return out
    with opener(path, "rt", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError("Expected JSON list")
    return data


def transform_coord(r: int, c: int, rows: int, cols: int, t: int) -> Coord:
    if t == 0:
        return (r, c)
    if t == 1:
        return (c, rows - 1 - r)
    if t == 2:
        return (rows - 1 - r, cols - 1 - c)
    if t == 3:
        return (cols - 1 - c, r)
    if t == 4:
        return (r, cols - 1 - c)
    if t == 5:
        return (rows - 1 - r, c)
    if t == 6:
        return (c, r)
    return (cols - 1 - c, rows - 1 - r)


def relabel_first_seen(grid: Grid) -> tuple[tuple[int, ...], ...]:
    remap: dict[int, int] = {}
    nxt = 0
    rows_out = []
    for row in grid:
        out_row = []
        for v in row:
            if v < 0:
                out_row.append(-1)
            else:
                if v not in remap:
                    remap[v] = nxt
                    nxt += 1
                out_row.append(remap[v])
        rows_out.append(tuple(out_row))
    return tuple(rows_out)


def canon_d4_color(grid: Grid, rows: int, cols: int) -> tuple[tuple[int, ...], ...]:
    transforms = range(8) if rows == cols else (0, 2, 4, 5)
    best = None
    for t in transforms:
        mapped = [[0] * cols for _ in range(rows)]
        for r in range(rows):
            for c in range(cols):
                sr, sc = transform_coord(r, c, rows, cols, t)
                mapped[r][c] = grid[sr][sc]
        cand = relabel_first_seen(mapped)
        if best is None or cand < best:
            best = cand
    assert best is not None
    return best


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("master", help="Master .json / .jsonl / .gz file")
    ap.add_argument("--size", help="Optional filter like 5x5 (e.g. for your 4k 5x5 check)")
    ap.add_argument("--write-canon-jsonl", help="Optional path to write D4+color-deduped JSONL")
    args = ap.parse_args()

    levels = load_levels(Path(args.master))
    if args.size:
        r_s, c_s = map(int, args.size.lower().split("x"))
        levels = [x for x in levels if int(x["rows"]) == r_s and int(x["cols"]) == c_s]

    exact_seen = set()
    color_seen = set()
    d4_seen = set()
    by_dim = defaultdict(int)
    kept = []

    for lvl in levels:
        rows, cols = int(lvl["rows"]), int(lvl["cols"])
        by_dim[f"{rows}x{cols}"] += 1
        puzzle = lvl["puzzle"]

        k_exact = (rows, cols, tuple(tuple(r) for r in puzzle))
        k_color = (rows, cols, relabel_first_seen(puzzle))
        k_d4 = (rows, cols, canon_d4_color(puzzle, rows, cols))

        exact_seen.add(k_exact)
        color_seen.add(k_color)
        if k_d4 not in d4_seen:
            d4_seen.add(k_d4)
            kept.append(lvl)

    print(f"Total audited: {len(levels)} | By size: {dict(by_dim)}")
    print(f"Unique exact puzzles:        {len(exact_seen)}")
    print(f"Unique color-relabeled:      {len(color_seen)}")
    print(f"Unique D4 + color orbits:    {len(d4_seen)}")

    if args.write_canon_jsonl:
        out_p = Path(args.write_canon_jsonl)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        with out_p.open("w", encoding="utf-8") as f:
            for item in kept:
                f.write(json.dumps(item, separators=(",", ":")))
                f.write("\n")
        print(f"Wrote {len(kept)} canonical levels -> {out_p}")


if __name__ == "__main__":
    main()

