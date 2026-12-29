"""Mirror Symmetry mode: coupled twin-color reflection and 180-degree rotational puzzles."""

from __future__ import annotations

import gzip
import random
import struct
from pathlib import Path

from openflow.cache import (
    CacheSession,
    canonical_corpus_dedupe_key,
    canonical_grid_puzzle_sig,
    grid_board_key,
    normalize_pack_id,
)
from openflow.geometry import (
    Coord,
    build_grid_neighbors,
    canonical_endpoint_signature,
    endpoints_to_grid,
    normalize_blocked,
    normalize_walls,
    normalize_warps,
    verify_solution_paths,
)
from openflow.pack import TLV_MIRROR_AXIS, compute_fun_score, encode_pack_v2

MIRROR_AXIS_VERTICAL = 1
MIRROR_AXIS_HORIZONTAL = 2
MIRROR_AXIS_ROT180 = 3
VALID_MIRROR_AXES: tuple[int, int, int] = (
    MIRROR_AXIS_VERTICAL,
    MIRROR_AXIS_HORIZONTAL,
    MIRROR_AXIS_ROT180,
)


def _validate_axis(axis: int) -> int:
    if isinstance(axis, bool) or axis not in VALID_MIRROR_AXES:
        raise ValueError(f"Invalid mirror axis: {axis!r} (expected 1, 2, or 3)")
    return int(axis)


def encode_mirror_axis_tlv(axis: int) -> bytes:
    """Encode mirror axis (1=vertical, 2=horizontal, 3=180 deg rotational) as <B."""
    return struct.pack("<B", _validate_axis(axis))


def decode_mirror_axis_tlv(payload: bytes) -> int:
    """Decode TLV_MIRROR_AXIS (<B) payload and validate axis in {1, 2, 3}."""
    if len(payload) != 1:
        raise ValueError(f"Invalid TLV_MIRROR_AXIS payload length: {len(payload)}")
    (axis,) = struct.unpack("<B", payload)
    return _validate_axis(axis)


def mirror_coord(r: int, c: int, rows: int, cols: int, axis: int) -> Coord:
    """Return the mirrored (r, c) coordinate under axis 1, 2, or 3."""
    ax = _validate_axis(axis)
    if rows < 1 or cols < 1:
        raise ValueError(f"Invalid grid dimensions: {rows}x{cols}")
    if not (0 <= r < rows and 0 <= c < cols):
        raise ValueError(f"Coord ({r}, {c}) out of bounds for {rows}x{cols}")
    if ax == MIRROR_AXIS_VERTICAL:
        return (r, cols - 1 - c)
    if ax == MIRROR_AXIS_HORIZONTAL:
        return (rows - 1 - r, c)
    return (rows - 1 - r, cols - 1 - c)


def mirror_cell_index(idx: int, rows: int, cols: int, axis: int) -> int:
    """Return the mirrored flat cell index under axis 1 (vertical), 2 (horizontal), or 3 (rot180)."""
    ax = _validate_axis(axis)
    if rows < 1 or cols < 1:
        raise ValueError(f"Invalid grid dimensions: {rows}x{cols}")
    total = rows * cols
    if not (0 <= idx < total):
        raise ValueError(f"Cell index {idx} out of bounds for {rows}x{cols}")
    r, c = divmod(idx, cols)
    mr, mc = mirror_coord(r, c, rows, cols, ax)
    return mr * cols + mc


def _coerce_endpoints(
    endpoints: dict[int, tuple[Coord, Coord]] | list[list[int]],
    rows: int,
    cols: int,
) -> dict[int, tuple[Coord, Coord]]:
    if isinstance(endpoints, list):
        if len(endpoints) != rows or any(len(row) != cols for row in endpoints):
            raise ValueError("Puzzle grid dimensions mismatch")
        found: dict[int, list[Coord]] = {}
        for r in range(rows):
            for c in range(cols):
                v = endpoints[r][c]
                if v >= 0:
                    found.setdefault(int(v), []).append((r, c))
        out: dict[int, tuple[Coord, Coord]] = {}
        for col, pts in found.items():
            if len(pts) != 2:
                raise ValueError(f"Color {col} has {len(pts)} endpoints (expected 2)")
            out[col] = (pts[0], pts[1])
        return out

    out = {}
    used_cells: set[int] = set()
    for col, pair in endpoints.items():
        if len(pair) != 2:
            raise ValueError(f"Color {col} must have exactly 2 endpoints")
        (r1, c1), (r2, c2) = pair
        if not (0 <= r1 < rows and 0 <= c1 < cols and 0 <= r2 < rows and 0 <= c2 < cols):
            raise ValueError(f"Color {col} endpoint out of bounds")
        u1 = r1 * cols + c1
        u2 = r2 * cols + c2
        if u1 == u2:
            raise ValueError(f"Color {col} endpoints coincide at ({r1}, {c1})")
        if u1 in used_cells or u2 in used_cells:
            raise ValueError(f"Overlapping endpoint cell for color {col}")
        used_cells.add(u1)
        used_cells.add(u2)
        out[int(col)] = ((int(r1), int(c1)), (int(r2), int(c2)))
    return out


def infer_mirror_partners(
    endpoints: dict[int, tuple[Coord, Coord]] | list[list[int]],
    rows: int,
    cols: int,
    axis: int,
) -> dict[int, int]:
    """Infer distinct twin color pairs (twin != c) under the given mirror axis.

    Raises ValueError if any color lacks a distinct mirrored twin pair.
    """
    ax = _validate_axis(axis)
    if rows < 1 or cols < 1:
        raise ValueError(f"Invalid grid dimensions: {rows}x{cols}")
    ep_dict = _coerce_endpoints(endpoints, rows, cols)
    if not ep_dict:
        return {}

    pair_to_color: dict[frozenset[int], int] = {}
    color_to_pair: dict[int, tuple[int, int]] = {}
    for col, ((r1, c1), (r2, c2)) in ep_dict.items():
        u1 = r1 * cols + c1
        u2 = r2 * cols + c2
        key = frozenset((u1, u2))
        pair_to_color[key] = col
        color_to_pair[col] = (u1, u2)

    partners: dict[int, int] = {}
    for col, (u1, u2) in sorted(color_to_pair.items()):
        mu1 = mirror_cell_index(u1, rows, cols, ax)
        mu2 = mirror_cell_index(u2, rows, cols, ax)
        if mu1 == u1 or mu2 == u2:
            raise ValueError(f"Color {col} has endpoint on fixed mirror cell")
        twin = pair_to_color.get(frozenset((mu1, mu2)))
        if twin is None:
            raise ValueError(f"Color {col} has no mirrored twin endpoints under axis {ax}")
        if twin == col:
            raise ValueError(f"Color {col} mirrors onto itself (twin == c is forbidden)")
        partners[col] = twin

    for col, twin in partners.items():
        if partners.get(twin) != col:
            raise ValueError(f"Non-reciprocal mirror partner mapping for color {col}")
    return partners


def verify_mirror_solution(
    sol: list[list[int]],
    puzzle: list[list[int]],
    rows: int,
    cols: int,
    axis: int,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> tuple[bool, str]:
    """Verify standard Flow validity plus coupled twin-color mirror symmetry."""
    if isinstance(axis, bool) or axis not in VALID_MIRROR_AXES:
        return False, f"invalid_mirror_axis:{axis}"

    ok, reason = verify_solution_paths(
        sol,
        puzzle,
        rows,
        cols,
        fill_all=fill_all,
        forbid_self_touch=forbid_self_touch,
        walls=walls,
        warps=warps,
        blocked=blocked,
    )
    if not ok:
        return False, reason

    try:
        partners = infer_mirror_partners(puzzle, rows, cols, axis)
    except ValueError as exc:
        return False, f"invalid_mirror_partners:{exc}"

    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    for bi in blocked_set:
        if mirror_cell_index(bi, rows, cols, axis) not in blocked_set:
            return False, f"asymmetric_blocked_cell@{bi}"

    for r in range(rows):
        for c in range(cols):
            u = r * cols + c
            mu = mirror_cell_index(u, rows, cols, axis)
            mr, mc = divmod(mu, cols)
            val = sol[r][c]
            mval = sol[mr][mc]
            if val == -1:
                if mval != -1:
                    return False, f"mirror_empty_mismatch@({r},{c})"
            else:
                if u == mu:
                    return False, f"mirror_fixed_cell_used@({r},{c})"
                expected = partners.get(val)
                if expected is None or mval != expected:
                    return False, f"mirror_color_mismatch@({r},{c})"
    return True, "ok"


def solve_puzzle_mirror(
    rows: int,
    cols: int,
    endpoints: dict[int, tuple[Coord, Coord]],
    axis: int,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    max_solutions: int = 2,
    max_nodes: int = 150000,
    flood_prune: bool = True,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> tuple[list[list[list[int]]], int, bool]:
    """Exact coupled-pair backtracking solver for Mirror Symmetry puzzles."""
    ax = _validate_axis(axis)
    if rows < 1 or cols < 1:
        raise ValueError(f"Invalid grid dimensions: {rows}x{cols}")

    try:
        partners = infer_mirror_partners(endpoints, rows, cols, ax)
    except ValueError:
        return [], 0, False

    total_cells = rows * cols
    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    nbrs = build_grid_neighbors(rows, cols, wall_set, warp_set, blocked_set)
    nbrs_sets = tuple(frozenset(ns) for ns in nbrs)
    mirror_map = [mirror_cell_index(i, rows, cols, ax) for i in range(total_cells)]

    for bi in blocked_set:
        if mirror_map[bi] not in blocked_set:
            return [], 0, False

    if fill_all:
        for i in range(total_cells):
            if i not in blocked_set and mirror_map[i] == i:
                return [], 0, False

    orig_colors = sorted(endpoints.keys())
    num_colors = len(orig_colors)
    if num_colors == 0:
        if fill_all and len(blocked_set) < total_cells:
            return [], 0, False
        return [[[-1] * cols for _ in range(rows)]], 0, False

    color_to_ci = {orig_c: ci for ci, orig_c in enumerate(orig_colors)}
    pairs: list[tuple[int, int]] = []
    seen_ci: set[int] = set()
    for orig_c in orig_colors:
        ci = color_to_ci[orig_c]
        if ci in seen_ci:
            continue
        twin_ci = color_to_ci[partners[orig_c]]
        seen_ci.add(ci)
        seen_ci.add(twin_ci)
        pairs.append((ci, twin_ci))

    num_pairs = len(pairs)
    grid: list[int] = [-1] * total_cells
    for bi in blocked_set:
        grid[bi] = -2

    heads: list[int] = [0] * num_pairs
    goals: list[int] = [0] * num_pairs
    twin_heads: list[int] = [0] * num_pairs
    twin_goals: list[int] = [0] * num_pairs
    done: list[bool] = [False] * num_pairs
    color_pair_idx: list[int] = [0] * num_colors

    for p, (ci, twin_ci) in enumerate(pairs):
        color_pair_idx[ci] = p
        color_pair_idx[twin_ci] = p
        (sr, sc), (er, ec) = endpoints[orig_colors[ci]]
        si = sr * cols + sc
        ei = er * cols + ec
        msi = mirror_map[si]
        mei = mirror_map[ei]
        if si in blocked_set or ei in blocked_set or msi in blocked_set or mei in blocked_set:
            return [], 0, False
        grid[si] = ci
        grid[ei] = ci
        grid[msi] = twin_ci
        grid[mei] = twin_ci
        heads[p] = si
        goals[p] = ei
        twin_heads[p] = msi
        twin_goals[p] = mei

    rem = total_cells - len(blocked_set) - 2 * num_colors
    active_count = num_pairs
    visited: list[int] = [0] * total_cells
    stamp = 0
    solutions: list[list[list[int]]] = []
    seen_sols: set[tuple[int, ...]] = set()
    nodes = 0
    hit_limit = False

    def is_active_terminal(cell: int, val: int) -> bool:
        p = color_pair_idx[val]
        if done[p]:
            return False
        return (
            cell == heads[p]
            or cell == goals[p]
            or cell == twin_heads[p]
            or cell == twin_goals[p]
        )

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
                elif val >= 0 and is_active_terminal(ni, val):
                    deg += 1
            if deg < 2:
                return True

        if not flood_prune or rem == 0:
            return False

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
                    elif val >= 0 and is_active_terminal(ni, val):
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
            if sig not in seen_sols:
                seen_sols.add(sig)
                mapped = [-1 if v < 0 else orig_colors[v] for v in grid]
                solutions.append([mapped[r * cols : (r + 1) * cols] for r in range(rows)])
            return

        best_p = -1
        best_moves: list[int] = []
        best_len = 999
        for p in range(num_pairs):
            if done[p]:
                continue
            ci, twin_ci = pairs[p]
            h = heads[p]
            g = goals[p]
            th = twin_heads[p]
            tg = twin_goals[p]
            th_nbrs = nbrs_sets[th]
            mv: list[int] = []
            for ni in nbrs[h]:
                mni = mirror_map[ni]
                if mni not in th_nbrs:
                    continue
                if ni == g:
                    if mni != tg:
                        continue
                else:
                    if ni == mni or grid[ni] != -1 or grid[mni] != -1:
                        continue
                if forbid_self_touch:
                    bad = False
                    for ai in nbrs[ni]:
                        if ai != h and ai != g and grid[ai] == ci:
                            bad = True
                            break
                    if bad:
                        continue
                    for mai in nbrs[mni]:
                        if mai != th and mai != tg and grid[mai] == twin_ci:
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
                best_p = p
                best_moves = mv

        if has_dead_end(last_placed):
            return

        ci, twin_ci = pairs[best_p]
        prev_h = heads[best_p]
        prev_th = twin_heads[best_p]
        goal = goals[best_p]
        tgoal = twin_goals[best_p]
        for ni in best_moves:
            mni = mirror_map[ni]
            if ni == goal:
                done[best_p] = True
                active_count -= 1
                heads[best_p] = goal
                twin_heads[best_p] = tgoal
                dfs(-2)
                heads[best_p] = prev_h
                twin_heads[best_p] = prev_th
                active_count += 1
                done[best_p] = False
            else:
                grid[ni] = ci
                grid[mni] = twin_ci
                rem -= 2
                heads[best_p] = ni
                twin_heads[best_p] = mni
                dfs(ni)
                heads[best_p] = prev_h
                twin_heads[best_p] = prev_th
                rem += 2
                grid[ni] = -1
                grid[mni] = -1
            if len(solutions) >= max_solutions or hit_limit:
                return

    dfs(-1)
    return solutions, nodes, hit_limit


def _path_crosses_midline(path: list[int], rows: int, cols: int) -> bool:
    """Return True if a path visits cells on both sides of the vertical or horizontal midline."""
    has_left = False
    has_right = False
    has_top = False
    has_bottom = False
    mid_c = cols // 2
    mid_r = rows // 2
    for cell in path:
        r, c = divmod(cell, cols)
        if c < mid_c:
            has_left = True
        else:
            has_right = True
        if r < mid_r:
            has_top = True
        else:
            has_bottom = True
    return (has_left and has_right) or (has_top and has_bottom)


def generate_partition_mirror(
    rows: int,
    cols: int,
    num_colors: int,
    axis: int,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    min_path_len: int = 3,
    max_path_len: int | None = None,
    rng: random.Random | None = None,
    max_nodes: int = 20000,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
    require_midline_crossing: bool = False,
) -> tuple[list[list[int]], dict[int, tuple[Coord, Coord]]] | None:
    """Generate a mirror-symmetric coupled-pair partition on a rows x cols grid.

    Paths may freely cross the symmetry midline whenever they do not collide with
    their own twin (e.g. axis=3 rotational symmetry, or warped boards).
    """
    ax = _validate_axis(axis)
    if rows < 1 or cols < 1:
        raise ValueError(f"Invalid grid dimensions: {rows}x{cols}")
    if num_colors < 2 or num_colors % 2 != 0:
        raise ValueError(f"Mirror mode requires an even num_colors >= 2, got {num_colors}")
    if min_path_len < 2:
        raise ValueError("min_path_len must be >= 2")

    rng = rng if rng is not None else random.Random()
    num_pairs = num_colors // 2
    total_cells = rows * cols
    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    nbrs = build_grid_neighbors(rows, cols, wall_set, warp_set, blocked_set)
    nbrs_sets = tuple(frozenset(ns) for ns in nbrs)
    mirror_map = [mirror_cell_index(i, rows, cols, ax) for i in range(total_cells)]

    for bi in blocked_set:
        if mirror_map[bi] not in blocked_set:
            return None

    usable = total_cells - len(blocked_set)
    if fill_all:
        for i in range(total_cells):
            if i not in blocked_set and mirror_map[i] == i:
                return None
        if usable < num_colors * min_path_len:
            return None
        if max_path_len is not None and usable > num_colors * max_path_len:
            return None
    elif usable < num_colors * min_path_len:
        return None

    grid: list[int] = [-1] * total_cells
    for bi in blocked_set:
        grid[bi] = -2

    paths: list[list[int]] = [[] for _ in range(num_pairs)]
    nodes = 0
    visited: list[int] = [0] * total_cells
    stamp = 0

    def remaining_viable(pairs_left: int, rem_cells: int, cur_head: int) -> bool:
        nonlocal stamp
        if not fill_all:
            return True
        if rem_cells == 0:
            return pairs_left == 0
        if pairs_left == 0 and cur_head < 0:
            return False
        if rem_cells < 2 * pairs_left * min_path_len:
            return False

        # Check no isolated empty cell (degree 0) and connected components size.
        stamp += 1
        cur_stamp = stamp
        for i in range(total_cells):
            if grid[i] != -1 or visited[i] == cur_stamp:
                continue
            comp_size = 0
            touches_cur = False
            stack = [i]
            visited[i] = cur_stamp
            while stack:
                u = stack.pop()
                comp_size += 1
                deg_empty = 0
                for ni in nbrs[u]:
                    if grid[ni] == -1:
                        deg_empty += 1
                        if visited[ni] != cur_stamp:
                            visited[ni] = cur_stamp
                            stack.append(ni)
                    elif ni == cur_head or (cur_head >= 0 and ni == mirror_map[cur_head]):
                        touches_cur = True
                if deg_empty == 0 and not touches_cur:
                    return False
            if not touches_cur and comp_size < min_path_len:
                return False
        return True

    def can_step(u: int, prev: int, ci: int, twin_ci: int) -> bool:
        mu = mirror_map[u]
        if u == mu or grid[u] != -1 or grid[mu] != -1:
            return False
        if prev >= 0 and mu not in nbrs_sets[mirror_map[prev]]:
            return False
        if forbid_self_touch:
            for ai in nbrs[u]:
                if ai != prev and grid[ai] == ci:
                    return False
            mprev = mirror_map[prev] if prev >= 0 else -1
            for mai in nbrs[mu]:
                if mai != mprev and grid[mai] == twin_ci:
                    return False
        return True

    def extend_pair(p: int, path: list[int], rem: int) -> bool:
        nonlocal nodes
        nodes += 1
        if nodes > max_nodes:
            return False

        pairs_after = num_pairs - 1 - p
        ci = 2 * p
        twin_ci = 2 * p + 1
        plen = len(path)
        min_rem_after = 2 * pairs_after * min_path_len
        max_len_here = (rem - min_rem_after) // 2 + plen if fill_all else (max_path_len or total_cells)
        if max_path_len is not None and max_len_here > max_path_len:
            max_len_here = max_path_len

        can_stop = plen >= min_path_len and (
            (pairs_after == 0 and (not fill_all or rem == 0))
            or (pairs_after > 0 and rem >= min_rem_after)
        )
        if pairs_after == 0 and fill_all and max_path_len is not None and plen + rem // 2 > max_path_len:
            return False

        head = path[-1]
        cand: list[tuple[int, float, int]] = []
        if plen < max_len_here:
            for ni in nbrs[head]:
                if can_step(ni, head, ci, twin_ci):
                    empty_deg = sum(1 for a in nbrs[ni] if grid[a] == -1 and a != mirror_map[ni])
                    priority = 0 if empty_deg <= 1 else 1
                    cand.append((priority, rng.random(), ni))
            cand.sort()

        # Decide whether to try stopping before extending or extending first.
        target_len = (rem // (2 * (pairs_after + 1))) + plen if fill_all else min_path_len + rng.randint(0, 4)
        try_stop_first = can_stop and (
            (pairs_after == 0 and rem == 0)
            or (plen >= target_len and rng.random() < 0.55)
        )

        def try_stop() -> bool:
            if not can_stop:
                return False
            if pairs_after == 0:
                if require_midline_crossing and not any(
                    _path_crosses_midline(paths[k], rows, cols) for k in range(num_pairs)
                ):
                    return False
                return True
            if not remaining_viable(pairs_after, rem, -1):
                return False
            return build_pair(p + 1, rem)

        if try_stop_first and try_stop():
            return True

        for _deg, _r, ni in cand:
            mni = mirror_map[ni]
            grid[ni] = ci
            grid[mni] = twin_ci
            path.append(ni)
            if remaining_viable(pairs_after, rem - 2, ni):
                if extend_pair(p, path, rem - 2):
                    return True
            path.pop()
            grid[ni] = -1
            grid[mni] = -1
            if nodes > max_nodes:
                return False

        if not try_stop_first and try_stop():
            return True
        return False

    def build_pair(p: int, rem: int) -> bool:
        nonlocal nodes
        nodes += 1
        if nodes > max_nodes:
            return False

        ci = 2 * p
        twin_ci = 2 * p + 1

        # Collect candidate start cells, prioritizing constrained (low-degree) cells.
        starts: list[tuple[int, float, int]] = []
        for i in range(total_cells):
            if grid[i] != -1:
                continue
            mi = mirror_map[i]
            if i == mi or grid[mi] != -1:
                continue
            # Break mirror-start symmetry: consider i < mi to halve duplicate branches.
            if i > mi:
                continue
            deg = sum(1 for ni in nbrs[i] if grid[ni] == -1 and ni != mi)
            if deg == 0:
                if fill_all:
                    return False
                continue
            priority = 0 if deg == 1 else 1
            starts.append((priority, rng.random(), i))

        if not starts:
            return False
        starts.sort()

        # If there is a forced degree-1 empty cell in fill_all, start from it.
        if fill_all and starts[0][0] == 0:
            starts = starts[:1]
        else:
            starts = starts[: min(len(starts), 6)]

        for _deg, _r, start in starts:
            mstart = mirror_map[start]
            grid[start] = ci
            grid[mstart] = twin_ci
            path = [start]
            paths[p] = path
            if extend_pair(p, path, rem - 2):
                return True
            grid[start] = -1
            grid[mstart] = -1
            paths[p] = []
            if nodes > max_nodes:
                return False
        return False

    if not build_pair(0, usable):
        return None

    grid_2d = [[-1 if grid[r * cols + c] < 0 else grid[r * cols + c] for c in range(cols)] for r in range(rows)]
    endpoints: dict[int, tuple[Coord, Coord]] = {}
    for p in range(num_pairs):
        ci = 2 * p
        twin_ci = 2 * p + 1
        p_cells = paths[p]
        e0, e1 = p_cells[0], p_cells[-1]
        if e0 > e1:
            e0, e1 = e1, e0
        te0, te1 = mirror_map[e0], mirror_map[e1]
        if te0 > te1:
            te0, te1 = te1, te0
        endpoints[ci] = (divmod(e0, cols), divmod(e1, cols))
        endpoints[twin_ci] = (divmod(te0, cols), divmod(te1, cols))

    return grid_2d, endpoints


def generate_mirror_pack(
    output_path: Path,
    levels_per_axis: int = 6,
    rows: int = 6,
    cols: int = 6,
    seed: int = 20260401,
    title: str = "Mirror Symmetry",
    cache: CacheSession | None = None,
) -> list[dict]:
    """Generate and write a verified FLPK v2 Mirror Symmetry pack."""
    rng = random.Random(seed)
    levels: list[dict] = []
    seen_sigs: set[bytes | str] = set()
    owns_cache = cache is None
    session = (
        cache
        if cache is not None
        else CacheSession(pack_id=normalize_pack_id(output_path), replace_pack=True)
    )
    try:
        for axis in VALID_MIRROR_AXES:
            bkey = grid_board_key(rows, cols, fill_all=True, mode=f"mirror_{axis}")
            axis_levels: list[dict] = []
            attempts = 0
            max_attempts = levels_per_axis * 800
            while len(axis_levels) < levels_per_axis and attempts < max_attempts:
                attempts += 1
                num_colors = 6 if len(axis_levels) < (levels_per_axis * 2) // 3 else 8
                part = generate_partition_mirror(
                    rows=rows,
                    cols=cols,
                    num_colors=num_colors,
                    axis=axis,
                    fill_all=True,
                    forbid_self_touch=True,
                    min_path_len=3,
                    rng=rng,
                    max_nodes=8000,
                    require_midline_crossing=(axis == MIRROR_AXIS_ROT180),
                )
                if part is None:
                    continue
                sol, endpoints = part
                puzzle = endpoints_to_grid(rows, cols, endpoints)
                sig = canonical_endpoint_signature(rows, cols, endpoints)
                if sig in seen_sigs:
                    continue

                ok, _reason = verify_mirror_solution(sol, puzzle, rows, cols, axis)
                if not ok:
                    continue

                psig = canonical_grid_puzzle_sig(rows, cols, endpoints, mirror_axis=axis)
                verdict, _, _ = session.evaluate_solve(
                    bkey,
                    psig,
                    uniqueness="unique",
                    forbid_self_touch=True,
                    strict_unique=True,
                    max_solver_nodes=50000,
                )
                if verdict == "skip":
                    continue
                if verdict != "eligible":
                    sols_strict, _nodes, hit_limit = solve_puzzle_mirror(
                        rows,
                        cols,
                        endpoints,
                        axis=axis,
                        fill_all=True,
                        forbid_self_touch=True,
                        max_solutions=2,
                        max_nodes=50000,
                    )
                    if hit_limit or len(sols_strict) != 1:
                        session.record_solve(
                            bkey,
                            psig,
                            solutions_strict=len(sols_strict),
                            strict_capped=bool(hit_limit),
                            max_nodes=50000,
                        )
                        continue

                    sols_loose, _nodes2, hit_limit2 = solve_puzzle_mirror(
                        rows,
                        cols,
                        endpoints,
                        axis=axis,
                        fill_all=True,
                        forbid_self_touch=False,
                        max_solutions=2,
                        max_nodes=50000,
                    )
                    session.record_solve(
                        bkey,
                        psig,
                        solutions_strict=1,
                        solutions_loose=len(sols_loose),
                        loose_capped=bool(hit_limit2),
                        max_nodes=50000,
                    )
                    if hit_limit2 or len(sols_loose) != 1:
                        continue

                lvl: dict = {
                    "rows": rows,
                    "cols": cols,
                    "num_colors": num_colors,
                    "fill_all": True,
                    "forbid_self_touch": True,
                    "puzzle": puzzle,
                    "solutions": [sol],
                    "endpoints": {str(c): [[p1[0], p1[1]], [p2[0], p2[1]]] for c, (p1, p2) in endpoints.items()},
                    "mirror_axis": axis,
                    "extra_tlvs": [(TLV_MIRROR_AXIS, encode_mirror_axis_tlv(axis))],
                }
                ckey = canonical_corpus_dedupe_key(lvl)
                if session.has_emitted(ckey):
                    continue
                seen_sigs.add(sig)
                session.record_emitted(ckey)
                axis_levels.append(lvl)

            if len(axis_levels) < levels_per_axis:
                raise RuntimeError(
                    f"Only generated {len(axis_levels)}/{levels_per_axis} mirror levels for axis={axis}"
                )
            axis_levels.sort(key=compute_fun_score)
            levels.extend(axis_levels)
        if owns_cache and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(session.pack_id, session._session_emitted)
    finally:
        if owns_cache:
            session.close()

    pack_levels = [{k: v for k, v in lvl.items() if k != "mirror_axis"} for lvl in levels]
    raw = encode_pack_v2(pack_levels, title=title, fill_all=True, forbid_self_touch=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(output_path, "wb", compresslevel=9) as f:
        f.write(raw)
    return levels
