#!/usr/bin/env python3
"""
Configurable, parallel Flow Free / Numberlink level generator, solver, and auditor.
Uses pure Python standard library (including sqlite3). All parameters live in config.json.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import gzip
import hashlib
import json
import logging
import os
import random
import signal
import sqlite3
import sys
import time
from collections import deque
from pathlib import Path

Coord = tuple[int, int]
WallEdge = tuple[int, int]
DIRS: tuple[Coord, ...] = ((-1, 0), (1, 0), (0, -1), (0, 1))
LABELS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


def normalize_walls(
    walls: object,
    rows: int,
    cols: int,
) -> list[WallEdge]:
    """Normalize walls from coord pairs [[[r1,c1],[r2,c2]],...] or flat (u,v) into sorted flat edges."""
    if not walls:
        return []
    out: set[WallEdge] = set()
    for item in walls:  # type: ignore[union-attr]
        a, b = item
        if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
            u = int(a[0]) * cols + int(a[1])
            v = int(b[0]) * cols + int(b[1])
        else:
            u = int(a)
            v = int(b)
        r1, c1 = divmod(u, cols)
        r2, c2 = divmod(v, cols)
        if not (0 <= r1 < rows and 0 <= c1 < cols and 0 <= r2 < rows and 0 <= c2 < cols):
            continue
        if abs(r1 - r2) + abs(c1 - c2) != 1:
            continue
        out.add((u, v) if u < v else (v, u))
    return sorted(out)


def walls_to_json(walls: list[WallEdge] | set[WallEdge], cols: int) -> list[list[list[int]]]:
    """Convert flat wall edges to sorted JSON coordinate pairs [[[r1,c1],[r2,c2]],...]."""
    out = []
    for u, v in sorted(walls):
        r1, c1 = divmod(u, cols)
        r2, c2 = divmod(v, cols)
        out.append([[r1, c1], [r2, c2]])
    return out


def build_grid_neighbors(
    rows: int,
    cols: int,
    walls: set[WallEdge] | frozenset[WallEdge] | None = None,
    warps: set[WallEdge] | frozenset[WallEdge] | None = None,
) -> tuple[tuple[int, ...], ...]:
    """Precompute flat 1D neighbor table, omitting walls and adding warp portals."""
    wall_set = walls or frozenset()
    warp_set = warps or frozenset()
    adj: list[list[int]] = []
    for r in range(rows):
        for c in range(cols):
            u = r * cols + c
            ns: list[int] = []
            for dr, dc in DIRS:
                nr, nc = r + dr, c + dc
                if 0 <= nr < rows and 0 <= nc < cols:
                    v = nr * cols + nc
                    edge = (u, v) if u < v else (v, u)
                    if edge not in wall_set:
                        ns.append(v)
            adj.append(ns)
    for u, v in warp_set:
        if u < v and 0 <= u < len(adj) and 0 <= v < len(adj):
            if v not in adj[u]:
                adj[u].append(v)
            if u not in adj[v]:
                adj[v].append(u)
    return tuple(tuple(ns) for ns in adj)


def normalize_warps(
    warps: object,
    rows: int,
    cols: int,
) -> list[WallEdge]:
    """Normalize warps from coord pairs [[[r1,c1],[r2,c2]],...] or flat (u,v) into sorted flat edges."""
    if not warps:
        return []
    out: set[WallEdge] = set()
    for item in warps:  # type: ignore[union-attr]
        a, b = item
        if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
            u = int(a[0]) * cols + int(a[1])
            v = int(b[0]) * cols + int(b[1])
        else:
            u = int(a)
            v = int(b)
        r1, c1 = divmod(u, cols)
        r2, c2 = divmod(v, cols)
        if not (0 <= r1 < rows and 0 <= c1 < cols and 0 <= r2 < rows and 0 <= c2 < cols):
            continue
        if u == v or abs(r1 - r2) + abs(c1 - c2) == 1:
            continue
        out.add((u, v) if u < v else (v, u))
    return sorted(out)


def generate_warps(
    rows: int,
    cols: int,
    mode: str,
    warp_count: int | None,
    rng: random.Random,
) -> list[WallEdge]:
    """Generate border warp portal pairs for 'horizontal', 'vertical', 'torus', or 'edges'."""
    m = mode.lower()
    if m == "none" or (rows < 3 and cols < 3):
        return []
    h_warps: list[WallEdge] = (
        [(r * cols, r * cols + (cols - 1)) for r in range(rows)] if cols >= 3 else []
    )
    v_warps: list[WallEdge] = (
        [(c, (rows - 1) * cols + c) for c in range(cols)] if rows >= 3 else []
    )
    if m == "horizontal":
        return sorted(h_warps)
    if m == "vertical":
        return sorted(v_warps)
    if m == "torus":
        return sorted(h_warps + v_warps)
    if m == "edges":
        pool = h_warps + v_warps
        if not pool:
            return []
        target = warp_count if (warp_count is not None and warp_count > 0) else max(2, (rows + cols) // 4)
        target = min(target, len(pool))
        return sorted(rng.sample(pool, target))
    return []


def normalize_links(
    links: object,
    rows: int,
    cols: int,
) -> list[WallEdge]:
    """Normalize link junction pairs from coord pairs or flat (u,v) into sorted flat edges."""
    if not links:
        return []
    out: set[WallEdge] = set()
    for item in links:  # type: ignore[union-attr]
        a, b = item
        if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
            u = int(a[0]) * cols + int(a[1])
            v = int(b[0]) * cols + int(b[1])
        else:
            u = int(a)
            v = int(b)
        if u == v or not (0 <= u < rows * cols and 0 <= v < rows * cols):
            continue
        out.add((u, v) if u < v else (v, u))
    return sorted(out)


def extract_links(
    rows: int,
    cols: int,
    endpoints: dict[int, tuple[Coord, Coord]],
    mode: str,
    link_count: int | None,
    nbrs: tuple[tuple[int, ...], ...],
    rng: random.Random,
) -> list[WallEdge]:
    """Select linked endpoint junctions between adjacent distinct colors."""
    m = mode.lower()
    if m == "none" or len(endpoints) < 2:
        return []

    ep_to_color: dict[int, int] = {}
    for c, ((r1, c1), (r2, c2)) in endpoints.items():
        ep_to_color[r1 * cols + c1] = c
        ep_to_color[r2 * cols + c2] = c

    cand_edges: list[WallEdge] = []
    seen_e: set[WallEdge] = set()
    for u, cu in ep_to_color.items():
        for v in nbrs[u]:
            cv = ep_to_color.get(v)
            if cv is not None and cv != cu:
                edge = (u, v) if u < v else (v, u)
                if edge not in seen_e:
                    seen_e.add(edge)
                    cand_edges.append(edge)
    if not cand_edges:
        return []

    rng.shuffle(cand_edges)
    if m == "pairs":
        target = link_count if (link_count is not None and link_count > 0) else max(1, len(endpoints) // 2)
        used_cells: set[int] = set()
        used_colors: set[int] = set()
        chosen: list[WallEdge] = []
        for u, v in cand_edges:
            if len(chosen) >= target:
                break
            cu, cv = ep_to_color[u], ep_to_color[v]
            if u in used_cells or v in used_cells or cu in used_colors or cv in used_colors:
                continue
            used_cells.add(u)
            used_cells.add(v)
            used_colors.add(cu)
            used_colors.add(cv)
            chosen.append((u, v))
        return sorted(chosen)

    if m == "chain":
        target = link_count if (link_count is not None and link_count > 0) else len(endpoints) - 1
        # Greedy DFS-like extension from random starting endpoint edge
        used_cells: set[int] = set()
        best: list[WallEdge] = []
        starts = cand_edges[: min(len(cand_edges), 12)]
        for su, sv in starts:
            # Track colors visited in this chain to keep it a simple color chain
            chain = [(su, sv)]
            u_cells = {su, sv}
            u_colors = {ep_to_color[su], ep_to_color[sv]}
            head_cell = sv
            head_color = ep_to_color[sv]
            while len(chain) < target:
                # Move to the other endpoint of head_color
                s_ep, e_ep = endpoints[head_color]
                s_idx = s_ep[0] * cols + s_ep[1]
                e_idx = e_ep[0] * cols + e_ep[1]
                other_ep = e_idx if head_cell == s_idx else s_idx
                if other_ep in u_cells:
                    break
                nxt_options = [
                    ni
                    for ni in nbrs[other_ep]
                    if ni in ep_to_color
                    and ni not in u_cells
                    and ep_to_color[ni] not in u_colors
                ]
                if not nxt_options:
                    break
                nxt = nxt_options[int(rng.random() * len(nxt_options))]
                edge = (other_ep, nxt) if other_ep < nxt else (nxt, other_ep)
                chain.append(edge)
                u_cells.add(other_ep)
                u_cells.add(nxt)
                u_colors.add(ep_to_color[nxt])
                head_cell = nxt
                head_color = ep_to_color[nxt]
            if len(chain) > len(best):
                best = chain
                if len(best) >= target:
                    break
        return sorted(best)

    if m == "loop":
        # Close a full Hamiltonian cycle over all colors: c0->c1->...->c(K-1)->c0
        k = len(endpoints)
        if k < 2:
            return []
        ep_pair = {
            c: (s[0] * cols + s[1], e[0] * cols + e[1])
            for c, (s, e) in endpoints.items()
        }

        def _dfs_loop(
            cur_exit: int,
            start_entry: int,
            used_colors: set[int],
            chain_links: list[WallEdge],
        ) -> bool:
            if len(used_colors) == k:
                if start_entry in nbrs[cur_exit]:
                    edge = (cur_exit, start_entry) if cur_exit < start_entry else (start_entry, cur_exit)
                    chain_links.append(edge)
                    return True
                return False
            cands = [
                ni for ni in nbrs[cur_exit]
                if ni in ep_to_color and ep_to_color[ni] not in used_colors
            ]
            rng.shuffle(cands)
            for ni in cands:
                nc = ep_to_color[ni]
                a, b = ep_pair[nc]
                nxt_exit = b if ni == a else a
                edge = (cur_exit, ni) if cur_exit < ni else (ni, cur_exit)
                used_colors.add(nc)
                chain_links.append(edge)
                if _dfs_loop(nxt_exit, start_entry, used_colors, chain_links):
                    return True
                chain_links.pop()
                used_colors.discard(nc)
            return False

        colors_list = list(endpoints.keys())
        rng.shuffle(colors_list)
        for start_c in colors_list[: min(k, 4)]:
            s0, s1 = ep_pair[start_c]
            for start_entry, start_exit in ((s0, s1), (s1, s0)):
                used_colors = {start_c}
                chain_links: list[WallEdge] = []
                if _dfs_loop(start_exit, start_entry, used_colors, chain_links):
                    return sorted(chain_links)
        return []

    return []


def _walls_graph_valid(
    rows: int,
    cols: int,
    walls: set[WallEdge],
    min_degree: int = 2,
) -> bool:
    """Verify graph stays connected and every cell meets min_degree."""
    total = rows * cols
    nbrs = build_grid_neighbors(rows, cols, walls)
    for ns in nbrs:
        if len(ns) < min_degree:
            return False
    seen = bytearray(total)
    stack = [0]
    seen[0] = 1
    count = 1
    while stack:
        cur = stack.pop()
        for ni in nbrs[cur]:
            if not seen[ni]:
                seen[ni] = 1
                count += 1
                stack.append(ni)
    return count == total


def generate_walls(
    rows: int,
    cols: int,
    mode: str,
    wall_count: int | None,
    fill_all: bool,
    rng: random.Random,
) -> list[WallEdge]:
    """Generate interior edge walls for 'random' or 'courtyard' modes."""
    m = mode.lower()
    if m == "none" or rows * cols < 9:
        return []
    min_deg = 2 if fill_all else 1
    walls: set[WallEdge] = set()

    if m == "courtyard":
        # Pick an interior rectangle and wall its perimeter except 2-3 doorways.
        max_h = max(1, rows - 2)
        max_w = max(1, cols - 2)
        for _ in range(24):
            rh = rng.randint(min(2, max_h), min(max_h, max(2, rows - 2)))
            rw = rng.randint(min(2, max_w), min(max_w, max(2, cols - 2)))
            r1 = rng.randint(1, max(1, rows - rh - 1)) if rows > rh + 1 else 0
            c1 = rng.randint(1, max(1, cols - rw - 1)) if cols > rw + 1 else 0
            r2 = r1 + rh - 1
            c2 = c1 + rw - 1
            perim: list[WallEdge] = []
            for c in range(c1, c2 + 1):
                if r1 > 0:
                    u, v = (r1 - 1) * cols + c, r1 * cols + c
                    perim.append((u, v))
                if r2 + 1 < rows:
                    u, v = r2 * cols + c, (r2 + 1) * cols + c
                    perim.append((u, v))
            for r in range(r1, r2 + 1):
                if c1 > 0:
                    u, v = r * cols + (c1 - 1), r * cols + c1
                    perim.append((u, v))
                if c2 + 1 < cols:
                    u, v = r * cols + c2, r * cols + (c2 + 1)
                    perim.append((u, v))
            if len(perim) < 4:
                continue
            doors = rng.randint(2, min(4, max(2, len(perim) // 3)))
            door_edges = set(rng.sample(perim, doors))
            cand = set(perim) - door_edges
            if _walls_graph_valid(rows, cols, cand, min_degree=min_deg):
                walls = cand
                break
        if wall_count is not None and wall_count > len(walls):
            extra_target = wall_count - len(walls)
            all_edges = [
                (r * cols + c, r * cols + c + 1)
                for r in range(rows)
                for c in range(cols - 1)
            ] + [
                (r * cols + c, (r + 1) * cols + c)
                for r in range(rows - 1)
                for c in range(cols)
            ]
            rng.shuffle(all_edges)
            added = 0
            for e in all_edges:
                if added >= extra_target:
                    break
                if e in walls:
                    continue
                walls.add(e)
                if _walls_graph_valid(rows, cols, walls, min_degree=min_deg):
                    added += 1
                else:
                    walls.discard(e)
        return sorted(walls)

    if m == "random":
        target = wall_count if (wall_count is not None and wall_count > 0) else max(1, (rows * cols) // 8)
        all_edges = [
            (r * cols + c, r * cols + c + 1)
            for r in range(rows)
            for c in range(cols - 1)
        ] + [
            (r * cols + c, (r + 1) * cols + c)
            for r in range(rows - 1)
            for c in range(cols)
        ]
        rng.shuffle(all_edges)
        for e in all_edges:
            if len(walls) >= target:
                break
            walls.add(e)
            if not _walls_graph_valid(rows, cols, walls, min_degree=min_deg):
                walls.discard(e)
        return sorted(walls)

    return []

logger = logging.getLogger("flow_gen")
stop_requested = False


def setup_logging(debug: bool) -> None:
    level = logging.DEBUG if debug else logging.INFO
    handler = logging.StreamHandler()
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    handler.setFormatter(formatter)
    logger.handlers.clear()
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False


def install_signal_handlers() -> None:
    def _handle_stop(signum: int, _frame: object) -> None:
        global stop_requested
        sig_name = signal.Signals(signum).name
        if not stop_requested:
            stop_requested = True
            logger.info(
                "Received %s; draining active workers, saving cache, and exiting safely "
                "(send again to force quit).",
                sig_name,
            )
        else:
            logger.warning("Received %s again; forcing exit.", sig_name)
            raise KeyboardInterrupt

    signal.signal(signal.SIGINT, _handle_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_stop)


def _worker_init() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)


def load_config(path: str) -> dict:
    cfg_path = Path(path)
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Config file not found: {cfg_path.resolve()}")
    try:
        with cfg_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in config file {cfg_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Config file {cfg_path} must contain a JSON object.")
    return data


def _is_jsonl_path(p: Path) -> bool:
    name = p.name.lower()
    return name.endswith(".jsonl") or name.endswith(".jsonl.gz")


def _is_gzip_path(p: Path) -> bool:
    return p.name.lower().endswith(".gz")


def load_levels_file(path: str | Path) -> list[dict]:
    p = Path(path)
    opener = gzip.open if _is_gzip_path(p) else open
    if _is_jsonl_path(p):
        items: list[dict] = []
        with opener(p, "rt", encoding="utf-8") as f:
            for line_no, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"Invalid JSON on line {line_no} of {p}: {exc}") from exc
                if not isinstance(obj, dict):
                    raise ValueError(f"Expected JSON object on line {line_no} of {p}")
                items.append(obj)
        return items
    with opener(p, "rt", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"Expected a JSON list in {p.resolve()}")
    return data


def save_levels_file(path: str | Path, levels: list[dict]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.tmp")
    is_gz = _is_gzip_path(p)
    is_jsonl = _is_jsonl_path(p)

    if is_jsonl:
        if is_gz:
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                for item in levels:
                    f.write(json.dumps(item, separators=(",", ":")))
                    f.write("\n")
        else:
            with tmp.open("w", encoding="utf-8") as f:
                for item in levels:
                    f.write(json.dumps(item, separators=(",", ":")))
                    f.write("\n")
    else:
        payload = json.dumps(levels, indent=2)
        if is_gz:
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                f.write(payload)
        else:
            tmp.write_text(payload, encoding="utf-8")

    tmp.replace(p)


def infer_color_range(
    rows: int,
    cols: int,
    fill_all: bool = True,
    min_path_len: int = 3,
) -> tuple[int, int]:
    small, large = sorted((rows, cols))
    area = rows * cols
    square_table = {
        5: (4, 5),
        6: (5, 6),
        7: (6, 7),
        8: (7, 9),
        9: (8, 10),
        10: (9, 11),
        11: (11, 12),
        12: (12, 13),
        13: (13, 14),
        14: (14, 15),
        15: (15, 16),
    }
    if small == large and small in square_table:
        low, high = square_table[small]
    elif small == 5 and 6 <= large <= 11:
        low, high = 4, 6
    elif small == 6 and 7 <= large <= 12:
        low, high = 5, 7
    elif small == 7 and 8 <= large <= 13:
        low, high = 7, 9
    elif small == 8 and 9 <= large <= 14:
        low, high = 8, 11
    elif small == 9 and 10 <= large <= 15:
        low, high = 10, 13
    elif (small, large) == (10, 12):
        low, high = 11, 12
    elif (small, large) == (11, 13):
        low, high = 12, 13
    elif (small, large) == (12, 14):
        low, high = 13, 14
    else:
        target = max(1, round(area / (5.0 + 0.65 * small)))
        low = max(1, target - 1)
        high = max(low, target + 1)

    max_cap = max(1, area // max(1, min_path_len)) if fill_all else max(1, area // 2)
    return min(low, max_cap), min(high, max_cap)


def parse_color_range(
    raw_colors: object, rows: int, cols: int, fill_all: bool, min_path_len: int
) -> tuple[int, int]:
    max_cap = max(1, (rows * cols) // max(1, min_path_len)) if fill_all else max(1, (rows * cols) // 2)
    if raw_colors is None or (
        isinstance(raw_colors, str) and raw_colors.strip().lower() in ("auto", "infer")
    ):
        return infer_color_range(rows, cols, fill_all, min_path_len)
    if isinstance(raw_colors, int) and not isinstance(raw_colors, bool):
        low = high = raw_colors
    elif isinstance(raw_colors, (list, tuple)) and len(raw_colors) == 2:
        low, high = int(raw_colors[0]), int(raw_colors[1])
    elif isinstance(raw_colors, str):
        s = raw_colors.strip()
        if "-" in s:
            parts = [p.strip() for p in s.split("-", 1)]
            low, high = int(parts[0]), int(parts[1])
        else:
            low = high = int(s)
    else:
        raise ValueError(f"Invalid num_colors specification: {raw_colors!r}")

    if low < 1 or high < low:
        raise ValueError(f"Invalid color range [{low}, {high}]")
    if fill_all:
        low = min(low, max_cap)
        high = min(high, max_cap)
    return low, high


def color_rules_key(
    rows: int,
    cols: int,
    color_min: int,
    color_max: int,
    fill_all: bool,
    forbid_self_touch: bool,
    wall_mode: str = "none",
    wall_count: int | None = None,
    warp_mode: str = "none",
    warp_count: int | None = None,
    link_mode: str = "none",
    link_count: int | None = None,
) -> str:
    color_tag = f"c{color_min}" if color_min == color_max else f"c{color_min}-{color_max}"
    parts = [f"{rows}x{cols}_{color_tag}_fill{int(fill_all)}_nst{int(forbid_self_touch)}"]
    wm = str(wall_mode).lower()
    if wm and wm != "none":
        wc = f"{wall_count}" if wall_count is not None else ""
        parts.append(f"w{wm}{wc}")
    wrm = str(warp_mode).lower()
    if wrm and wrm != "none":
        wrc = f"{warp_count}" if warp_count is not None else ""
        parts.append(f"wr{wrm}{wrc}")
    lkm = str(link_mode).lower()
    if lkm and lkm != "none":
        lkc = f"{link_count}" if link_count is not None else ""
        parts.append(f"lk{lkm}{lkc}")
    return "_".join(parts)


def _raw_endpoint_string(endpoints: dict[int, tuple[Coord, Coord]]) -> str:
    pairs = sorted((min(s, e), max(s, e)) for s, e in endpoints.values())
    return "|".join(f"{r1},{c1}-{r2},{c2}" for (r1, c1), (r2, c2) in pairs)


def _transform_coord(r: int, c: int, rows: int, cols: int, t: int) -> Coord:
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


def _raw_walls_string(walls: list[WallEdge], cols: int) -> str:
    parts = []
    for u, v in sorted(walls):
        r1, c1 = divmod(u, cols)
        r2, c2 = divmod(v, cols)
        parts.append(f"{r1},{c1}-{r2},{c2}")
    return "|".join(parts)


def canonical_endpoint_signature(
    rows: int,
    cols: int,
    endpoints: dict[int, tuple[Coord, Coord]],
    as_blob: bool = True,
    walls: list[WallEdge] | set[WallEdge] | None = None,
    warps: list[WallEdge] | set[WallEdge] | None = None,
    links: list[WallEdge] | set[WallEdge] | None = None,
) -> bytes | str:
    transforms = range(8) if rows == cols else (0, 2, 4, 5)
    norm_walls = sorted(walls) if walls else []
    norm_warps = sorted(warps) if warps else []
    norm_links = sorted(links) if links else []
    best: str | None = None
    for t in transforms:
        transformed = {
            c: (
                _transform_coord(s[0], s[1], rows, cols, t),
                _transform_coord(e[0], e[1], rows, cols, t),
            )
            for c, (s, e) in endpoints.items()
        }
        sig = _raw_endpoint_string(transformed)
        if norm_walls:
            t_walls: list[WallEdge] = []
            for u, v in norm_walls:
                r1, c1 = divmod(u, cols)
                r2, c2 = divmod(v, cols)
                a = _transform_coord(r1, c1, rows, cols, t)
                b = _transform_coord(r2, c2, rows, cols, t)
                ua = a[0] * cols + a[1]
                ub = b[0] * cols + b[1]
                t_walls.append((ua, ub) if ua < ub else (ub, ua))
            sig = f"{sig}||{_raw_walls_string(t_walls, cols)}"
        if norm_warps:
            t_warps: list[WallEdge] = []
            for u, v in norm_warps:
                r1, c1 = divmod(u, cols)
                r2, c2 = divmod(v, cols)
                a = _transform_coord(r1, c1, rows, cols, t)
                b = _transform_coord(r2, c2, rows, cols, t)
                ua = a[0] * cols + a[1]
                ub = b[0] * cols + b[1]
                t_warps.append((ua, ub) if ua < ub else (ub, ua))
            sig = f"{sig}##{_raw_walls_string(t_warps, cols)}"
        if norm_links:
            t_links: list[WallEdge] = []
            for u, v in norm_links:
                r1, c1 = divmod(u, cols)
                r2, c2 = divmod(v, cols)
                a = _transform_coord(r1, c1, rows, cols, t)
                b = _transform_coord(r2, c2, rows, cols, t)
                ua = a[0] * cols + a[1]
                ub = b[0] * cols + b[1]
                t_links.append((ua, ub) if ua < ub else (ub, ua))
            sig = f"{sig}@@{_raw_walls_string(t_links, cols)}"
        if best is None or sig < best:
            best = sig
    assert best is not None
    digest = hashlib.sha256(best.encode("utf-8")).digest()
    return digest[:8] if as_blob else digest[:8].hex()


def canonical_board_key(
    grid: list[list[int]],
    rows: int,
    cols: int,
    empty: int = -1,
    walls: list[WallEdge] | set[WallEdge] | None = None,
    warps: list[WallEdge] | set[WallEdge] | None = None,
    links: list[WallEdge] | set[WallEdge] | None = None,
) -> str:
    """D4 dihedral + color-permutation canonical hash for deduplication."""
    transforms = range(8) if rows == cols else (0, 2, 4, 5)
    norm_walls = sorted(walls) if walls else []
    norm_warps = sorted(warps) if warps else []
    norm_links = sorted(links) if links else []
    need_map = bool(norm_walls or norm_warps or norm_links)
    best_obj: tuple[object, ...] | None = None
    best_payload: bytes | None = None
    for t in transforms:
        remap: dict[int, int] = {}
        next_id = 0
        canon_rows = []
        coord_map: dict[Coord, Coord] = {}
        for r in range(rows):
            row_vals = []
            for c in range(cols):
                sr, sc = _transform_coord(r, c, rows, cols, t)
                if need_map:
                    coord_map[(sr, sc)] = (r, c)
                val = grid[sr][sc]
                if val == empty:
                    row_vals.append(empty)
                else:
                    if val not in remap:
                        remap[val] = next_id
                        next_id += 1
                    row_vals.append(remap[val])
            canon_rows.append(tuple(row_vals))
        cand_grid = tuple(canon_rows)
        if need_map:
            t_walls: list[WallEdge] = []
            for u, v in norm_walls:
                a = coord_map[divmod(u, cols)]
                b = coord_map[divmod(v, cols)]
                ua = a[0] * cols + a[1]
                ub = b[0] * cols + b[1]
                t_walls.append((ua, ub) if ua < ub else (ub, ua))
            t_warps: list[WallEdge] = []
            for u, v in norm_warps:
                a = coord_map[divmod(u, cols)]
                b = coord_map[divmod(v, cols)]
                ua = a[0] * cols + a[1]
                ub = b[0] * cols + b[1]
                t_warps.append((ua, ub) if ua < ub else (ub, ua))
            t_links: list[WallEdge] = []
            for u, v in norm_links:
                a = coord_map[divmod(u, cols)]
                b = coord_map[divmod(v, cols)]
                ua = a[0] * cols + a[1]
                ub = b[0] * cols + b[1]
                t_links.append((ua, ub) if ua < ub else (ub, ua))
            if norm_links:
                cand_obj: tuple[object, ...] = (cand_grid, tuple(sorted(t_walls)), tuple(sorted(t_warps)), tuple(sorted(t_links)))
            elif norm_warps:
                cand_obj = (cand_grid, tuple(sorted(t_walls)), tuple(sorted(t_warps)))
            else:
                cand_obj = (cand_grid, tuple(sorted(t_walls)))
            if best_obj is None or cand_obj < best_obj:
                best_obj = cand_obj
                best_payload = json.dumps(cand_obj, separators=(",", ":")).encode("utf-8")
        else:
            cand_obj = cand_grid
            if best_obj is None or cand_obj < best_obj:
                best_obj = cand_obj
                best_payload = json.dumps(cand_grid, separators=(",", ":")).encode("utf-8")
    assert best_payload is not None
    return hashlib.sha256(best_payload).hexdigest()


def level_dedupe_key(item: dict) -> str:
    rows = int(item["rows"])
    cols = int(item["cols"])
    fill_all = int(bool(item.get("fill_all", True)))
    nst = int(bool(item.get("forbid_self_touch", True)))
    walls = normalize_walls(item.get("walls"), rows, cols)
    warps = normalize_warps(item.get("warps"), rows, cols)
    links = normalize_links(item.get("links"), rows, cols)
    p_key = canonical_board_key(item["puzzle"], rows, cols, walls=walls, warps=warps, links=links)
    sols = item.get("solutions") or []
    if sols:
        s_key = canonical_board_key(sols[0], rows, cols, walls=walls, warps=warps, links=links)
        return f"f{fill_all}n{nst}:{p_key}:{s_key}"
    return f"f{fill_all}n{nst}:{p_key}"


def neighbors(r: int, c: int, rows: int, cols: int) -> list[Coord]:
    out = []
    for dr, dc in DIRS:
        nr, nc = r + dr, c + dc
        if 0 <= nr < rows and 0 <= nc < cols:
            out.append((nr, nc))
    return out


def touches_own_path_illegally(
    grid: list[list[int]],
    color: int,
    nr: int,
    nc: int,
    prev: Coord,
    rows: int,
    cols: int,
    goal: Coord | None = None,
) -> bool:
    for ar, ac in neighbors(nr, nc, rows, cols):
        if (ar, ac) == prev:
            continue
        if goal is not None and (ar, ac) == goal:
            continue
        if grid[ar][ac] == color:
            return True
    return False


def verify_solution_paths(
    sol: list[list[int]],
    puzzle: list[list[int]],
    rows: int,
    cols: int,
    fill_all: bool,
    forbid_self_touch: bool,
    walls: object = None,
    warps: object = None,
    links: object = None,
) -> tuple[bool, str]:
    if len(sol) != rows or any(len(row) != cols for row in sol):
        return False, "dimensions_mismatch"
    for r in range(rows):
        for c in range(cols):
            pe = puzzle[r][c]
            if pe != -1 and sol[r][c] != pe:
                return False, f"endpoint_mismatch@({r},{c})"
            if fill_all and sol[r][c] == -1:
                return False, f"unfilled@({r},{c})"

    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    link_list = normalize_links(links, rows, cols) if links else []
    nbrs_table = build_grid_neighbors(rows, cols, wall_set, warp_set)
    colors = {v for row in sol for v in row if v != -1}
    for col in colors:
        cells = [r * cols + c for r in range(rows) for c in range(cols) if sol[r][c] == col]
        cell_set = set(cells)
        adj = {u: [v for v in nbrs_table[u] if v in cell_set] for u in cells}
        ends = [p for p, nbrs in adj.items() if len(nbrs) == 1]
        if len(ends) != 2 or any(len(nbrs) > 2 for nbrs in adj.values()):
            return False, f"branch_or_cycle_color_{col}"

        seen = {ends[0]}
        stack = [ends[0]]
        while stack:
            cur = stack.pop()
            for nxt in adj[cur]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        if len(seen) != len(cells):
            return False, f"disconnected_color_{col}"

    for u, v in link_list:
        r1, c1 = divmod(u, cols)
        r2, c2 = divmod(v, cols)
        pu, pv = puzzle[r1][c1], puzzle[r2][c2]
        if pu == -1 or pv == -1 or pu == pv:
            return False, f"invalid_link_endpoints@({r1},{c1})-({r2},{c2})"
        if v not in nbrs_table[u]:
            return False, f"link_not_adjacent@({r1},{c1})-({r2},{c2})"

    return True, "ok"


def compute_level_metrics(level: dict) -> dict:
    rows = int(level["rows"])
    cols = int(level["cols"])
    puzzle = level["puzzle"]
    sols = level.get("solutions") or []
    sol = sols[0] if sols else puzzle
    endpoints = level.get("endpoints") or {}

    manhattan_sum = 0
    border_eps = 0
    interior_eps = 0
    for _label, pts in endpoints.items():
        if not isinstance(pts, (list, tuple)) or len(pts) != 2:
            continue
        p1, p2 = pts[0], pts[1]
        manhattan_sum += abs(p1[0] - p2[0]) + abs(p1[1] - p2[1])
        for r, c in (p1, p2):
            if r == 0 or r == rows - 1 or c == 0 or c == cols - 1:
                border_eps += 1
            else:
                interior_eps += 1

    total_eps = max(1, border_eps + interior_eps)
    interior_ratio = round(interior_eps / total_eps, 4)

    wall_set = set(normalize_walls(level.get("walls"), rows, cols)) if level.get("walls") else set()
    turns = 0
    colors = {v for row in sol for v in row if v != -1}
    for col in colors:
        cells = [(r, c) for r in range(rows) for c in range(cols) if sol[r][c] == col]
        cell_set = set(cells)
        deg: dict[Coord, list[Coord]] = {}
        for r, c in cells:
            u = r * cols + c
            ns_list: list[Coord] = []
            for dr, dc in DIRS:
                nr, nc = r + dr, c + dc
                if (nr, nc) in cell_set:
                    if wall_set:
                        v = nr * cols + nc
                        edge = (u, v) if u < v else (v, u)
                        if edge in wall_set:
                            continue
                    ns_list.append((nr, nc))
            deg[(r, c)] = ns_list
        ends = [p for p, nbrs in deg.items() if len(nbrs) == 1]
        if len(ends) != 2:
            continue
        prev = None
        curr = ends[0]
        prev_dir = None
        while True:
            nxt = next((n for n in deg[curr] if n != prev), None)
            if nxt is None:
                break
            step_dir = (nxt[0] - curr[0], nxt[1] - curr[1])
            if prev_dir is not None and step_dir != prev_dir:
                turns += 1
            prev_dir = step_dir
            prev, curr = curr, nxt

    puzzle_eps = sum(1 for row in puzzle for v in row if v != -1)
    return {
        "manhattan_sum": manhattan_sum,
        "turn_count": turns,
        "interior_endpoint_ratio": interior_ratio,
        "endpoint_cells": puzzle_eps,
    }


def check_levels_file(path: str, forbid_self_touch_override: bool | None = None) -> int:
    p = Path(path)
    if not p.is_file():
        logger.error("Levels file not found: %s", p.resolve())
        return 1
    try:
        data = load_levels_file(p)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        logger.error("Failed to read %s: %s", p.resolve(), exc)
        return 1

    seen_exact: dict[str, int] = {}
    seen_canon: dict[str, int] = {}
    seen_sigs: dict[str, int] = {}
    issues = 0

    for idx, item in enumerate(data, 1):
        lvl_id = item.get("level", idx)
        rows = int(item["rows"])
        cols = int(item["cols"])
        fill_all = bool(item.get("fill_all", True))
        nst = (
            bool(item.get("forbid_self_touch", True))
            if forbid_self_touch_override is None
            else forbid_self_touch_override
        )
        puzzle = item["puzzle"]
        sols = item.get("solutions") or []

        if not sols:
            logger.warning("Level %s: missing solutions", lvl_id)
            issues += 1
        else:
            ok, reason = verify_solution_paths(
                sols[0],
                puzzle,
                rows,
                cols,
                fill_all,
                nst,
                walls=item.get("walls"),
                warps=item.get("warps"),
                links=item.get("links"),
            )
            if not ok:
                logger.warning("Level %s: invalid solution (%s)", lvl_id, reason)
                issues += 1

        exact_key = json.dumps(puzzle, separators=(",", ":"))
        if exact_key in seen_exact:
            logger.warning("Level %s: exact puzzle duplicate of level %s", lvl_id, seen_exact[exact_key])
            issues += 1
        else:
            seen_exact[exact_key] = lvl_id

        ckey = level_dedupe_key(item)
        if ckey in seen_canon:
            logger.info("Level %s: D4+color-orbit duplicate of level %s", lvl_id, seen_canon[ckey])
        else:
            seen_canon[ckey] = lvl_id

        sig = item.get("sig")
        if sig:
            if sig in seen_sigs:
                logger.debug("Level %s: sig collision with level %s", lvl_id, seen_sigs[sig])
            else:
                seen_sigs[sig] = lvl_id

    logger.info(
        "Audit complete: %d levels, %d unique exact puzzles, %d unique D4+color orbits, %d unique sigs, %d issues.",
        len(data),
        len(seen_exact),
        len(seen_canon),
        len(seen_sigs),
        issues,
    )
    return 1 if issues else 0


class SQLiteCache:
    """Parent-owned SQLite cache with WAL mode and incremental upserts."""

    def __init__(self, db_path: str) -> None:
        p = Path(db_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.path = p
        self.conn = sqlite3.connect(str(p), timeout=30.0)
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self.conn.execute("PRAGMA temp_store=MEMORY;")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS rules_meta (
                rules_key TEXT PRIMARY KEY,
                run_count INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS layout_cache (
                rules_key TEXT NOT NULL,
                sig BLOB NOT NULL,
                status TEXT NOT NULL,
                solutions_found INTEGER NOT NULL,
                capped INTEGER NOT NULL,
                max_solver_nodes INTEGER NOT NULL,
                emitted INTEGER NOT NULL,
                PRIMARY KEY (rules_key, sig)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS emitted_keys (
                rules_key TEXT NOT NULL,
                dedupe_key TEXT NOT NULL,
                PRIMARY KEY (rules_key, dedupe_key)
            ) WITHOUT ROWID;
            """
        )
        self.conn.commit()

    def get_and_bump_run_count(self, rkey: str) -> int:
        row = self.conn.execute(
            "SELECT run_count FROM rules_meta WHERE rules_key = ?",
            (rkey,),
        ).fetchone()
        run_count = int(row[0]) if row else 0
        self.conn.execute(
            """
            INSERT INTO rules_meta (rules_key, run_count)
            VALUES (?, ?)
            ON CONFLICT(rules_key) DO UPDATE SET run_count = excluded.run_count
            """,
            (rkey, run_count + 1),
        )
        self.conn.commit()
        return run_count

    def count_entries(self, rkey: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) FROM layout_cache WHERE rules_key = ?",
            (rkey,),
        ).fetchone()
        return int(row[0]) if row else 0

    def load_skippable_sigs(
        self, rkey: str, uniqueness: str, max_solver_nodes: int
    ) -> set[bytes]:
        """Preload signatures guaranteed to be skipped under current rules."""
        skippable: set[bytes] = set()
        rows = self.conn.execute(
            """
            SELECT sig, status, solutions_found, capped, max_solver_nodes, emitted
            FROM layout_cache
            WHERE rules_key = ?
            """,
            (rkey,),
        )
        for sig, status, sols_found, capped, prev_nodes, emitted in rows:
            entry = {
                "status": status,
                "solutions_found": int(sols_found),
                "capped": bool(capped),
                "max_solver_nodes": int(prev_nodes),
                "emitted": bool(emitted),
            }
            skip, _ = should_skip_cached(entry, uniqueness, max_solver_nodes)
            if skip:
                skippable.add(bytes(sig))
        return skippable

    def get_entry(self, rkey: str, sig: bytes) -> dict | None:
        row = self.conn.execute(
            """
            SELECT status, solutions_found, capped, max_solver_nodes, emitted
            FROM layout_cache
            WHERE rules_key = ? AND sig = ?
            """,
            (rkey, sqlite3.Binary(sig)),
        ).fetchone()
        if row is None:
            return None
        return {
            "status": row[0],
            "solutions_found": int(row[1]),
            "capped": bool(row[2]),
            "max_solver_nodes": int(row[3]),
            "emitted": bool(row[4]),
        }

    def upsert_entry(
        self,
        rkey: str,
        sig: bytes,
        status: str,
        solutions_found: int,
        capped: bool,
        max_solver_nodes: int,
        emitted: bool,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO layout_cache (
                rules_key, sig, status, solutions_found, capped, max_solver_nodes, emitted
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(rules_key, sig) DO UPDATE SET
                status = excluded.status,
                solutions_found = excluded.solutions_found,
                capped = excluded.capped,
                max_solver_nodes = excluded.max_solver_nodes,
                emitted = excluded.emitted
            """,
            (
                rkey,
                sqlite3.Binary(sig),
                status,
                int(solutions_found),
                int(bool(capped)),
                int(max_solver_nodes),
                int(bool(emitted)),
            ),
        )

    def count_emitted_keys(self, rkey: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) FROM emitted_keys WHERE rules_key = ?",
            (rkey,),
        ).fetchone()
        return int(row[0]) if row else 0

    def has_emitted_key(self, rkey: str, dedupe_key: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM emitted_keys WHERE rules_key = ? AND dedupe_key = ?",
            (rkey, dedupe_key),
        ).fetchone()
        return row is not None

    def add_emitted_key(self, rkey: str, dedupe_key: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO emitted_keys (rules_key, dedupe_key) VALUES (?, ?)",
            (rkey, dedupe_key),
        )

    def seed_emitted_keys(self, rkey: str, keys: set[str]) -> int:
        if not keys:
            return 0
        before = self.count_emitted_keys(rkey)
        self.conn.executemany(
            "INSERT OR IGNORE INTO emitted_keys (rules_key, dedupe_key) VALUES (?, ?)",
            [(rkey, k) for k in keys],
        )
        self.conn.commit()
        return self.count_emitted_keys(rkey) - before

    def flush(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        try:
            self.conn.commit()
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        finally:
            self.conn.close()


def should_skip_cached(
    entry: dict,
    uniqueness: str,
    max_solver_nodes: int,
) -> tuple[bool, str]:
    if entry.get("emitted", False):
        return True, "already_emitted"
    status = entry.get("status", "")
    capped = bool(entry.get("capped", False))
    sols_found = int(entry.get("solutions_found", 0))
    prev_nodes = int(entry.get("max_solver_nodes", 0))
    if capped and max_solver_nodes > prev_nodes:
        return False, "retry_higher_node_budget"
    if status == "unsolvable":
        return True, "cached_unsolvable"
    if uniqueness == "unique" and sols_found >= 2:
        return True, "cached_non_unique"
    if uniqueness == "multi":
        if status == "rejected_not_unique" and sols_found >= 2:
            return False, "retry_multi_eligible"
        if sols_found == 1 and not capped:
            return True, "cached_not_multi"
    if uniqueness == "any" and status in ("rejected_not_unique", "rejected_not_multi") and sols_found >= 1:
        return False, "retry_any_eligible"
    return True, f"cached_{status or 'seen'}"


def _partition_state_viable_flat(
    grid: list[int],
    nbrs: tuple[tuple[int, ...], ...],
    head: int,
    placed: int,
    rem: int,
    colors_left_after: int,
    min_path_len: int,
    fill_all: bool,
) -> bool:
    if not fill_all:
        return True
    if rem < colors_left_after * min_path_len:
        return False
    # Only check for stranded empty components once no future colors remain
    # to start fresh in those cells (dropping the false-positive exits < 2 check).
    if colors_left_after != 0 or rem == 0:
        return True

    # Pinch check: only flood-fill if placing `placed` touches >=2 occupied/wall edges.
    placed_nbrs = nbrs[placed]
    occ_or_edge = 4 - len(placed_nbrs)
    for ni in placed_nbrs:
        if grid[ni] != -1:
            occ_or_edge += 1
    if occ_or_edge < 2:
        return True

    visited = bytearray(len(grid))
    for i, val in enumerate(grid):
        if val != -1 or visited[i]:
            continue
        touches_head = False
        stack = [i]
        visited[i] = 1
        while stack:
            cur = stack.pop()
            for ni in nbrs[cur]:
                if ni == head:
                    touches_head = True
                elif grid[ni] == -1 and not visited[ni]:
                    visited[ni] = 1
                    stack.append(ni)
        if not touches_head:
            return False

    return True


def generate_partition(
    rows: int,
    cols: int,
    num_colors: int,
    fill_all: bool,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
    max_nodes: int = 100000,
    walls: set[WallEdge] | frozenset[WallEdge] | None = None,
    warps: set[WallEdge] | frozenset[WallEdge] | None = None,
) -> tuple[tuple[list[list[int]], dict[int, tuple[Coord, Coord]]] | None, int, bool]:
    total_cells = rows * cols
    if fill_all and num_colors * min_path_len > total_cells:
        return None, 0, False
    if max_path_len is not None and fill_all and num_colors * max_path_len < total_cells:
        return None, 0, False

    # Precompute flat 1D neighbor table (omits walls, adds warp portals).
    nbrs = build_grid_neighbors(rows, cols, walls, warps)

    grid: list[int] = [-1] * total_cells
    paths: list[list[int]] = []
    nodes = 0
    hit_limit = False
    _rand = rng.random
    _shuffle = rng.shuffle
    _max_len = max_path_len

    def extend_path(color: int, path: list[int], colors_left_after: int, rem: int) -> bool:
        nonlocal nodes, hit_limit
        nodes += 1
        if nodes > max_nodes:
            hit_limit = True
            return False

        if fill_all and rem < colors_left_after * min_path_len:
            return False
        if (
            _max_len is not None
            and fill_all
            and rem > (_max_len - len(path)) + colors_left_after * _max_len
        ):
            return False

        plen = len(path)
        can_finish = plen >= min_path_len
        if colors_left_after == 0 and fill_all and rem != 0:
            can_finish = False

        head = path[-1]
        cands: list[int] = []
        if _max_len is None or plen < _max_len:
            for ni in nbrs[head]:
                if grid[ni] != -1:
                    continue
                if forbid_self_touch:
                    bad = False
                    for ai in nbrs[ni]:
                        if ai != head and grid[ai] == color:
                            bad = True
                            break
                    if bad:
                        continue
                cands.append(ni)

        nc = len(cands)
        if nc == 2:
            if _rand() < 0.5:
                cands[0], cands[1] = cands[1], cands[0]
        elif nc == 3:
            if _rand() < 0.5:
                cands[0], cands[1] = cands[1], cands[0]
            r = _rand()
            if r < 0.3333333333333333:
                cands[0], cands[2] = cands[2], cands[0]
            elif r < 0.6666666666666667:
                cands[1], cands[2] = cands[2], cands[1]
        elif nc > 3:
            _shuffle(cands)

        if colors_left_after == 0 and fill_all:
            if rem == 0 and can_finish:
                paths.append(path.copy())
                return True
            next_rem = rem - 1
            for ni in cands:
                grid[ni] = color
                path.append(ni)
                if _partition_state_viable_flat(
                    grid, nbrs, ni, ni, next_rem, colors_left_after, min_path_len, fill_all
                ) and extend_path(color, path, colors_left_after, next_rem):
                    return True
                path.pop()
                grid[ni] = -1
            return False

        if can_finish and nc:
            if _rand() < 0.5:
                actions = (True, False)
            else:
                actions = (False, True)
        elif can_finish:
            actions = (True,)
        elif nc:
            actions = (False,)
        else:
            return False

        next_rem = rem - 1
        for do_finish in actions:
            if do_finish:
                paths.append(path.copy())
                if build_color(color + 1, rem):
                    return True
                paths.pop()
            else:
                for ni in cands:
                    grid[ni] = color
                    path.append(ni)
                    if extend_path(color, path, colors_left_after, next_rem):
                        return True
                    path.pop()
                    grid[ni] = -1
        return False

    def build_color(color: int, rem: int) -> bool:
        nonlocal hit_limit
        if color == num_colors:
            return (not fill_all) or (rem == 0)
        if rem == 0:
            return False

        # Bucket empty cells by empty-neighbor degree (0..4) instead of full sort.
        buckets: list[list[int]] = [[], [], [], [], []]
        for i, val in enumerate(grid):
            if val != -1:
                continue
            deg = 0
            for ni in nbrs[i]:
                if grid[ni] == -1:
                    deg += 1
            buckets[deg].append(i)

        chosen: list[int] = []
        for b in buckets:
            if not b:
                continue
            need = 6 - len(chosen)
            if len(b) <= need:
                if len(b) > 1:
                    _shuffle(b)
                chosen.extend(b)
            else:
                _shuffle(b)
                chosen.extend(b[:need])
            if len(chosen) >= 6:
                break

        next_colors = num_colors - color - 1
        next_rem = rem - 1
        for si in chosen:
            grid[si] = color
            if extend_path(color, [si], next_colors, next_rem):
                return True
            grid[si] = -1
            if hit_limit:
                return False
        return False

    if not build_color(0, total_cells):
        return None, nodes, hit_limit

    grid_2d = [grid[r * cols : (r + 1) * cols] for r in range(rows)]
    endpoints: dict[int, tuple[Coord, Coord]] = {
        c: (divmod(p[0], cols), divmod(p[-1], cols)) for c, p in enumerate(paths)
    }
    return (grid_2d, endpoints), nodes, hit_limit

def _check_self_touch_cell(
    grid: list[int],
    nbrs: tuple[tuple[int, ...], ...],
    color: int,
    cell: int,
    allowed_neighbor: int,
) -> bool:
    """Return True if placing `color` at `cell` (extending from `allowed_neighbor`)
    would illegally touch another cell of the same `color`."""
    for ai in nbrs[cell]:
        if ai != allowed_neighbor and grid[ai] == color:
            return True
    return False


def _verify_flat_partition(
    grid: list[int],
    paths: list[deque[int]],
    nbrs: tuple[tuple[int, ...], ...],
    fill_all: bool,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
) -> bool:
    if fill_all and any(v == -1 for v in grid):
        return False
    for color, p in enumerate(paths):
        plen = len(p)
        if plen < min_path_len:
            return False
        if max_path_len is not None and plen > max_path_len:
            return False
        if forbid_self_touch:
            prev_u = -1
            p_list = list(p)
            for k in range(plen):
                u = p_list[k]
                next_u = p_list[k + 1] if k + 1 < plen else -1
                for ai in nbrs[u]:
                    if ai != prev_u and ai != next_u and grid[ai] == color:
                        return False
                prev_u = u
    return True


def generate_partition_rewire(
    rows: int,
    cols: int,
    num_colors: int,
    fill_all: bool,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
    max_iters: int = 25000,
    restarts: int = 12,
    walls: set[WallEdge] | frozenset[WallEdge] | None = None,
    warps: set[WallEdge] | frozenset[WallEdge] | None = None,
) -> tuple[tuple[list[list[int]], dict[int, tuple[Coord, Coord]]] | None, int, bool]:
    """Seed-and-rewire partition generator for larger grids (e.g. 8x10, 15x15, 16x16).

    Seeds `num_colors` valid simple paths, then iteratively extends into empty
    cells and steals boundary endpoints from neighboring paths while preserving
    connectivity and `forbid_self_touch`.
    """
    total_cells = rows * cols
    if fill_all and num_colors * min_path_len > total_cells:
        return None, 0, False
    if max_path_len is not None and fill_all and num_colors * max_path_len < total_cells:
        return None, 0, False

    nbrs = build_grid_neighbors(rows, cols, walls, warps)

    _rand = rng.random
    _shuffle = rng.shuffle
    steps_total = 0
    iters_per_restart = max(500, max_iters // max(1, restarts))
    order = list(range(num_colors))

    def _mark_len(
        col: int,
        plens: list[int],
        short_list: list[int],
        short_pos: list[int],
    ) -> None:
        is_short = plens[col] < min_path_len
        pos = short_pos[col]
        if is_short and pos == -1:
            short_pos[col] = len(short_list)
            short_list.append(col)
        elif not is_short and pos != -1:
            last_col = short_list.pop()
            if col != last_col:
                short_list[pos] = last_col
                short_pos[last_col] = pos
            short_pos[col] = -1

    for _attempt in range(restarts):
        grid: list[int] = [-1] * total_cells
        starts = list(range(total_cells))
        _shuffle(starts)

        paths: list[deque[int]] = []
        plens: list[int] = [1] * num_colors
        for c in range(num_colors):
            si = starts[c]
            grid[si] = c
            paths.append(deque((si,)))
        rem = total_cells - num_colors

        # Round-robin greedy seed growth
        progressed = True
        while progressed and rem > 0:
            progressed = False
            _shuffle(order)
            for c in order:
                if max_path_len is not None and plens[c] >= max_path_len:
                    continue
                p = paths[c]
                ends = (True, False) if _rand() < 0.5 else (False, True)
                for at_head in ends:
                    end_cell = p[-1] if at_head else p[0]
                    cands: list[int] = []
                    for ni in nbrs[end_cell]:
                        if grid[ni] != -1:
                            continue
                        if forbid_self_touch and _check_self_touch_cell(grid, nbrs, c, ni, end_cell):
                            continue
                        cands.append(ni)
                    if cands:
                        nc = len(cands)
                        pick = cands[0] if nc == 1 else cands[int(_rand() * nc)]
                        grid[pick] = c
                        if at_head:
                            p.append(pick)
                        else:
                            p.appendleft(pick)
                        plens[c] += 1
                        rem -= 1
                        progressed = True
                        break

        # Track colors below min_path_len in O(1) via swap-pop array.
        short_list: list[int] = []
        short_pos: list[int] = [-1] * num_colors
        for c in range(num_colors):
            if plens[c] < min_path_len:
                short_pos[c] = len(short_list)
                short_list.append(c)

        # Rewire loop: fill empties and repair length constraints
        stagnant = 0
        for _step in range(iters_per_restart):
            steps_total += 1
            if not short_list and (not fill_all or rem == 0) and _verify_flat_partition(
                grid, paths, nbrs, fill_all, forbid_self_touch, min_path_len, max_path_len
            ):
                grid_2d = [grid[r * cols : (r + 1) * cols] for r in range(rows)]
                endpoints: dict[int, tuple[Coord, Coord]] = {
                    c: (divmod(p[0], cols), divmod(p[-1], cols)) for c, p in enumerate(paths)
                }
                return (grid_2d, endpoints), steps_total, False

            moved = False
            n_short = len(short_list)
            if n_short and _rand() < 0.6:
                c = short_list[int(_rand() * n_short)]
            else:
                c = int(_rand() * num_colors)

            p = paths[c]
            can_grow = max_path_len is None or plens[c] < max_path_len
            at_head = _rand() < 0.5
            end_cell = p[-1] if at_head else p[0]

            # Move 1: extend directly into an empty neighbor
            if can_grow and rem > 0:
                cands = []
                for ni in nbrs[end_cell]:
                    if grid[ni] != -1:
                        continue
                    if forbid_self_touch and _check_self_touch_cell(grid, nbrs, c, ni, end_cell):
                        continue
                    cands.append(ni)
                if cands:
                    nc = len(cands)
                    pick = cands[0] if nc == 1 else cands[int(_rand() * nc)]
                    grid[pick] = c
                    if at_head:
                        p.append(pick)
                    else:
                        p.appendleft(pick)
                    plens[c] += 1
                    _mark_len(c, plens, short_list, short_pos)
                    rem -= 1
                    moved = True

            # Move 2: steal an endpoint cell from a neighboring color
            if not moved and can_grow:
                steal_cands: list[tuple[int, int, bool]] = []
                for ni in nbrs[end_cell]:
                    other = grid[ni]
                    if other == -1 or other == c:
                        continue
                    if plens[other] <= 2:
                        continue
                    if stagnant < 40 and plens[other] <= min_path_len and plens[c] >= min_path_len:
                        continue
                    op = paths[other]
                    if ni == op[-1]:
                        o_head = True
                    elif ni == op[0]:
                        o_head = False
                    else:
                        continue
                    if forbid_self_touch and _check_self_touch_cell(grid, nbrs, c, ni, end_cell):
                        continue
                    steal_cands.append((ni, other, o_head))
                if steal_cands:
                    nsc = len(steal_cands)
                    ni, other, o_head = steal_cands[0] if nsc == 1 else steal_cands[int(_rand() * nsc)]
                    if o_head:
                        paths[other].pop()
                    else:
                        paths[other].popleft()
                    plens[other] -= 1
                    _mark_len(other, plens, short_list, short_pos)
                    grid[ni] = c
                    if at_head:
                        p.append(ni)
                    else:
                        p.appendleft(ni)
                    plens[c] += 1
                    _mark_len(c, plens, short_list, short_pos)
                    moved = True

            # Move 3: perturbation on plateau — shrink a long path end by 1 cell
            if not moved and stagnant > 25:
                rc = int(_rand() * num_colors)
                if plens[rc] > 2:
                    rp = paths[rc]
                    freed = rp.pop() if _rand() < 0.5 else rp.popleft()
                    plens[rc] -= 1
                    _mark_len(rc, plens, short_list, short_pos)
                    grid[freed] = -1
                    rem += 1
                    moved = True
                    stagnant = 0

            if moved:
                stagnant = 0 if (rem == 0 or _rand() < 0.5) else stagnant + 1
            else:
                stagnant += 1

    return None, steps_total, True


def solve_puzzle(
    rows: int,
    cols: int,
    endpoints: dict[int, tuple[Coord, Coord]],
    fill_all: bool,
    forbid_self_touch: bool,
    max_solutions: int = 2,
    max_nodes: int = 150000,
    flood_prune: bool = True,
    walls: object = None,
    warps: object = None,
) -> tuple[list[list[list[int]]], int, bool]:
    total_cells = rows * cols
    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    nbrs = build_grid_neighbors(rows, cols, wall_set, warp_set)

    orig_colors = sorted(endpoints.keys())
    num_colors = len(orig_colors)
    grid: list[int] = [-1] * total_cells
    heads: list[int] = [0] * num_colors
    goals: list[int] = [0] * num_colors
    done: list[bool] = [False] * num_colors

    for ci, orig_c in enumerate(orig_colors):
        (sr, sc), (er, ec) = endpoints[orig_c]
        si = sr * cols + sc
        ei = er * cols + ec
        grid[si] = ci
        grid[ei] = ci
        heads[ci] = si
        goals[ci] = ei

    rem = total_cells - 2 * num_colors
    active_count = num_colors
    visited: list[int] = [0] * total_cells
    stamp = 0
    solutions: list[list[list[int]]] = []
    seen: set = set()
    nodes = 0
    hit_limit = False

    def has_dead_end(last_placed: int) -> bool:
        nonlocal stamp
        if not fill_all:
            return False

        for i in range(total_cells):
            if grid[i] != -1:
                continue
            deg = 0
            for ni in nbrs[i]:
                val = grid[ni]
                if val == -1:
                    deg += 1
                elif not done[val] and (ni == heads[val] or ni == goals[val]):
                    deg += 1
            if deg < 2:
                return True

        if not flood_prune or rem == 0:
            return False

        # Pinch check: skip flood-fill unless we're at root (-1), just finished
        # a color (-2), or the last placed cell touched >=2 occupied/wall edges.
        if last_placed >= 0:
            pn = nbrs[last_placed]
            occ_or_edge = 4 - len(pn)
            for ni in pn:
                if grid[ni] != -1:
                    occ_or_edge += 1
            if occ_or_edge < 2:
                return False

        stamp += 1
        cur_stamp = stamp
        for i in range(total_cells):
            if grid[i] != -1 or visited[i] == cur_stamp:
                continue
            touches_active = False
            stack = [i]
            visited[i] = cur_stamp
            while stack:
                cur = stack.pop()
                for ni in nbrs[cur]:
                    val = grid[ni]
                    if val == -1:
                        if visited[ni] != cur_stamp:
                            visited[ni] = cur_stamp
                            stack.append(ni)
                    elif not done[val] and (ni == heads[val] or ni == goals[val]):
                        touches_active = True
            if not touches_active:
                return True
        return False

    def dfs(last_placed: int) -> None:
        nonlocal nodes, hit_limit, rem, active_count
        if len(solutions) >= max_solutions or hit_limit:
            return
        nodes += 1
        if nodes > max_nodes:
            hit_limit = True
            return

        if active_count == 0:
            if fill_all and rem != 0:
                return
            sig = tuple(grid)
            if sig not in seen:
                seen.add(sig)
                mapped = [v if v == -1 else orig_colors[v] for v in grid]
                solutions.append([mapped[r * cols : (r + 1) * cols] for r in range(rows)])
            return

        best_c = -1
        best_moves: list[int] = []
        best_len = 5
        for c in range(num_colors):
            if done[c]:
                continue
            h = heads[c]
            g = goals[c]
            mv: list[int] = []
            for ni in nbrs[h]:
                if ni == g or grid[ni] == -1:
                    if forbid_self_touch:
                        bad = False
                        for ai in nbrs[ni]:
                            if ai != h and ai != g and grid[ai] == c:
                                bad = True
                                break
                        if bad:
                            continue
                    mv.append(ni)
            n_mv = len(mv)
            if n_mv == 0:
                return
            if n_mv < best_len:
                best_len = n_mv
                best_c = c
                best_moves = mv

        if has_dead_end(last_placed):
            return

        prev_head = heads[best_c]
        goal = goals[best_c]
        for ni in best_moves:
            if ni == goal:
                done[best_c] = True
                active_count -= 1
                heads[best_c] = goal
                dfs(-2)
                heads[best_c] = prev_head
                active_count += 1
                done[best_c] = False
            else:
                grid[ni] = best_c
                rem -= 1
                heads[best_c] = ni
                dfs(ni)
                heads[best_c] = prev_head
                rem += 1
                grid[ni] = -1
            if len(solutions) >= max_solutions or hit_limit:
                return

    dfs(-1)
    return solutions, nodes, hit_limit


def sat_available() -> bool:
    """Return True if python-sat (pysat) is importable."""
    try:
        from pysat.solvers import Solver  # noqa: F401
    except ImportError:
        return False
    return True


def _at_most_k_clauses(lits: list[int], k: int) -> list[list[int]]:
    """Return exact CNF clauses enforcing sum(lits) <= k for small len(lits) (<= 4)."""
    from itertools import combinations

    if k >= len(lits):
        return []
    return [[-x for x in combo] for combo in combinations(lits, k + 1)]


def _at_least_k_clauses(lits: list[int], k: int) -> list[list[int]]:
    """Return exact CNF clauses enforcing sum(lits) >= k for small len(lits) (<= 4)."""
    from itertools import combinations

    n = len(lits)
    if k <= 0:
        return []
    if k > n:
        return [[]]
    return [list(combo) for combo in combinations(lits, n - k + 1)]


def solve_puzzle_sat(
    rows: int,
    cols: int,
    endpoints: dict[int, tuple[Coord, Coord]],
    fill_all: bool,
    forbid_self_touch: bool,
    max_solutions: int = 2,
    max_nodes: int = 150000,
    solver_name: str = "cadical195",
    walls: object = None,
    warps: object = None,
) -> tuple[list[list[list[int]]], int, bool]:
    """Solve a Flow Free puzzle using python-sat with lazy cycle elimination."""
    from pysat.solvers import Solver

    total_cells = rows * cols
    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    orig_colors = sorted(endpoints.keys())
    num_colors = len(orig_colors)

    if num_colors == 0:
        return ([[[-1] * cols for _ in range(rows)]] if not fill_all else []), 0, False

    # Variable allocator (1-indexed positive integers for DIMACS CNF).
    next_var = 1

    def new_var() -> int:
        nonlocal next_var
        v = next_var
        next_var += 1
        return v

    # x[i][c]: cell i has internal color c.
    ep_color: dict[int, int] = {}
    for ci, orig_c in enumerate(orig_colors):
        (sr, sc), (er, ec) = endpoints[orig_c]
        ep_color[sr * cols + sc] = ci
        ep_color[er * cols + ec] = ci

    x: list[list[int]] = [[new_var() for _ in range(num_colors)] for _ in range(total_cells)]

    # Undirected grid edges u < v (omits walled pairs, so walls also exempt self-touch).
    edge_var: dict[tuple[int, int], int] = {}
    inc: list[list[int]] = [[] for _ in range(total_cells)]
    for r in range(rows):
        for c in range(cols):
            u = r * cols + c
            if r + 1 < rows:
                v = u + cols
                if (u, v) not in wall_set:
                    ev = new_var()
                    edge_var[(u, v)] = ev
                    inc[u].append(ev)
                    inc[v].append(ev)
            if c + 1 < cols:
                v = u + 1
                if (u, v) not in wall_set:
                    ev = new_var()
                    edge_var[(u, v)] = ev
                    inc[u].append(ev)
                    inc[v].append(ev)
    for u, v in sorted(warp_set):
        if (u, v) not in edge_var:
            ev = new_var()
            edge_var[(u, v)] = ev
            inc[u].append(ev)
            inc[v].append(ev)

    # Optional occupancy vars when fill_all is False.
    occ: list[int] | None = None if fill_all else [new_var() for _ in range(total_cells)]

    clauses: list[list[int]] = []

    # 1. Color assignment per cell.
    for i in range(total_cells):
        xi = x[i]
        fixed_c = ep_color.get(i)
        if fixed_c is not None:
            for c in range(num_colors):
                clauses.append([xi[c] if c == fixed_c else -xi[c]])
            if occ is not None:
                clauses.append([occ[i]])
        else:
            # At most one color per cell.
            for c1 in range(num_colors):
                v1 = xi[c1]
                for c2 in range(c1 + 1, num_colors):
                    clauses.append([-v1, -xi[c2]])
            if fill_all:
                clauses.append(list(xi))
            else:
                assert occ is not None
                oi = occ[i]
                for c in range(num_colors):
                    clauses.append([-xi[c], oi])
                clauses.append([-oi, *xi])

    # 2. Degree constraints on active edges.
    for i in range(total_cells):
        ev_list = inc[i]
        if i in ep_color:
            clauses.extend(_at_least_k_clauses(ev_list, 1))
            clauses.extend(_at_most_k_clauses(ev_list, 1))
        elif fill_all:
            clauses.extend(_at_least_k_clauses(ev_list, 2))
            clauses.extend(_at_most_k_clauses(ev_list, 2))
        else:
            assert occ is not None
            oi = occ[i]
            for ev in ev_list:
                clauses.append([-ev, oi])
            for cl in _at_least_k_clauses(ev_list, 2):
                clauses.append([-oi, *cl])
            for cl in _at_most_k_clauses(ev_list, 2):
                clauses.append([-oi, *cl])

    # 3. Edge <-> same-color linking (and optional forbid_self_touch).
    for (u, v), ev in edge_var.items():
        xu = x[u]
        xv = x[v]
        for c in range(num_colors):
            clauses.append([-ev, -xu[c], xv[c]])
            clauses.append([-ev, xu[c], -xv[c]])
            if forbid_self_touch:
                clauses.append([-xu[c], -xv[c], ev])

    # Fallback solver name if cadical195 isn't bundled in the installed pysat build.
    chosen_name = solver_name
    try:
        sat = Solver(name=chosen_name, bootstrap_with=clauses)
    except Exception:
        chosen_name = "g4"
        sat = Solver(name=chosen_name, bootstrap_with=clauses)

    # Precompute inverse lookup for fast cycle extraction from model.
    edge_items = list(edge_var.items())
    solutions: list[list[list[int]]] = []
    seen_grids: set[tuple[int, ...]] = set()
    conflicts = 0
    hit_limit = False

    try:
        while len(solutions) < max_solutions:
            if max_nodes > 0:
                sat.conf_budget(max(1000, max_nodes - conflicts))
                res = sat.solve_limited(expect_interrupt=True)
            else:
                res = sat.solve()

            stats = sat.accum_stats()
            conflicts = int(stats.get("conflicts", conflicts))
            if res is None:
                hit_limit = True
                break
            if not res:
                break

            model = sat.get_model()
            if model is None:
                break
            # Build fast truth table indexed by var id (1-based).
            model_len = next_var
            truth = bytearray(model_len)
            for lit in model:
                if lit > 0 and lit < model_len:
                    truth[lit] = 1

            # Build adjacency from active edges and eliminate disconnected cycles lazily.
            adj: list[list[tuple[int, int]]] = [[] for _ in range(total_cells)]
            for (u, v), ev in edge_items:
                if truth[ev]:
                    adj[u].append((v, ev))
                    adj[v].append((u, ev))

            visited = bytearray(total_cells)
            cycle_clauses: list[list[int]] = []
            for start in range(total_cells):
                if visited[start] or not adj[start]:
                    continue
                comp_edges: set[int] = set()
                has_endpoint = False
                stack = [start]
                visited[start] = 1
                while stack:
                    cur = stack.pop()
                    if cur in ep_color:
                        has_endpoint = True
                    for nxt, ev in adj[cur]:
                        comp_edges.add(ev)
                        if not visited[nxt]:
                            visited[nxt] = 1
                            stack.append(nxt)
                if not has_endpoint and comp_edges:
                    cycle_clauses.append([-ev for ev in comp_edges])

            if cycle_clauses:
                for cl in cycle_clauses:
                    sat.add_clause(cl)
                continue

            # Valid cycle-free solution: extract color grid.
            flat_grid = [-1] * total_cells
            block_clause: list[int] = []
            for i in range(total_cells):
                xi = x[i]
                assigned = -1
                for c in range(num_colors):
                    if truth[xi[c]]:
                        assigned = c
                        break
                if assigned != -1:
                    flat_grid[i] = orig_colors[assigned]
                if i not in ep_color:
                    if assigned == -1:
                        block_clause.extend(xi)
                    else:
                        block_clause.append(-xi[assigned])

            sig = tuple(flat_grid)
            if sig not in seen_grids:
                seen_grids.add(sig)
                solutions.append([flat_grid[r * cols : (r + 1) * cols] for r in range(rows)])

            if not block_clause:
                break
            sat.add_clause(block_clause)
    finally:
        sat.delete()

    return solutions, conflicts, hit_limit


def compute_scaled_budgets(
    rows: int,
    cols: int,
    base_gen_nodes: int,
    base_solver_nodes: int,
    scale_with_area: bool,
) -> tuple[int, int]:
    if not scale_with_area:
        return base_gen_nodes, base_solver_nodes
    area = rows * cols
    factor = max(1.0, area / 25.0) ** 1.35
    return int(round(base_gen_nodes * factor)), int(round(base_solver_nodes * factor))


def _init_valid_strips(
    rows: int,
    cols: int,
    num_colors: int,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
    warps: set[WallEdge] | frozenset[WallEdge] | None = None,
) -> tuple[list[int], list[deque[int]]] | None:
    """Build a valid rem=0 partition from straight row/column strips."""
    warp_set = warps or frozenset()
    orientations = [(rows, cols, False), (cols, rows, True)]
    if rng.random() < 0.5:
        orientations.reverse()
    for R, C, transposed in orientations:
        if num_colors < R:
            continue
        if R * (C // max(1, min_path_len)) < num_colors:
            continue
        # Any strip whose two ends are linked by a warp must be split into >=2 segments
        # so it doesn't wrap around and touch itself on initialization.
        counts = [1] * R
        if warp_set:
            for r in range(R):
                if transposed:
                    u, v = r, (rows - 1) * cols + r
                else:
                    u, v = r * cols, r * cols + (cols - 1)
                edge = (u, v) if u < v else (v, u)
                if edge in warp_set:
                    counts[r] = 2
        if sum(counts) > num_colors:
            continue
        if any(C // counts[r] < min_path_len for r in range(R)):
            continue
        rem = num_colors - sum(counts)
        ok = True
        for _ in range(rem):
            cands = [r for r in range(R) if C // (counts[r] + 1) >= min_path_len]
            if not cands:
                ok = False
                break
            counts[cands[int(rng.random() * len(cands))]] += 1
        if not ok:
            continue
        paths: list[deque[int]] = []
        for r in range(R):
            k = counts[r]
            base, extra = divmod(C, k)
            lens = [base + (1 if i < extra else 0) for i in range(k)]
            rng.shuffle(lens)
            if any(ln < min_path_len for ln in lens):
                ok = False
                break
            if max_path_len is not None and any(ln > max_path_len for ln in lens):
                ok = False
                break
            col_cur = 0
            for ln in lens:
                if transposed:
                    seg = [c * cols + r for c in range(col_cur, col_cur + ln)]
                else:
                    seg = [r * cols + c for c in range(col_cur, col_cur + ln)]
                paths.append(deque(seg))
                col_cur += ln
        if ok and len(paths) == num_colors:
            grid = [-1] * (rows * cols)
            for c, p in enumerate(paths):
                for u in p:
                    grid[u] = c
            return grid, paths
    # On even square torus grids (rows == cols >= 6), straight strips wrap into cycles
    # and require >= 2*rows colors; fall back to 2-diagonal staircase rings which need >= rows colors.
    if warp_set and rows == cols and rows >= 6 and rows % 2 == 0 and num_colors >= rows:
        return _init_torus_staircases(rows, num_colors, min_path_len, max_path_len, rng)
    return None


def _init_torus_staircases(
    n: int,
    num_colors: int,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
) -> tuple[list[int], list[deque[int]]] | None:
    """Tile an even n x n torus with num_colors >= n self-touch-free staircase paths."""
    n_rings = n // 2
    if num_colors < 2 * n_rings:
        return None
    if 2 * n // 2 < min_path_len:
        return None

    # Build n/2 disjoint closed staircase rings of length 2*n from adjacent diagonals.
    rings: list[list[int]] = []
    for m in range(n_rings):
        d = 2 * m
        ring: list[int] = []
        for s in range(n):
            ring.append(((d + s) % n) * n + (s % n))
            ring.append(((d + s) % n) * n + ((s + 1) % n))
        rot = int(rng.random() * len(ring))
        rings.append(ring[rot:] + ring[:rot])

    counts = [2] * n_rings
    rem = num_colors - 2 * n_rings
    ring_len = 2 * n
    for _ in range(rem):
        cands = [i for i in range(n_rings) if ring_len // (counts[i] + 1) >= min_path_len]
        if not cands:
            return None
        counts[cands[int(rng.random() * len(cands))]] += 1

    paths: list[deque[int]] = []
    for ring, k in zip(rings, counts, strict=True):
        base, extra = divmod(ring_len, k)
        lens = [base + (1 if i < extra else 0) for i in range(k)]
        rng.shuffle(lens)
        if any(ln < min_path_len for ln in lens):
            return None
        if max_path_len is not None and any(ln > max_path_len for ln in lens):
            return None
        cur = 0
        for ln in lens:
            paths.append(deque(ring[cur : cur + ln]))
            cur += ln

    grid = [-1] * (n * n)
    for c, p in enumerate(paths):
        for u in p:
            grid[u] = c
    return grid, paths


def generate_walls_for_solution(
    rows: int,
    cols: int,
    mode: str,
    wall_count: int | None,
    grid_2d: list[list[int]],
    rng: random.Random,
) -> list[WallEdge]:
    """Place walls only between different-color cells of an already-valid solution."""
    m = mode.lower()
    if m == "none" or rows * cols < 9:
        return []

    def is_diff(u: int, v: int) -> bool:
        r1, c1 = divmod(u, cols)
        r2, c2 = divmod(v, cols)
        return grid_2d[r1][c1] != grid_2d[r2][c2]

    if m == "courtyard":
        max_h = max(2, rows - 2)
        max_w = max(2, cols - 2)
        best: list[WallEdge] = []
        for _ in range(16):
            rh = rng.randint(2, max_h)
            rw = rng.randint(2, max_w)
            r1 = rng.randint(1, max(1, rows - rh - 1)) if rows > rh + 1 else 0
            c1 = rng.randint(1, max(1, cols - rw - 1)) if cols > rw + 1 else 0
            r2 = r1 + rh - 1
            c2 = c1 + rw - 1
            cand: list[WallEdge] = []
            for c in range(c1, c2 + 1):
                if r1 > 0:
                    e = ((r1 - 1) * cols + c, r1 * cols + c)
                    if is_diff(e[0], e[1]):
                        cand.append(e)
                if r2 + 1 < rows:
                    e = (r2 * cols + c, (r2 + 1) * cols + c)
                    if is_diff(e[0], e[1]):
                        cand.append(e)
            for r in range(r1, r2 + 1):
                if c1 > 0:
                    e = (r * cols + (c1 - 1), r * cols + c1)
                    if is_diff(e[0], e[1]):
                        cand.append(e)
                if c2 + 1 < cols:
                    e = (r * cols + c2, r * cols + (c2 + 1))
                    if is_diff(e[0], e[1]):
                        cand.append(e)
            if len(cand) > len(best):
                best = cand
            if len(best) >= 4:
                break
        if wall_count is not None and wall_count > 0 and len(best) > wall_count:
            best = rng.sample(best, wall_count)
        return sorted(set(best))

    if m == "random":
        target = wall_count if (wall_count is not None and wall_count > 0) else max(1, (rows * cols) // 8)
        candidates: list[WallEdge] = []
        for r in range(rows):
            for c in range(cols - 1):
                u, v = r * cols + c, r * cols + c + 1
                if grid_2d[r][c] != grid_2d[r][c + 1]:
                    candidates.append((u, v))
        for r in range(rows - 1):
            for c in range(cols):
                u, v = r * cols + c, (r + 1) * cols + c
                if grid_2d[r][c] != grid_2d[r + 1][c]:
                    candidates.append((u, v))
        rng.shuffle(candidates)
        return sorted(candidates[:target])

    return []


def generate_partition_rem0_scramble(
    rows: int,
    cols: int,
    num_colors: int,
    fill_all: bool,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
    steps: int | None = None,
    warps: set[WallEdge] | frozenset[WallEdge] | None = None,
) -> tuple[tuple[list[list[int]], dict[int, tuple[Coord, Coord]]] | None, int, bool]:
    """Generate a guaranteed rem=0 full-board partition by scrambling valid strips.

    Starts from straight row/column strips (100% valid, zero empties, zero
    self-touches) and applies invariant-preserving endpoint-steal and
    split-and-merge moves. Ideal for dense large grids such as 10x10 and 15x15.
    """
    if not fill_all:
        return None, 0, False
    total_cells = rows * cols
    if num_colors * min_path_len > total_cells:
        return None, 0, False
    if max_path_len is not None and num_colors * max_path_len < total_cells:
        return None, 0, False

    init = _init_valid_strips(rows, cols, num_colors, min_path_len, max_path_len, rng, warps=warps)
    if init is None:
        return None, 0, False
    grid, paths = init
    plens = [len(p) for p in paths]

    nbrs = build_grid_neighbors(rows, cols, None, warps)
    _rand = rng.random
    total_steps = steps if steps is not None else total_cells * 40

    def can_append_seq(target_c: int, target_h: bool, seq: list[int]) -> bool:
        if max_path_len is not None and plens[target_c] + len(seq) > max_path_len:
            return False
        if not forbid_self_touch:
            return True
        tp = paths[target_c]
        te = tp[-1] if target_h else tp[0]
        for idx, u in enumerate(seq):
            for v in nbrs[u]:
                if grid[v] == target_c and not (idx == 0 and v == te):
                    return False
        return True

    def try_split_merge(c: int) -> bool:
        plen = plens[c]
        if plen < 2 * min_path_len:
            return False
        pl = list(paths[c])
        k = min_path_len + int(_rand() * (plen - 2 * min_path_len + 1))
        if _rand() < 0.5:
            keep, detach = pl[:k], pl[k:]
        else:
            keep, detach = pl[k:], pl[:k]
        revs = (False, True) if _rand() < 0.5 else (True, False)
        for rev in revs:
            seq = list(reversed(detach)) if rev else detach
            u = seq[0]
            for ni in nbrs[u]:
                o = grid[ni]
                if o == c:
                    continue
                op = paths[o]
                if ni == op[-1]:
                    oh = True
                elif ni == op[0]:
                    oh = False
                else:
                    continue
                if can_append_seq(o, oh, seq):
                    if oh:
                        op.extend(seq)
                    else:
                        for ru in seq:
                            op.appendleft(ru)
                    for ru in seq:
                        grid[ru] = o
                    plens[o] += len(seq)
                    paths[c] = deque(keep)
                    plens[c] = len(keep)
                    return True
        return False

    for _ in range(total_steps):
        c = int(_rand() * num_colors)
        if _rand() < 0.12:
            try_split_merge(c)
            continue
        if max_path_len is not None and plens[c] >= max_path_len:
            continue
        p = paths[c]
        at_head = _rand() < 0.5
        e = p[-1] if at_head else p[0]
        steal: list[tuple[int, int, bool]] = []
        for ni in nbrs[e]:
            o = grid[ni]
            if o == c or plens[o] <= min_path_len:
                continue
            op = paths[o]
            if ni == op[-1]:
                oh = True
            elif ni == op[0]:
                oh = False
            else:
                continue
            if forbid_self_touch and _check_self_touch_cell(grid, nbrs, c, ni, e):
                continue
            steal.append((ni, o, oh))
        if steal:
            n_st = len(steal)
            ni, o, oh = steal[0] if n_st == 1 else steal[int(_rand() * n_st)]
            if oh:
                paths[o].pop()
            else:
                paths[o].popleft()
            plens[o] -= 1
            grid[ni] = c
            if at_head:
                p.append(ni)
            else:
                p.appendleft(ni)
            plens[c] += 1

    grid_2d = [grid[r * cols : (r + 1) * cols] for r in range(rows)]
    endpoints: dict[int, tuple[Coord, Coord]] = {
        c: (divmod(p[0], cols), divmod(p[-1], cols)) for c, p in enumerate(paths)
    }
    return (grid_2d, endpoints), total_steps, False


def _canonical_hamiltonian_cycle(rows: int, cols: int) -> list[int] | None:
    """Return a canonical snake Hamiltonian cycle for any even-sized grid."""
    if rows < 2 or cols < 2 or (rows * cols) % 2 == 1:
        return None
    transpose = rows % 2 == 1
    r_cnt, c_cnt = (cols, rows) if transpose else (rows, cols)
    pts: list[tuple[int, int]] = []
    for r in range(r_cnt):
        if r % 2 == 0:
            for c in range(1, c_cnt):
                pts.append((r, c))
        else:
            for c in range(c_cnt - 1, 0, -1):
                pts.append((r, c))
    for r in range(r_cnt - 1, -1, -1):
        pts.append((r, 0))
    if transpose:
        return [c * cols + r for r, c in pts]
    return [r * cols + c for r, c in pts]


def _cut_cycle_into_segments(
    cycle: list[int],
    rows: int,
    cols: int,
    num_colors: int,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
) -> list[list[int]] | None:
    """Partition a Hamiltonian cycle into num_colors valid contiguous segments."""
    n = len(cycle)
    if forbid_self_touch:
        pos = [0] * n
        for idx, cell in enumerate(cycle):
            pos[cell] = idx
        fwd_chord = [n] * n
        for i in range(n):
            u = cycle[i]
            r, c = divmod(u, cols)
            best = n
            if r > 0:
                d = (pos[u - cols] - i) % n
                if 2 <= d < best:
                    best = d
            if r + 1 < rows:
                d = (pos[u + cols] - i) % n
                if 2 <= d < best:
                    best = d
            if c > 0:
                d = (pos[u - 1] - i) % n
                if 2 <= d < best:
                    best = d
            if c + 1 < cols:
                d = (pos[u + 1] - i) % n
                if 2 <= d < best:
                    best = d
            fwd_chord[i] = best
        max_end = [0] * (2 * n)
        lim = 2 * n
        for i in range(2 * n - 1, -1, -1):
            lim = min(lim, i + fwd_chord[i % n])
            max_end[i] = lim
    else:
        max_end = [i + n for i in range(2 * n)]

    _rand = rng.random
    for _ in range(12):
        s = int(_rand() * n)
        end_target = s + n
        cur = s
        cuts = [s]
        ok = True
        while cur < end_target:
            nxt = max_end[cur]
            if max_path_len is not None:
                nxt = min(nxt, cur + max_path_len)
            if nxt >= end_target:
                break
            if nxt - cur < min_path_len:
                ok = False
                break
            cuts.append(nxt)
            cur = nxt
            if len(cuts) > num_colors:
                ok = False
                break
        if not ok or len(cuts) > num_colors:
            continue
        last_len = end_target - cuts[-1]
        if last_len < min_path_len or (max_path_len is not None and last_len > max_path_len):
            continue

        # Split longest segments until we have exactly num_colors segments.
        lens = [
            (cuts[i + 1] if i + 1 < len(cuts) else end_target) - cuts[i]
            for i in range(len(cuts))
        ]
        while len(cuts) < num_colors:
            best_i = -1
            best_l = -1
            for i, seg_len in enumerate(lens):
                if seg_len >= 2 * min_path_len and seg_len > best_l:
                    best_l = seg_len
                    best_i = i
            if best_i < 0:
                break
            half = lens[best_i] // 2
            mid = cuts[best_i] + half
            cuts.insert(best_i + 1, mid)
            lens[best_i] = half
            lens.insert(best_i + 1, best_l - half)
        if len(cuts) != num_colors:
            continue

        # Gently slide boundaries left/right to balance and randomize segment lengths.
        for _ in range(num_colors * 6):
            bi = int(_rand() * num_colors)
            prev_i = (bi - 1) % num_colors
            delta = -1 if _rand() < 0.5 else 1
            if delta == -1:
                if lens[prev_i] <= min_path_len:
                    continue
                if max_path_len is not None and lens[bi] >= max_path_len:
                    continue
                new_cut = cuts[bi] - 1
                seg_end = cuts[bi] + lens[bi]
                if seg_end <= max_end[new_cut % n] + (new_cut - new_cut % n):
                    cuts[bi] = new_cut
                    lens[prev_i] -= 1
                    lens[bi] += 1
            else:
                if lens[bi] <= min_path_len:
                    continue
                if max_path_len is not None and lens[prev_i] >= max_path_len:
                    continue
                prev_start = cuts[bi] - lens[prev_i]
                new_cut = cuts[bi] + 1
                if new_cut <= max_end[prev_start % n] + (prev_start - prev_start % n):
                    cuts[bi] = new_cut
                    lens[prev_i] += 1
                    lens[bi] -= 1

        # Recompute segments using cyclic cuts to avoid wraparound edge bugs.
        segs: list[list[int]] = []
        base_start = cuts[0]
        cur_pos = base_start
        for i in range(num_colors):
            seg_len = lens[i]
            segs.append([cycle[(cur_pos + offset) % n] for offset in range(seg_len)])
            cur_pos += seg_len
        return segs
    return None


def generate_partition_links_loop(
    rows: int,
    cols: int,
    num_colors: int,
    fill_all: bool,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
    rounds: int | None = None,
) -> tuple[
    tuple[list[list[int]], dict[int, tuple[Coord, Coord]]] | None,
    list[WallEdge],
    int,
    bool,
]:
    """Constructively generate a full-board closed-cycle links-loop partition.

    On an unwarped grid graph (bipartite), a closed Hamiltonian cycle only exists
    when rows * cols is even. Starts from a canonical snake Hamiltonian cycle and
    applies accepted backbite-close mutations that preserve valid K-color cutting
    with zero self-touches.
    """
    if not fill_all or num_colors < 2:
        return None, [], 0, False
    total_cells = rows * cols
    if total_cells % 2 == 1:
        return None, [], 0, False
    if num_colors * min_path_len > total_cells:
        return None, [], 0, False
    if max_path_len is not None and num_colors * max_path_len < total_cells:
        return None, [], 0, False

    cyc = _canonical_hamiltonian_cycle(rows, cols)
    if cyc is None:
        return None, [], 0, False

    nbrs = build_grid_neighbors(rows, cols, None, None)
    _rand = rng.random
    n_rounds = rounds if rounds is not None else min(100, max(40, total_cells))
    best_segs: list[list[int]] | None = None
    work_steps = 0

    for _ in range(n_rounds):
        rot = int(_rand() * total_cells)
        p = cyc[rot:] + cyc[:rot]
        pos = [0] * total_cells
        for idx, u in enumerate(p):
            pos[u] = idx
        closed: list[int] | None = None
        for step in range(40):
            work_steps += 1
            if _rand() < 0.5:
                u = p[-1]
                ns = nbrs[u]
                v = ns[int(_rand() * len(ns))]
                iv = pos[v]
                if iv < total_cells - 2:
                    lo, hi = iv + 1, total_cells - 1
                    while lo < hi:
                        a, b = p[lo], p[hi]
                        p[lo], p[hi] = b, a
                        pos[a], pos[b] = hi, lo
                        lo += 1
                        hi -= 1
            else:
                u = p[0]
                ns = nbrs[u]
                v = ns[int(_rand() * len(ns))]
                iv = pos[v]
                if iv > 1:
                    lo, hi = 0, iv - 1
                    while lo < hi:
                        a, b = p[lo], p[hi]
                        p[lo], p[hi] = b, a
                        pos[a], pos[b] = hi, lo
                        lo += 1
                        hi -= 1
            if step >= 1 and p[0] in nbrs[p[-1]]:
                closed = p
                break
        if closed is not None:
            segs = _cut_cycle_into_segments(
                closed, rows, cols, num_colors, forbid_self_touch, min_path_len, max_path_len, rng
            )
            if segs is not None:
                cyc = closed
                best_segs = segs

    if best_segs is None:
        best_segs = _cut_cycle_into_segments(
            cyc, rows, cols, num_colors, forbid_self_touch, min_path_len, max_path_len, rng
        )
    if best_segs is None:
        return None, [], work_steps, False

    grid_2d = [[-1] * cols for _ in range(rows)]
    endpoints: dict[int, tuple[Coord, Coord]] = {}
    links: list[WallEdge] = []
    for c, seg in enumerate(best_segs):
        for cell in seg:
            r, col = divmod(cell, cols)
            grid_2d[r][col] = c
        endpoints[c] = (divmod(seg[0], cols), divmod(seg[-1], cols))
        nxt_seg = best_segs[(c + 1) % num_colors]
        u, v = seg[-1], nxt_seg[0]
        links.append((u, v) if u < v else (v, u))
    links.sort()
    return (grid_2d, endpoints), links, work_steps, False


def _roll_partition_worker(
    roll: int,
    roll_seed: int,
    rows: int,
    cols: int,
    num_colors: int,
    fill_all: bool,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
    max_gen_nodes: int = 100000,
    wall_mode: str = "none",
    wall_count: int | None = None,
    warp_mode: str = "none",
    warp_count: int | None = None,
    link_mode: str = "none",
    link_count: int | None = None,
) -> dict:
    rng = random.Random(roll_seed)
    warps = generate_warps(rows, cols, warp_mode, warp_count, rng)
    warp_set = set(warps) if warps else None
    part = None
    walls: list[WallEdge] = []
    wall_set: set[WallEdge] | None = None
    links_preset: list[WallEdge] | None = None
    gen_nodes = 0
    gen_capped = False

    lm = str(link_mode).lower()
    if lm == "loop" and fill_all and link_count is None and wall_mode == "none" and warp_mode == "none":
        if (rows * cols) % 2 == 1:
            return {"roll": roll, "ok": False, "gen_nodes": 0, "gen_capped": False}
        part, links_loop, gen_nodes, gen_capped = generate_partition_links_loop(
            rows=rows,
            cols=cols,
            num_colors=num_colors,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            min_path_len=min_path_len,
            max_path_len=max_path_len,
            rng=rng,
        )
        if part is not None:
            links_preset = links_loop

    # On larger boards (or unwalled boards), run fast rem=0 scramble first
    # (with warp-aware neighbors) and place walls post-hoc between distinct colors.
    use_scramble = fill_all and num_colors >= min(rows, cols) and rows * cols >= 36
    if part is None and use_scramble and (wall_mode == "none" or rows * cols >= 64):
        part, gen_nodes, gen_capped = generate_partition_rem0_scramble(
            rows=rows,
            cols=cols,
            num_colors=num_colors,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            min_path_len=min_path_len,
            max_path_len=max_path_len,
            rng=rng,
            warps=warp_set,
        )
        if part is not None and wall_mode != "none":
            walls = generate_walls_for_solution(rows, cols, wall_mode, wall_count, part[0], rng)
            wall_set = set(walls) if walls else None

    if part is None:
        walls = generate_walls(rows, cols, wall_mode, wall_count, fill_all, rng)
        wall_set = set(walls) if walls else None
        rewire_iters = max(25000, rows * cols * 400)
        part, gen_nodes, gen_capped = generate_partition_rewire(
            rows=rows,
            cols=cols,
            num_colors=num_colors,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            min_path_len=min_path_len,
            max_path_len=max_path_len,
            rng=rng,
            max_iters=rewire_iters,
            walls=wall_set,
            warps=warp_set,
        )
    if part is None and rows * cols <= 49:
        fb_part, fb_nodes, fb_capped = generate_partition(
            rows=rows,
            cols=cols,
            num_colors=num_colors,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            min_path_len=min_path_len,
            max_path_len=max_path_len,
            rng=rng,
            max_nodes=max_gen_nodes,
            walls=wall_set,
            warps=warp_set,
        )
        if fb_part is not None:
            part = fb_part
            gen_nodes = fb_nodes
            gen_capped = False
        else:
            gen_capped = fb_capped
    if part is None:
        return {"roll": roll, "ok": False, "gen_nodes": gen_nodes, "gen_capped": gen_capped}
    _, endpoints = part
    links: list[WallEdge] = []
    if links_preset is not None:
        links = links_preset
    elif lm != "none":
        nbrs_eff = build_grid_neighbors(rows, cols, wall_set, warp_set)
        links = extract_links(rows, cols, endpoints, link_mode, link_count, nbrs_eff, rng)
        if not links:
            return {"roll": roll, "ok": False, "gen_nodes": gen_nodes, "gen_capped": False}
        if lm == "chain" and link_count is None and len(links) < len(endpoints) - 1:
            return {"roll": roll, "ok": False, "gen_nodes": gen_nodes, "gen_capped": False}
        if lm == "loop" and len(links) != len(endpoints):
            return {"roll": roll, "ok": False, "gen_nodes": gen_nodes, "gen_capped": False}
    sig = canonical_endpoint_signature(
        rows, cols, endpoints, as_blob=True, walls=walls, warps=warps, links=links
    )
    return {
        "roll": roll,
        "ok": True,
        "gen_nodes": gen_nodes,
        "gen_capped": gen_capped,
        "endpoints": endpoints,
        "walls": walls,
        "warps": warps,
        "links": links,
        "sig": sig,
    }


def _solve_worker(
    roll: int,
    sig: bytes,
    endpoints: dict[int, tuple[Coord, Coord]],
    gen_nodes: int,
    rows: int,
    cols: int,
    fill_all: bool,
    forbid_self_touch: bool,
    max_solutions: int,
    max_solver_nodes: int,
    flood_prune: bool = True,
    solver_backend: str = "auto",
    walls: list[WallEdge] | None = None,
    warps: list[WallEdge] | None = None,
    links: list[WallEdge] | None = None,
) -> dict:
    use_sat = solver_backend == "sat" or (
        solver_backend == "auto"
        and sat_available()
        and (rows * cols >= 49 or (not fill_all and rows * cols >= 36))
    )
    if use_sat:
        sols, solve_nodes, solve_capped = solve_puzzle_sat(
            rows=rows,
            cols=cols,
            endpoints=endpoints,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            max_solutions=max_solutions,
            max_nodes=max_solver_nodes,
            walls=walls,
            warps=warps,
        )
    else:
        sols, solve_nodes, solve_capped = solve_puzzle(
            rows=rows,
            cols=cols,
            endpoints=endpoints,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            max_solutions=max_solutions,
            max_nodes=max_solver_nodes,
            flood_prune=flood_prune,
            walls=walls,
            warps=warps,
        )
    puzzle_grid = endpoints_to_grid(rows, cols, endpoints)
    verified_sols = []
    for sol in sols:
        ok, _ = verify_solution_paths(
            sol, puzzle_grid, rows, cols, fill_all, forbid_self_touch, walls=walls, warps=warps, links=links
        )
        if ok:
            verified_sols.append(sol)
    return {
        "roll": roll,
        "sig": sig,
        "endpoints": endpoints,
        "walls": walls or [],
        "warps": warps or [],
        "links": links or [],
        "gen_nodes": gen_nodes,
        "sols": verified_sols,
        "solve_nodes": solve_nodes,
        "solve_capped": solve_capped,
    }


def format_grid(grid: list[list[int]]) -> str:
    return "\n".join(
        " ".join("." if v == -1 else LABELS[v] for v in row) for row in grid
    )


def endpoints_to_grid(
    rows: int, cols: int, endpoints: dict[int, tuple[Coord, Coord]]
) -> list[list[int]]:
    grid = [[-1] * cols for _ in range(rows)]
    for c, (s, e) in endpoints.items():
        grid[s[0]][s[1]] = c
        grid[e[0]][e[1]] = c
    return grid


def _format_duration(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    if sec < 60:
        return f"{sec}s"
    mins, s = divmod(sec, 60)
    if mins < 60:
        return f"{mins}m{s:02d}s"
    hrs, m = divmod(mins, 60)
    return f"{hrs}h{m:02d}m"


def _format_progress_bar(
    accepted: int,
    target: int,
    elapsed: float,
    total_rolls: int,
    cache_hits: int,
    cache_streak: int,
    part_fail: int,
    rejected: int,
    orbit_dup: int,
    width: int = 20,
) -> str:
    if target > 0:
        frac = min(1.0, accepted / target)
        filled = int(round(frac * width))
        bar = "█" * filled + "░" * (width - filled)
        pct = f"{frac * 100:3.0f}%"
    else:
        bar = "░" * width
        pct = "  -"
    rate = accepted / elapsed if elapsed > 0 else 0.0
    if rate > 0 and target > accepted:
        eta = _format_duration((target - accepted) / rate)
    elif target > 0 and accepted >= target:
        eta = "0s"
    else:
        eta = "?"
    return (
        f"[{bar}] {accepted:>4}/{target} ({pct}) | {rate:5.1f}/s | "
        f"rolls={total_rolls:,} hits={cache_hits:,} streak={cache_streak} "
        f"fail={part_fail} rej={rejected} dup={orbit_dup} | "
        f"{_format_duration(elapsed)} ETA {eta}"
    )


def _parse_generation_config(cfg: dict) -> dict:
    """Normalize and validate generator config options into a flat runtime dict."""
    rows = int(cfg["rows"])
    cols = int(cfg["cols"])
    fill_all = bool(cfg.get("fill_all", True))
    forbid_self_touch = bool(cfg.get("forbid_self_touch", True))
    uniqueness = cfg.get("uniqueness", "any").lower()
    min_path_len = int(cfg.get("min_path_len", 3))
    max_path_len = cfg.get("max_path_len")
    color_min, color_max = parse_color_range(
        cfg.get("num_colors", "auto"), rows, cols, fill_all, min_path_len
    )
    max_solutions = int(cfg.get("max_solutions_to_find", 2))
    if uniqueness == "unique" and max_solutions < 2:
        logger.debug(
            "Clamping max_solutions_to_find from %d to 2 to verify true uniqueness.",
            max_solutions,
        )
        max_solutions = 2
    if uniqueness == "multi" and max_solutions < 2:
        max_solutions = 2

    raw_max_rolls = cfg.get("max_total_rolls")
    raw_max_seconds = cfg.get("max_seconds")
    base_gen_nodes = int(cfg.get("max_gen_nodes", 100000))
    base_solver_nodes = int(cfg.get("max_solver_nodes", 150000))
    scale_budgets = bool(cfg.get("scale_node_budgets", True))
    solver_backend = str(cfg.get("solver", "auto")).lower()
    if solver_backend == "sat" and not sat_available():
        raise RuntimeError(
            "solver='sat' requires python-sat. Install it with: uv sync --extra sat"
        )
    max_gen_nodes, max_solver_nodes = compute_scaled_budgets(
        rows, cols, base_gen_nodes, base_solver_nodes, scale_budgets
    )
    cfg_workers = cfg.get("workers")
    workers = (
        max(1, os.cpu_count() or 1)
        if (cfg_workers is None or int(cfg_workers) <= 0)
        else int(cfg_workers)
    )
    wall_mode = str(cfg.get("wall_mode", "none")).lower()
    wall_count = int(cfg["wall_count"]) if cfg.get("wall_count") is not None else None
    warp_mode = str(cfg.get("warp_mode", "none")).lower()
    warp_count = int(cfg["warp_count"]) if cfg.get("warp_count") is not None else None
    link_mode = str(cfg.get("link_mode", "none")).lower()
    link_count = int(cfg["link_count"]) if cfg.get("link_count") is not None else None
    return {
        "rows": rows,
        "cols": cols,
        "fill_all": fill_all,
        "forbid_self_touch": forbid_self_touch,
        "uniqueness": uniqueness,
        "min_path_len": min_path_len,
        "max_path_len": max_path_len,
        "color_min": color_min,
        "color_max": color_max,
        "color_sampling": str(cfg.get("color_sampling", "cycle")).lower(),
        "num_levels": int(cfg.get("num_levels", 1)),
        "max_solutions": max_solutions,
        "max_attempts": int(cfg.get("max_gen_attempts", 500)),
        "max_total_rolls": 0 if raw_max_rolls is None else int(raw_max_rolls),
        "max_seconds": 0.0 if raw_max_seconds is None else float(raw_max_seconds),
        "max_gen_nodes": max_gen_nodes,
        "max_solver_nodes": max_solver_nodes,
        "flood_prune": bool(cfg.get("flood_prune", True)),
        "solver_backend": solver_backend,
        "max_cache_streak": int(cfg.get("max_cache_streak", 200)),
        "max_seed_rotations": int(cfg.get("max_seed_rotations", 0)),
        "base_seed": cfg.get("seed"),
        "rotate_seed": bool(cfg.get("rotate_seed", True)),
        "workers": workers,
        "use_cache": bool(cfg.get("use_cache", True)),
        "cache_file": cfg.get("cache_file", "cache.db"),
        "wall_mode": wall_mode,
        "wall_count": wall_count,
        "warp_mode": warp_mode,
        "warp_count": warp_count,
        "link_mode": link_mode,
        "link_count": link_count,
        "rkey": color_rules_key(
            rows,
            cols,
            color_min,
            color_max,
            fill_all,
            forbid_self_touch,
            wall_mode,
            wall_count,
            warp_mode,
            warp_count,
            link_mode,
            link_count,
        ),
    }


def generate_levels(cfg: dict, existing_keys: set[str] | None = None) -> list[dict]:
    pc = _parse_generation_config(cfg)
    rows = pc["rows"]
    cols = pc["cols"]
    fill_all = pc["fill_all"]
    forbid_self_touch = pc["forbid_self_touch"]
    uniqueness = pc["uniqueness"]
    min_path_len = pc["min_path_len"]
    max_path_len = pc["max_path_len"]
    color_min = pc["color_min"]
    color_max = pc["color_max"]
    color_sampling = pc["color_sampling"]
    num_levels = pc["num_levels"]
    max_solutions = pc["max_solutions"]
    max_attempts = pc["max_attempts"]
    max_total_rolls = pc["max_total_rolls"]
    max_seconds = pc["max_seconds"]
    max_gen_nodes = pc["max_gen_nodes"]
    max_solver_nodes = pc["max_solver_nodes"]
    flood_prune = pc["flood_prune"]
    solver_backend = pc["solver_backend"]
    max_cache_streak = pc["max_cache_streak"]
    max_seed_rotations = pc["max_seed_rotations"]
    base_seed = pc["base_seed"]
    rotate_seed = pc["rotate_seed"]
    workers = pc["workers"]
    use_cache = pc["use_cache"]
    cache_file = pc["cache_file"]
    wall_mode = pc["wall_mode"]
    wall_count = pc["wall_count"]
    warp_mode = pc["warp_mode"]
    warp_count = pc["warp_count"]
    link_mode = pc["link_mode"]
    link_count = pc["link_count"]
    rkey = pc["rkey"]

    seen_dedupe_keys: set[str] = set(existing_keys or ())
    cached_skip_sigs: set[bytes] = set()
    db_cache: SQLiteCache | None = None
    run_count = 0
    existing_entries = 0
    if use_cache and cache_file:
        db_cache = SQLiteCache(cache_file)
        run_count = db_cache.get_and_bump_run_count(rkey)
        existing_entries = db_cache.count_entries(rkey)
        cached_skip_sigs = db_cache.load_skippable_sigs(rkey, uniqueness, max_solver_nodes)
        logger.debug(
            "Preloaded %d/%d skippable sig(s) into memory for %s",
            len(cached_skip_sigs),
            existing_entries,
            rkey,
        )
        if seen_dedupe_keys:
            added = db_cache.seed_emitted_keys(rkey, seen_dedupe_keys)
            logger.debug("Seeded %d new canonical key(s) into SQLite emitted_keys for %s", added, rkey)

    effective_seed = (int(base_seed) + run_count) if (base_seed is not None and rotate_seed) else base_seed

    master_rng = random.Random(effective_seed)
    results: list[dict] = []
    cache_streak = 0
    seed_rotations = 0
    stop_reason = "target_reached"
    attempt = 0
    total_rolls = 0
    pending_writes = 0
    in_flight_sigs: set = set()
    stats = {
        "partition_fail": 0,
        "partition_capped": 0,
        "cache_hit": 0,
        "cache_retry": 0,
        "inflight_dup": 0,
        "orbit_dup": 0,
        "unsolvable": 0,
        "uniqueness_reject": 0,
        "solver_capped": 0,
    }

    t_start = time.perf_counter()
    logger.debug(
        "Starting parallel generation: workers=%d grid=%dx%d colors=%d..%d fill_all=%s "
        "self_touch=%s uniqueness=%s target=%d max_attempts=%d max_total_rolls=%d "
        "base_seed=%s effective_seed=%s rotate_seed=%s cache_entries=%d existing_keys=%d "
        "max_cache_streak=%d cache_key=%s",
        workers,
        rows,
        cols,
        color_min,
        color_max,
        fill_all,
        forbid_self_touch,
        uniqueness,
        num_levels,
        max_attempts,
        max_total_rolls,
        base_seed,
        effective_seed,
        rotate_seed,
        existing_entries,
        len(seen_dedupe_keys),
        max_cache_streak,
        rkey,
    )

    pool = cf.ProcessPoolExecutor(max_workers=workers, initializer=_worker_init)
    gen_futures: set = set()
    solve_futures: set = set()
    stop_submitting = False

    def pick_colors(roll_num: int) -> int:
        if color_min == color_max:
            return color_min
        if color_sampling == "random":
            return master_rng.randint(color_min, color_max)
        span = color_max - color_min + 1
        return color_min + ((roll_num - 1) % span)

    def submit_gen() -> None:
        nonlocal total_rolls
        total_rolls += 1
        roll_seed = master_rng.getrandbits(64)
        roll_colors = pick_colors(total_rolls)
        fut = pool.submit(
            _roll_partition_worker,
            total_rolls,
            roll_seed,
            rows,
            cols,
            roll_colors,
            fill_all,
            forbid_self_touch,
            min_path_len,
            max_path_len,
            max_gen_nodes,
            wall_mode,
            wall_count,
            warp_mode,
            warp_count,
            link_mode,
            link_count,
        )
        fut._roll_colors = roll_colors  # type: ignore[attr-defined]
        gen_futures.add(fut)

    def maybe_flush() -> None:
        nonlocal pending_writes
        if db_cache is not None and pending_writes >= 100:
            db_cache.flush()
            pending_writes = 0

    def can_submit_more() -> bool:
        nonlocal stop_submitting, stop_reason
        if stop_submitting:
            return False
        if stop_requested:
            stop_submitting = True
            stop_reason = "signal"
            return False
        if len(results) >= num_levels:
            stop_submitting = True
            stop_reason = "target_reached"
            return False
        if attempt >= max_attempts:
            stop_submitting = True
            stop_reason = "max_attempts"
            return False
        if max_total_rolls > 0 and total_rolls >= max_total_rolls:
            stop_submitting = True
            stop_reason = "max_total_rolls"
            return False
        if max_seconds > 0 and (time.perf_counter() - t_start) >= max_seconds:
            stop_submitting = True
            stop_reason = "max_seconds"
            return False
        return True

    show_live_progress = not logger.isEnabledFor(logging.DEBUG)
    is_tty = sys.stderr.isatty()
    last_progress_at = 0.0
    progress_drawn = False

    def maybe_render_progress(force: bool = False) -> None:
        nonlocal last_progress_at, progress_drawn
        if not show_live_progress:
            return
        now = time.perf_counter()
        interval = 0.1 if is_tty else 5.0
        if not force and (now - last_progress_at) < interval:
            return
        last_progress_at = now
        line = _format_progress_bar(
            accepted=len(results),
            target=num_levels,
            elapsed=now - t_start,
            total_rolls=total_rolls,
            cache_hits=stats["cache_hit"],
            cache_streak=cache_streak,
            part_fail=stats["partition_fail"],
            rejected=stats["unsolvable"] + stats["uniqueness_reject"],
            orbit_dup=stats["orbit_dup"],
        )
        if is_tty:
            sys.stderr.write(f"\r{line}\x1b[K")
            sys.stderr.flush()
            progress_drawn = True
        else:
            logger.info("%s", line)

    try:
        while len(gen_futures) + len(solve_futures) < workers and can_submit_more():
            submit_gen()
        maybe_render_progress(force=True)

        while gen_futures or solve_futures:
            done, _ = cf.wait(gen_futures | solve_futures, return_when=cf.FIRST_COMPLETED)
            for fut in done:
                if fut in solve_futures:
                    solve_futures.remove(fut)
                    res = fut.result()
                    sig: bytes = res["sig"]
                    in_flight_sigs.discard(sig)
                    sols = res["sols"]
                    solve_nodes = res["solve_nodes"]
                    solve_capped = res["solve_capped"]
                    if solve_capped:
                        stats["solver_capped"] += 1

                    if not sols:
                        status = "unsolvable"
                    elif uniqueness == "unique" and len(sols) != 1:
                        status = "rejected_not_unique"
                    elif uniqueness == "multi" and len(sols) < 2:
                        status = "rejected_not_multi"
                    else:
                        status = "accepted"

                    puzzle_grid = endpoints_to_grid(rows, cols, res["endpoints"])
                    res_walls = res.get("walls") or []
                    res_warps = res.get("warps") or []
                    res_links = res.get("links") or []
                    walls_json = walls_to_json(res_walls, cols) if res_walls else []
                    warps_json = walls_to_json(res_warps, cols) if res_warps else []
                    links_json = walls_to_json(res_links, cols) if res_links else []
                    dedupe_key = (
                        f"f{int(fill_all)}n{int(forbid_self_touch)}:"
                        f"{canonical_board_key(puzzle_grid, rows, cols, walls=res_walls, warps=res_warps, links=res_links)}:"
                        f"{canonical_board_key(sols[0], rows, cols, walls=res_walls, warps=res_warps, links=res_links)}"
                        if sols
                        else ""
                    )
                    is_dup = bool(
                        dedupe_key
                        and (
                            dedupe_key in seen_dedupe_keys
                            or (db_cache is not None and db_cache.has_emitted_key(rkey, dedupe_key))
                        )
                    )
                    if is_dup:
                        stats["orbit_dup"] += 1

                    accepted_now = (
                        status == "accepted"
                        and not is_dup
                        and len(results) < num_levels
                    )

                    if db_cache is not None:
                        db_cache.upsert_entry(
                            rkey=rkey,
                            sig=sig,
                            status=status,
                            solutions_found=len(sols),
                            capped=solve_capped,
                            max_solver_nodes=max_solver_nodes,
                            emitted=accepted_now,
                        )
                        cached_skip_sigs.add(sig)
                        pending_writes += 1
                        maybe_flush()

                    if status == "unsolvable":
                        stats["unsolvable"] += 1
                        logger.debug(
                            "roll=%d: solver found 0 solutions (cached, nodes=%d, capped=%s)",
                            res["roll"],
                            solve_nodes,
                            solve_capped,
                        )
                        continue
                    if status == "rejected_not_unique":
                        stats["uniqueness_reject"] += 1
                        logger.debug(
                            "roll=%d: rejected for uniqueness='unique' (cached, found=%d, capped=%s)",
                            res["roll"],
                            len(sols),
                            solve_capped,
                        )
                        continue
                    if status == "rejected_not_multi":
                        stats["uniqueness_reject"] += 1
                        logger.debug(
                            "roll=%d: rejected for uniqueness='multi' (cached, found=%d, capped=%s)",
                            res["roll"],
                            len(sols),
                            solve_capped,
                        )
                        continue
                    if is_dup:
                        logger.debug(
                            "roll=%d: skipped as D4+color-orbit duplicate (cached, nodes=%d)",
                            res["roll"],
                            solve_nodes,
                        )
                        continue
                    if not accepted_now:
                        continue

                    seen_dedupe_keys.add(dedupe_key)
                    if db_cache is not None and dedupe_key:
                        db_cache.add_emitted_key(rkey, dedupe_key)
                        pending_writes += 1
                        maybe_flush()
                    lvl_entry = {
                        "level": len(results) + 1,
                        "rows": rows,
                        "cols": cols,
                        "num_colors": getattr(fut, "_roll_colors", color_min),
                        "fill_all": fill_all,
                        "forbid_self_touch": forbid_self_touch,
                        "solutions_found": len(sols),
                        "puzzle": puzzle_grid,
                        "endpoints": {
                            LABELS[c]: [list(s), list(e)]
                            for c, (s, e) in res["endpoints"].items()
                        },
                        "solutions": sols,
                        "attempt": getattr(fut, "_attempt", attempt),
                        "roll": res["roll"],
                        "seed": effective_seed,
                        "sig": sig.hex(),
                    }
                    if walls_json:
                        lvl_entry["walls"] = walls_json
                    if warps_json:
                        lvl_entry["warps"] = warps_json
                    if links_json:
                        lvl_entry["links"] = links_json
                    lvl_entry["metrics"] = compute_level_metrics(lvl_entry)
                    results.append(lvl_entry)
                    logger.debug(
                        "roll=%d: ACCEPTED level %d (solutions=%d, gen_nodes=%d, solve_nodes=%d)",
                        res["roll"],
                        len(results),
                        len(sols),
                        res["gen_nodes"],
                        solve_nodes,
                    )
                    if len(results) >= num_levels:
                        stop_submitting = True
                else:
                    gen_futures.remove(fut)
                    res = fut.result()
                    if res["gen_capped"]:
                        stats["partition_capped"] += 1
                    if not res["ok"]:
                        attempt += 1
                        stats["partition_fail"] += 1
                        logger.debug(
                            "attempt=%d (roll=%d): partition failed (nodes=%d, capped=%s)",
                            attempt,
                            res["roll"],
                            res["gen_nodes"],
                            res["gen_capped"],
                        )
                        if attempt >= max_attempts:
                            stop_submitting = True
                        continue

                    sig = res["sig"]
                    if sig in in_flight_sigs:
                        stats["inflight_dup"] += 1
                        logger.debug("roll=%d: duplicate already in-flight, skipping", res["roll"])
                        continue

                    if db_cache is not None:
                        skip = False
                        reason = ""
                        if sig in cached_skip_sigs:
                            skip = True
                            reason = "mem_cache"
                        else:
                            entry = db_cache.get_entry(rkey, sig)
                            if entry is not None:
                                skip, reason = should_skip_cached(entry, uniqueness, max_solver_nodes)
                                if skip:
                                    cached_skip_sigs.add(sig)
                                else:
                                    stats["cache_retry"] += 1
                                    logger.debug("roll=%d: cache retry (%s)", res["roll"], reason)
                        if skip:
                            stats["cache_hit"] += 1
                            cache_streak += 1
                            logger.debug(
                                "roll=%d: cache hit (%s, streak=%d), not counted as attempt",
                                res["roll"],
                                reason,
                                cache_streak,
                            )
                            if max_cache_streak > 0 and cache_streak >= max_cache_streak:
                                if (
                                    effective_seed is not None
                                    and rotate_seed
                                    and seed_rotations < max_seed_rotations
                                ):
                                    effective_seed = int(effective_seed) + 1
                                    seed_rotations += 1
                                    master_rng = random.Random(effective_seed)
                                    cache_streak = 0
                                    logger.info(
                                        "Hit %d consecutive cached layouts; rotating seed -> %d (%d/%d).",
                                        max_cache_streak,
                                        effective_seed,
                                        seed_rotations,
                                        max_seed_rotations,
                                    )
                                else:
                                    logger.info(
                                        "Hit %d consecutive cached layouts on seed=%s; stopping early "
                                        "(run again to rotate seed, or bump 'seed').",
                                        cache_streak,
                                        effective_seed,
                                    )
                                    stop_reason = "cache_streak"
                                    stop_submitting = True
                            continue

                    if stop_submitting or stop_requested or len(results) >= num_levels:
                        continue
                    if attempt >= max_attempts:
                        stop_submitting = True
                        continue

                    attempt += 1
                    cache_streak = 0
                    in_flight_sigs.add(sig)
                    roll_colors = getattr(fut, "_roll_colors", color_min)
                    sfut = pool.submit(
                        _solve_worker,
                        res["roll"],
                        sig,
                        res["endpoints"],
                        res["gen_nodes"],
                        rows,
                        cols,
                        fill_all,
                        forbid_self_touch,
                        max_solutions,
                        max_solver_nodes,
                        flood_prune,
                        solver_backend,
                        res.get("walls") or [],
                        res.get("warps") or [],
                        res.get("links") or [],
                    )
                    sfut._roll_colors = roll_colors  # type: ignore[attr-defined]
                    sfut._attempt = attempt  # type: ignore[attr-defined]
                    solve_futures.add(sfut)

            if stop_requested:
                stop_reason = "signal"
                stop_submitting = True
            elif len(results) >= num_levels:
                stop_reason = "target_reached"
                stop_submitting = True
            elif attempt >= max_attempts:
                stop_reason = "max_attempts"
                stop_submitting = True

            while len(gen_futures) + len(solve_futures) < workers and can_submit_more():
                submit_gen()
            maybe_render_progress()
    finally:
        if progress_drawn:
            maybe_render_progress(force=True)
            sys.stderr.write("\n")
            sys.stderr.flush()
        pool.shutdown(wait=True, cancel_futures=True)
        if db_cache is not None:
            try:
                db_cache.close()
                logger.debug(
                    "Flushed & closed SQLite cache (run_count=%d for %s) at %s",
                    run_count + 1,
                    rkey,
                    db_cache.path.resolve(),
                )
            except sqlite3.Error as exc:
                logger.warning("Failed to close SQLite cache %s: %s", db_cache.path, exc)

    elapsed = time.perf_counter() - t_start
    if len(results) >= num_levels:
        stop_reason = "target_reached"
    logger.info(
        "Finished in %.2fs (reason=%s, stopped=%s): accepted=%d/%d attempts=%d rolls=%d seed_rotations=%d stats=%s",
        elapsed,
        stop_reason,
        stop_requested,
        len(results),
        num_levels,
        attempt,
        total_rolls,
        seed_rotations,
        stats,
    )
    return results


_UNSET = object()


def _parse_optional_int(raw: str) -> int | None:
    val = raw.strip().lower()
    if val in ("none", "null", ""):
        return None
    try:
        return int(val)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected an integer or 'none', got {raw!r}") from exc


def _parse_optional_float(raw: str) -> float | None:
    val = raw.strip().lower()
    if val in ("none", "null", ""):
        return None
    try:
        return float(val)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected a number or 'none', got {raw!r}") from exc


def _parse_optional_workers(raw: str) -> int | None:
    val = raw.strip().lower()
    if val in ("auto", "none", "null", ""):
        return None
    try:
        return int(val)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected a positive integer or 'auto'/'none', got {raw!r}") from exc


def _parse_optional_str(raw: str) -> str | None:
    val = raw.strip()
    if val.lower() in ("none", "null", ""):
        return None
    return val


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Configurable parallel Flow Free level generator. Any CLI option overrides the loaded JSON config."
    )
    parser.add_argument("--config", default="config.json", help="Path to JSON config file.")
    parser.add_argument(
        "--check",
        metavar="LEVELS_JSON",
        default=None,
        help="Audit an existing levels file (.json/.jsonl/.gz) and exit.",
    )
    parser.add_argument(
        "--reseed-cache",
        action="store_true",
        help="Re-hash matching existing levels into SQLite emitted_keys even if already populated.",
    )

    board_group = parser.add_argument_group("Board & Rules")
    board_group.add_argument("--rows", type=int, default=_UNSET, help="Override grid row count (rows).")
    board_group.add_argument("--cols", type=int, default=_UNSET, help="Override grid column count (cols).")
    board_group.add_argument(
        "--num-colors",
        "--colors",
        dest="num_colors",
        type=str,
        default=_UNSET,
        help="Override color count/range: 'auto', 'N', or 'MIN-MAX' (num_colors).",
    )
    board_group.add_argument(
        "--color-sampling",
        choices=("cycle", "random"),
        type=str.lower,
        default=_UNSET,
        help="Override color sampling strategy across rolls (color_sampling).",
    )
    board_group.add_argument(
        "--fill-all",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Require every grid cell to be filled (fill_all).",
    )
    board_group.add_argument(
        "--forbid-self-touch",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Disallow paths from touching themselves orthogonally (forbid_self_touch).",
    )
    board_group.add_argument(
        "--uniqueness",
        choices=("any", "unique", "multi"),
        type=str.lower,
        default=_UNSET,
        help="Override solution uniqueness requirement (uniqueness).",
    )
    board_group.add_argument(
        "--min-path-len",
        type=int,
        default=_UNSET,
        help="Override minimum path length in cells (min_path_len).",
    )
    board_group.add_argument(
        "--max-path-len",
        type=_parse_optional_int,
        default=_UNSET,
        metavar="N|none",
        help="Override maximum path length in cells, or 'none' for unlimited (max_path_len).",
    )
    board_group.add_argument(
        "--wall-mode",
        choices=("none", "random", "courtyard"),
        type=str.lower,
        default=_UNSET,
        help="Override wall generation mode: 'none', 'random', or 'courtyard' (wall_mode).",
    )
    board_group.add_argument(
        "--wall-count",
        type=_parse_optional_int,
        default=_UNSET,
        metavar="N|none",
        help="Override target wall count for random/courtyard modes (wall_count).",
    )
    board_group.add_argument(
        "--warp-mode",
        choices=("none", "horizontal", "vertical", "torus", "edges"),
        type=str.lower,
        default=_UNSET,
        help="Override border warp mode: 'none', 'horizontal', 'vertical', 'torus', or 'edges' (warp_mode).",
    )
    board_group.add_argument(
        "--warp-count",
        type=_parse_optional_int,
        default=_UNSET,
        metavar="N|none",
        help="Override target warp portal count for 'edges' mode (warp_count).",
    )
    board_group.add_argument(
        "--link-mode",
        choices=("none", "pairs", "chain", "loop"),
        type=str.lower,
        default=_UNSET,
        help="Override linked color-handoff mode: 'none', 'pairs', 'chain', or 'loop' (link_mode).",
    )
    board_group.add_argument(
        "--link-count",
        type=_parse_optional_int,
        default=_UNSET,
        metavar="N|none",
        help="Override target link junction count for 'pairs'/'chain' modes (link_count).",
    )

    search_group = parser.add_argument_group("Search & Budgets")
    search_group.add_argument(
        "--num-levels",
        type=int,
        default=_UNSET,
        help="Override target number of levels to generate (num_levels).",
    )
    search_group.add_argument(
        "--max-solutions-to-find",
        "--max-solutions",
        dest="max_solutions_to_find",
        type=int,
        default=_UNSET,
        help="Override maximum solutions searched per candidate (max_solutions_to_find).",
    )
    search_group.add_argument(
        "--max-gen-attempts",
        type=int,
        default=_UNSET,
        help="Override maximum valid-partition solver attempts (max_gen_attempts).",
    )
    search_group.add_argument(
        "--max-total-rolls",
        type=_parse_optional_int,
        default=_UNSET,
        metavar="N|none",
        help="Override maximum total roll submissions; 0 or 'none' disables (max_total_rolls).",
    )
    search_group.add_argument(
        "--max-seconds",
        type=_parse_optional_float,
        default=_UNSET,
        metavar="S|none",
        help="Override wall-clock time limit in seconds; 0 or 'none' disables (max_seconds).",
    )
    search_group.add_argument(
        "--max-gen-nodes",
        type=int,
        default=_UNSET,
        help="Override base partition generator node cap (max_gen_nodes).",
    )
    search_group.add_argument(
        "--max-solver-nodes",
        type=int,
        default=_UNSET,
        help="Override base solver node cap (max_solver_nodes).",
    )
    search_group.add_argument(
        "--scale-node-budgets",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Scale node budgets with board area (scale_node_budgets).",
    )
    search_group.add_argument(
        "--flood-prune",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable flood-fill dead-region pruning in the solver (flood_prune).",
    )
    search_group.add_argument(
        "--solver",
        choices=("auto", "dfs", "sat"),
        type=str.lower,
        default=_UNSET,
        help="Override solver backend: 'auto', 'dfs', or 'sat' (requires python-sat) (solver).",
    )

    cache_group = parser.add_argument_group("Cache & Output")
    cache_group.add_argument(
        "--use-cache",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable or disable SQLite deduplication cache (use_cache).",
    )
    cache_group.add_argument(
        "--cache-file",
        type=_parse_optional_str,
        default=_UNSET,
        metavar="PATH|none",
        help="Override SQLite cache file path, or 'none' to disable path (cache_file).",
    )
    cache_group.add_argument(
        "--max-cache-streak",
        type=int,
        default=_UNSET,
        help="Override consecutive cache-hit stop threshold; 0 disables (max_cache_streak).",
    )
    cache_group.add_argument(
        "--output-file",
        "--output",
        "--levels",
        dest="output_file",
        type=_parse_optional_str,
        default=_UNSET,
        metavar="PATH|none",
        help="Override output file path, or 'none' to skip writing (output_file).",
    )

    exec_group = parser.add_argument_group("Execution & Logging")
    exec_group.add_argument(
        "--workers",
        type=_parse_optional_workers,
        default=_UNSET,
        metavar="N|auto",
        help="Override worker process count, or 'auto'/'none' for CPU count (workers).",
    )
    exec_group.add_argument(
        "--seed",
        type=_parse_optional_int,
        default=_UNSET,
        metavar="N|none",
        help="Override RNG base seed, or 'none' for nondeterministic (seed).",
    )
    exec_group.add_argument(
        "--rotate-seed",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Increment base seed by cache run_count each run (rotate_seed).",
    )
    exec_group.add_argument(
        "--max-seed-rotations",
        type=int,
        default=_UNSET,
        help="Rotate fixed seed in-run on cache streak up to N times before stopping (max_seed_rotations).",
    )
    exec_group.add_argument(
        "--debug",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable or disable debug logging (debug).",
    )

    return parser


def apply_cli_overrides(cfg: dict, args: argparse.Namespace) -> dict:
    """Merge explicitly provided CLI flags into cfg and validate values."""
    merged = dict(cfg)
    cli_keys = (
        "rows",
        "cols",
        "num_colors",
        "color_sampling",
        "fill_all",
        "forbid_self_touch",
        "uniqueness",
        "min_path_len",
        "max_path_len",
        "wall_mode",
        "wall_count",
        "warp_mode",
        "warp_count",
        "link_mode",
        "link_count",
        "num_levels",
        "max_solutions_to_find",
        "max_gen_attempts",
        "max_total_rolls",
        "max_seconds",
        "max_gen_nodes",
        "max_solver_nodes",
        "scale_node_budgets",
        "flood_prune",
        "solver",
        "use_cache",
        "cache_file",
        "max_cache_streak",
        "output_file",
        "workers",
        "seed",
        "rotate_seed",
        "max_seed_rotations",
        "debug",
    )
    for key in cli_keys:
        val = getattr(args, key)
        if val is not _UNSET and val is not None:
            merged[key] = val
        elif key in ("max_path_len", "wall_count", "warp_count", "link_count", "max_total_rolls", "max_seconds", "workers", "seed", "cache_file", "output_file") and val is None:
            merged[key] = None

    rows = int(merged["rows"])
    cols = int(merged["cols"])
    if rows < 1:
        raise ValueError("rows must be >= 1")
    if cols < 1:
        raise ValueError("cols must be >= 1")

    fill_all = bool(merged.get("fill_all", True))
    min_path_len = int(merged.get("min_path_len", 3))
    if min_path_len < 2:
        raise ValueError("min_path_len must be >= 2")

    max_path_len = merged.get("max_path_len")
    if max_path_len is not None:
        max_path_len = int(max_path_len)
        if max_path_len < 1:
            raise ValueError("max_path_len must be >= 1 or null")
        if max_path_len < min_path_len:
            raise ValueError(f"max_path_len ({max_path_len}) must be >= min_path_len ({min_path_len})")
        merged["max_path_len"] = max_path_len

    parse_color_range(merged.get("num_colors", "auto"), rows, cols, fill_all, min_path_len)

    if int(merged.get("num_levels", 1)) < 0:
        raise ValueError("num_levels must be >= 0")
    if int(merged.get("max_solutions_to_find", 2)) < 1:
        raise ValueError("max_solutions_to_find must be >= 1")
    if int(merged.get("max_gen_attempts", 500)) < 0:
        raise ValueError("max_gen_attempts must be >= 0")
    if merged.get("max_total_rolls") is not None and int(merged["max_total_rolls"]) < 0:
        raise ValueError("max_total_rolls must be >= 0 or null")
    if merged.get("max_seconds") is not None and float(merged["max_seconds"]) < 0:
        raise ValueError("max_seconds must be >= 0 or null")
    if int(merged.get("max_gen_nodes", 100000)) < 1:
        raise ValueError("max_gen_nodes must be >= 1")
    if int(merged.get("max_solver_nodes", 150000)) < 1:
        raise ValueError("max_solver_nodes must be >= 1")
    if int(merged.get("max_cache_streak", 200)) < 0:
        raise ValueError("max_cache_streak must be >= 0")
    if int(merged.get("max_seed_rotations", 0)) < 0:
        raise ValueError("max_seed_rotations must be >= 0")

    if str(merged.get("wall_mode", "none")).lower() not in ("none", "random", "courtyard"):
        raise ValueError("wall_mode must be one of: none, random, courtyard")
    if merged.get("wall_count") is not None and int(merged["wall_count"]) < 0:
        raise ValueError("wall_count must be >= 0 or null")
    if str(merged.get("warp_mode", "none")).lower() not in ("none", "horizontal", "vertical", "torus", "edges"):
        raise ValueError("warp_mode must be one of: none, horizontal, vertical, torus, edges")
    if merged.get("warp_count") is not None and int(merged["warp_count"]) < 0:
        raise ValueError("warp_count must be >= 0 or null")
    if str(merged.get("link_mode", "none")).lower() not in ("none", "pairs", "chain", "loop"):
        raise ValueError("link_mode must be one of: none, pairs, chain, loop")
    if merged.get("link_count") is not None and int(merged["link_count"]) < 0:
        raise ValueError("link_count must be >= 0 or null")

    if str(merged.get("solver", "auto")).lower() not in ("auto", "dfs", "sat"):
        raise ValueError("solver must be one of: auto, dfs, sat")

    workers = merged.get("workers")
    if workers is not None and int(workers) < 1:
        raise ValueError("workers must be >= 1 or auto/null")

    return merged


def main() -> None:
    install_signal_handlers()

    parser = build_parser()
    args = parser.parse_args()

    setup_logging(bool(args.debug))
    if args.check:
        sys.exit(check_levels_file(args.check))

    try:
        cfg = apply_cli_overrides(load_config(args.config), args)
    except (FileNotFoundError, ValueError) as exc:
        logger.error("%s", exc)
        sys.exit(1)

    setup_logging(bool(cfg.get("debug", False)))
    logger.debug("Loaded config from %s", Path(args.config).resolve())

    existing: list[dict] = []
    existing_keys: set[str] = set()
    out_path = cfg.get("output_file")
    if out_path:
        out_p = Path(out_path)
        if out_p.is_file():
            try:
                loaded = load_levels_file(out_p)
                if isinstance(loaded, list):
                    existing = loaded
                    rows = int(cfg["rows"])
                    cols = int(cfg["cols"])
                    fill_all = bool(cfg.get("fill_all", True))
                    nst = bool(cfg.get("forbid_self_touch", True))
                    min_pl = int(cfg.get("min_path_len", 3))
                    wall_mode = str(cfg.get("wall_mode", "none")).lower()
                    raw_wc = cfg.get("wall_count")
                    wall_count = int(raw_wc) if raw_wc is not None else None
                    warp_mode = str(cfg.get("warp_mode", "none")).lower()
                    raw_wrc = cfg.get("warp_count")
                    warp_count = int(raw_wrc) if raw_wrc is not None else None
                    link_mode = str(cfg.get("link_mode", "none")).lower()
                    raw_lkc = cfg.get("link_count")
                    link_count = int(raw_lkc) if raw_lkc is not None else None
                    cmin, cmax = parse_color_range(
                        cfg.get("num_colors", "auto"), rows, cols, fill_all, min_pl
                    )
                    need_seed = args.reseed_cache
                    if not need_seed and cfg.get("use_cache", True) and cfg.get("cache_file", "cache.db"):
                        rkey = color_rules_key(
                            rows, cols, cmin, cmax, fill_all, nst, wall_mode, wall_count, warp_mode, warp_count, link_mode, link_count
                        )
                        tmp_cache = SQLiteCache(cfg.get("cache_file", "cache.db"))
                        try:
                            need_seed = tmp_cache.count_emitted_keys(rkey) == 0
                        finally:
                            tmp_cache.close()
                    elif not cfg.get("use_cache", True):
                        need_seed = True

                    if need_seed:
                        skipped_other_rules = 0
                        for item in existing:
                            if not (isinstance(item, dict) and "puzzle" in item):
                                continue
                            it_rows = int(item.get("rows", -1))
                            it_cols = int(item.get("cols", -1))
                            it_fill = bool(item.get("fill_all", True))
                            it_nst = bool(item.get("forbid_self_touch", True))
                            if (it_rows, it_cols, it_fill, it_nst) != (rows, cols, fill_all, nst):
                                skipped_other_rules += 1
                                continue
                            raw_nc = item.get("num_colors")
                            it_nc = int(raw_nc) if raw_nc is not None else len(
                                {v for row in item["puzzle"] for v in row if v >= 0}
                            )
                            if not (cmin <= it_nc <= cmax):
                                skipped_other_rules += 1
                                continue
                            existing_keys.add(level_dedupe_key(item))
                        logger.debug(
                            "Hashed %d matching existing level(s) for emitted_keys seed (skipped %d from other rules/sizes).",
                            len(existing_keys),
                            skipped_other_rules,
                        )
                    else:
                        logger.debug("Skipped re-hashing %d existing level(s) (SQLite emitted_keys already populated).", len(existing))
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("Could not read existing %s (%s); backing up.", out_p.resolve(), exc)
                out_p.replace(out_p.with_name(f"{out_p.name}.bak"))

    try:
        levels = generate_levels(cfg, existing_keys=existing_keys)
    except RuntimeError as exc:
        logger.error("%s", exc)
        sys.exit(1)
    print(
        f"Generated {len(levels)}/{cfg.get('num_levels', 1)} level(s) "
        f"({cfg['rows']}x{cfg['cols']}, colors={cfg.get('num_colors', 'auto')}, "
        f"uniqueness={cfg.get('uniqueness', 'any')})\n"
    )

    if out_path and (levels or not stop_requested):
        out_p = Path(out_path)
        combined = existing + levels
        for idx, item in enumerate(combined, 1):
            if isinstance(item, dict):
                item["level"] = idx
        save_levels_file(out_p, combined)
        logger.info("Saved %d total level(s) to %s", len(combined), out_p.resolve())


if __name__ == "__main__":
    main()
