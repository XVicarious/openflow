"""Numbered Endpoints (exact path-length hints, FLPK v2 TLV 0x8C) solver, verifier, and generator.

Semantics:
- Length hints map ``color_id -> target_cell_count`` (``>= 2``, inclusive of both endpoints).
- Each hinted color's flow path must occupy *exactly* ``target_cell_count`` cells.
- Supports both ``fill_all=True`` and ``fill_all=False`` (partial-fill numbered deduction).
"""

from __future__ import annotations

import gzip
import random
import struct
from pathlib import Path
from typing import Any

from openflow.cache import (
    CacheSession,
    canonical_corpus_dedupe_key,
    canonical_grid_puzzle_sig,
    grid_board_key,
    normalize_pack_id,
)
from openflow.generators import generate_partition, generate_partition_rewire
from openflow.geometry import (
    Coord,
    _transform_coord,
    build_grid_neighbors,
    compute_level_metrics,
    endpoints_to_grid,
    normalize_blocked,
    normalize_walls,
    normalize_warps,
    verify_solution_paths,
)
from openflow.pack import compute_fun_score, encode_pack_v2
from openflow.solvers import solve_puzzle

TLV_LENGTH_HINTS = 0x8C


def normalize_length_hints(
    length_hints: object,
    num_colors: int | None = None,
    max_cells: int | None = None,
) -> dict[int, int]:
    """Normalize ``color_id -> target_cell_count`` hints (``target >= 2``, ``0 <= c < 126``)."""
    if not length_hints:
        return {}
    raw_items: list[tuple[object, object]]
    if isinstance(length_hints, dict):
        raw_items = list(length_hints.items())
    else:
        raw_items = list(length_hints)  # type: ignore[arg-type]

    out: dict[int, int] = {}
    for k, v in raw_items:
        cid = int(k)  # type: ignore[arg-type]
        target = int(v)  # type: ignore[arg-type]
        if cid < 0 or cid >= 126:
            continue
        if num_colors is not None and cid >= num_colors:
            continue
        if target < 2:
            continue
        if max_cells is not None and target > max_cells:
            continue
        out[cid] = target
    return {cid: out[cid] for cid in sorted(out)}


def encode_length_hints_tlv(length_hints: object) -> tuple[int, bytes]:
    """Pack length hints into FLPK v2 TLV ``0x8C`` ``(<B count + count * <BH)``."""
    norm = normalize_length_hints(length_hints)
    items = sorted(norm.items())
    payload = struct.pack("<B", len(items)) + b"".join(
        struct.pack("<BH", c, ln) for c, ln in items
    )
    return TLV_LENGTH_HINTS, payload


def decode_length_hints_tlv(payload: bytes) -> dict[int, int]:
    """Decode FLPK v2 TLV ``0x8C`` payload into sorted ``{color_id: target_cell_count}``."""
    if len(payload) < 1:
        raise ValueError("Truncated TLV_LENGTH_HINTS count")
    (count,) = struct.unpack_from("<B", payload, 0)
    expected = 1 + count * 3
    if len(payload) != expected:
        raise ValueError(
            f"Truncated TLV_LENGTH_HINTS payload: got {len(payload)} bytes, expected {expected}"
        )
    hints: dict[int, int] = {}
    for i in range(count):
        c, ln = struct.unpack_from("<BH", payload, 1 + i * 3)
        if c >= 126 or ln < 2:
            raise ValueError(f"Invalid TLV_LENGTH_HINTS entry: color={c}, len={ln}")
        hints[c] = ln
    return {c: hints[c] for c in sorted(hints)}


def verify_numbered_solution(
    sol: list[list[int]],
    puzzle: list[list[int]],
    rows: int,
    cols: int,
    length_hints: object,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> tuple[bool, str]:
    """Verify a Flow solution against numbered endpoint length-hint constraints."""
    ok, reason = verify_solution_paths(
        sol,
        puzzle,
        rows,
        cols,
        fill_all,
        forbid_self_touch,
        walls=walls,
        warps=warps,
        blocked=blocked,
    )
    if not ok:
        return False, reason

    hints = normalize_length_hints(length_hints)
    if not hints:
        return True, "ok"

    counts: dict[int, int] = {}
    for row in sol:
        for v in row:
            if v >= 0:
                counts[v] = counts.get(v, 0) + 1

    for col, target in hints.items():
        actual = counts.get(col, 0)
        if actual != target:
            return False, f"length_hint_mismatch_color_{col}:expected_{target}_got_{actual}"

    return True, "ok"


def solve_puzzle_numbered(
    rows: int,
    cols: int,
    endpoints: dict[int, tuple[Coord, Coord]],
    length_hints: object,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    max_solutions: int = 2,
    max_nodes: int = 150000,
    flood_prune: bool = True,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> tuple[list[list[list[int]]], int, bool]:
    """Solve a Flow puzzle with exact per-color cell-count hints using pruned flat 1D DFS.

    Both endpoints of every color are pre-placed, so each color starts with ``path_len = 2``.
    """
    total_cells = rows * cols
    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    nbrs = build_grid_neighbors(rows, cols, wall_set, warp_set, blocked_set)
    use_manhattan = not warp_set

    orig_colors = sorted(endpoints.keys())
    num_colors = len(orig_colors)
    color_to_ci = {orig_c: ci for ci, orig_c in enumerate(orig_colors)}

    hints = normalize_length_hints(length_hints)
    # If a hint references a color not present on the board, no solution can satisfy it.
    for h_col in hints:
        if h_col not in color_to_ci:
            return [], 0, False

    grid: list[int] = [-1] * total_cells
    for bi in blocked_set:
        grid[bi] = -2

    heads: list[int] = [0] * num_colors
    goals: list[int] = [0] * num_colors
    goal_rc: list[Coord] = [(0, 0)] * num_colors
    done: list[bool] = [False] * num_colors
    # Both endpoints are pre-placed so initial path_len is 2.
    path_len: list[int] = [2] * num_colors
    target_len: list[int] = [-1] * num_colors

    active_cells = total_cells - len(blocked_set)
    rem = active_cells - 2 * num_colors
    if rem < 0:
        return [], 0, False

    all_hinted = True
    remaining_needed = 0
    for ci, orig_c in enumerate(orig_colors):
        (sr, sc), (er, ec) = endpoints[orig_c]
        si = sr * cols + sc
        ei = er * cols + ec
        if si in blocked_set or ei in blocked_set:
            return [], 0, False
        grid[si] = ci
        grid[ei] = ci
        heads[ci] = si
        goals[ci] = ei
        goal_rc[ci] = (er, ec)
        t = hints.get(orig_c, -1)
        target_len[ci] = t
        if t != -1:
            if use_manhattan:
                d0 = abs(sr - er) + abs(sc - ec)
                if t < d0 + 1 or ((t - 1) & 1) != (d0 & 1):
                    return [], 0, False
            remaining_needed += t - 2
        else:
            all_hinted = False

    if remaining_needed > rem:
        return [], 0, False
    if fill_all and all_hinted and remaining_needed != rem:
        return [], 0, False

    row_of = [i // cols for i in range(total_cells)]
    col_of = [i % cols for i in range(total_cells)]
    active_count = num_colors
    visited: list[int] = [0] * total_cells
    stamp = 0
    solutions: list[list[list[int]]] = []
    seen: set[tuple[int, ...]] = set()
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
                elif val >= 0 and not done[val] and (ni == heads[val] or ni == goals[val]):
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
                    elif val >= 0 and not done[val] and (ni == heads[val] or ni == goals[val]):
                        touches_active = True
            if not touches_active:
                return True
        return False

    def dfs(last_placed: int) -> None:
        nonlocal nodes, hit_limit, rem, active_count, remaining_needed
        if len(solutions) >= max_solutions or hit_limit:
            return
        nodes += 1
        if nodes > max_nodes:
            hit_limit = True
            return

        if remaining_needed > rem:
            return

        if active_count == 0:
            if fill_all and rem != 0:
                return
            sig = tuple(grid)
            if sig not in seen:
                seen.add(sig)
                mapped = [v if v < 0 else orig_colors[v] for v in grid]
                solutions.append([mapped[r * cols : (r + 1) * cols] for r in range(rows)])
            return

        best_c = -1
        best_moves: list[int] = []
        best_score = (100, 1000)
        for c in range(num_colors):
            if done[c]:
                continue
            h = heads[c]
            g = goals[c]
            t = target_len[c]
            plen = path_len[c]
            gr, gc = goal_rc[c]
            mv: list[int] = []
            for ni in nbrs[h]:
                if ni == g:
                    if t != -1 and plen != t:
                        continue
                elif grid[ni] == -1:
                    if t != -1:
                        new_len = plen + 1
                        if new_len > t:
                            continue
                        if use_manhattan:
                            dist = abs(row_of[ni] - gr) + abs(col_of[ni] - gc)
                            needed_after = t - new_len
                            if needed_after < dist - 1 or ((needed_after ^ (dist - 1)) & 1):
                                continue
                        elif new_len == t and g not in nbrs[ni]:
                            continue
                else:
                    continue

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
            slack = (t - plen) if t != -1 else 999
            score = (n_mv, slack)
            if score < best_score:
                best_score = score
                best_c = c
                best_moves = mv

        if has_dead_end(last_placed):
            return

        prev_head = heads[best_c]
        goal = goals[best_c]
        has_hint = target_len[best_c] != -1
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
                path_len[best_c] += 1
                if has_hint:
                    remaining_needed -= 1
                heads[best_c] = ni
                dfs(ni)
                heads[best_c] = prev_head
                if has_hint:
                    remaining_needed += 1
                path_len[best_c] -= 1
                rem += 1
                grid[ni] = -1
            if len(solutions) >= max_solutions or hit_limit:
                return

    dfs(-1)
    return solutions, nodes, hit_limit


def _color_lengths(sol: list[list[int]]) -> dict[int, int]:
    counts: dict[int, int] = {}
    for row in sol:
        for v in row:
            if v >= 0:
                counts[v] = counts.get(v, 0) + 1
    return {c: counts[c] for c in sorted(counts)}


def _trim_partition_to_partial(
    sol: list[list[int]],
    endpoints: dict[int, tuple[Coord, Coord]],
    rows: int,
    cols: int,
    target_empty: int,
    min_path_len: int,
    rng: random.Random,
) -> tuple[list[list[int]], dict[int, tuple[Coord, Coord]]] | None:
    """Trim endpoint cells from a full non-self-touching partition to leave exact empty cells."""
    nbrs = build_grid_neighbors(rows, cols)
    paths: dict[int, list[int]] = {}
    for col, (s, e) in endpoints.items():
        si = s[0] * cols + s[1]
        ei = e[0] * cols + e[1]
        cells = {r * cols + c for r in range(rows) for c in range(cols) if sol[r][c] == col}
        path = [si]
        prev = -1
        cur = si
        while cur != ei:
            cands = [v for v in nbrs[cur] if v in cells and v != prev]
            if len(cands) != 1:
                return None
            nxt = cands[0]
            path.append(nxt)
            prev, cur = cur, nxt
        paths[col] = path

    grid = [row[:] for row in sol]
    removed = 0
    while removed < target_empty:
        eligible = [c for c, p in paths.items() if len(p) > min_path_len]
        if not eligible:
            break
        c = eligible[int(rng.random() * len(eligible))]
        p = paths[c]
        cell = p.pop(0) if rng.random() < 0.5 else p.pop()
        r, col_i = divmod(cell, cols)
        grid[r][col_i] = -1
        removed += 1

    new_endpoints: dict[int, tuple[Coord, Coord]] = {
        c: (divmod(p[0], cols), divmod(p[-1], cols)) for c, p in paths.items()
    }
    return grid, new_endpoints


def generate_numbered_puzzle(
    rows: int,
    cols: int,
    num_colors: int,
    rng: random.Random | None = None,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    min_path_len: int = 3,
    max_path_len: int | None = None,
    require_hints_for_uniqueness: bool = False,
    strict_unique: bool = True,
    min_empty_cells: int = 3,
    max_empty_cells: int | None = None,
    max_attempts: int = 400,
    max_nodes: int = 100000,
    cache: CacheSession | None = None,
) -> dict[str, Any] | None:
    """Generate a unique Numbered Endpoints puzzle (supporting both fill_all=True and False)."""
    rgen = rng if rng is not None else random.Random()
    total_cells = rows * cols
    max_emp = max_empty_cells if max_empty_cells is not None else max(min_empty_cells, total_cells // 3)
    check_nst = False if (strict_unique and forbid_self_touch) else forbid_self_touch
    bkey = (
        grid_board_key(rows, cols, fill_all=fill_all, mode="numbered")
        if cache is not None
        else b""
    )

    for _ in range(max_attempts):
        part = None
        if rows * cols >= 16:
            full_part, _, _ = generate_partition_rewire(
                rows,
                cols,
                num_colors,
                fill_all=True,
                forbid_self_touch=forbid_self_touch,
                min_path_len=min_path_len,
                max_path_len=max_path_len if fill_all else None,
                rng=rgen,
            )
            if full_part is not None:
                if fill_all:
                    part = full_part
                else:
                    target_emp = rgen.randint(min_empty_cells, max_emp)
                    part = _trim_partition_to_partial(
                        full_part[0],
                        full_part[1],
                        rows,
                        cols,
                        target_emp,
                        min_path_len,
                        rgen,
                    )
        if part is None:
            part, _, _ = generate_partition(
                rows,
                cols,
                num_colors,
                fill_all=fill_all,
                forbid_self_touch=forbid_self_touch,
                min_path_len=min_path_len,
                max_path_len=max_path_len,
                rng=rgen,
                max_nodes=max_nodes,
            )
        if part is None:
            continue
        sol, endpoints = part
        empty_cnt = sum(1 for row in sol for v in row if v < 0)
        if not fill_all and not (min_empty_cells <= empty_cnt <= max_emp):
            continue
        if max_path_len is not None:
            lens = _color_lengths(sol)
            if any(ln > max_path_len for ln in lens.values()):
                continue

        puzzle = endpoints_to_grid(rows, cols, endpoints)
        full_hints = _color_lengths(sol)

        if require_hints_for_uniqueness:
            base_sols, _, base_hit = solve_puzzle(
                rows,
                cols,
                endpoints,
                fill_all=fill_all,
                forbid_self_touch=check_nst,
                max_solutions=2,
                max_nodes=min(max_nodes, 40000),
            )
            if base_hit or len(base_sols) < 2:
                continue

        psig = (
            canonical_grid_puzzle_sig(rows, cols, endpoints, length_hints=full_hints)
            if cache is not None
            else b""
        )
        nodes = 0
        need_solve = True
        if cache is not None:
            verdict, _, _ = cache.evaluate_solve(
                bkey,
                psig,
                uniqueness="unique",
                forbid_self_touch=forbid_self_touch,
                strict_unique=strict_unique,
                max_solver_nodes=max_nodes,
            )
            if verdict == "skip":
                continue
            if verdict == "eligible":
                need_solve = False

        if need_solve:
            sols, nodes, hit = solve_puzzle_numbered(
                rows,
                cols,
                endpoints,
                full_hints,
                fill_all=fill_all,
                forbid_self_touch=forbid_self_touch,
                max_solutions=2,
                max_nodes=max_nodes,
            )
            s_strict = len(sols) if forbid_self_touch else -1
            c_strict = bool(hit) if forbid_self_touch else False
            s_loose = -1 if forbid_self_touch else len(sols)
            c_loose = False if forbid_self_touch else bool(hit)
            if not hit and len(sols) == 1 and strict_unique and forbid_self_touch:
                strict_sols, _, strict_hit = solve_puzzle_numbered(
                    rows,
                    cols,
                    endpoints,
                    full_hints,
                    fill_all=fill_all,
                    forbid_self_touch=False,
                    max_solutions=2,
                    max_nodes=max_nodes,
                )
                s_loose = len(strict_sols)
                c_loose = bool(strict_hit)
            if cache is not None:
                cache.record_solve(
                    bkey,
                    psig,
                    solutions_strict=s_strict,
                    solutions_loose=s_loose,
                    strict_capped=c_strict,
                    loose_capped=c_loose,
                    max_nodes=max_nodes,
                )
            if hit or len(sols) != 1 or sols[0] != sol:
                continue
            if strict_unique and forbid_self_touch and (c_loose or s_loose != 1):
                continue

        ok, _ = verify_numbered_solution(
            sol,
            puzzle,
            rows,
            cols,
            full_hints,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
        )
        if not ok:
            continue

        lvl: dict[str, Any] = {
            "rows": rows,
            "cols": cols,
            "num_colors": num_colors,
            "fill_all": fill_all,
            "forbid_self_touch": forbid_self_touch,
            "endpoints": endpoints,
            "puzzle": puzzle,
            "solutions": [sol],
            "length_hints": full_hints,
        }
        m = compute_level_metrics(lvl)
        fscore = round(compute_fun_score(lvl) + 0.5 * len(full_hints), 2)
        lvl["metrics"] = {
            "total_turns": int(m["turn_count"]),
            "solver_nodes": int(nodes),
            "fun_score": fscore,
        }
        return lvl

    return None


def _canonical_numbered_key(
    puzzle: list[list[int]],
    length_hints: dict[int, int],
    fill_all: bool,
    rows: int,
    cols: int,
) -> tuple[object, ...]:
    """D4 + color-relabeling canonical signature including per-color length hints and fill_all."""
    transforms = range(8) if rows == cols else (0, 2, 4, 5)
    best: tuple[object, ...] | None = None
    for t in transforms:
        remap: dict[int, int] = {}
        nxt = 0
        canon_rows: list[tuple[int, ...]] = []
        for r in range(rows):
            row_vals: list[int] = []
            for c in range(cols):
                sr, sc = _transform_coord(r, c, rows, cols, t)
                v = puzzle[sr][sc]
                if v < 0:
                    row_vals.append(-1)
                else:
                    if v not in remap:
                        remap[v] = nxt
                        nxt += 1
                    row_vals.append(remap[v])
            canon_rows.append(tuple(row_vals))
        t_hints = tuple(
            sorted((remap[c], ln) for c, ln in length_hints.items() if c in remap)
        )
        cand = (int(fill_all), tuple(canon_rows), t_hints)
        if best is None or cand < best:
            best = cand
    assert best is not None
    return best


def build_numbered_pack(
    out_path: Path | None = None,
    fill_all_count: int = 10,
    partial_count: int = 10,
    seed: int = 20260812,
    cache: CacheSession | None = None,
) -> bytes:
    """Generate and encode the 20-level 6x6 Numbered Endpoints FLPK v2 pack.

    Mixes ``fill_all=True`` and per-level ``fill_all=False`` numbered deduction levels.
    """
    rng = random.Random(seed)
    levels: list[dict[str, Any]] = []
    seen_keys: set[tuple[object, ...]] = set()
    pid = normalize_pack_id(out_path) if out_path is not None else "numbered-6x6"
    owns_cache = cache is None
    session = cache if cache is not None else CacheSession(pack_id=pid, replace_pack=True)
    try:
        # Part 1: fill_all=True numbered levels.
        full_colors = (4, 5, 5, 6)
        attempts = 0
        while len(levels) < fill_all_count and attempts < fill_all_count * 80:
            attempts += 1
            num_colors = full_colors[len(levels) % len(full_colors)]
            lvl = generate_numbered_puzzle(
                6,
                6,
                num_colors,
                rng=rng,
                fill_all=True,
                forbid_self_touch=True,
                min_path_len=3,
                require_hints_for_uniqueness=True,
                strict_unique=True,
                max_attempts=60,
                cache=session,
            )
            if lvl is None:
                continue
            key = _canonical_numbered_key(lvl["puzzle"], lvl["length_hints"], True, 6, 6)
            ckey = canonical_corpus_dedupe_key(lvl)
            if key in seen_keys or session.has_emitted(ckey):
                continue
            seen_keys.add(key)
            session.record_emitted(ckey)
            levels.append(lvl)

        if len(levels) != fill_all_count:
            raise RuntimeError(f"Generated only {len(levels)}/{fill_all_count} fill_all=True numbered levels")

        # Part 2: per-level fill_all=False numbered deduction levels.
        partial_colors = (5, 5, 6, 6)
        partial_added = 0
        attempts = 0
        while partial_added < partial_count and attempts < partial_count * 120:
            attempts += 1
            num_colors = partial_colors[partial_added % len(partial_colors)]
            lvl = generate_numbered_puzzle(
                6,
                6,
                num_colors,
                rng=rng,
                fill_all=False,
                forbid_self_touch=True,
                min_path_len=3,
                max_path_len=8,
                require_hints_for_uniqueness=True,
                strict_unique=True,
                min_empty_cells=3,
                max_empty_cells=10,
                max_attempts=80,
                cache=session,
            )
            if lvl is None:
                continue
            key = _canonical_numbered_key(lvl["puzzle"], lvl["length_hints"], False, 6, 6)
            ckey = canonical_corpus_dedupe_key(lvl)
            if key in seen_keys or session.has_emitted(ckey):
                continue
            seen_keys.add(key)
            session.record_emitted(ckey)
            levels.append(lvl)
            partial_added += 1

        if partial_added != partial_count:
            raise RuntimeError(
                f"Generated only {partial_added}/{partial_count} fill_all=False numbered levels"
            )
        if owns_cache and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(session.pack_id, session._session_emitted)
    finally:
        if owns_cache:
            session.close()

    levels.sort(key=lambda item: float(item["metrics"]["fun_score"]))
    pack_levels: list[dict[str, Any]] = []
    for lvl in levels:
        tlv = encode_length_hints_tlv(lvl["length_hints"])
        pack_levels.append(
            {
                "rows": lvl["rows"],
                "cols": lvl["cols"],
                "num_colors": lvl["num_colors"],
                "fill_all": lvl["fill_all"],
                "forbid_self_touch": lvl["forbid_self_touch"],
                "puzzle": lvl["puzzle"],
                "solutions": lvl["solutions"],
                "metrics": lvl["metrics"],
                "extra_tlvs": [tlv],
            }
        )

    raw = encode_pack_v2(
        pack_levels,
        title="Numbered Endpoints",
        fill_all=True,
        forbid_self_touch=True,
        category="novel",
        tags=["numbered", "length-hints", "deduction", "6x6"],
    )
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(out_path, "wb", compresslevel=9) as f:
            f.write(raw)
    return raw


if __name__ == "__main__":
    default_out = Path(__file__).resolve().parent.parent / "packs" / "numbered-6x6.flp.gz"
    raw_bytes = build_numbered_pack(default_out)
    print(f"Wrote {default_out} ({len(raw_bytes):,} raw bytes, {default_out.stat().st_size:,} gz bytes)")
