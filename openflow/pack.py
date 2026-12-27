#!/usr/bin/env python3
"""
Convert Flow generator output (.json, .jsonl, .json.gz, .jsonl.gz) into the
compact binary Flow Level Pack (.flp or .flp.gz) format.

Binary Format (.flp v1, little-endian):
  Header (fixed 16 bytes + UTF-8 pack title):
    0..3   4B   Magic: b"FLPK"
    4      1B   Version: 1
    5      1B   Flags: bit0 = fill_all, bit1 = forbid_self_touch
    6..9   4B   uint32 level_count
    10..11 2B   uint16 title_len (bytes, UTF-8)
    12..15 4B   uint32 reserved (0)
    16..   N B  UTF-8 pack title

  Per-level record (3 + rows*cols bytes):
    0      1B   rows (1..255)
    1      1B   cols (1..255)
    2      1B   num_colors (1..127)
    3..    R*C  cell bytes (row-major):
                  bit 7 (0x80): 1 if endpoint dot, 0 otherwise
                  bits 0..6 (0x7F): color_id (0..126), or 0x7F for empty cell
"""

from __future__ import annotations

import argparse
import gzip
import json
import struct
import sys
from collections import defaultdict
from pathlib import Path

from openflow.geometry import _transform_coord

MAGIC = b"FLPK"
VERSION = 1
FLAG_FILL_ALL = 1 << 0
FLAG_FORBID_SELF_TOUCH = 1 << 1
FLAG_HAS_WALLS = 1 << 2
FLAG_HAS_WARPS = 1 << 3
FLAG_HAS_LINKS = 1 << 4
FLAG_HAS_BRIDGES = 1 << 5
FLAG_HAS_SHAPES = 1 << 6
EMPTY_BYTE = 0x7F
ENDPOINT_BIT = 0x80
HEADER_STRUCT = struct.Struct("<4sBBIHI")
BRIDGE_STRUCT = struct.Struct("<HBB")


def _encode_edge_list(rows: int, cols: int, raw_edges: object) -> bytes:
    """Encode arbitrary undirected cell pairs as uint16 count + (uint16 u, uint16 v)."""
    pairs: list[tuple[int, int]] = []
    if raw_edges:
        seen: set[tuple[int, int]] = set()
        for item in raw_edges:  # type: ignore[union-attr]
            a, b = item
            if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
                u = int(a[0]) * cols + int(a[1])
                v = int(b[0]) * cols + int(b[1])
            else:
                u, v = int(a), int(b)
            if u == v or not (0 <= u < rows * cols and 0 <= v < rows * cols):
                continue
            pair = (u, v) if u < v else (v, u)
            if pair not in seen:
                seen.add(pair)
                pairs.append(pair)
        pairs.sort()
    out = bytearray(struct.pack("<H", len(pairs)))
    for u, v in pairs:
        out.extend(struct.pack("<HH", u, v))
    return bytes(out)


def decode_edge_list(rows: int, cols: int, data: bytes, pos: int) -> tuple[list[list[list[int]]], int]:
    """Decode uint16 count + (uint16 u, uint16 v) pairs into JSON coord pairs."""
    if pos + 2 > len(data):
        raise ValueError("Truncated warp edge count")
    (count,) = struct.unpack_from("<H", data, pos)
    pos += 2
    if pos + count * 4 > len(data):
        raise ValueError("Truncated warp edge list")
    warps: list[list[list[int]]] = []
    for _ in range(count):
        u, v = struct.unpack_from("<HH", data, pos)
        pos += 4
        r1, c1 = divmod(u, cols)
        r2, c2 = divmod(v, cols)
        warps.append([[r1, c1], [r2, c2]])
    return warps, pos


def _wall_bit_count(rows: int, cols: int) -> int:
    return rows * (cols - 1) + (rows - 1) * cols


def _encode_walls_bitmask(rows: int, cols: int, raw_walls: object) -> bytes:
    """Encode undirected adjacent-cell walls as a compact little-endian bitmask.

    Bit ordering:
      0 .. R*(C-1)-1: horizontal edges (r, c) <-> (r, c+1) in row-major order
      R*(C-1) .. end: vertical edges   (r, c) <-> (r+1, c) in row-major order
    """
    n_bits = _wall_bit_count(rows, cols)
    n_bytes = (n_bits + 7) // 8
    buf = bytearray(n_bytes)
    if not raw_walls:
        return bytes(buf)
    h_count = rows * (cols - 1)
    for item in raw_walls:  # type: ignore[union-attr]
        a, b = item
        if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
            r1, c1 = int(a[0]), int(a[1])
            r2, c2 = int(b[0]), int(b[1])
        else:
            r1, c1 = divmod(int(a), cols)
            r2, c2 = divmod(int(b), cols)
        if (r1, c1) > (r2, c2):
            r1, c1, r2, c2 = r2, c2, r1, c1
        if r1 == r2 and c2 == c1 + 1 and 0 <= r1 < rows and 0 <= c1 < cols - 1:
            bit = r1 * (cols - 1) + c1
        elif c1 == c2 and r2 == r1 + 1 and 0 <= r1 < rows - 1 and 0 <= c1 < cols:
            bit = h_count + r1 * cols + c1
        else:
            continue
        buf[bit >> 3] |= 1 << (bit & 7)
    return bytes(buf)


def decode_walls_bitmask(rows: int, cols: int, mask: bytes) -> list[list[list[int]]]:
    """Decode a wall bitmask back into sorted JSON coord pairs [[[r1,c1],[r2,c2]],...]."""
    walls: list[list[list[int]]] = []
    h_count = rows * (cols - 1)
    for r in range(rows):
        for c in range(cols - 1):
            bit = r * (cols - 1) + c
            if mask[bit >> 3] & (1 << (bit & 7)):
                walls.append([[r, c], [r, c + 1]])
    for r in range(rows - 1):
        for c in range(cols):
            bit = h_count + r * cols + c
            if mask[bit >> 3] & (1 << (bit & 7)):
                walls.append([[r, c], [r + 1, c]])
    return walls


def _is_gzip(path: Path) -> bool:
    return path.name.lower().endswith(".gz")


def _is_jsonl(path: Path) -> bool:
    name = path.name.lower()
    return name.endswith(".jsonl") or name.endswith(".jsonl.gz")


def load_levels(path: Path) -> list[dict]:
    opener = gzip.open if _is_gzip(path) else open
    if _is_jsonl(path):
        levels: list[dict] = []
        with opener(path, "rt", encoding="utf-8") as f:
            for line_no, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                if not isinstance(obj, dict):
                    raise ValueError(f"Line {line_no}: expected JSON object")
                levels.append(obj)
        return levels

    with opener(path, "rt", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"Expected a JSON array in {path}")
    return data


def _extract_endpoints(level: dict, rows: int, cols: int) -> set[tuple[int, int]]:
    eps: set[tuple[int, int]] = set()
    puzzle = level.get("puzzle")
    if isinstance(puzzle, list) and len(puzzle) == rows:
        for r in range(rows):
            row = puzzle[r]
            for c in range(cols):
                if row[c] >= 0:
                    eps.add((r, c))
        if eps:
            return eps

    raw_eps = level.get("endpoints")
    if isinstance(raw_eps, dict):
        for pair in raw_eps.values():
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                for p in pair:
                    eps.add((int(p[0]), int(p[1])))
    return eps


def encode_pack(
    levels: list[dict],
    title: str,
    fill_all: bool,
    forbid_self_touch: bool,
) -> bytes:
    has_walls = any(bool(lvl.get("walls")) for lvl in levels)
    has_warps = any(bool(lvl.get("warps")) for lvl in levels)
    has_links = any(bool(lvl.get("links")) for lvl in levels)
    has_bridges = any(bool(lvl.get("bridges")) for lvl in levels)
    has_shapes = any(bool(lvl.get("blocked")) for lvl in levels)
    flags = 0
    if fill_all:
        flags |= FLAG_FILL_ALL
    if forbid_self_touch:
        flags |= FLAG_FORBID_SELF_TOUCH
    if has_walls:
        flags |= FLAG_HAS_WALLS
    if has_warps:
        flags |= FLAG_HAS_WARPS
    if has_links:
        flags |= FLAG_HAS_LINKS
    if has_bridges:
        flags |= FLAG_HAS_BRIDGES
    if has_shapes:
        flags |= FLAG_HAS_SHAPES

    title_bytes = title.encode("utf-8")
    if len(title_bytes) > 65535:
        raise ValueError("Pack title exceeds 65535 UTF-8 bytes")

    out = bytearray()
    out.extend(HEADER_STRUCT.pack(MAGIC, VERSION, flags, len(levels), len(title_bytes), 0))
    out.extend(title_bytes)

    for idx, lvl in enumerate(levels):
        rows = int(lvl["rows"])
        cols = int(lvl["cols"])
        num_colors = int(lvl.get("num_colors", 0))
        sols = lvl.get("solutions") or []
        if not sols:
            raise ValueError(f"Level index {idx} (level={lvl.get('level')}) is missing solutions[0]")
        sol = sols[0]
        if len(sol) != rows or any(len(r) != cols for r in sol):
            raise ValueError(f"Level index {idx}: solution dimensions do not match {rows}x{cols}")

        if not (1 <= rows <= 255 and 1 <= cols <= 255):
            raise ValueError(f"Level index {idx}: rows/cols out of byte range ({rows}x{cols})")

        max_color = max((v for row in sol for v in row if v >= 0), default=-1)
        if num_colors <= 0:
            num_colors = max_color + 1
        if max_color >= 127 or num_colors > 127:
            raise ValueError(f"Level index {idx}: color count exceeds 7-bit limit (127)")

        eps = _extract_endpoints(lvl, rows, cols)
        out.extend((rows, cols, num_colors))

        for r in range(rows):
            row = sol[r]
            for c in range(cols):
                v = int(row[c])
                if v < 0:
                    out.append(EMPTY_BYTE)
                else:
                    b = v & 0x7F
                    if (r, c) in eps:
                        b |= ENDPOINT_BIT
                    out.append(b)
        if has_walls:
            out.extend(_encode_walls_bitmask(rows, cols, lvl.get("walls")))
        if has_warps:
            out.extend(_encode_edge_list(rows, cols, lvl.get("warps")))
        if has_links:
            out.extend(_encode_edge_list(rows, cols, lvl.get("links")))
        if has_bridges:
            raw_b = lvl.get("bridges") or []
            b_colors = lvl.get("bridge_colors") or {}
            out.extend(struct.pack("<H", len(raw_b)))
            for item in raw_b:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    br, bc = int(item[0]), int(item[1])
                else:
                    br, bc = divmod(int(item), cols)
                cell_idx = br * cols + bc
                pair = b_colors.get(f"{br},{bc}") or [sol[br][bc], sol[br][bc]]
                out.extend(BRIDGE_STRUCT.pack(cell_idx, int(pair[0]) & 0x7F, int(pair[1]) & 0x7F))
        if has_shapes:
            raw_blk = lvl.get("blocked") or []
            blk_idx: list[int] = []
            for item in raw_blk:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    blk_idx.append(int(item[0]) * cols + int(item[1]))
                else:
                    blk_idx.append(int(item))
            blk_sorted = sorted(set(blk_idx))
            out.extend(struct.pack("<H", len(blk_sorted)))
            for bi in blk_sorted:
                out.extend(struct.pack("<H", bi))

    return bytes(out)


def decode_pack(data: bytes) -> dict:
    if len(data) < HEADER_STRUCT.size:
        raise ValueError("Data too short for FLPK header")
    magic, version, flags, count, title_len, _reserved = HEADER_STRUCT.unpack_from(data, 0)
    if magic != MAGIC:
        raise ValueError(f"Bad magic: {magic!r}")
    if version != VERSION:
        raise ValueError(f"Unsupported FLPK version: {version}")
    pos = HEADER_STRUCT.size
    title = data[pos : pos + title_len].decode("utf-8")
    pos += title_len

    has_walls = bool(flags & FLAG_HAS_WALLS)
    has_warps = bool(flags & FLAG_HAS_WARPS)
    has_links = bool(flags & FLAG_HAS_LINKS)
    has_bridges = bool(flags & FLAG_HAS_BRIDGES)
    has_shapes = bool(flags & FLAG_HAS_SHAPES)
    levels = []
    for _ in range(count):
        if pos + 3 > len(data):
            raise ValueError("Truncated level header")
        rows, cols, num_colors = data[pos], data[pos + 1], data[pos + 2]
        pos += 3
        n_cells = rows * cols
        if pos + n_cells > len(data):
            raise ValueError("Truncated level grid data")
        cells = data[pos : pos + n_cells]
        pos += n_cells
        if not has_walls and not has_warps and not has_links and not has_bridges and not has_shapes:
            levels.append((rows, cols, num_colors, cells))
            continue
        wall_bytes = b""
        if has_walls:
            n_wall_bytes = (_wall_bit_count(rows, cols) + 7) // 8
            if pos + n_wall_bytes > len(data):
                raise ValueError("Truncated level wall bitmask")
            wall_bytes = data[pos : pos + n_wall_bytes]
            pos += n_wall_bytes
        warps_list: list[list[list[int]]] = []
        if has_warps:
            warps_list, pos = decode_edge_list(rows, cols, data, pos)
        links_list: list[list[list[int]]] = []
        if has_links:
            links_list, pos = decode_edge_list(rows, cols, data, pos)
        bridges_list: list[tuple[int, int, int]] = []
        if has_bridges:
            if pos + 2 > len(data):
                raise ValueError("Truncated level bridge count")
            (b_count,) = struct.unpack_from("<H", data, pos)
            pos += 2
            if pos + b_count * BRIDGE_STRUCT.size > len(data):
                raise ValueError("Truncated level bridge entries")
            for _ in range(b_count):
                cell_idx, hc, vc = BRIDGE_STRUCT.unpack_from(data, pos)
                pos += BRIDGE_STRUCT.size
                bridges_list.append((cell_idx, hc, vc))
        blocked_list: list[int] = []
        if has_shapes:
            if pos + 2 > len(data):
                raise ValueError("Truncated level blocked count")
            (blk_count,) = struct.unpack_from("<H", data, pos)
            pos += 2
            if pos + blk_count * 2 > len(data):
                raise ValueError("Truncated level blocked entries")
            for _ in range(blk_count):
                (bi,) = struct.unpack_from("<H", data, pos)
                pos += 2
                blocked_list.append(bi)
        if has_shapes:
            levels.append((rows, cols, num_colors, cells, wall_bytes, warps_list, links_list, bridges_list, blocked_list))
        elif has_bridges:
            levels.append((rows, cols, num_colors, cells, wall_bytes, warps_list, links_list, bridges_list))
        elif has_links:
            levels.append((rows, cols, num_colors, cells, wall_bytes, warps_list, links_list))
        elif has_warps:
            levels.append((rows, cols, num_colors, cells, wall_bytes, warps_list))
        else:
            levels.append((rows, cols, num_colors, cells, wall_bytes))

    if pos != len(data):
        raise ValueError(f"Trailing bytes in FLPK: {len(data) - pos}")

    return {
        "version": version,
        "fill_all": bool(flags & FLAG_FILL_ALL),
        "forbid_self_touch": bool(flags & FLAG_FORBID_SELF_TOUCH),
        "has_walls": has_walls,
        "has_warps": has_warps,
        "has_links": has_links,
        "has_bridges": has_bridges,
        "has_shapes": has_shapes,
        "title": title,
        "levels": levels,
    }


def build_manifest(packs_dir: Path) -> dict:
    """Scan a directory for .flp/.flp.gz files and build a GitHub Pages manifest."""
    entries = []
    pack_files = sorted(
        (p for p in packs_dir.iterdir() if p.is_file() and p.name.lower().endswith((".flp", ".flp.gz"))),
        key=lambda p: p.name.lower(),
    )
    for pf in pack_files:
        if _is_gzip(pf):
            with gzip.open(pf, "rb") as f:
                raw = f.read()
        else:
            raw = pf.read_bytes()
        decoded = decode_pack(raw)
        sizes = sorted(
            {f"{rec[0]}x{rec[1]}" for rec in decoded["levels"]},
            key=lambda s: tuple(map(int, s.split("x"))),
        )
        stem = pf.name.removesuffix(".gz").removesuffix(".flp")
        lvl_dicts = _decode_pack_to_dicts(decoded)
        avg_score = (
            round(sum(compute_fun_score(lvl) for lvl in lvl_dicts) / len(lvl_dicts), 2)
            if lvl_dicts
            else 0.0
        )
        entries.append(
            {
                "id": stem,
                "title": decoded["title"],
                "file": pf.name,
                "levels": len(decoded["levels"]),
                "sizes": sizes,
                "fill_all": decoded["fill_all"],
                "forbid_self_touch": decoded["forbid_self_touch"],
                "has_walls": decoded.get("has_walls", False),
                "has_warps": decoded.get("has_warps", False),
                "has_links": decoded.get("has_links", False),
                "has_bridges": decoded.get("has_bridges", False),
                "has_shapes": decoded.get("has_shapes", False),
                "avg_fun_score": avg_score,
                "difficulty": difficulty_label(avg_score),
                "bytes": pf.stat().st_size,
            }
        )
    return {"version": 1, "packs": entries}


def write_manifest(packs_dir: Path, output_path: Path | None = None) -> tuple[dict, Path]:
    """Build and atomically write manifest.json for all .flp(.gz) packs in packs_dir."""
    manifest = build_manifest(packs_dir)
    out_p = output_path if output_path is not None else packs_dir / "manifest.json"
    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_p.with_name(f"{out_p.name}.tmp")
    tmp.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    tmp.replace(out_p)
    return manifest, out_p


def _relabel_first_seen(grid: list[list[int]]) -> tuple[tuple[int, ...], ...]:
    remap: dict[int, int] = {}
    nxt = 0
    rows_out: list[tuple[int, ...]] = []
    for row in grid:
        out_row: list[int] = []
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


def _canon_d4_color(grid: list[list[int]], rows: int, cols: int) -> tuple[tuple[int, ...], ...]:
    transforms = range(8) if rows == cols else (0, 2, 4, 5)
    best: tuple[tuple[int, ...], ...] | None = None
    for t in transforms:
        mapped = [[0] * cols for _ in range(rows)]
        for r in range(rows):
            for c in range(cols):
                sr, sc = _transform_coord(r, c, rows, cols, t)
                mapped[r][c] = grid[sr][sc]
        cand = _relabel_first_seen(mapped)
        if best is None or cand < best:
            best = cand
    assert best is not None
    return best


def _decode_pack_to_dicts(pack: dict) -> list[dict]:
    """Convert a decoded FLPK pack dict into level dicts for audit/scoring."""
    out: list[dict] = []
    for rec in pack["levels"]:
        rows, cols, num_colors, cells = rec[0], rec[1], rec[2], rec[3]
        puzzle = [[-1] * cols for _ in range(rows)]
        sol = [[-1] * cols for _ in range(rows)]
        for idx, b in enumerate(cells):
            r, c = divmod(idx, cols)
            color = b & 0x7F
            if color != EMPTY_BYTE:
                sol[r][c] = color
                if b & ENDPOINT_BIT:
                    puzzle[r][c] = color
        lvl: dict = {
            "rows": rows,
            "cols": cols,
            "num_colors": num_colors,
            "fill_all": pack["fill_all"],
            "forbid_self_touch": pack["forbid_self_touch"],
            "puzzle": puzzle,
            "solutions": [sol],
        }
        if pack.get("has_walls") and len(rec) > 4 and rec[4]:
            lvl["walls"] = decode_walls_bitmask(rows, cols, rec[4])
        if pack.get("has_warps") and len(rec) > 5 and rec[5]:
            lvl["warps"] = rec[5]
        if pack.get("has_links") and len(rec) > 6 and rec[6]:
            lvl["links"] = rec[6]
        if pack.get("has_bridges") and len(rec) > 7 and rec[7]:
            lvl["bridges"] = [[idx // cols, idx % cols] for idx, _, _ in rec[7]]
            lvl["bridge_colors"] = {f"{idx // cols},{idx % cols}": [hc, vc] for idx, hc, vc in rec[7]}
        out.append(lvl)
    return out


def _load_levels_for_audit(path: Path) -> list[dict]:
    """Load levels from JSON/JSONL(.gz) or binary FLPK .flp(.gz) for auditing."""
    name = path.name.lower()
    if name.endswith((".flp", ".flp.gz")):
        if _is_gzip(path):
            with gzip.open(path, "rb") as f:
                raw = f.read()
        else:
            raw = path.read_bytes()
        return _decode_pack_to_dicts(decode_pack(raw))
    return load_levels(path)


def audit_levels(levels: list[dict], size: str | None = None) -> dict:
    """Audit levels for duplicates, color/feature distributions, and solution metrics."""
    if size:
        r_s, c_s = map(int, size.lower().split("x"))
        levels = [x for x in levels if int(x["rows"]) == r_s and int(x["cols"]) == c_s]

    exact_seen: set = set()
    color_seen: set = set()
    d4_seen: set = set()
    by_dim: dict[str, int] = defaultdict(int)
    by_colors: dict[int, int] = defaultdict(int)
    kept: list[dict] = []

    fill_all_cnt = 0
    no_touch_cnt = 0
    wall_lvls = 0
    warp_lvls = 0
    link_lvls = 0
    bridge_lvls = 0
    wall_total = 0
    warp_total = 0
    link_total = 0
    bridge_total = 0
    unique_sol_cnt = 0
    multi_sol_cnt = 0
    empty_total = 0
    turns_vals: list[float] = []
    solver_nodes_vals: list[float] = []
    sol_seen_cnt = 0

    for lvl in levels:
        rows, cols = int(lvl["rows"]), int(lvl["cols"])
        by_dim[f"{rows}x{cols}"] += 1
        puzzle = lvl["puzzle"]

        k_exact = (rows, cols, tuple(tuple(r) for r in puzzle))
        k_color = (rows, cols, _relabel_first_seen(puzzle))
        k_d4 = (rows, cols, _canon_d4_color(puzzle, rows, cols))

        exact_seen.add(k_exact)
        color_seen.add(k_color)
        if k_d4 not in d4_seen:
            d4_seen.add(k_d4)
            kept.append(lvl)

        nc = lvl.get("num_colors")
        if nc is None:
            nc = len({v for row in puzzle for v in row if v >= 0})
        by_colors[int(nc)] += 1

        if lvl.get("fill_all", True):
            fill_all_cnt += 1
        if lvl.get("forbid_self_touch", True):
            no_touch_cnt += 1
        walls = lvl.get("walls") or []
        warps = lvl.get("warps") or []
        links = lvl.get("links") or []
        bridges = lvl.get("bridges") or []
        if walls:
            wall_lvls += 1
            wall_total += len(walls)
        if warps:
            warp_lvls += 1
            warp_total += len(warps)
        if links:
            link_lvls += 1
            link_total += len(links)
        if bridges:
            bridge_lvls += 1
            bridge_total += len(bridges)

        sols = lvl.get("solutions")
        if isinstance(sols, list) and sols:
            sol_seen_cnt += 1
            if len(sols) == 1:
                unique_sol_cnt += 1
            else:
                multi_sol_cnt += 1
            sol0 = sols[0]
            if isinstance(sol0, list):
                empty_total += sum(1 for row in sol0 for v in row if v < 0)

        m = lvl.get("metrics")
        if isinstance(m, dict):
            if isinstance(m.get("total_turns"), (int, float)):
                turns_vals.append(float(m["total_turns"]))
            if isinstance(m.get("solver_nodes"), (int, float)):
                solver_nodes_vals.append(float(m["solver_nodes"]))

    total = len(levels)
    return {
        "total": total,
        "by_size": dict(sorted(by_dim.items())),
        "by_colors": dict(sorted(by_colors.items())),
        "unique_exact": len(exact_seen),
        "unique_color": len(color_seen),
        "unique_d4": len(d4_seen),
        "dup_exact": total - len(exact_seen),
        "dup_color": len(exact_seen) - len(color_seen),
        "dup_d4": len(color_seen) - len(d4_seen),
        "fill_all_count": fill_all_cnt,
        "forbid_self_touch_count": no_touch_cnt,
        "wall_levels": wall_lvls,
        "wall_avg": (wall_total / wall_lvls) if wall_lvls else 0.0,
        "warp_levels": warp_lvls,
        "warp_avg": (warp_total / warp_lvls) if warp_lvls else 0.0,
        "link_levels": link_lvls,
        "link_avg": (link_total / link_lvls) if link_lvls else 0.0,
        "bridge_levels": bridge_lvls,
        "bridge_avg": (bridge_total / bridge_lvls) if bridge_lvls else 0.0,
        "sol_present": sol_seen_cnt,
        "unique_sol": unique_sol_cnt,
        "multi_sol": multi_sol_cnt,
        "avg_empty": (empty_total / sol_seen_cnt) if sol_seen_cnt else 0.0,
        "avg_turns": (sum(turns_vals) / len(turns_vals)) if turns_vals else None,
        "avg_solver_nodes": (sum(solver_nodes_vals) / len(solver_nodes_vals)) if solver_nodes_vals else None,
        "avg_fun_score": (
            sum(compute_fun_score(lvl) for lvl in levels) / total if total else 0.0
        ),
        "kept": kept,
    }


def difficulty_label(score: float) -> str:
    """Bucket a fun/difficulty score into a player-facing tier."""
    if score < 35.0:
        return "Easy"
    if score < 45.0:
        return "Medium"
    if score < 55.0:
        return "Hard"
    return "Expert"


def compute_fun_score(lvl: dict) -> float:
    """Heuristic curation score (higher = richer/harder puzzle)."""
    rows, cols = int(lvl["rows"]), int(lvl["cols"])
    puzzle = lvl["puzzle"]
    area = max(1, rows * cols)
    ep_cells = 0
    interior_eps = 0
    for r in range(rows):
        for c in range(cols):
            if puzzle[r][c] >= 0:
                ep_cells += 1
                if 0 < r < rows - 1 and 0 < c < cols - 1:
                    interior_eps += 1
    interior_ratio = (interior_eps / ep_cells) if ep_cells else 0.0
    turns = 0
    sols = lvl.get("solutions") or []
    if sols and isinstance(sols[0], list):
        sol = sols[0]
        # Count direction changes around each color cell (corner proxy).
        for r in range(rows):
            for c in range(cols):
                v = sol[r][c]
                if v < 0:
                    continue
                h = (c > 0 and sol[r][c - 1] == v) or (c + 1 < cols and sol[r][c + 1] == v)
                vert = (r > 0 and sol[r - 1][c] == v) or (r + 1 < rows and sol[r + 1][c] == v)
                if h and vert:
                    turns += 1
    feat_bonus = (
        len(lvl.get("walls") or []) * 0.4
        + len(lvl.get("warps") or []) * 0.6
        + len(lvl.get("links") or []) * 0.8
        + len(lvl.get("bridges") or []) * 1.5
    )
    return round((turns / area) * 100.0 + interior_ratio * 20.0 + feat_bonus, 2)


def main() -> None:
    parser = argparse.ArgumentParser(description="Pack, inspect, audit, and manifest Flow levels (.json/.jsonl/.flp/.gz)")
    parser.add_argument("input", help="Input .json, .jsonl, .json.gz, .jsonl.gz, .flp(.gz), or packs dir with --manifest")
    parser.add_argument("output", nargs="?", help="Output .flp or .flp.gz file")
    parser.add_argument("--title", default=None, help="Pack title stored in header")
    parser.add_argument("--gzip", action="store_true", help="Force gzip compression even if output lacks .gz")
    parser.add_argument("--inspect", action="store_true", help="Decode and print summary of an existing .flp(.gz) file")
    parser.add_argument("--manifest", action="store_true", help="Generate packs/manifest.json for all .flp(.gz) files in input directory")
    parser.add_argument("--audit", action="store_true", help="Audit levels for exact, color-relabeled, and D4+color-orbit duplicates")
    parser.add_argument("--size", default=None, help="Optional size filter like 5x5 for --audit")
    parser.add_argument("--write-canon-jsonl", default=None, help="Optional path to write D4+color-deduped JSONL when using --audit")
    parser.add_argument("--sort-by-difficulty", action="store_true", help="Sort packed levels easiest -> hardest by fun/difficulty score")
    args = parser.parse_args()

    in_path = Path(args.input)
    if args.manifest:
        out_p = Path(args.output) if args.output else None
        manifest, written = write_manifest(in_path, out_p)
        print(f"Wrote manifest with {len(manifest['packs'])} pack(s) -> {written}")
        return
    if args.audit:
        levels = _load_levels_for_audit(in_path)
        res = audit_levels(levels, size=args.size)
        print(f"Total audited: {res['total']} | By size: {res['by_size']}")
        if res["by_colors"]:
            print(f"By color count:              {res['by_colors']}")
        print(f"Unique exact puzzles:        {res['unique_exact']} (dups: {res['dup_exact']})")
        print(f"Unique color-relabeled:      {res['unique_color']} (extra dups: {res['dup_color']})")
        print(f"Unique D4 + color orbits:    {res['unique_d4']} (extra dups: {res['dup_d4']})")
        print(f"Rules: fill_all={res['fill_all_count']}/{res['total']} | no_self_touch={res['forbid_self_touch_count']}/{res['total']}")
        feats = []
        if res["wall_levels"]:
            feats.append(f"walls={res['wall_levels']} (avg {res['wall_avg']:.1f})")
        if res["warp_levels"]:
            feats.append(f"warps={res['warp_levels']} (avg {res['warp_avg']:.1f})")
        if res["link_levels"]:
            feats.append(f"links={res['link_levels']} (avg {res['link_avg']:.1f})")
        if res["bridge_levels"]:
            feats.append(f"bridges={res['bridge_levels']} (avg {res['bridge_avg']:.1f})")
        if feats:
            print(f"Features:                    {' | '.join(feats)}")
        if res["sol_present"]:
            print(
                f"Solutions:                   unique={res['unique_sol']} multi={res['multi_sol']} | avg_empty={res['avg_empty']:.2f}"
            )
        if res["avg_turns"] is not None or res["avg_solver_nodes"] is not None:
            m_parts = []
            if res["avg_turns"] is not None:
                m_parts.append(f"avg_turns={res['avg_turns']:.1f}")
            if res["avg_solver_nodes"] is not None:
                m_parts.append(f"avg_solver_nodes={res['avg_solver_nodes']:.0f}")
            print(f"Metrics:                     {' | '.join(m_parts)}")
        if res["total"]:
            print(f"Avg fun score:               {res['avg_fun_score']:.2f}")
        if args.write_canon_jsonl:
            out_p = Path(args.write_canon_jsonl)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            with out_p.open("w", encoding="utf-8") as f:
                for item in res["kept"]:
                    f.write(json.dumps(item, separators=(",", ":")))
                    f.write("\n")
            print(f"Wrote {len(res['kept'])} canonical levels -> {out_p}")
        return
    if args.inspect:
        if _is_gzip(in_path):
            with gzip.open(in_path, "rb") as f:
                raw = f.read()
        else:
            raw = in_path.read_bytes()
        pack = decode_pack(raw)
        dims = {}
        for rec in pack["levels"]:
            r, c = rec[0], rec[1]
            key = f"{r}x{c}"
            dims[key] = dims.get(key, 0) + 1
        print(f"Title: {pack['title']}")
        print(f"Version: {pack['version']} | fill_all={pack['fill_all']} | forbid_self_touch={pack['forbid_self_touch']} | has_walls={pack.get('has_walls', False)} | has_warps={pack.get('has_warps', False)} | has_links={pack.get('has_links', False)} | has_bridges={pack.get('has_bridges', False)}")
        print(f"Levels: {len(pack['levels'])} | Sizes: {dims} | Raw bytes: {len(raw):,}")
        return

    levels = load_levels(in_path)
    if not levels:
        print("No levels found in input.", file=sys.stderr)
        sys.exit(1)
    if args.sort_by_difficulty:
        levels = sorted(levels, key=compute_fun_score)

    first = levels[0]
    fill_all = bool(first.get("fill_all", True))
    forbid_self_touch = bool(first.get("forbid_self_touch", True))
    title = args.title or in_path.name.split(".")[0]

    raw = encode_pack(levels, title=title, fill_all=fill_all, forbid_self_touch=forbid_self_touch)
    # Round-trip sanity check
    _ = decode_pack(raw)

    out_path = Path(args.output) if args.output else in_path.with_name(f"{in_path.name.split('.')[0]}.flp.gz")
    use_gz = args.gzip or _is_gzip(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if use_gz:
        with gzip.open(out_path, "wb", compresslevel=9) as f:
            f.write(raw)
    else:
        out_path.write_bytes(raw)

    in_size = in_path.stat().st_size
    out_size = out_path.stat().st_size
    ratio = (out_size / in_size * 100.0) if in_size else 0.0
    print(
        f"Packed {len(levels)} level(s) -> {out_path} | "
        f"raw={len(raw):,} B | file={out_size:,} B "
        f"(vs input {in_size:,} B, {ratio:.1f}%)"
    )


if __name__ == "__main__":
    main()
