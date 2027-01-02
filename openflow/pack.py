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
import hashlib
import json
import struct
import sys
from collections import defaultdict
from pathlib import Path

from openflow.geometry import _transform_coord, compute_level_hash

MAGIC = b"FLPK"
VERSION = 1
VERSION_V2 = 2
FLAG_FILL_ALL = 1 << 0
FLAG_FORBID_SELF_TOUCH = 1 << 1
FLAG_HAS_WALLS = 1 << 2
FLAG_HAS_WARPS = 1 << 3
FLAG_HAS_LINKS = 1 << 4
FLAG_HAS_BRIDGES = 1 << 5
FLAG_HAS_SHAPES = 1 << 6
VOID_BYTE = 0x7E
EMPTY_BYTE = 0x7F
ENDPOINT_BIT = 0x80
HEADER_STRUCT = struct.Struct("<4sBBIHI")
BRIDGE_STRUCT = struct.Struct("<HBB")

# FLPK v2 header, flags, and TLV tags
V2_HEADER_STRUCT = struct.Struct("<4sBBHHHII")
V2_PACK_FILL_ALL = 1 << 0
V2_PACK_FORBID_SELF_TOUCH = 1 << 1
V2_PACK_HAS_TLVS = 1 << 2
V2_TOPO_HAS_FACE_IDS = 1 << 0
V2_TOPO_HAS_EDGE_KINDS = 1 << 1
V2_TOPO_HAS_TLVS = 1 << 2
V2_BOARD_GRID = 0
V2_BOARD_TOPOLOGY = 1
V2_LVL_FILL_ALL = 1 << 0
V2_LVL_FORBID_SELF_TOUCH = 1 << 1
V2_LVL_OVERRIDE_RULES = 1 << 2
V2_LVL_HAS_TLVS = 1 << 3
V2_LVL_HAS_SOLUTION = 1 << 4
TLV_HEADER_STRUCT = struct.Struct("<BBI")

TLV_CATEGORY = 0x01
TLV_TAGS = 0x02
TLV_AUTHOR_NOTES = 0x03
TLV_PALETTE_HINT = 0x04

TLV_TOPO_MESH3D = 0x10
TLV_TOPO_LAYER_Z = 0x11
TLV_TOPO_REQUIRED = 0x12

TLV_GRID_WALLS = 0x80
TLV_EDGE_WALLS = 0x81
TLV_WARPS = 0x82
TLV_LINKS = 0x83
TLV_GRID_BRIDGES = 0x84
TLV_GRAPH_BRIDGES = 0x85
TLV_BLOCKED_MASK = 0x86
TLV_METRICS = 0x87
TLV_PAR_TIME = 0x88
TLV_MODE = 0x89
TLV_NAME = 0x8A
# Novel mode level TLV tags
TLV_DIRECTED_EDGES = 0x8B
TLV_LENGTH_HINTS = 0x8C
TLV_PRISM_NODES = 0x8D
TLV_MIRROR_AXIS = 0x8E
TLV_LAYER_COUNT = 0x8F

V2_MODE_IDS = {
    "standard": 0,
    "chain": 1,
    "loop": 2,
    "single_line": 3,
    "multi_loop": 4,
    "amoeba": 5,
    "one_stroke": 6,
    "blind": 7,
    "zen": 8,
}
V2_MODE_NAMES = {v: k for k, v in V2_MODE_IDS.items()}
V2_METRICS_STRUCT = struct.Struct("<HIHB")
V2_PAR_TIME_STRUCT = struct.Struct("<HH")
V2_GRAPH_BRIDGE_STRUCT = struct.Struct("<HHHHHBB")
V2_LENGTH_HINT_STRUCT = struct.Struct("<BH")
V2_PRISM_NODE_STRUCT = struct.Struct("<HBB")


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
            elif not isinstance(a, (list, tuple)) and not isinstance(b, (list, tuple)):
                u, v = int(a), int(b)
            else:
                continue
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
        elif not isinstance(a, (list, tuple)) and not isinstance(b, (list, tuple)):
            r1, c1 = divmod(int(a), cols)
            r2, c2 = divmod(int(b), cols)
        else:
            continue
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
    n_bytes = (_wall_bit_count(rows, cols) + 7) // 8
    if len(mask) < n_bytes:
        raise ValueError(f"Truncated wall bitmask: got {len(mask)} bytes, need {n_bytes}")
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
                elif not isinstance(item, (list, tuple)):
                    br, bc = divmod(int(item), cols)
                else:
                    continue
                cell_idx = br * cols + bc
                pair = b_colors.get(f"{br},{bc}") or [sol[br][bc], sol[br][bc]]
                out.extend(BRIDGE_STRUCT.pack(cell_idx, int(pair[0]) & 0x7F, int(pair[1]) & 0x7F))
        if has_shapes:
            raw_blk = lvl.get("blocked") or []
            blk_idx: list[int] = []
            for item in raw_blk:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    blk_idx.append(int(item[0]) * cols + int(item[1]))
                elif not isinstance(item, (list, tuple)):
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
    if version == VERSION_V2:
        return decode_pack_v2(data)
    if version != VERSION:
        raise ValueError(f"Unsupported FLPK version: {version}")
    pos = HEADER_STRUCT.size
    if pos + title_len > len(data):
        raise ValueError("Truncated FLPK title")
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


def _pack_tlv(tag: int, payload: bytes, flags: int = 0) -> bytes:
    return TLV_HEADER_STRUCT.pack(tag, flags, len(payload)) + payload


def _unpack_tlvs_bytes(buf: bytes) -> list[tuple[int, int, bytes]]:
    out: list[tuple[int, int, bytes]] = []
    pos = 0
    end = len(buf)
    while pos < end:
        if pos + TLV_HEADER_STRUCT.size > end:
            raise ValueError("Truncated TLV header")
        tag, flags, length = TLV_HEADER_STRUCT.unpack_from(buf, pos)
        pos += TLV_HEADER_STRUCT.size
        if pos + length > end:
            raise ValueError(f"Truncated TLV payload for tag 0x{tag:02x}")
        out.append((tag, flags, buf[pos : pos + length]))
        pos += length
    return out


def _unpack_tlvs_count(data: bytes, pos: int, count: int) -> tuple[list[tuple[int, int, bytes]], int]:
    out: list[tuple[int, int, bytes]] = []
    for _ in range(count):
        if pos + TLV_HEADER_STRUCT.size > len(data):
            raise ValueError("Truncated TLV header")
        tag, flags, length = TLV_HEADER_STRUCT.unpack_from(data, pos)
        pos += TLV_HEADER_STRUCT.size
        if pos + length > len(data):
            raise ValueError(f"Truncated TLV payload for tag 0x{tag:02x}")
        out.append((tag, flags, data[pos : pos + length]))
        pos += length
    return out, pos


def _quantize_coord(val: float, max_val: float) -> int:
    if max_val <= 0:
        return 0
    scaled = round((val / max_val) * 65535.0)
    return max(0, min(65535, scaled))


def _dequantize_coord(q: int, max_val: float) -> float:
    return round((q / 65535.0) * max_val, 2)


def _encode_topology(topo: dict) -> bytes:
    name = str(topo.get("name") or topo.get("shape") or "graph").encode("utf-8")
    if len(name) > 65535:
        raise ValueError("Topology name exceeds 65535 bytes")
    vb = topo.get("viewbox") or [600.0, 600.0]
    vb_w, vb_h = float(vb[0]), float(vb[1])
    polygons = topo.get("polygons") or []
    centers = topo.get("centers") or []
    edges = topo.get("edges") or []
    n_cells = len(polygons)
    n_edges = len(edges)
    if len(centers) != n_cells:
        raise ValueError(f"Topology '{name.decode()}': centers ({len(centers)}) != polygons ({n_cells})")
    face_ids = topo.get("face_ids")
    edge_kinds = topo.get("edge_kinds")
    topo_tlvs = topo.get("tlvs") or []
    topo_flags = 0
    if face_ids is not None:
        if len(face_ids) != n_cells:
            raise ValueError("face_ids length must match cell_count")
        topo_flags |= V2_TOPO_HAS_FACE_IDS
    if edge_kinds is not None:
        if len(edge_kinds) != n_edges:
            raise ValueError("edge_kinds length must match edge_count")
        topo_flags |= V2_TOPO_HAS_EDGE_KINDS
    if topo_tlvs:
        topo_flags |= V2_TOPO_HAS_TLVS

    out = bytearray()
    out.extend(struct.pack("<H", len(name)))
    out.extend(name)
    out.extend(struct.pack("<ffHHB", vb_w, vb_h, n_cells, n_edges, topo_flags))
    for i in range(n_cells):
        cx, cy = centers[i]
        out.extend(struct.pack("<HH", _quantize_coord(float(cx), vb_w), _quantize_coord(float(cy), vb_h)))
        poly = polygons[i]
        if len(poly) > 255:
            raise ValueError("Polygon has more than 255 vertices")
        out.append(len(poly))
        for px, py in poly:
            out.extend(struct.pack("<HH", _quantize_coord(float(px), vb_w), _quantize_coord(float(py), vb_h)))
    for u, v in edges:
        out.extend(struct.pack("<HH", int(u), int(v)))
    if face_ids is not None:
        out.extend(bytes(int(f) & 0xFF for f in face_ids))
    if edge_kinds is not None:
        out.extend(bytes(int(k) & 0xFF for k in edge_kinds))
    if topo_tlvs:
        out.extend(struct.pack("<H", len(topo_tlvs)))
        for tag, payload in topo_tlvs:
            out.extend(_pack_tlv(tag, payload))
    return bytes(out)


def _decode_topology(data: bytes, pos: int) -> tuple[dict, int]:
    if pos + 2 > len(data):
        raise ValueError("Truncated topology name length")
    (name_len,) = struct.unpack_from("<H", data, pos)
    pos += 2
    if pos + name_len + 13 > len(data):
        raise ValueError("Truncated topology header")
    name = data[pos : pos + name_len].decode("utf-8")
    pos += name_len
    vb_w, vb_h, n_cells, n_edges, topo_flags = struct.unpack_from("<ffHHB", data, pos)
    pos += 13

    centers: list[list[float]] = []
    polygons: list[list[list[float]]] = []
    for _ in range(n_cells):
        if pos + 5 > len(data):
            raise ValueError("Truncated topology cell header")
        qcx, qcy, poly_len = struct.unpack_from("<HHB", data, pos)
        pos += 5
        if pos + poly_len * 4 > len(data):
            raise ValueError("Truncated topology polygon vertices")
        centers.append([_dequantize_coord(qcx, vb_w), _dequantize_coord(qcy, vb_h)])
        poly: list[list[float]] = []
        for _ in range(poly_len):
            qx, qy = struct.unpack_from("<HH", data, pos)
            pos += 4
            poly.append([_dequantize_coord(qx, vb_w), _dequantize_coord(qy, vb_h)])
        polygons.append(poly)

    if pos + n_edges * 4 > len(data):
        raise ValueError("Truncated topology edges")
    edges: list[list[int]] = []
    for _ in range(n_edges):
        u, v = struct.unpack_from("<HH", data, pos)
        pos += 4
        edges.append([u, v])

    topo: dict = {
        "name": name,
        "viewbox": [round(vb_w, 2), round(vb_h, 2)],
        "centers": centers,
        "polygons": polygons,
        "edges": edges,
    }
    if topo_flags & V2_TOPO_HAS_FACE_IDS:
        if pos + n_cells > len(data):
            raise ValueError("Truncated topology face_ids")
        topo["face_ids"] = list(data[pos : pos + n_cells])
        pos += n_cells
    if topo_flags & V2_TOPO_HAS_EDGE_KINDS:
        if pos + n_edges > len(data):
            raise ValueError("Truncated topology edge_kinds")
        topo["edge_kinds"] = list(data[pos : pos + n_edges])
        pos += n_edges
    if topo_flags & V2_TOPO_HAS_TLVS:
        if pos + 2 > len(data):
            raise ValueError("Truncated topology TLV count")
        (tlv_count,) = struct.unpack_from("<H", data, pos)
        pos += 2
        tlvs, pos = _unpack_tlvs_count(data, pos, tlv_count)
        topo["tlvs"] = tlvs
    return topo, pos


def _topology_key(topo: dict) -> str:
    tlvs_digest = [
        [int(entry[0]), hashlib.sha256(bytes(entry[-1])).hexdigest()]
        for entry in (topo.get("tlvs") or [])
    ]
    return json.dumps(
        {
            "name": topo.get("name") or topo.get("shape") or "graph",
            "viewbox": topo.get("viewbox"),
            "centers": topo.get("centers"),
            "polygons": topo.get("polygons"),
            "edges": topo.get("edges"),
            "face_ids": topo.get("face_ids"),
            "edge_kinds": topo.get("edge_kinds"),
            "tlvs": tlvs_digest,
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def _encode_edge_list_styled(n_cells: int, raw_edges: object, default_style: int = 0) -> bytes:
    entries: list[tuple[int, int, int]] = []
    if raw_edges:
        seen: set[tuple[int, int]] = set()
        for item in raw_edges:  # type: ignore[union-attr]
            if len(item) == 3:
                u, v, style = int(item[0]), int(item[1]), int(item[2])
            else:
                u, v = int(item[0]), int(item[1])
                style = default_style
            if u == v or not (0 <= u < n_cells and 0 <= v < n_cells):
                continue
            pair = (u, v) if u < v else (v, u)
            if pair not in seen:
                seen.add(pair)
                entries.append((pair[0], pair[1], style & 0xFF))
        entries.sort()
    out = bytearray(struct.pack("<H", len(entries)))
    for u, v, style in entries:
        out.extend(struct.pack("<HHB", u, v, style))
    return bytes(out)


def _encode_grid_or_graph_warps(rows: int, cols: int, raw_warps: object) -> bytes:
    entries: list[tuple[int, int, int]] = []
    n_cells = rows * cols
    if raw_warps:
        seen: set[tuple[int, int]] = set()
        for item in raw_warps:  # type: ignore[union-attr]
            a, b = item[0], item[1]
            style = int(item[2]) if len(item) > 2 else 0
            if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
                u = int(a[0]) * cols + int(a[1])
                v = int(b[0]) * cols + int(b[1])
            elif not isinstance(a, (list, tuple)) and not isinstance(b, (list, tuple)):
                u, v = int(a), int(b)
            else:
                continue
            if u == v or not (0 <= u < n_cells and 0 <= v < n_cells):
                continue
            pair = (u, v) if u < v else (v, u)
            if pair not in seen:
                seen.add(pair)
                entries.append((pair[0], pair[1], style & 0xFF))
        entries.sort()
    out = bytearray(struct.pack("<H", len(entries)))
    for u, v, style in entries:
        out.extend(struct.pack("<HHB", u, v, style))
    return bytes(out)


def _encode_directed_edges(
    n_cells: int,
    raw_edges: object,
    rows: int | None = None,
    cols: int | None = None,
) -> bytes:
    """Encode ordered directed cell pairs as <H count + count * <HH (from_cell, to_cell)."""
    pairs: list[tuple[int, int]] = []
    if isinstance(raw_edges, (list, tuple)):
        seen: set[tuple[int, int]] = set()
        for item in raw_edges:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                continue
            a, b = item
            if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
                if rows is None or cols is None or len(a) != 2 or len(b) != 2:
                    continue
                r1, c1 = int(a[0]), int(a[1])
                r2, c2 = int(b[0]), int(b[1])
                if not (0 <= r1 < rows and 0 <= c1 < cols and 0 <= r2 < rows and 0 <= c2 < cols):
                    continue
                u = r1 * cols + c1
                v = r2 * cols + c2
            elif not isinstance(a, (list, tuple)) and not isinstance(b, (list, tuple)):
                u, v = int(a), int(b)
            else:
                continue
            if u == v or not (0 <= u < n_cells and 0 <= v < n_cells):
                continue
            pair = (u, v)
            if pair not in seen:
                seen.add(pair)
                pairs.append(pair)
    out = bytearray(struct.pack("<H", len(pairs)))
    for u, v in pairs:
        out.extend(struct.pack("<HH", u, v))
    return bytes(out)


def encode_pack_v2(
    levels: list[dict],
    title: str,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    topologies: list[dict] | None = None,
    category: str | None = None,
    tags: list[str] | None = None,
    author_notes: dict | None = None,
    palette_hint: str | None = None,
) -> bytes:
    """Encode grid and/or graph-topology levels into FLPK v2 binary format."""
    title_bytes = title.encode("utf-8")
    if len(title_bytes) > 65535:
        raise ValueError("Pack title exceeds 65535 UTF-8 bytes")

    meta_tlv_buf = bytearray()
    if category:
        meta_tlv_buf.extend(_pack_tlv(TLV_CATEGORY, category.encode("utf-8")))
    if tags:
        meta_tlv_buf.extend(_pack_tlv(TLV_TAGS, json.dumps(tags, separators=(",", ":")).encode("utf-8")))
    if author_notes:
        meta_tlv_buf.extend(_pack_tlv(TLV_AUTHOR_NOTES, json.dumps(author_notes, separators=(",", ":")).encode("utf-8")))
    if palette_hint:
        meta_tlv_buf.extend(_pack_tlv(TLV_PALETTE_HINT, palette_hint.encode("utf-8")))

    topo_list: list[dict] = []
    topo_map: dict[str, int] = {}
    if topologies:
        for t in topologies:
            k = _topology_key(t)
            if k not in topo_map:
                topo_map[k] = len(topo_list)
                topo_list.append(t)

    def register_topo(t: dict) -> int:
        k = _topology_key(t)
        idx = topo_map.get(k)
        if idx is None:
            idx = len(topo_list)
            topo_map[k] = idx
            topo_list.append(t)
        return idx

    level_chunks: list[bytes] = []
    for idx, lvl in enumerate(levels):
        is_graph = "polygons" in lvl or "topology_index" in lvl or lvl.get("board_kind") == "topology"
        l_fill = bool(lvl.get("fill_all", fill_all))
        l_no_touch = bool(lvl.get("forbid_self_touch", forbid_self_touch))
        l_flags = 0
        if l_fill:
            l_flags |= V2_LVL_FILL_ALL
        if l_no_touch:
            l_flags |= V2_LVL_FORBID_SELF_TOUCH
        if l_fill != fill_all or l_no_touch != forbid_self_touch:
            l_flags |= V2_LVL_OVERRIDE_RULES

        tlvs: list[tuple[int, bytes]] = []
        body = bytearray()
        rows = 0
        cols = 0
        n_cells = 0

        if is_graph:
            if "topology_index" in lvl:
                t_idx = int(lvl["topology_index"])
                topo = topo_list[t_idx]
            else:
                topo = {
                    "name": lvl.get("shape") or lvl.get("name") or "graph",
                    "viewbox": lvl.get("viewbox"),
                    "centers": lvl.get("centers"),
                    "polygons": lvl.get("polygons"),
                    "edges": lvl.get("edges"),
                    "face_ids": lvl.get("face_ids"),
                    "edge_kinds": lvl.get("edge_kinds"),
                }
                topo_tlvs: list[tuple[int, bytes]] = []
                if lvl.get("mesh3d") is not None:
                    topo_tlvs.append(
                        (TLV_TOPO_MESH3D, json.dumps(lvl["mesh3d"], separators=(",", ":")).encode("utf-8"))
                    )
                if lvl.get("layer_z") is not None:
                    topo_tlvs.append((TLV_TOPO_LAYER_Z, bytes(int(z) & 0xFF for z in lvl["layer_z"])))
                if lvl.get("required_edges") is not None:
                    req_buf = bytearray()
                    for ei in lvl["required_edges"]:
                        req_buf.extend(struct.pack("<H", int(ei)))
                    topo_tlvs.append((TLV_TOPO_REQUIRED, bytes(req_buf)))
                if topo_tlvs:
                    topo["tlvs"] = topo_tlvs
                t_idx = register_topo(topo)
            n_cells = len(topo["polygons"])
            raw_sol = lvl.get("sol")
            if raw_sol is None:
                sols = lvl.get("solutions") or []
                raw_sol = sols[0] if sols else None
            has_sol = raw_sol is not None
            if has_sol:
                l_flags |= V2_LVL_HAS_SOLUTION
            ep_set: set[int] = set()
            raw_eps = lvl.get("endpoints") or {}
            if isinstance(raw_eps, dict):
                for pair in raw_eps.values():
                    for p in pair:
                        ep_set.add(int(p))
            max_color = max((int(v) for v in (raw_sol or []) if int(v) >= 0), default=-1)
            num_colors = int(lvl.get("num_colors", len(raw_eps) or (max_color + 1)))
            if num_colors > VOID_BYTE or max_color >= VOID_BYTE:
                raise ValueError(f"Level index {idx}: color count exceeds FLPK v2 limit ({VOID_BYTE}; 0x7E reserved for VOID)")
            blocked_set = {int(b) for b in (lvl.get("blocked") or [])}
            body.extend(struct.pack("<H", t_idx))
            for ci in range(n_cells):
                if ci in blocked_set:
                    body.append(VOID_BYTE)
                    continue
                if has_sol:
                    v = int(raw_sol[ci])  # type: ignore[index]
                    if v == -2:
                        body.append(VOID_BYTE)
                    elif v < 0:
                        body.append(EMPTY_BYTE)
                    else:
                        b = v & 0x7F
                        if ci in ep_set:
                            b |= ENDPOINT_BIT
                        body.append(b)
                else:
                    body.append(EMPTY_BYTE)
            if lvl.get("edge_walls"):
                ew = [int(e) for e in lvl["edge_walls"]]
                ew_buf = bytearray(struct.pack("<H", len(ew)))
                for e in ew:
                    ew_buf.extend(struct.pack("<H", e))
                tlvs.append((TLV_EDGE_WALLS, bytes(ew_buf)))
            if lvl.get("warps"):
                tlvs.append((TLV_WARPS, _encode_edge_list_styled(n_cells, lvl["warps"])))
            if lvl.get("links"):
                tlvs.append((TLV_LINKS, _encode_edge_list(1, n_cells, lvl["links"])))
            if lvl.get("graph_bridges"):
                gb = lvl["graph_bridges"]
                gb_buf = bytearray(struct.pack("<H", len(gb)))
                for entry in gb:
                    gb_buf.extend(V2_GRAPH_BRIDGE_STRUCT.pack(*entry))
                tlvs.append((TLV_GRAPH_BRIDGES, bytes(gb_buf)))
        else:
            rows = int(lvl["rows"])
            cols = int(lvl["cols"])
            if not (1 <= rows <= 255 and 1 <= cols <= 255):
                raise ValueError(f"Level index {idx}: rows/cols out of byte range ({rows}x{cols})")
            n_cells = rows * cols
            sols = lvl.get("solutions") or []
            has_sol = bool(sols)
            if has_sol:
                l_flags |= V2_LVL_HAS_SOLUTION
            sol = sols[0] if has_sol else lvl.get("puzzle")
            if sol is None:
                raise ValueError(f"Level index {idx} is missing both solutions[0] and puzzle")
            num_colors = int(lvl.get("num_colors", 0))
            max_color = max((v for row in sol for v in row if v >= 0), default=-1)
            if num_colors <= 0:
                num_colors = max_color + 1
            if max_color >= VOID_BYTE or num_colors > VOID_BYTE:
                raise ValueError(f"Level index {idx}: color count exceeds FLPK v2 limit ({VOID_BYTE}; 0x7E reserved for VOID)")
            eps = _extract_endpoints(lvl, rows, cols)
            blocked_rc: set[tuple[int, int]] = set()
            for item in lvl.get("blocked") or []:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    blocked_rc.add((int(item[0]), int(item[1])))
                elif not isinstance(item, (list, tuple)):
                    blocked_rc.add(divmod(int(item), cols))
            body.extend((rows, cols))
            for r in range(rows):
                row = sol[r]
                for c in range(cols):
                    if (r, c) in blocked_rc:
                        body.append(VOID_BYTE)
                        continue
                    v = int(row[c])
                    if v == -2:
                        body.append(VOID_BYTE)
                    elif v < 0:
                        body.append(EMPTY_BYTE)
                    else:
                        b = v & 0x7F
                        if (r, c) in eps:
                            b |= ENDPOINT_BIT
                        body.append(b)
            if lvl.get("walls"):
                tlvs.append((TLV_GRID_WALLS, _encode_walls_bitmask(rows, cols, lvl["walls"])))
            if lvl.get("warps"):
                tlvs.append((TLV_WARPS, _encode_grid_or_graph_warps(rows, cols, lvl["warps"])))
            if lvl.get("links"):
                tlvs.append((TLV_LINKS, _encode_edge_list(rows, cols, lvl["links"])))
            if lvl.get("bridges"):
                raw_b = lvl["bridges"]
                b_colors = lvl.get("bridge_colors") or {}
                b_buf = bytearray(struct.pack("<H", len(raw_b)))
                for item in raw_b:
                    if isinstance(item, (list, tuple)) and len(item) == 2:
                        br, bc = int(item[0]), int(item[1])
                    elif not isinstance(item, (list, tuple)):
                        br, bc = divmod(int(item), cols)
                    else:
                        continue
                    pair = b_colors.get(f"{br},{bc}") or [sol[br][bc], sol[br][bc]]
                    b_buf.extend(BRIDGE_STRUCT.pack(br * cols + bc, int(pair[0]) & 0x7F, int(pair[1]) & 0x7F))
                tlvs.append((TLV_GRID_BRIDGES, bytes(b_buf)))

        if lvl.get("directed_edges"):
            de_payload = _encode_directed_edges(
                n_cells,
                lvl["directed_edges"],
                rows=None if is_graph else rows,
                cols=None if is_graph else cols,
            )
            if struct.unpack_from("<H", de_payload, 0)[0] > 0:
                tlvs.append((TLV_DIRECTED_EDGES, de_payload))
        if lvl.get("length_hints"):
            raw_hints = lvl["length_hints"]
            if not isinstance(raw_hints, dict):
                raise ValueError(f"Level index {idx}: length_hints must be a dict")
            hint_map: dict[int, int] = {}
            for k, v in raw_hints.items():
                cid = int(k)
                tlen = int(v)
                if not (0 <= cid < VOID_BYTE):
                    raise ValueError(f"Level index {idx}: invalid length_hints color_id {cid}")
                if not (2 <= tlen <= 65535):
                    raise ValueError(f"Level index {idx}: invalid length_hints target_cell_count {tlen}")
                hint_map[cid] = tlen
            hint_items = sorted(hint_map.items())
            if len(hint_items) > 255:
                raise ValueError(f"Level index {idx}: length_hints count exceeds 255")
            lh_buf = bytearray((len(hint_items),))
            for cid, tlen in hint_items:
                lh_buf.extend(V2_LENGTH_HINT_STRUCT.pack(cid, tlen))
            tlvs.append((TLV_LENGTH_HINTS, bytes(lh_buf)))
        if lvl.get("prism_nodes"):
            raw_prisms = lvl["prism_nodes"]
            prism_items: list[tuple[int, int, int]] = []
            for entry in raw_prisms:
                cell_raw, ca_raw, cb_raw = entry
                if isinstance(cell_raw, (list, tuple)):
                    if is_graph or len(cell_raw) != 2:
                        raise ValueError(f"Level index {idx}: invalid prism_nodes cell {cell_raw!r}")
                    pr, pc = int(cell_raw[0]), int(cell_raw[1])
                    if not (0 <= pr < rows and 0 <= pc < cols):
                        raise ValueError(f"Level index {idx}: prism_nodes cell out of range ({pr}, {pc})")
                    ci = pr * cols + pc
                else:
                    ci = int(cell_raw)
                ca, cb = int(ca_raw), int(cb_raw)
                if not (0 <= ci < n_cells):
                    raise ValueError(f"Level index {idx}: prism_nodes cell_idx {ci} out of range")
                if not (0 <= ca < VOID_BYTE and 0 <= cb < VOID_BYTE):
                    raise ValueError(f"Level index {idx}: prism_nodes colors ({ca}, {cb}) out of range")
                prism_items.append((ci, ca, cb))
            prism_items.sort(key=lambda item: item[0])
            if len(prism_items) > 255:
                raise ValueError(f"Level index {idx}: prism_nodes count exceeds 255")
            pn_buf = bytearray((len(prism_items),))
            for ci, ca, cb in prism_items:
                pn_buf.extend(V2_PRISM_NODE_STRUCT.pack(ci, ca, cb))
            tlvs.append((TLV_PRISM_NODES, bytes(pn_buf)))
        if lvl.get("mirror_axis") is not None:
            axis = int(lvl["mirror_axis"])
            if axis not in (1, 2, 3):
                raise ValueError("Invalid TLV_MIRROR_AXIS")
            tlvs.append((TLV_MIRROR_AXIS, bytes((axis,))))
        if lvl.get("layer_count") is not None:
            layers = int(lvl["layer_count"])
            if not (2 <= layers <= 255) or (not is_graph and rows % layers != 0):
                raise ValueError("Invalid TLV_LAYER_COUNT")
            tlvs.append((TLV_LAYER_COUNT, bytes((layers,))))
        if lvl.get("metrics") and isinstance(lvl["metrics"], dict):
            m = lvl["metrics"]
            turns = min(65535, int(m.get("total_turns", 0)))
            nodes = int(m.get("solver_nodes", 0))
            fscore = float(m.get("fun_score", 0.0))
            tier = DIFFICULTY_TIER_IDS.get(difficulty_label(fscore), 0)
            tlvs.append((TLV_METRICS, V2_METRICS_STRUCT.pack(turns, nodes, min(65535, round(fscore * 100)), tier)))
        if lvl.get("par_moves") is not None or lvl.get("target_time_s") is not None:
            tlvs.append((TLV_PAR_TIME, V2_PAR_TIME_STRUCT.pack(int(lvl.get("par_moves", 0)), int(lvl.get("target_time_s", 0)))))
        if lvl.get("mode") in V2_MODE_IDS:
            tlvs.append((TLV_MODE, bytes((V2_MODE_IDS[lvl["mode"]],))))
        if lvl.get("name"):
            tlvs.append((TLV_NAME, str(lvl["name"]).encode("utf-8")))
        for extra_tag, extra_payload in lvl.get("extra_tlvs") or []:
            tlvs.append((int(extra_tag) & 0xFF, bytes(extra_payload)))

        if tlvs:
            l_flags |= V2_LVL_HAS_TLVS

        rec = bytearray((V2_BOARD_TOPOLOGY if is_graph else V2_BOARD_GRID, l_flags, num_colors))
        rec.extend(body)
        if tlvs:
            rec.extend(struct.pack("<H", len(tlvs)))
            for tag, payload in tlvs:
                rec.extend(_pack_tlv(tag, payload))
        level_chunks.append(bytes(rec))

    pack_flags = 0
    if fill_all:
        pack_flags |= V2_PACK_FILL_ALL
    if forbid_self_touch:
        pack_flags |= V2_PACK_FORBID_SELF_TOUCH
    if meta_tlv_buf:
        pack_flags |= V2_PACK_HAS_TLVS

    out = bytearray()
    out.extend(
        V2_HEADER_STRUCT.pack(
            MAGIC,
            VERSION_V2,
            pack_flags,
            len(level_chunks),
            len(topo_list),
            len(title_bytes),
            len(meta_tlv_buf),
            0,
        )
    )
    out.extend(title_bytes)
    out.extend(meta_tlv_buf)
    for t in topo_list:
        out.extend(_encode_topology(t))
    for chunk in level_chunks:
        out.extend(chunk)
    return bytes(out)


def decode_pack_v2(data: bytes) -> dict:
    """Decode an FLPK v2 binary pack (preserving unknown TLV tags safely)."""
    if len(data) < V2_HEADER_STRUCT.size:
        raise ValueError("Data too short for FLPK v2 header")
    magic, version, pack_flags, level_count, topo_count, title_len, meta_tlv_len, _reserved = (
        V2_HEADER_STRUCT.unpack_from(data, 0)
    )
    if magic != MAGIC:
        raise ValueError(f"Bad magic: {magic!r}")
    if version != VERSION_V2:
        raise ValueError(f"Unsupported FLPK v2 version: {version}")
    pos = V2_HEADER_STRUCT.size
    if pos + title_len + meta_tlv_len > len(data):
        raise ValueError("Truncated FLPK v2 title or metadata")
    title = data[pos : pos + title_len].decode("utf-8")
    pos += title_len
    meta_tlvs = _unpack_tlvs_bytes(data[pos : pos + meta_tlv_len]) if meta_tlv_len else []
    pos += meta_tlv_len

    default_fill_all = bool(pack_flags & V2_PACK_FILL_ALL)
    default_no_touch = bool(pack_flags & V2_PACK_FORBID_SELF_TOUCH)
    pack_meta: dict = {}
    for tag, _tflags, payload in meta_tlvs:
        if tag == TLV_CATEGORY:
            pack_meta["category"] = payload.decode("utf-8")
        elif tag == TLV_TAGS:
            pack_meta["tags"] = json.loads(payload.decode("utf-8"))
        elif tag == TLV_AUTHOR_NOTES:
            pack_meta["author_notes"] = json.loads(payload.decode("utf-8"))
        elif tag == TLV_PALETTE_HINT:
            pack_meta["palette_hint"] = payload.decode("utf-8")

    topologies: list[dict] = []
    for _ in range(topo_count):
        topo, pos = _decode_topology(data, pos)
        topologies.append(topo)

    levels: list[dict] = []
    has_walls = False
    has_warps = False
    has_links = False
    has_bridges = False
    has_shapes = topo_count > 0

    for _ in range(level_count):
        if pos + 3 > len(data):
            raise ValueError("Truncated FLPK v2 level header")
        board_kind, l_flags, num_colors = data[pos], data[pos + 1], data[pos + 2]
        pos += 3
        override = bool(l_flags & V2_LVL_OVERRIDE_RULES)
        fill_all = bool(l_flags & V2_LVL_FILL_ALL) if override else default_fill_all
        no_touch = bool(l_flags & V2_LVL_FORBID_SELF_TOUCH) if override else default_no_touch
        has_sol = bool(l_flags & V2_LVL_HAS_SOLUTION)

        if board_kind == V2_BOARD_TOPOLOGY:
            if pos + 2 > len(data):
                raise ValueError("Truncated FLPK v2 topology_index")
            (t_idx,) = struct.unpack_from("<H", data, pos)
            pos += 2
            if t_idx >= len(topologies):
                raise ValueError(f"Invalid topology_index: {t_idx}")
            n_cells = len(topologies[t_idx]["polygons"])
            if pos + n_cells > len(data):
                raise ValueError("Truncated FLPK v2 topology cell data")
            cells = data[pos : pos + n_cells]
            pos += n_cells
            if any(b == VOID_BYTE for b in cells):
                has_shapes = True
            lvl: dict = {
                "board_kind": "topology",
                "topology_index": t_idx,
                "num_colors": num_colors,
                "fill_all": fill_all,
                "forbid_self_touch": no_touch,
                "has_solution": has_sol,
                "cells": cells,
            }
            rows = cols = 0
        elif board_kind == V2_BOARD_GRID:
            if pos + 2 > len(data):
                raise ValueError("Truncated FLPK v2 grid dims")
            rows, cols = data[pos], data[pos + 1]
            pos += 2
            n_cells = rows * cols
            if pos + n_cells > len(data):
                raise ValueError("Truncated FLPK v2 grid cell data")
            cells = data[pos : pos + n_cells]
            pos += n_cells
            if any(b == VOID_BYTE for b in cells):
                has_shapes = True
            lvl = {
                "board_kind": "grid",
                "rows": rows,
                "cols": cols,
                "num_colors": num_colors,
                "fill_all": fill_all,
                "forbid_self_touch": no_touch,
                "has_solution": has_sol,
                "cells": cells,
            }
        else:
            raise ValueError(f"Unknown FLPK v2 board_kind: {board_kind}")

        if l_flags & V2_LVL_HAS_TLVS:
            if pos + 2 > len(data):
                raise ValueError("Truncated FLPK v2 level TLV count")
            (tlv_count,) = struct.unpack_from("<H", data, pos)
            pos += 2
            tlvs, pos = _unpack_tlvs_count(data, pos, tlv_count)
            unknown_tlvs: list[tuple[int, bytes]] = []
            for tag, _tflags, payload in tlvs:
                if tag == TLV_GRID_WALLS and board_kind == V2_BOARD_GRID:
                    lvl["walls"] = decode_walls_bitmask(rows, cols, payload)
                    has_walls = True
                elif tag == TLV_EDGE_WALLS:
                    if len(payload) < 2:
                        raise ValueError("Truncated TLV_EDGE_WALLS count")
                    (cnt,) = struct.unpack_from("<H", payload, 0)
                    if 2 + cnt * 2 > len(payload):
                        raise ValueError("Truncated TLV_EDGE_WALLS entries")
                    lvl["edge_walls"] = [struct.unpack_from("<H", payload, 2 + i * 2)[0] for i in range(cnt)]
                    has_walls = True
                elif tag == TLV_WARPS:
                    if len(payload) < 2:
                        raise ValueError("Truncated TLV_WARPS count")
                    (cnt,) = struct.unpack_from("<H", payload, 0)
                    if 2 + cnt * 5 > len(payload):
                        raise ValueError("Truncated TLV_WARPS entries")
                    warps = []
                    for i in range(cnt):
                        u, v, style = struct.unpack_from("<HHB", payload, 2 + i * 5)
                        if board_kind == V2_BOARD_GRID:
                            r1, c1 = divmod(u, cols)
                            r2, c2 = divmod(v, cols)
                            warps.append([[r1, c1], [r2, c2], style] if style else [[r1, c1], [r2, c2]])
                        else:
                            warps.append([u, v, style])
                    lvl["warps"] = warps
                    has_warps = True
                elif tag == TLV_LINKS:
                    if board_kind == V2_BOARD_GRID:
                        links, _ = decode_edge_list(rows, cols, payload, 0)
                    else:
                        if len(payload) < 2:
                            raise ValueError("Truncated TLV_LINKS count")
                        (cnt,) = struct.unpack_from("<H", payload, 0)
                        if 2 + cnt * 4 > len(payload):
                            raise ValueError("Truncated TLV_LINKS entries")
                        links = [list(struct.unpack_from("<HH", payload, 2 + i * 4)) for i in range(cnt)]
                    lvl["links"] = links
                    has_links = True
                elif tag == TLV_GRID_BRIDGES and board_kind == V2_BOARD_GRID:
                    if len(payload) < 2:
                        raise ValueError("Truncated TLV_GRID_BRIDGES count")
                    (cnt,) = struct.unpack_from("<H", payload, 0)
                    if 2 + cnt * BRIDGE_STRUCT.size > len(payload):
                        raise ValueError("Truncated TLV_GRID_BRIDGES entries")
                    bridges = []
                    for i in range(cnt):
                        ci, hc, vc = BRIDGE_STRUCT.unpack_from(payload, 2 + i * BRIDGE_STRUCT.size)
                        bridges.append((ci, hc, vc))
                    lvl["bridges"] = bridges
                    has_bridges = True
                elif tag == TLV_GRAPH_BRIDGES:
                    if len(payload) < 2:
                        raise ValueError("Truncated TLV_GRAPH_BRIDGES count")
                    (cnt,) = struct.unpack_from("<H", payload, 0)
                    if 2 + cnt * V2_GRAPH_BRIDGE_STRUCT.size > len(payload):
                        raise ValueError("Truncated TLV_GRAPH_BRIDGES entries")
                    gb = []
                    for i in range(cnt):
                        gb.append(V2_GRAPH_BRIDGE_STRUCT.unpack_from(payload, 2 + i * V2_GRAPH_BRIDGE_STRUCT.size))
                    lvl["graph_bridges"] = gb
                    has_bridges = True
                elif tag == TLV_METRICS and len(payload) == V2_METRICS_STRUCT.size:
                    turns, nodes, fscore_x100, tier = V2_METRICS_STRUCT.unpack(payload)
                    lvl["metrics"] = {
                        "total_turns": turns,
                        "solver_nodes": nodes,
                        "fun_score": round(fscore_x100 / 100.0, 2),
                        "difficulty_tier": tier,
                    }
                elif tag == TLV_PAR_TIME and len(payload) == V2_PAR_TIME_STRUCT.size:
                    par_moves, target_time_s = V2_PAR_TIME_STRUCT.unpack(payload)
                    lvl["par_moves"] = par_moves
                    lvl["target_time_s"] = target_time_s
                elif tag == TLV_MODE:
                    if len(payload) < 1:
                        raise ValueError("Truncated TLV_MODE")
                    lvl["mode"] = V2_MODE_NAMES.get(payload[0], payload[0])
                elif tag == TLV_NAME:
                    lvl["name"] = payload.decode("utf-8")
                elif tag == TLV_DIRECTED_EDGES:
                    if len(payload) < 2:
                        raise ValueError("Truncated TLV_DIRECTED_EDGES count")
                    (cnt,) = struct.unpack_from("<H", payload, 0)
                    if 2 + cnt * 4 > len(payload):
                        raise ValueError("Truncated TLV_DIRECTED_EDGES entries")
                    directed: list[list] = []
                    seen_dir: set[tuple[int, int]] = set()
                    for i in range(cnt):
                        u, v = struct.unpack_from("<HH", payload, 2 + i * 4)
                        if u == v or not (0 <= u < n_cells and 0 <= v < n_cells):
                            raise ValueError(f"Invalid TLV_DIRECTED_EDGES pair ({u}, {v})")
                        if (u, v) in seen_dir:
                            continue
                        seen_dir.add((u, v))
                        if board_kind == V2_BOARD_GRID:
                            r1, c1 = divmod(u, cols)
                            r2, c2 = divmod(v, cols)
                            directed.append([[r1, c1], [r2, c2]])
                        else:
                            directed.append([u, v])
                    lvl["directed_edges"] = directed
                elif tag == TLV_LENGTH_HINTS:
                    if len(payload) < 1:
                        raise ValueError("Truncated TLV_LENGTH_HINTS count")
                    cnt = payload[0]
                    if 1 + cnt * V2_LENGTH_HINT_STRUCT.size > len(payload):
                        raise ValueError("Truncated TLV_LENGTH_HINTS entries")
                    hints: dict[int, int] = {}
                    for i in range(cnt):
                        cid, tlen = V2_LENGTH_HINT_STRUCT.unpack_from(
                            payload, 1 + i * V2_LENGTH_HINT_STRUCT.size
                        )
                        if not (0 <= cid < VOID_BYTE) or tlen < 2:
                            raise ValueError(f"Invalid TLV_LENGTH_HINTS entry ({cid}, {tlen})")
                        hints[cid] = tlen
                    lvl["length_hints"] = hints
                elif tag == TLV_PRISM_NODES:
                    if len(payload) < 1:
                        raise ValueError("Truncated TLV_PRISM_NODES count")
                    cnt = payload[0]
                    if 1 + cnt * V2_PRISM_NODE_STRUCT.size > len(payload):
                        raise ValueError("Truncated TLV_PRISM_NODES entries")
                    prisms: list[tuple[int, int, int]] = []
                    for i in range(cnt):
                        ci, ca, cb = V2_PRISM_NODE_STRUCT.unpack_from(
                            payload, 1 + i * V2_PRISM_NODE_STRUCT.size
                        )
                        if not (0 <= ci < n_cells) or not (0 <= ca < VOID_BYTE and 0 <= cb < VOID_BYTE):
                            raise ValueError(f"Invalid TLV_PRISM_NODES entry ({ci}, {ca}, {cb})")
                        prisms.append((ci, ca, cb))
                    lvl["prism_nodes"] = prisms
                elif tag == TLV_MIRROR_AXIS:
                    if len(payload) != 1 or payload[0] not in (1, 2, 3):
                        raise ValueError("Invalid TLV_MIRROR_AXIS")
                    lvl["mirror_axis"] = payload[0]
                elif tag == TLV_LAYER_COUNT:
                    if len(payload) != 1 or payload[0] < 2 or (board_kind == V2_BOARD_GRID and rows % payload[0] != 0):
                        raise ValueError("Invalid TLV_LAYER_COUNT")
                    lvl["layer_count"] = payload[0]
                else:
                    unknown_tlvs.append((tag, payload))
            if unknown_tlvs:
                lvl["unknown_tlvs"] = unknown_tlvs

        levels.append(lvl)

    if pos != len(data):
        raise ValueError(f"Trailing bytes in FLPK v2: {len(data) - pos}")

    return {
        "version": VERSION_V2,
        "fill_all": default_fill_all,
        "forbid_self_touch": default_no_touch,
        "has_walls": has_walls,
        "has_warps": has_warps,
        "has_links": has_links,
        "has_bridges": has_bridges,
        "has_shapes": has_shapes,
        "title": title,
        "meta": pack_meta,
        "topologies": topologies,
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
        if decoded["version"] == VERSION_V2:
            size_set: set[str] = set()
            scores: list[float] = []
            topos = decoded["topologies"]
            for lvl in decoded["levels"]:
                if lvl["board_kind"] == "grid":
                    size_set.add(f"{lvl['rows']}x{lvl['cols']}")
                else:
                    size_set.add(topos[lvl["topology_index"]]["name"])
                if (
                    not lvl.get("has_solution")
                    and isinstance(lvl.get("metrics"), dict)
                    and "total_turns" not in lvl["metrics"]
                    and "fun_score" in lvl["metrics"]
                ):
                    scores.append(float(lvl["metrics"]["fun_score"]))
                else:
                    scores.append(_compute_v2_level_fun_score(lvl, topos))
            sizes = sorted(size_set)
            avg_score = round(sum(scores) / len(scores), 2) if scores else 0.0
        else:
            sizes = sorted(
                {f"{rec[0]}x{rec[1]}" for rec in decoded["levels"]},
                key=lambda s: tuple(map(int, s.split("x"))),
            )
            lvl_dicts = _decode_pack_to_dicts(decoded)
            avg_score = (
                round(sum(compute_fun_score(lvl) for lvl in lvl_dicts) / len(lvl_dicts), 2)
                if lvl_dicts
                else 0.0
            )
        stem = pf.name.removesuffix(".gz").removesuffix(".flp")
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


_D4_PERMS_CACHE: dict[tuple[int, int], tuple[tuple[int, ...], ...]] = {}


def _d4_perms(rows: int, cols: int) -> tuple[tuple[int, ...], ...]:
    key = (rows, cols)
    cached = _D4_PERMS_CACHE.get(key)
    if cached is not None:
        return cached
    transforms = range(8) if rows == cols else (0, 2, 4, 5)
    perms = tuple(
        tuple(
            _transform_coord(r, c, rows, cols, t)[0] * cols + _transform_coord(r, c, rows, cols, t)[1]
            for r in range(rows)
            for c in range(cols)
        )
        for t in transforms
    )
    _D4_PERMS_CACHE[key] = perms
    return perms


def _relabel_first_seen(grid: list[list[int]]) -> tuple[tuple[int, ...], ...]:
    remap: dict[int, int] = {}
    nxt = 0
    rows_out: list[tuple[int, ...]] = []
    for row in grid:
        out_row: list[int] = []
        append = out_row.append
        for v in row:
            if v < 0:
                append(-1)
            else:
                rv = remap.get(v)
                if rv is None:
                    rv = nxt
                    remap[v] = nxt
                    nxt += 1
                append(rv)
        rows_out.append(tuple(out_row))
    return tuple(rows_out)


def _canon_d4_color(grid: list[list[int]], rows: int, cols: int) -> tuple[tuple[int, ...], ...]:
    flat = [v for row in grid for v in row]
    best: list[int] | None = None
    for perm in _d4_perms(rows, cols):
        remap: dict[int, int] = {}
        nxt = 0
        cand: list[int] = []
        append = cand.append
        for idx in perm:
            v = flat[idx]
            if v < 0:
                append(-1)
            else:
                rv = remap.get(v)
                if rv is None:
                    rv = nxt
                    remap[v] = nxt
                    nxt += 1
                append(rv)
        if best is None or cand < best:
            best = cand
    assert best is not None
    return tuple(tuple(best[r * cols : (r + 1) * cols]) for r in range(rows))


def _decode_pack_to_dicts(pack: dict) -> list[dict]:
    """Convert a decoded FLPK v1/v2 pack dict into level dicts for audit/scoring."""
    out: list[dict] = []
    if pack.get("version") == VERSION_V2:
        for rec in pack["levels"]:
            is_graph = rec.get("board_kind") == "topology"
            cells = rec["cells"]
            rows = 1 if is_graph else int(rec["rows"])
            cols = len(cells) if is_graph else int(rec["cols"])
            puzzle = [[-1] * cols for _ in range(rows)]
            sol = [[-1] * cols for _ in range(rows)]
            blocked: list[list[int]] = []
            for idx, b in enumerate(cells):
                r, c = (0, idx) if is_graph else divmod(idx, cols)
                if b == VOID_BYTE:
                    blocked.append([r, c])
                    continue
                color = b & 0x7F
                if color != EMPTY_BYTE:
                    sol[r][c] = color
                    if b & ENDPOINT_BIT:
                        puzzle[r][c] = color
            lvl: dict = {
                "rows": rows,
                "cols": cols,
                "num_colors": int(rec["num_colors"]),
                "fill_all": bool(rec.get("fill_all", pack["fill_all"])),
                "forbid_self_touch": bool(rec.get("forbid_self_touch", pack["forbid_self_touch"])),
                "puzzle": puzzle,
                "solutions": [sol],
            }
            if is_graph:
                t_idx = int(rec["topology_index"])
                lvl["board_kind"] = "topology"
                lvl["topology_index"] = t_idx
                topo = pack["topologies"][t_idx]
                if "edges" in topo:
                    lvl["edges"] = topo["edges"]
                for t_entry in topo.get("tlvs") or []:
                    if int(t_entry[0]) == TLV_TOPO_REQUIRED:
                        t_buf = bytes(t_entry[-1])
                        lvl["required_edges"] = [
                            struct.unpack_from("<H", t_buf, off)[0]
                            for off in range(0, len(t_buf) - 1, 2)
                        ]
                        break
            if blocked:
                lvl["blocked"] = blocked
            if rec.get("walls"):
                lvl["walls"] = rec["walls"]
            if rec.get("edge_walls"):
                lvl["edge_walls"] = rec["edge_walls"]
            if rec.get("warps"):
                lvl["warps"] = rec["warps"]
            if rec.get("links"):
                lvl["links"] = rec["links"]
            if rec.get("bridges"):
                lvl["bridges"] = [[idx // cols, idx % cols] for idx, _, _ in rec["bridges"]]
                lvl["bridge_colors"] = {f"{idx // cols},{idx % cols}": [hc, vc] for idx, hc, vc in rec["bridges"]}
            if rec.get("graph_bridges"):
                lvl["graph_bridges"] = rec["graph_bridges"]
            for key in (
                "directed_edges",
                "length_hints",
                "prism_nodes",
                "mirror_axis",
                "layer_count",
                "metrics",
                "par_moves",
                "target_time_s",
                "mode",
                "name",
            ):
                if key in rec:
                    lvl[key] = rec[key]
            out.append(lvl)
        return out

    has_walls = bool(pack.get("has_walls"))
    has_warps = bool(pack.get("has_warps"))
    has_links = bool(pack.get("has_links"))
    has_bridges = bool(pack.get("has_bridges"))
    has_shapes = bool(pack.get("has_shapes"))
    p_fill = pack["fill_all"]
    p_notouch = pack["forbid_self_touch"]
    append_out = out.append
    for rec in pack["levels"]:
        rows, cols, num_colors, cells = rec[0], rec[1], rec[2], rec[3]
        puzzle = [[-1] * cols for _ in range(rows)]
        sol = [[-1] * cols for _ in range(rows)]
        base = 0
        for r in range(rows):
            p_row = puzzle[r]
            s_row = sol[r]
            for c in range(cols):
                b = cells[base + c]
                color = b & 0x7F
                if color != EMPTY_BYTE:
                    s_row[c] = color
                    if b & ENDPOINT_BIT:
                        p_row[c] = color
            base += cols
        lvl = {
            "rows": rows,
            "cols": cols,
            "num_colors": num_colors,
            "fill_all": p_fill,
            "forbid_self_touch": p_notouch,
            "puzzle": puzzle,
            "solutions": [sol],
        }
        if has_walls and len(rec) > 4 and rec[4]:
            lvl["walls"] = decode_walls_bitmask(rows, cols, rec[4])
        if has_warps and len(rec) > 5 and rec[5]:
            lvl["warps"] = rec[5]
        if has_links and len(rec) > 6 and rec[6]:
            lvl["links"] = rec[6]
        if has_bridges and len(rec) > 7 and rec[7]:
            lvl["bridges"] = [[idx // cols, idx % cols] for idx, _, _ in rec[7]]
            lvl["bridge_colors"] = {f"{idx // cols},{idx % cols}": [hc, vc] for idx, hc, vc in rec[7]}
        if has_shapes and len(rec) > 8 and rec[8]:
            lvl["blocked"] = [[bi // cols, bi % cols] for bi in rec[8]]
        append_out(lvl)
    return out


def pack_level_hashes(pack_or_raw: dict | bytes) -> list[str]:
    """Return ordered canonical 32-hex `level_hash` list for a decoded or raw FLPK v1/v2 pack."""
    decoded = decode_pack(pack_or_raw) if isinstance(pack_or_raw, (bytes, bytearray)) else pack_or_raw
    p_fill = bool(decoded.get("fill_all", True))
    p_notouch = bool(decoded.get("forbid_self_touch", True))
    if decoded.get("version") == VERSION_V2:
        topos = decoded.get("topologies") or []
        return [
            compute_level_hash(
                rec,
                default_fill_all=p_fill,
                default_forbid_self_touch=p_notouch,
                topologies=topos,
            )
            for rec in decoded["levels"]
        ]
    return [
        compute_level_hash(lvl, default_fill_all=p_fill, default_forbid_self_touch=p_notouch)
        for lvl in _decode_pack_to_dicts(decoded)
    ]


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


DIFFICULTY_TIERS: tuple[str, ...] = (
    "Very Easy",
    "Easy",
    "Medium",
    "Hard",
    "Expert",
    "Master",
)
DIFFICULTY_TIER_IDS: dict[str, int] = {name: idx for idx, name in enumerate(DIFFICULTY_TIERS)}


def difficulty_label(score: float) -> str:
    """Bucket a fun/difficulty score into one of 6 player-facing tiers."""
    if score < 25.0:
        return "Very Easy"
    if score < 38.0:
        return "Easy"
    if score < 52.0:
        return "Medium"
    if score < 66.0:
        return "Hard"
    if score < 80.0:
        return "Expert"
    return "Master"


def _has_non_orientable_warps(rows: int, cols: int, warps: list) -> bool:
    """Return True if boundary warps wrap opposite edges with inverted orientation (Mobius/Klein)."""
    if len(warps) < 2 or rows < 2 or cols < 2:
        return False
    horiz: list[tuple[int, int]] = []
    vert: list[tuple[int, int]] = []
    for w in warps:
        if not isinstance(w, (list, tuple)) or len(w) < 2:
            continue
        p1, p2 = w[0], w[1]
        if not (isinstance(p1, (list, tuple)) and isinstance(p2, (list, tuple)) and len(p1) >= 2 and len(p2) >= 2):
            continue
        r1, c1 = int(p1[0]), int(p1[1])
        r2, c2 = int(p2[0]), int(p2[1])
        if {c1, c2} == {0, cols - 1}:
            horiz.append((r1, r2) if c1 == 0 else (r2, r1))
        if {r1, r2} == {0, rows - 1}:
            vert.append((c1, c2) if r1 == 0 else (c2, c1))
    for pairs in (horiz, vert):
        if len(pairs) >= 2:
            pairs.sort()
            if pairs[0][1] > pairs[-1][1]:
                return True
    return False


def _mode_complexity_bonus(lvl: dict) -> float:
    """Shared cognitive-load bonus for rule-twist modes and multi-layer boards."""
    axis = lvl.get("mirror_axis")
    mirror_bonus = 12.0 if axis == 3 else (5.0 if axis in (1, 2) else 0.0)
    prism_nodes = lvl.get("prism_nodes") or []
    prism_bonus = max(8.0, len(prism_nodes) * 4.0) if prism_nodes else 0.0
    directed_bonus = min(18.0, len(lvl.get("directed_edges") or []) * 1.2)
    hints_bonus = min(12.0, len(lvl.get("length_hints") or {}) * 1.0)
    partial_bonus = 8.0 if lvl.get("fill_all", True) is False else 0.0
    stroke_bonus = 10.0 if lvl.get("mode") == "one_stroke" else 0.0
    layers = int(lvl.get("layer_count") or 1)
    voxel_bonus = (12.0 + 2.5 * (layers - 2)) if layers >= 2 else 0.0
    return (
        mirror_bonus
        + prism_bonus
        + directed_bonus
        + hints_bonus
        + partial_bonus
        + stroke_bonus
        + voxel_bonus
    )


def _compute_v2_level_fun_score(lvl: dict, topologies: list[dict]) -> float:
    """Compute calibrated 6-tier fun/difficulty score for an FLPK v2 level."""
    cells = lvl["cells"]
    if lvl["board_kind"] == "grid":
        rows, cols = int(lvl["rows"]), int(lvl["cols"])
        puzzle = [[-1] * cols for _ in range(rows)]
        sol = [[-1] * cols for _ in range(rows)]
        blocked: list[list[int]] = []
        for idx, b in enumerate(cells):
            r, c = divmod(idx, cols)
            if b == VOID_BYTE:
                puzzle[r][c] = -2
                blocked.append([r, c])
                continue
            if b == EMPTY_BYTE:
                continue
            color = b & 0x7F
            sol[r][c] = color
            if b & ENDPOINT_BIT:
                puzzle[r][c] = color
        tmp = {
            "rows": rows,
            "cols": cols,
            "fill_all": lvl.get("fill_all", True),
            "mode": lvl.get("mode"),
            "puzzle": puzzle,
            "solutions": [sol] if lvl.get("has_solution", True) else [],
            "blocked": blocked,
            "walls": lvl.get("walls") or [],
            "warps": lvl.get("warps") or [],
            "links": lvl.get("links") or [],
            "bridges": lvl.get("bridges") or [],
            "directed_edges": lvl.get("directed_edges") or [],
            "length_hints": lvl.get("length_hints") or {},
            "prism_nodes": lvl.get("prism_nodes") or [],
            "mirror_axis": lvl.get("mirror_axis"),
            "layer_count": lvl.get("layer_count"),
            "metrics": lvl.get("metrics"),
        }
        return compute_fun_score(tmp)

    topo = topologies[int(lvl["topology_index"])]
    n_total = len(cells)
    active_cells = sum(1 for b in cells if b != VOID_BYTE)
    n_cells = max(1, active_cells)
    norm_area = max(25, n_cells)
    size_bonus = max(0.0, (n_cells - 25) * 0.18)
    adj: list[list[int]] = [[] for _ in range(n_total)]
    for u, v in topo["edges"]:
        if 0 <= u < n_total and 0 <= v < n_total:
            adj[u].append(v)
            adj[v].append(u)
    ep_cells = 0
    interior_eps = 0
    colors = [(-1 if b in (VOID_BYTE, EMPTY_BYTE) else (b & 0x7F)) for b in cells]
    for i, b in enumerate(cells):
        if b in (VOID_BYTE, EMPTY_BYTE):
            continue
        if b & ENDPOINT_BIT:
            ep_cells += 1
            if len(adj[i]) >= 4:
                interior_eps += 1
    # Estimate bendiness via same-color neighbor pairs (or TLV_METRICS fallback if solution stripped).
    turns = 0
    if lvl.get("has_solution", True):
        for i, col in enumerate(colors):
            if col < 0:
                continue
            same_n = [nb for nb in adj[i] if colors[nb] == col]
            if len(same_n) == 2:
                cx, cy = topo["centers"][i]
                x1, y1 = topo["centers"][same_n[0]]
                x2, y2 = topo["centers"][same_n[1]]
                v1x, v1y = x1 - cx, y1 - cy
                v2x, v2y = x2 - cx, y2 - cy
                mag = ((v1x * v1x + v1y * v1y) * (v2x * v2x + v2y * v2y)) ** 0.5
                if mag > 1e-6 and (v1x * v2x + v1y * v2y) / mag > -0.85:
                    turns += 1
    elif isinstance(lvl.get("metrics"), dict) and isinstance(lvl["metrics"].get("total_turns"), (int, float)):
        turns = int(lvl["metrics"]["total_turns"])
    interior_ratio = (interior_eps / ep_cells) if ep_cells else 0.0
    topo_tags = {int(entry[0]) for entry in (topo.get("tlvs") or [])}
    topo_name = str(topo.get("name") or "").lower()
    topo_bonus = 14.0 if TLV_TOPO_MESH3D in topo_tags else 3.0
    if "mobius" in topo_name or "klein" in topo_name:
        topo_bonus += 10.0
    if "torus3d" in topo_name:
        topo_bonus += 12.0
    if TLV_TOPO_LAYER_Z in topo_tags and not lvl.get("layer_count"):
        topo_bonus += 12.0
    feat_bonus = (
        len(lvl.get("edge_walls") or []) * 0.4
        + len(lvl.get("warps") or []) * 0.6
        + len(lvl.get("links") or []) * 0.8
        + len(lvl.get("graph_bridges") or []) * 4.0
        + _mode_complexity_bonus(lvl)
        + topo_bonus
        + size_bonus
    )
    return round((turns / norm_area) * 100.0 + interior_ratio * 20.0 + feat_bonus, 2)


def compute_fun_score(lvl: dict) -> float:
    """Heuristic curation & 6-tier difficulty score (higher = richer/harder puzzle)."""
    rows, cols = int(lvl["rows"]), int(lvl["cols"])
    puzzle = lvl["puzzle"]
    blocked_set = {
        (int(b[0]), int(b[1]))
        for b in (lvl.get("blocked") or [])
        if isinstance(b, (list, tuple)) and len(b) >= 2
    }
    active_cells = 0
    ep_cells = 0
    interior_eps = 0
    rows_m1 = rows - 1
    cols_m1 = cols - 1
    for r in range(rows):
        puz_r = puzzle[r]
        is_int_r = 0 < r < rows_m1
        for c in range(cols):
            v = puz_r[c]
            if v == -2 or (r, c) in blocked_set:
                continue
            active_cells += 1
            if v >= 0:
                ep_cells += 1
                if is_int_r and 0 < c < cols_m1:
                    interior_eps += 1
    n_cells = max(1, active_cells)
    norm_area = max(25, n_cells)
    size_bonus = max(0.0, (n_cells - 25) * 0.18)
    interior_ratio = (interior_eps / ep_cells) if ep_cells else 0.0
    turns = 0
    sols = lvl.get("solutions") or []
    if sols and isinstance(sols[0], list):
        sol = sols[0]
        # Count direction changes around each color cell (corner proxy).
        for r in range(rows):
            sol_r = sol[r]
            sol_up = sol[r - 1] if r > 0 else None
            sol_dn = sol[r + 1] if r < rows_m1 else None
            for c in range(cols):
                v = sol_r[c]
                if v < 0:
                    continue
                if ((c > 0 and sol_r[c - 1] == v) or (c < cols_m1 and sol_r[c + 1] == v)) and (
                    (sol_up is not None and sol_up[c] == v) or (sol_dn is not None and sol_dn[c] == v)
                ):
                    turns += 1
    elif isinstance(lvl.get("metrics"), dict) and isinstance(lvl["metrics"].get("total_turns"), (int, float)):
        turns = int(lvl["metrics"]["total_turns"])
    warps = lvl.get("warps") or []
    non_orient_bonus = 10.0 if _has_non_orientable_warps(rows, cols, warps) else 0.0
    feat_bonus = (
        len(lvl.get("walls") or []) * 0.4
        + len(warps) * 0.6
        + len(lvl.get("links") or []) * 0.8
        + len(lvl.get("bridges") or []) * 1.5
        + non_orient_bonus
        + _mode_complexity_bonus(lvl)
        + size_bonus
    )
    return round((turns / norm_area) * 100.0 + interior_ratio * 20.0 + feat_bonus, 2)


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
    parser.add_argument("--v2", action="store_true", help="Write FLPK v2 format (auto-enabled for graph/topology packs)")
    args = parser.parse_args()

    in_path = Path(args.input)
    if args.manifest:
        out_p = Path(args.output) if args.output else None
        manifest, written = write_manifest(in_path, out_p)
        print(f"Wrote manifest with {len(manifest['packs'])} pack(s) -> {written}")
        return
    if args.audit:
        from openflow.cli_ui import render_audit_report

        levels = _load_levels_for_audit(in_path)
        res = audit_levels(levels, size=args.size)
        if not render_audit_report(res):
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
        dims: dict[str, int] = {}
        for rec in pack["levels"]:
            if pack["version"] == VERSION_V2:
                key = (
                    f"{rec['rows']}x{rec['cols']}"
                    if rec["board_kind"] == "grid"
                    else pack["topologies"][rec["topology_index"]]["name"]
                )
            else:
                r, c = rec[0], rec[1]
                key = f"{r}x{c}"
            dims[key] = dims.get(key, 0) + 1
        print(f"Title: {pack['title']}")
        extra_topo = f" | topologies={len(pack.get('topologies', []))}" if pack["version"] == VERSION_V2 else ""
        print(f"Version: {pack['version']} | fill_all={pack['fill_all']} | forbid_self_touch={pack['forbid_self_touch']} | has_walls={pack.get('has_walls', False)} | has_warps={pack.get('has_warps', False)} | has_links={pack.get('has_links', False)} | has_bridges={pack.get('has_bridges', False)}{extra_topo}")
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

    use_v2 = args.v2 or any("polygons" in lvl or "topology_index" in lvl for lvl in levels)
    if use_v2:
        raw = encode_pack_v2(levels, title=title, fill_all=fill_all, forbid_self_touch=forbid_self_touch)
    else:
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
