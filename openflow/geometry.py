"""Grid geometry, walls, warps, links, D4 signatures, and solution verification."""

from __future__ import annotations

import hashlib
import json
import random
import struct
from functools import lru_cache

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
        elif not isinstance(a, (list, tuple)) and not isinstance(b, (list, tuple)):
            u = int(a)
            v = int(b)
        else:
            continue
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
    blocked: set[int] | frozenset[int] | None = None,
) -> tuple[tuple[int, ...], ...]:
    """Precompute flat 1D neighbor table, omitting walls/blocked cells and adding warp portals."""
    wall_set = walls or frozenset()
    warp_set = warps or frozenset()
    blocked_set = blocked or frozenset()
    adj: list[list[int]] = []
    for r in range(rows):
        for c in range(cols):
            u = r * cols + c
            if u in blocked_set:
                adj.append([])
                continue
            ns: list[int] = []
            for dr, dc in DIRS:
                nr, nc = r + dr, c + dc
                if 0 <= nr < rows and 0 <= nc < cols:
                    v = nr * cols + nc
                    if v in blocked_set:
                        continue
                    edge = (u, v) if u < v else (v, u)
                    if edge not in wall_set:
                        ns.append(v)
            adj.append(ns)
    for u, v in warp_set:
        if u < v and 0 <= u < len(adj) and 0 <= v < len(adj):
            if u in blocked_set or v in blocked_set:
                continue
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
        elif not isinstance(a, (list, tuple)) and not isinstance(b, (list, tuple)):
            u = int(a)
            v = int(b)
        else:
            continue
        r1, c1 = divmod(u, cols)
        r2, c2 = divmod(v, cols)
        if not (0 <= r1 < rows and 0 <= c1 < cols and 0 <= r2 < rows and 0 <= c2 < cols):
            continue
        if u == v or abs(r1 - r2) + abs(c1 - c2) == 1:
            continue
        out.add((u, v) if u < v else (v, u))
    return sorted(out)


def progressive_warp_count(
    level_index: int,
    rows: int,
    cols: int,
    *,
    step_levels: int = 30,
) -> int:
    """Return target warp count for 0-based `level_index` (1 for 0..29, 2 for 30..59, ...)."""
    h_cap = rows if cols >= 3 else 0
    v_cap = cols if rows >= 3 else 0
    total_cap = h_cap + v_cap
    if total_cap <= 0:
        return 0
    # Leave at least 2 enclosed perimeter segments on normal grids so high tiers don't collapse to full torus
    reasonable_cap = max(1, min(total_cap, max(1, rows + cols - 2)))
    tier = 1 + max(0, int(level_index)) // max(1, int(step_levels))
    return min(reasonable_cap, tier)


def _pick_varied_axis_warps(
    pool: list[WallEdge],
    k: int,
    rng: random.Random,
) -> list[WallEdge]:
    """Sample `k` boundary warps along one axis with varied spacing and edge/interior positions."""
    if k <= 0 or not pool:
        return []
    if k >= len(pool):
        return list(pool)
    if k == 1:
        return [rng.choice(pool)]
    n = len(pool)
    # 60% of the time prefer wider positional spread (avoiding clumped adjacent portals); 40% uniform
    if n >= 2 * k - 1 and rng.random() < 0.6:
        best_idxs: list[int] | None = None
        best_score = (-1, -1)
        for _ in range(6):
            cand = sorted(rng.sample(range(n), k))
            min_gap = min(cand[i + 1] - cand[i] for i in range(k - 1))
            span = cand[-1] - cand[0]
            score = (min_gap, span)
            if score > best_score:
                best_score = score
                best_idxs = cand
        if best_idxs is not None:
            return [pool[i] for i in best_idxs]
    return rng.sample(pool, k)


def _sample_varied_warps(
    h_warps: list[WallEdge],
    v_warps: list[WallEdge],
    target: int,
    rng: random.Random,
) -> list[WallEdge]:
    """Sample `target` warps across horizontal and vertical boundaries with varied directions & positions."""
    total_pool = len(h_warps) + len(v_warps)
    if total_pool <= 0 or target <= 0:
        return []
    k = min(target, total_pool)
    if not v_warps:
        nh, nv = k, 0
    elif not h_warps:
        nh, nv = 0, k
    elif k == 1:
        # Equal 50/50 horizontal vs vertical chance regardless of rectangular aspect ratio
        nh, nv = (1, 0) if rng.random() < 0.5 else (0, 1)
    else:
        roll = rng.random()
        if roll < 0.22 and len(h_warps) >= k:
            nh, nv = k, 0
        elif roll < 0.44 and len(v_warps) >= k:
            nh, nv = 0, k
        else:
            min_nh = max(1, k - len(v_warps))
            max_nh = min(k - 1, len(h_warps))
            if min_nh <= max_nh:
                nh = rng.randint(min_nh, max_nh)
                nv = k - nh
            elif len(h_warps) >= k:
                nh, nv = k, 0
            else:
                nh, nv = 0, k
    chosen = _pick_varied_axis_warps(h_warps, nh, rng) + _pick_varied_axis_warps(v_warps, nv, rng)
    return sorted(chosen)


def generate_warps(
    rows: int,
    cols: int,
    mode: str,
    warp_count: int | None,
    rng: random.Random,
) -> list[WallEdge]:
    """Generate border warp portal pairs for 'horizontal', 'vertical', 'torus', 'mobius', 'klein', 'edges', or 'progressive'."""
    m = mode.lower()
    if m == "none" or (rows < 3 and cols < 3):
        return []
    h_warps: list[WallEdge] = (
        [(r * cols, r * cols + (cols - 1)) for r in range(rows)] if cols >= 3 else []
    )
    h_mobius: list[WallEdge] = (
        [
            tuple(sorted((r * cols, (rows - 1 - r) * cols + (cols - 1))))  # type: ignore[misc]
            for r in range(rows)
        ]
        if cols >= 3
        else []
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
    if m == "mobius":
        return sorted(set(h_mobius))
    if m == "klein":
        return sorted(set(h_mobius + v_warps))
    if m in ("edges", "progressive"):
        default_cnt = 1 if m == "progressive" else max(2, (rows + cols) // 4)
        target = warp_count if (warp_count is not None and warp_count > 0) else default_cnt
        return _sample_varied_warps(h_warps, v_warps, target, rng)
    return []


SHAPE_PRESETS = ("none", "donut", "cross", "diamond", "corners", "lshape")


def normalize_blocked(blocked: object, rows: int, cols: int) -> list[int]:
    """Normalize blocked/void shape cells from [[r,c],...] or flat indices into sorted unique ints."""
    if not blocked:
        return []
    total = rows * cols
    out: set[int] = set()
    for item in blocked:  # type: ignore[union-attr]
        if isinstance(item, int):
            if 0 <= item < total:
                out.add(item)
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            r, c = int(item[0]), int(item[1])
            if 0 <= r < rows and 0 <= c < cols:
                out.add(r * cols + c)
    return sorted(out)


def blocked_to_json(blocked: object, rows: int, cols: int) -> list[list[int]]:
    """Convert blocked cells to sorted [[r, c], ...] JSON coordinates."""
    return [[u // cols, u % cols] for u in normalize_blocked(blocked, rows, cols)]


def generate_shape_mask(rows: int, cols: int, shape: str) -> list[int]:
    """Return sorted flat indices of void/blocked cells for a named shape preset."""
    s = shape.lower()
    if s == "none":
        return []
    out: set[int] = set()
    if s == "corners":
        if rows >= 4 and cols >= 4:
            out.update({0, cols - 1, (rows - 1) * cols, rows * cols - 1})
    elif s == "donut":
        if rows >= 5 and cols >= 5:
            hr = max(1, rows // 3)
            hc = max(1, cols // 3)
            r0 = (rows - hr) // 2
            c0 = (cols - hc) // 2
            for r in range(r0, r0 + hr):
                for c in range(c0, c0 + hc):
                    out.add(r * cols + c)
    elif s == "cross":
        if rows >= 5 and cols >= 5:
            cr = min(max(1, rows // 3), (rows - 2) // 2)
            cc = min(max(1, cols // 3), (cols - 2) // 2)
            for r in range(rows):
                for c in range(cols):
                    if (r < cr or r >= rows - cr) and (c < cc or c >= cols - cc):
                        out.add(r * cols + c)
    elif s == "diamond":
        if rows >= 5 and cols >= 5:
            mr = (rows - 1) / 2.0
            mc = (cols - 1) / 2.0
            rad = (rows + cols) / 4.0 + 0.5
            for r in range(rows):
                for c in range(cols):
                    if abs(r - mr) + abs(c - mc) > rad:
                        out.add(r * cols + c)
    elif s == "lshape":
        if rows >= 4 and cols >= 4:
            cut_r = max(1, rows // 2 - 1)
            cut_c = max(1, cols // 2)
            for r in range(cut_r):
                for c in range(cut_c, cols):
                    out.add(r * cols + c)
    return sorted(out)


def generate_amoeba_mask(
    rows: int,
    cols: int,
    target_active_ratio: float = 0.72,
    rng: object | None = None,
) -> list[int]:
    """Generate an organic connected Inkblot/Amoeba void-cell mask via flood growth."""
    import random as _random

    rgen = rng if rng is not None else _random.Random()
    total = rows * cols
    target = max(9, min(total - 1, round(total * target_active_ratio)))
    start = (rows // 2) * cols + (cols // 2)
    active: set[int] = {start}
    frontier: list[int] = []

    def push_nbrs(u: int) -> None:
        r, c = divmod(u, cols)
        for nr, nc in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)):
            if 0 <= nr < rows and 0 <= nc < cols:
                v = nr * cols + nc
                if v not in active and v not in frontier:
                    frontier.append(v)

    push_nbrs(start)
    while len(active) < target and frontier:
        idx = int(rgen.random() * len(frontier))  # type: ignore[union-attr]
        cell = frontier.pop(idx)
        active.add(cell)
        push_nbrs(cell)
    return sorted(u for u in range(total) if u not in active)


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
        elif not isinstance(a, (list, tuple)) and not isinstance(b, (list, tuple)):
            u = int(a)
            v = int(b)
        else:
            continue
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


@lru_cache(maxsize=64)
def _transform_index_tables(
    rows: int, cols: int, t: int
) -> tuple[tuple[tuple[int, ...], ...], tuple[int, ...]]:
    """Return source flat indices per output row and source->output flat map for transform ``t``."""
    src_rows: list[tuple[int, ...]] = []
    inv = [0] * (rows * cols)
    pos = 0
    for r in range(rows):
        row: list[int] = []
        for c in range(cols):
            sr, sc = _transform_coord(r, c, rows, cols, t)
            src = sr * cols + sc
            row.append(src)
            inv[src] = pos
            pos += 1
        src_rows.append(tuple(row))
    return tuple(src_rows), tuple(inv)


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
    flat_grid = [val for row in grid for val in row]
    best_obj: tuple[object, ...] | None = None
    for t in transforms:
        src_rows, inv = _transform_index_tables(rows, cols, t)
        remap: dict[int, int] = {}
        next_id = 0
        canon_rows = []
        for src_row in src_rows:
            row_vals = []
            for src in src_row:
                val = flat_grid[src]
                if val == empty:
                    row_vals.append(empty)
                else:
                    mapped = remap.get(val)
                    if mapped is None:
                        mapped = next_id
                        remap[val] = mapped
                        next_id += 1
                    row_vals.append(mapped)
            canon_rows.append(tuple(row_vals))
        cand_grid = tuple(canon_rows)
        if need_map:
            t_walls: list[WallEdge] = []
            for u, v in norm_walls:
                ua = inv[u]
                ub = inv[v]
                t_walls.append((ua, ub) if ua < ub else (ub, ua))
            t_warps: list[WallEdge] = []
            for u, v in norm_warps:
                ua = inv[u]
                ub = inv[v]
                t_warps.append((ua, ub) if ua < ub else (ub, ua))
            t_links: list[WallEdge] = []
            for u, v in norm_links:
                ua = inv[u]
                ub = inv[v]
                t_links.append((ua, ub) if ua < ub else (ub, ua))
            if norm_links:
                cand_obj: tuple[object, ...] = (cand_grid, tuple(sorted(t_walls)), tuple(sorted(t_warps)), tuple(sorted(t_links)))
            elif norm_warps:
                cand_obj = (cand_grid, tuple(sorted(t_walls)), tuple(sorted(t_warps)))
            else:
                cand_obj = (cand_grid, tuple(sorted(t_walls)))
        else:
            cand_obj = cand_grid
        if best_obj is None or cand_obj < best_obj:
            best_obj = cand_obj
    assert best_obj is not None
    best_payload = json.dumps(best_obj, separators=(",", ":")).encode("utf-8")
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


_LEVEL_HASH_MODE_NAMES: tuple[str, ...] = (
    "standard",
    "chain",
    "loop",
    "single_line",
    "multi_loop",
    "amoeba",
    "one_stroke",
    "blind",
    "zen",
)
_LH_VOID_BYTE = 0x7E
_LH_EMPTY_BYTE = 0x7F
_LH_ENDPOINT_BIT = 0x80


def _lh_cell_index(item: object, is_topo: bool, rows: int, cols: int, n_cells: int) -> int | None:
    if isinstance(item, bool):
        return None
    if isinstance(item, int):
        return item if 0 <= item < n_cells else None
    if isinstance(item, (list, tuple)) and len(item) == 2:
        r, c = int(item[0]), int(item[1])
        if is_topo:
            return c if (r == 0 and 0 <= c < n_cells) else None
        if 0 <= r < rows and 0 <= c < cols:
            return r * cols + c
    return None


def _lh_pair_list(
    raw_items: object,
    is_topo: bool,
    rows: int,
    cols: int,
    n_cells: int,
    *,
    ordered: bool = False,
    adjacent_grid_only: bool = False,
) -> list[list[int]]:
    if not raw_items:
        return []
    seen: set[tuple[int, int]] = set()
    for item in raw_items:  # type: ignore[union-attr]
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        u = _lh_cell_index(item[0], is_topo, rows, cols, n_cells)
        v = _lh_cell_index(item[1], is_topo, rows, cols, n_cells)
        if u is None or v is None or u == v:
            continue
        if adjacent_grid_only and not is_topo:
            r1, c1 = divmod(u, cols)
            r2, c2 = divmod(v, cols)
            if abs(r1 - r2) + abs(c1 - c2) != 1:
                continue
        pair = (u, v) if ordered else ((u, v) if u < v else (v, u))
        seen.add(pair)
    return [[u, v] for u, v in sorted(seen)]


def canonical_level_hash_payload(
    level: dict,
    *,
    default_fill_all: bool = True,
    default_forbid_self_touch: bool = True,
    topologies: list[dict] | None = None,
) -> str:
    """Serialize immutable puzzle geometry and rules into canonical compact JSON for `level_hash`."""
    raw_mode = level.get("mode")
    raw_directed = level.get("directed_edges")
    raw_hints = level.get("length_hints")
    raw_prisms = level.get("prism_nodes")
    raw_mirror_axis = level.get("mirror_axis")
    raw_layers = level.get("layer_count") if level.get("layer_count") is not None else level.get("layers")

    for entry in level.get("extra_tlvs") or []:
        if not isinstance(entry, (list, tuple)) or len(entry) < 2:
            continue
        tag = int(entry[0])
        payload = bytes(entry[-1])
        if tag == 0x89 and raw_mode is None and len(payload) >= 1:
            raw_mode = payload[0]
        elif tag == 0x8B and raw_directed is None and len(payload) >= 2:
            (cnt,) = struct.unpack_from("<H", payload, 0)
            if 2 + cnt * 4 <= len(payload):
                raw_directed = [struct.unpack_from("<HH", payload, 2 + i * 4) for i in range(cnt)]
        elif tag == 0x8C and raw_hints is None and len(payload) >= 1:
            cnt = payload[0]
            if 1 + cnt * 3 <= len(payload):
                raw_hints = {
                    cid: tlen
                    for i in range(cnt)
                    for cid, tlen in (struct.unpack_from("<BH", payload, 1 + i * 3),)
                }
        elif tag == 0x8D and raw_prisms is None and len(payload) >= 1:
            cnt = payload[0]
            if 1 + cnt * 4 <= len(payload):
                raw_prisms = [struct.unpack_from("<HBB", payload, 1 + i * 4) for i in range(cnt)]
        elif tag == 0x8E and raw_mirror_axis is None and len(payload) == 1:
            raw_mirror_axis = payload[0]
        elif tag == 0x8F and raw_layers is None and len(payload) == 1:
            raw_layers = payload[0]

    is_topo = (
        level.get("board_kind") == "topology"
        or "polygons" in level
        or "edges" in level
        or "topology_index" in level
    )
    topo: dict | None = None
    if is_topo and topologies is not None and "topology_index" in level:
        t_idx = int(level["topology_index"])
        if 0 <= t_idx < len(topologies):
            topo = topologies[t_idx]

    if is_topo:
        raw_edges = list(level.get("edges") or (topo.get("edges") if topo else None) or [])
        if level.get("polygons"):
            n_cells = len(level["polygons"])
        elif topo and topo.get("polygons"):
            n_cells = len(topo["polygons"])
        elif level.get("centers"):
            n_cells = len(level["centers"])
        elif isinstance(level.get("cells"), (bytes, bytearray, list, tuple)):
            n_cells = len(level["cells"])
        elif isinstance(level.get("puzzle"), list) and level["puzzle"]:
            n_cells = len(level["puzzle"][0])
        elif isinstance(level.get("sol"), list):
            n_cells = len(level["sol"])
        else:
            n_cells = int(level.get("cols") or 0)
        rows, cols = 1, n_cells

        edge_set: set[tuple[int, int]] = set()
        for e in raw_edges:
            if isinstance(e, (list, tuple)) and len(e) >= 2:
                u, v = int(e[0]), int(e[1])
                if u != v and 0 <= u < n_cells and 0 <= v < n_cells:
                    edge_set.add((u, v) if u < v else (v, u))
        norm_edges = [[u, v] for u, v in sorted(edge_set)]

        raw_req = level.get("required_edges")
        if raw_req is None and topo and topo.get("tlvs"):
            for t_entry in topo["tlvs"]:
                if int(t_entry[0]) == 0x12:
                    t_buf = bytes(t_entry[-1])
                    raw_req = [
                        struct.unpack_from("<H", t_buf, off)[0]
                        for off in range(0, len(t_buf) - 1, 2)
                    ]
                    break
        req_set: set[tuple[int, int]] = set()
        for item in raw_req or []:
            if isinstance(item, int) and not isinstance(item, bool):
                if 0 <= item < len(raw_edges):
                    u, v = int(raw_edges[item][0]), int(raw_edges[item][1])
                else:
                    continue
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                u, v = int(item[0]), int(item[1])
            else:
                continue
            if u != v and 0 <= u < n_cells and 0 <= v < n_cells:
                req_set.add((u, v) if u < v else (v, u))
        board_spec: list[object] = ["topology", n_cells, norm_edges, [[u, v] for u, v in sorted(req_set)]]
    else:
        rows = int(level["rows"])
        cols = int(level["cols"])
        n_cells = rows * cols
        layers_int = int(raw_layers) if raw_layers is not None else 1
        layers = layers_int if (layers_int >= 2 and rows % layers_int == 0) else 1
        board_spec = ["grid", rows, cols, layers]

    fill_all = bool(level.get("fill_all", default_fill_all))
    no_touch = bool(level.get("forbid_self_touch", default_forbid_self_touch))
    rules = [1 if fill_all else 0, 1 if no_touch else 0]

    blocked_set: set[int] = set()
    for item in level.get("blocked") or []:
        bi = _lh_cell_index(item, is_topo, rows, cols, n_cells)
        if bi is not None:
            blocked_set.add(bi)
    cells_raw = level.get("cells")
    if isinstance(cells_raw, (bytes, bytearray)):
        for idx, b in enumerate(cells_raw):
            if b == _LH_VOID_BYTE and idx < n_cells:
                blocked_set.add(idx)
    puz_raw = level.get("puzzle")
    if isinstance(puz_raw, list):
        if is_topo and len(puz_raw) == 1 and isinstance(puz_raw[0], list):
            for idx, val in enumerate(puz_raw[0]):
                if int(val) == -2 and idx < n_cells:
                    blocked_set.add(idx)
        elif not is_topo and len(puz_raw) == rows:
            for r in range(rows):
                for c in range(cols):
                    if int(puz_raw[r][c]) == -2:
                        blocked_set.add(r * cols + c)
    sol_flat = level.get("sol")
    if is_topo and isinstance(sol_flat, list):
        for idx, val in enumerate(sol_flat):
            if int(val) == -2 and idx < n_cells:
                blocked_set.add(idx)
    blocked_list = sorted(blocked_set)

    if is_topo:
        wall_set: set[tuple[int, int]] = set()
        for item in level.get("edge_walls") or []:
            if isinstance(item, int) and not isinstance(item, bool):
                if 0 <= item < len(raw_edges):
                    u, v = int(raw_edges[item][0]), int(raw_edges[item][1])
                    if u != v and 0 <= u < n_cells and 0 <= v < n_cells:
                        wall_set.add((u, v) if u < v else (v, u))
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                u, v = int(item[0]), int(item[1])
                if u != v and 0 <= u < n_cells and 0 <= v < n_cells:
                    wall_set.add((u, v) if u < v else (v, u))
        for u, v in _lh_pair_list(level.get("walls"), True, rows, cols, n_cells):
            wall_set.add((u, v))
        walls_list = [[u, v] for u, v in sorted(wall_set)]
    else:
        walls_list = _lh_pair_list(
            level.get("walls"), False, rows, cols, n_cells, adjacent_grid_only=True
        )

    warps_list = _lh_pair_list(level.get("warps"), is_topo, rows, cols, n_cells)
    links_list = _lh_pair_list(level.get("links"), is_topo, rows, cols, n_cells)

    if is_topo:
        gb_map: dict[int, list[int]] = {}
        raw_gb = level.get("graph_bridges")
        if isinstance(raw_gb, dict):
            for u_k, gb_v in raw_gb.items():
                u = int(u_k)
                a1, a2 = int(gb_v["a"][0]), int(gb_v["a"][1])
                b1, b2 = int(gb_v["b"][0]), int(gb_v["b"][1])
                gb_map[u] = [u, min(a1, a2), max(a1, a2), min(b1, b2), max(b1, b2)]
        elif isinstance(raw_gb, (list, tuple)):
            for item in raw_gb:
                if isinstance(item, (list, tuple)) and len(item) >= 5:
                    u, a1, a2, b1, b2 = int(item[0]), int(item[1]), int(item[2]), int(item[3]), int(item[4])
                    gb_map[u] = [u, min(a1, a2), max(a1, a2), min(b1, b2), max(b1, b2)]
        bridges_list: list[int] | list[list[int]] = [gb_map[u] for u in sorted(gb_map)]
    else:
        b_set: set[int] = set()
        for item in level.get("bridges") or []:
            if isinstance(item, (list, tuple)) and len(item) == 3:
                ci: int | None = int(item[0])
            else:
                ci = _lh_cell_index(item, False, rows, cols, n_cells)
            if ci is not None and 0 <= ci < n_cells:
                b_set.add(ci)
        bridges_list = sorted(b_set)

    by_color: dict[int, set[int]] = {}
    if isinstance(cells_raw, (bytes, bytearray)):
        for idx, b in enumerate(cells_raw):
            if idx >= n_cells or b == _LH_VOID_BYTE:
                continue
            cid = b & 0x7F
            if cid != _LH_EMPTY_BYTE and (b & _LH_ENDPOINT_BIT):
                by_color.setdefault(cid, set()).add(idx)
    elif not is_topo and isinstance(puz_raw, list) and len(puz_raw) == rows:
        for r in range(rows):
            for c in range(cols):
                v = int(puz_raw[r][c])
                if v >= 0:
                    by_color.setdefault(v, set()).add(r * cols + c)
    elif is_topo and isinstance(puz_raw, list) and len(puz_raw) == 1 and isinstance(puz_raw[0], list):
        for idx, val in enumerate(puz_raw[0]):
            v = int(val)
            if v >= 0 and idx < n_cells:
                by_color.setdefault(v, set()).add(idx)

    if not by_color and isinstance(level.get("endpoints"), dict):
        for ck, pair in level["endpoints"].items():
            if isinstance(ck, str) and not ck.lstrip("-").isdigit() and ck in LABELS:
                cid = LABELS.index(ck)
            else:
                cid = int(ck)
            if not isinstance(pair, (list, tuple)):
                continue
            for pt in pair:
                pi = _lh_cell_index(pt, is_topo, rows, cols, n_cells)
                if pi is not None:
                    by_color.setdefault(cid, set()).add(pi)

    ordered_colors = sorted((sorted(pts), cid) for cid, pts in by_color.items() if pts)
    canon_endpoints = [pts for pts, _ in ordered_colors]
    color_remap: dict[int, int] = {cid: new_i for new_i, (_, cid) in enumerate(ordered_colors)}
    next_extra_color = len(ordered_colors)

    def _map_color(cid: int) -> int:
        nonlocal next_extra_color
        mapped = color_remap.get(cid)
        if mapped is None:
            mapped = next_extra_color
            color_remap[cid] = mapped
            next_extra_color += 1
        return mapped

    if raw_mode is None or raw_mode == "":
        mode_str = "standard"
    elif isinstance(raw_mode, int) and not isinstance(raw_mode, bool):
        mode_str = (
            _LEVEL_HASH_MODE_NAMES[raw_mode]
            if 0 <= raw_mode < len(_LEVEL_HASH_MODE_NAMES)
            else str(raw_mode)
        )
    else:
        mode_str = str(raw_mode)

    directed_list = _lh_pair_list(raw_directed, is_topo, rows, cols, n_cells, ordered=True)

    hints_list: list[list[int]] = []
    if isinstance(raw_hints, dict) and raw_hints:
        raw_hint_pairs = sorted((int(k), int(v)) for k, v in raw_hints.items() if int(v) >= 2)
        hints_list = sorted([_map_color(cid), tlen] for cid, tlen in raw_hint_pairs)

    prisms_list: list[list[int]] = []
    if raw_prisms:
        norm_prisms: list[tuple[int, int, int]] = []
        if isinstance(raw_prisms, dict):
            for ck, pair in raw_prisms.items():
                ci = _lh_cell_index(int(ck), is_topo, rows, cols, n_cells)
                if ci is not None and isinstance(pair, (list, tuple)) and len(pair) >= 2:
                    norm_prisms.append((ci, int(pair[0]), int(pair[1])))
        elif isinstance(raw_prisms, (list, tuple)):
            for entry in raw_prisms:
                if isinstance(entry, (list, tuple)) and len(entry) >= 3:
                    ci = _lh_cell_index(entry[0], is_topo, rows, cols, n_cells)
                    if ci is not None:
                        norm_prisms.append((ci, int(entry[1]), int(entry[2])))
        norm_prisms.sort(key=lambda item: item[0])
        for ci, ca, cb in norm_prisms:
            prisms_list.append([ci, _map_color(ca), _map_color(cb)])

    axis_int = int(raw_mirror_axis) if (raw_mirror_axis is not None and not isinstance(raw_mirror_axis, bool)) else 0
    mirror_axis = axis_int if axis_int in (1, 2, 3) else 0

    canon = [
        "openflow-lh-v1",
        board_spec,
        rules,
        blocked_list,
        walls_list,
        warps_list,
        links_list,
        bridges_list,
        canon_endpoints,
        mode_str,
        directed_list,
        hints_list,
        prisms_list,
        mirror_axis,
    ]
    return json.dumps(canon, separators=(",", ":"))


def compute_level_hash(
    level: dict,
    *,
    default_fill_all: bool = True,
    default_forbid_self_touch: bool = True,
    topologies: list[dict] | None = None,
) -> str:
    """Return 16-byte BLAKE2b hex digest (32 lowercase hex chars) of immutable puzzle geometry & rules."""
    payload = canonical_level_hash_payload(
        level,
        default_fill_all=default_fill_all,
        default_forbid_self_touch=default_forbid_self_touch,
        topologies=topologies,
    )
    return hashlib.blake2b(payload.encode("utf-8"), digest_size=16).hexdigest()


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
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> bool:
    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    nbrs = build_grid_neighbors(rows, cols, wall_set, warp_set, blocked_set)
    for ni in nbrs[nr * cols + nc]:
        ar, ac = divmod(ni, cols)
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
    blocked: object = None,
) -> tuple[bool, str]:
    if len(sol) != rows or any(len(row) != cols for row in sol):
        return False, "dimensions_mismatch"
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    for r in range(rows):
        for c in range(cols):
            u = r * cols + c
            if u in blocked_set:
                if sol[r][c] != -1 or puzzle[r][c] != -1:
                    return False, f"blocked_cell_used@({r},{c})"
                continue
            pe = puzzle[r][c]
            if pe != -1 and sol[r][c] != pe:
                return False, f"endpoint_mismatch@({r},{c})"
            if fill_all and sol[r][c] == -1:
                return False, f"unfilled@({r},{c})"

    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    link_list = normalize_links(links, rows, cols) if links else []
    nbrs_table = build_grid_neighbors(rows, cols, wall_set, warp_set, blocked_set)
    colors = {v for row in sol for v in row if v != -1}
    puzzle_eps: dict[int, list[int]] = {}
    for r in range(rows):
        for c in range(cols):
            pe = puzzle[r][c]
            if pe != -1:
                puzzle_eps.setdefault(pe, []).append(r * cols + c)
    for col, eps in puzzle_eps.items():
        if len(eps) != 2:
            return False, f"bad_endpoint_count_color_{col}"
    for col in colors:
        cells = [r * cols + c for r in range(rows) for c in range(cols) if sol[r][c] == col]
        cell_set = set(cells)
        if col not in puzzle_eps:
            return False, f"orphan_color_{col}"
        ep_pair = set(puzzle_eps[col])
        adj = {u: [v for v in nbrs_table[u] if v in cell_set] for u in cells}
        if forbid_self_touch:
            ends = [p for p, nbrs in adj.items() if len(nbrs) == 1]
            if len(ends) != 2 or set(ends) != ep_pair or any(len(nbrs) > 2 for nbrs in adj.values()):
                return False, f"branch_or_cycle_color_{col}"

        start = puzzle_eps[col][0]
        seen = {start}
        stack = [start]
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


def _playable_step_dir(
    u: int,
    v: int,
    rows: int,
    cols: int,
    warp_set: set[WallEdge],
) -> tuple[int, int]:
    """Return canonical unit step direction ``(dr, dc)`` across playable edge ``u -> v``."""
    r1, c1 = divmod(u, cols)
    r2, c2 = divmod(v, cols)
    if abs(r2 - r1) + abs(c2 - c1) == 1:
        return (r2 - r1, c2 - c1)
    edge = (u, v) if u < v else (v, u)
    if edge in warp_set:
        if c1 == 0 and c2 == cols - 1:
            return (0, -1)
        if c1 == cols - 1 and c2 == 0:
            return (0, 1)
        if r1 == 0 and r2 == rows - 1:
            return (-1, 0)
        if r1 == rows - 1 and r2 == 0:
            return (1, 0)
    return (r2 - r1, c2 - c1)


def count_playable_grid_turns(
    sol: list[list[int]],
    rows: int,
    cols: int,
    *,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> int:
    """Count orthogonal corners along solution paths strictly over playable graph edges."""
    if rows <= 0 or cols <= 0 or not sol:
        return 0
    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    nbrs = build_grid_neighbors(rows, cols, wall_set, warp_set, blocked_set)
    turns = 0
    for r in range(rows):
        sol_r = sol[r]
        for c in range(cols):
            v = sol_r[c]
            if v < 0:
                continue
            u = r * cols + c
            if u in blocked_set:
                continue
            has_h = False
            has_v = False
            for nb in nbrs[u]:
                nr, nc = divmod(nb, cols)
                if sol[nr][nc] != v:
                    continue
                dr, dc = _playable_step_dir(u, nb, rows, cols, warp_set)
                if dr == 0 and dc != 0:
                    has_h = True
                elif dc == 0 and dr != 0:
                    has_v = True
                else:
                    has_h = True
                    has_v = True
            if has_h and has_v:
                turns += 1
    return turns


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
    warp_set = set(normalize_warps(level.get("warps"), rows, cols)) if level.get("warps") else set()
    blocked_set = (
        set(normalize_blocked(level.get("blocked"), rows, cols)) if level.get("blocked") else set()
    )
    nbrs = build_grid_neighbors(rows, cols, wall_set, warp_set, blocked_set)
    turns = 0
    colors = {v for row in sol for v in row if v >= 0}
    for col in colors:
        cells = [
            r * cols + c
            for r in range(rows)
            for c in range(cols)
            if sol[r][c] == col and (r * cols + c) not in blocked_set
        ]
        cell_set = set(cells)
        deg = {u: [nb for nb in nbrs[u] if nb in cell_set] for u in cells}
        ends = [u for u, ns_list in deg.items() if len(ns_list) == 1]
        if len(ends) != 2:
            continue
        prev = -1
        curr = ends[0]
        prev_dir = None
        while True:
            nxt = next((n for n in deg[curr] if n != prev), -1)
            if nxt < 0:
                break
            step_dir = _playable_step_dir(curr, nxt, rows, cols, warp_set)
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


def normalize_bridges(rows: int, cols: int, raw_bridges: object | None) -> list[int]:
    """Normalize bridge cells to sorted unique flat indices strictly inside the grid."""
    if not raw_bridges:
        return []
    out: set[int] = set()
    for item in raw_bridges:  # type: ignore[union-attr]
        if isinstance(item, (list, tuple)) and len(item) == 2:
            r, c = int(item[0]), int(item[1])
        elif not isinstance(item, (list, tuple)):
            r, c = divmod(int(item), cols)
        else:
            continue
        if 0 < r < rows - 1 and 0 < c < cols - 1:
            out.add(r * cols + c)
    return sorted(out)


def bridges_to_json(bridges: list[int], cols: int) -> list[list[int]]:
    """Convert flat bridge cell indices to JSON [[r, c], ...] coordinates."""
    return [[b // cols, b % cols] for b in sorted(set(bridges))]


def verify_bridge_solution(
    sol: list[list[int]],
    bridge_colors: dict[str, list[int]],
    endpoints: dict[int, tuple[Coord, Coord]],
    rows: int,
    cols: int,
    bridges: list[int],
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    walls: object = None,
    warps: object = None,
    links: object = None,
    blocked: object = None,
) -> tuple[bool, str]:
    """Verify a Flow solution with perpendicular bridge crossings."""
    bridge_set = set(bridges)
    if not bridge_set:
        puz = endpoints_to_grid(rows, cols, endpoints)
        return verify_solution_paths(
            sol,
            puz,
            rows,
            cols,
            fill_all,
            forbid_self_touch,
            walls=walls,
            warps=warps,
            links=links,
            blocked=blocked,
        )

    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    link_list = normalize_links(links, rows, cols) if links else []

    # Check every bridge cell has valid perpendicular colors (h_color, v_color).
    b_map: dict[int, tuple[int, int]] = {}
    for b in bridge_set:
        br, bc = divmod(b, cols)
        if b in blocked_set:
            return False, f"Bridge ({br},{bc}) lies on a blocked cell"
        key = f"{br},{bc}"
        pair = bridge_colors.get(key)
        if not pair or len(pair) != 2:
            return False, f"Missing bridge_colors for ({br},{bc})"
        hc, vc = int(pair[0]), int(pair[1])
        if hc < 0 or vc < 0:
            return False, f"Negative bridge color at ({br},{bc})"
        if hc == vc:
            return False, f"Bridge ({br},{bc}) has same color on both layers"
        b_map[b] = (hc, vc)

    # Build expanded graph nodes: regular cell i -> node i, bridge b -> h_node(b), v_node(b).
    total = rows * cols
    h_node: dict[int, int] = {}
    v_node: dict[int, int] = {}
    node_color: dict[int, int] = {}
    node_coord: dict[int, Coord] = {}
    nxt_id = total
    for r in range(rows):
        for c in range(cols):
            idx = r * cols + c
            if idx in blocked_set:
                if sol[r][c] not in (-1, -2):
                    return False, f"Blocked cell used at ({r},{c})"
                continue
            if idx in bridge_set:
                hc, vc = b_map[idx]
                hid = nxt_id
                vid = nxt_id + 1
                nxt_id += 2
                h_node[idx] = hid
                v_node[idx] = vid
                node_color[hid] = hc
                node_color[vid] = vc
                node_coord[hid] = (r, c)
                node_coord[vid] = (r, c)
            else:
                col = sol[r][c]
                if fill_all and col < 0:
                    return False, f"Empty cell at ({r},{c})"
                if col >= 0:
                    node_color[idx] = col
                    node_coord[idx] = (r, c)

    # Build adjacency on expanded nodes.
    adj: dict[int, list[int]] = {u: [] for u in node_color}

    def add_edge(u: int, v: int) -> None:
        if u in adj and v in adj:
            adj[u].append(v)
            adj[v].append(u)

    for r in range(rows):
        for c in range(cols):
            u = r * cols + c
            if u in blocked_set:
                continue
            if c + 1 < cols:
                v = u + 1
                if v not in blocked_set and (u, v) not in wall_set:
                    un = h_node.get(u, u)
                    vn = h_node.get(v, v)
                    add_edge(un, vn)
            if r + 1 < rows:
                v = u + cols
                if v not in blocked_set and (u, v) not in wall_set:
                    un = v_node.get(u, u)
                    vn = v_node.get(v, v)
                    add_edge(un, vn)

    if warp_set:
        for u, v in sorted(warp_set):
            if u in blocked_set or v in blocked_set:
                continue
            us = (h_node[u], v_node[u]) if u in bridge_set else (u,)
            vs = (h_node[v], v_node[v]) if v in bridge_set else (v,)
            for un in us:
                for vn in vs:
                    add_edge(un, vn)

    # Verify each color forms a single simple path connecting its endpoints.
    color_nodes: dict[int, list[int]] = {}
    for u, col in node_color.items():
        color_nodes.setdefault(col, []).append(u)

    for c, (s, e) in endpoints.items():
        s_idx = s[0] * cols + s[1]
        e_idx = e[0] * cols + e[1]
        if s_idx in bridge_set or e_idx in bridge_set:
            return False, f"Endpoint for color {c} lies on a bridge"
        if node_color.get(s_idx) != c or node_color.get(e_idx) != c:
            return False, f"Endpoint color mismatch for color {c}"
        nodes_c = color_nodes.get(c, [])
        seen: set[int] = set()
        prev = -1
        curr = s_idx
        while True:
            seen.add(curr)
            same_nbrs = [ni for ni in adj[curr] if node_color.get(ni) == c]
            if forbid_self_touch:
                allowed = 1 if curr in (s_idx, e_idx) else 2
                if len(same_nbrs) != allowed:
                    return False, f"Color {c} has degree {len(same_nbrs)} (expected {allowed}) at {node_coord[curr]}"
            nxt_cands = [ni for ni in same_nbrs if ni != prev]
            if curr == e_idx:
                if nxt_cands:
                    return False, f"Color {c} continues past goal endpoint"
                break
            if len(nxt_cands) != 1:
                return False, f"Color {c} path broken or branched at {node_coord[curr]}"
            prev, curr = curr, nxt_cands[0]
            if curr in seen:
                return False, f"Color {c} contains a cycle"
        if len(seen) != len(nodes_c):
            return False, f"Color {c} has disconnected cells"

    if link_list:
        puz = endpoints_to_grid(rows, cols, endpoints)
        nbrs_table = build_grid_neighbors(rows, cols, wall_set, warp_set, blocked_set)
        for u, v in link_list:
            r1, c1 = divmod(u, cols)
            r2, c2 = divmod(v, cols)
            pu, pv = puz[r1][c1], puz[r2][c2]
            if pu == -1 or pv == -1 or pu == pv:
                return False, f"invalid_link_endpoints@({r1},{c1})-({r2},{c2})"
            if v not in nbrs_table[u]:
                return False, f"link_not_adjacent@({r1},{c1})-({r2},{c2})"

    return True, "ok"
