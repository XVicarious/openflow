"""Color-shift Prism Nodes mode (TLV 0x8D): paths must pass through their assigned prism cell."""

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
from openflow.generators import generate_partition, generate_partition_rewire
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
from openflow.pack import TLV_PRISM_NODES, compute_fun_score, encode_pack_v2
from openflow.solvers import solve_puzzle

PRISM_ENTRY_STRUCT = struct.Struct("<HBB")
MAX_PALETTE_COLORS = 16


def encode_prism_nodes_tlv(prism_nodes: list[tuple[int, int, int]]) -> bytes:
    """Encode prism nodes as <B count + count * <HBB (prism_cell, color_ep0, color_ep1) sorted by cell."""
    ordered = sorted(
        ((int(cell), int(c0), int(c1)) for cell, c0, c1 in prism_nodes),
        key=lambda item: item[0],
    )
    if len(ordered) > 255:
        raise ValueError(f"Too many prism nodes: {len(ordered)} > 255")
    out = bytearray(struct.pack("<B", len(ordered)))
    for cell, c0, c1 in ordered:
        if not (0 <= cell <= 0xFFFF):
            raise ValueError(f"Prism cell index out of uint16 range: {cell}")
        if not (0 <= c0 <= 0xFF and 0 <= c1 <= 0xFF):
            raise ValueError(f"Prism color id out of byte range: ({c0}, {c1})")
        out.extend(PRISM_ENTRY_STRUCT.pack(cell, c0, c1))
    return bytes(out)


def decode_prism_nodes_tlv(payload: bytes) -> list[tuple[int, int, int]]:
    """Decode TLV_PRISM_NODES (<B count + count * <HBB) with strict bounds checking."""
    if len(payload) < 1:
        raise ValueError("Truncated TLV_PRISM_NODES count")
    (count,) = struct.unpack_from("<B", payload, 0)
    expected = 1 + count * PRISM_ENTRY_STRUCT.size
    if len(payload) != expected:
        raise ValueError(
            f"Truncated TLV_PRISM_NODES payload: got {len(payload)} bytes, expected {expected}"
        )
    out: list[tuple[int, int, int]] = []
    pos = 1
    for _ in range(count):
        cell, c0, c1 = PRISM_ENTRY_STRUCT.unpack_from(payload, pos)
        pos += PRISM_ENTRY_STRUCT.size
        out.append((cell, c0, c1))
    return out


def normalize_prism_nodes(
    prism_nodes: object,
    rows: int,
    cols: int,
    num_colors: int | None = None,
) -> list[tuple[int, int, int]]:
    """Validate and sort prism nodes by prism_cell ascending."""
    if not prism_nodes:
        return []
    total_cells = rows * cols
    seen_cells: set[int] = set()
    seen_c0: set[int] = set()
    seen_c1: set[int] = set()
    normalized: list[tuple[int, int, int]] = []

    for item in prism_nodes:  # type: ignore[union-attr]
        raw_cell, raw_c0, raw_c1 = item
        if isinstance(raw_cell, (list, tuple)):
            if len(raw_cell) != 2:
                raise ValueError(f"Invalid prism cell coordinate: {raw_cell!r}")
            r, c = int(raw_cell[0]), int(raw_cell[1])
            if not (0 <= r < rows and 0 <= c < cols):
                raise ValueError(f"Prism cell ({r}, {c}) out of bounds for {rows}x{cols}")
            cell = r * cols + c
        else:
            cell = int(raw_cell)
            if not (0 <= cell < total_cells):
                raise ValueError(f"Prism cell {cell} out of bounds for {rows}x{cols}")

        c0 = int(raw_c0)
        c1 = int(raw_c1)
        if c0 < 0 or c1 < 0 or c0 == c1:
            raise ValueError(f"Invalid prism color pair ({c0}, {c1})")
        if c1 >= MAX_PALETTE_COLORS:
            raise ValueError(f"Shifted color_ep1={c1} must be < {MAX_PALETTE_COLORS}")
        if num_colors is not None:
            if not (0 <= c0 < num_colors):
                raise ValueError(f"Base color_ep0={c0} out of range [0, {num_colors})")
            if c1 < num_colors:
                raise ValueError(
                    f"Shifted color_ep1={c1} must be an unused palette color >= num_colors ({num_colors})"
                )
        if cell in seen_cells:
            raise ValueError(f"Duplicate prism cell: {cell}")
        if c0 in seen_c0:
            raise ValueError(f"Duplicate prism base color_ep0: {c0}")
        if c1 in seen_c1:
            raise ValueError(f"Duplicate prism shifted color_ep1: {c1}")
        seen_cells.add(cell)
        seen_c0.add(c0)
        seen_c1.add(c1)
        normalized.append((cell, c0, c1))

    normalized.sort(key=lambda entry: entry[0])
    return normalized


def verify_prism_solution(
    sol: list[list[int]],
    puzzle: list[list[int]],
    rows: int,
    cols: int,
    prism_nodes: object,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> tuple[bool, str]:
    """Verify standard Flow solution plus prism color-shift constraints.

    Each shifted path is encoded in sol/puzzle under color_ep0 (smaller flat-index
    endpoint has color_ep0, larger flat-index endpoint shifts to unused color_ep1),
    and color_ep0's path must pass through prism_cell.
    """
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

    puzzle_eps: dict[int, list[int]] = {}
    for r in range(rows):
        for c in range(cols):
            v = puzzle[r][c]
            if v >= 0:
                puzzle_eps.setdefault(v, []).append(r * cols + c)

    num_colors = len(puzzle_eps)
    try:
        prisms = normalize_prism_nodes(prism_nodes, rows, cols, num_colors=num_colors)
    except ValueError as exc:
        return False, f"invalid_prism_nodes:{exc}"

    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    for cell, c0, c1 in prisms:
        if cell in blocked_set:
            return False, f"prism_on_blocked_cell@{cell}"
        pr, pc = divmod(cell, cols)
        if puzzle[pr][pc] != -1:
            return False, f"prism_on_endpoint_cell@{cell}"
        if c0 not in puzzle_eps:
            return False, f"prism_unknown_color_{c0}"
        if c1 in puzzle_eps:
            return False, f"prism_shifted_color_already_used_{c1}"
        if sol[pr][pc] != c0:
            return False, f"prism_missed_by_color_{c0}@{cell}"

    return True, "ok"


def solve_puzzle_prism(
    rows: int,
    cols: int,
    endpoints: dict[int, tuple[Coord, Coord]],
    prism_nodes: object,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    max_solutions: int = 2,
    max_nodes: int = 150000,
    flood_prune: bool = True,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> tuple[list[list[list[int]]], int, bool]:
    """Exact backtracking solver requiring every color_ep0 path to pass through its prism_cell."""
    total_cells = rows * cols
    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    nbrs = build_grid_neighbors(rows, cols, wall_set, warp_set, blocked_set)

    orig_colors = sorted(endpoints.keys())
    num_colors = len(orig_colors)
    color_to_ci = {orig_c: ci for ci, orig_c in enumerate(orig_colors)}

    try:
        prisms = normalize_prism_nodes(prism_nodes, rows, cols, num_colors=num_colors)
    except ValueError:
        return [], 0, False

    grid: list[int] = [-1] * total_cells
    for bi in blocked_set:
        grid[bi] = -2

    heads: list[int] = [0] * num_colors
    goals: list[int] = [0] * num_colors
    done: list[bool] = [False] * num_colors
    ep_cells: set[int] = set()

    for ci, orig_c in enumerate(orig_colors):
        (sr, sc), (er, ec) = endpoints[orig_c]
        si = sr * cols + sc
        ei = er * cols + ec
        if si > ei:
            si, ei = ei, si
        if si in blocked_set or ei in blocked_set:
            return [], 0, False
        grid[si] = ci
        grid[ei] = ci
        heads[ci] = si
        goals[ci] = ei
        ep_cells.add(si)
        ep_cells.add(ei)

    prism_owner: list[int] = [-1] * total_cells
    color_prism: list[int] = [-1] * num_colors
    for cell, c0, _c1 in prisms:
        if cell in blocked_set or cell in ep_cells or c0 not in color_to_ci:
            return [], 0, False
        ci = color_to_ci[c0]
        prism_owner[cell] = ci
        color_prism[ci] = cell

    rem = total_cells - len(blocked_set) - 2 * num_colors
    active_count = num_colors
    visited: list[int] = [0] * total_cells
    stamp = 0
    solutions: list[list[list[int]]] = []
    seen: set[tuple[int, ...]] = set()
    nodes = 0
    hit_limit = False

    def has_dead_end(last_placed: int) -> bool:
        nonlocal stamp
        # Always check unvisited prism cells even when fill_all is False.
        for ci in range(num_colors):
            pc = color_prism[ci]
            if pc == -1:
                continue
            if grid[pc] == ci:
                continue
            if done[ci]:
                return True
            deg = 0
            for ni in nbrs[pc]:
                val = grid[ni]
                if val == -1:
                    if prism_owner[ni] == -1 or prism_owner[ni] == ci:
                        deg += 1
                elif val == ci and (ni == heads[ci] or ni == goals[ci]):
                    deg += 1
            if deg < 2:
                return True

        if not fill_all:
            return False

        for i in range(total_cells):
            if grid[i] != -1:
                continue
            owner = prism_owner[i]
            if owner != -1:
                continue  # Already checked with stricter prism degree above.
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
            for ci in range(num_colors):
                pc = color_prism[ci]
                if pc != -1 and grid[pc] != ci:
                    return
            sig = tuple(grid)
            if sig not in seen:
                seen.add(sig)
                mapped = [-1 if v < 0 else orig_colors[v] for v in grid]
                solutions.append([mapped[r * cols : (r + 1) * cols] for r in range(rows)])
            return

        best_c = -1
        best_moves: list[int] = []
        best_len = 999
        for c in range(num_colors):
            if done[c]:
                continue
            h = heads[c]
            g = goals[c]
            req_prism = color_prism[c]
            prism_visited = req_prism == -1 or grid[req_prism] == c
            mv: list[int] = []
            for ni in nbrs[h]:
                if ni == g:
                    if not prism_visited:
                        continue
                elif grid[ni] == -1:
                    owner = prism_owner[ni]
                    if owner != -1 and owner != c:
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


def _canonicalize_endpoints(
    endpoints: dict[int, tuple[Coord, Coord]],
    cols: int,
) -> dict[int, tuple[Coord, Coord]]:
    """Order each color's endpoint pair so endpoints[c][0] has smaller flat index."""
    out: dict[int, tuple[Coord, Coord]] = {}
    for c, (p1, p2) in endpoints.items():
        u1 = p1[0] * cols + p1[1]
        u2 = p2[0] * cols + p2[1]
        out[c] = (p1, p2) if u1 < u2 else (p2, p1)
    return out


def generate_prism_puzzle(
    rows: int,
    cols: int,
    num_colors: int,
    rng: random.Random,
    min_prisms: int = 1,
    max_prisms: int = 3,
    min_path_len: int = 3,
    require_prism_disambiguation: bool = True,
    max_attempts: int = 300,
    cache: CacheSession | None = None,
) -> dict | None:
    """Generate a strictly unique Color Prisms puzzle on a rows x cols grid."""
    if num_colors < 2 or num_colors >= MAX_PALETTE_COLORS:
        raise ValueError(f"num_colors must be in [2, {MAX_PALETTE_COLORS - 1}]")
    max_allowed_prisms = min(max_prisms, num_colors, MAX_PALETTE_COLORS - num_colors)
    if max_allowed_prisms < 1 or min_prisms < 1 or min_prisms > max_allowed_prisms:
        raise ValueError("Invalid prism count bounds for available palette colors")
    bkey = grid_board_key(rows, cols, fill_all=True, mode="prism") if cache is not None else b""

    for attempt in range(max_attempts):
        part, _gen_nodes, _gen_capped = generate_partition_rewire(
            rows=rows,
            cols=cols,
            num_colors=num_colors,
            fill_all=True,
            forbid_self_touch=True,
            min_path_len=min_path_len,
            max_path_len=None,
            rng=rng,
        )
        if part is None and attempt % 5 == 0:
            part, _gen_nodes, _gen_capped = generate_partition(
                rows=rows,
                cols=cols,
                num_colors=num_colors,
                fill_all=True,
                forbid_self_touch=True,
                min_path_len=min_path_len,
                max_path_len=None,
                rng=rng,
                max_nodes=8000,
            )
        if part is None:
            continue
        sol, raw_eps = part
        endpoints = _canonicalize_endpoints(raw_eps, cols)
        puzzle = endpoints_to_grid(rows, cols, endpoints)

        # Find interior cells per color.
        interior_by_color: dict[int, list[int]] = {c: [] for c in range(num_colors)}
        for r in range(rows):
            for c in range(cols):
                col = sol[r][c]
                if col >= 0 and puzzle[r][c] == -1:
                    interior_by_color[col].append(r * cols + c)

        base_sols, _nodes, hit_limit = solve_puzzle(
            rows,
            cols,
            endpoints,
            fill_all=True,
            forbid_self_touch=True,
            max_solutions=2,
            max_nodes=15000,
        )
        if hit_limit or not base_sols:
            continue

        alt_sol: list[list[int]] | None = None
        if len(base_sols) >= 2:
            alt_sol = base_sols[1] if base_sols[0] == sol else base_sols[0]
        else:
            loose_sols, _ln, lhit = solve_puzzle(
                rows,
                cols,
                endpoints,
                fill_all=True,
                forbid_self_touch=False,
                max_solutions=2,
                max_nodes=15000,
            )
            if not lhit and len(loose_sols) >= 2:
                alt_sol = loose_sols[1] if loose_sols[0] == sol else loose_sols[0]

        chosen_prisms: list[tuple[int, int, int]] = []
        used_base_colors: set[int] = set()
        next_shifted_color = num_colors

        if alt_sol is not None:
            # Iteratively add prism nodes at distinguishing cells until unique under both modes.
            cur_alt: list[list[int]] | None = alt_sol
            while cur_alt is not None and len(chosen_prisms) < max_allowed_prisms:
                diff_cells = [
                    r * cols + c
                    for r in range(rows)
                    for c in range(cols)
                    if puzzle[r][c] == -1
                    and sol[r][c] != cur_alt[r][c]
                    and sol[r][c] not in used_base_colors
                ]
                if not diff_cells:
                    break
                cell = rng.choice(diff_cells)
                c0 = sol[cell // cols][cell % cols]
                chosen_prisms.append((cell, c0, next_shifted_color))
                used_base_colors.add(c0)
                next_shifted_color += 1

                p_sols, _pn, p_hit = solve_puzzle_prism(
                    rows,
                    cols,
                    endpoints,
                    chosen_prisms,
                    fill_all=True,
                    forbid_self_touch=False,
                    max_solutions=2,
                    max_nodes=20000,
                )
                if p_hit or not p_sols:
                    chosen_prisms = []
                    break
                if len(p_sols) == 1:
                    break
                cur_alt = p_sols[1] if p_sols[0] == sol else p_sols[0]
        elif not require_prism_disambiguation:
            eligible = [c for c, cells in interior_by_color.items() if cells]
            if not eligible:
                continue
            rng.shuffle(eligible)
            k = min(max_allowed_prisms, len(eligible), rng.randint(1, max_allowed_prisms))
            for c0 in eligible[:k]:
                cell = rng.choice(interior_by_color[c0])
                chosen_prisms.append((cell, c0, next_shifted_color))
                next_shifted_color += 1
        else:
            continue

        if not chosen_prisms:
            continue

        # Top up to min_prisms on distinct remaining colors if requested.
        if len(chosen_prisms) < min_prisms:
            extra_colors = [
                c
                for c, cells in interior_by_color.items()
                if c not in used_base_colors and cells
            ]
            rng.shuffle(extra_colors)
            for c0 in extra_colors:
                if len(chosen_prisms) >= min_prisms:
                    break
                cell = rng.choice(interior_by_color[c0])
                chosen_prisms.append((cell, c0, next_shifted_color))
                used_base_colors.add(c0)
                next_shifted_color += 1
            if len(chosen_prisms) < min_prisms:
                continue

        chosen_prisms.sort(key=lambda item: item[0])
        ok, _reason = verify_prism_solution(sol, puzzle, rows, cols, chosen_prisms)
        if not ok:
            continue

        psig = (
            canonical_grid_puzzle_sig(rows, cols, endpoints, prism_nodes=chosen_prisms)
            if cache is not None
            else b""
        )
        need_solve = True
        if cache is not None:
            verdict, _, _ = cache.evaluate_solve(
                bkey,
                psig,
                uniqueness="unique",
                forbid_self_touch=True,
                strict_unique=True,
                max_solver_nodes=20000,
            )
            if verdict == "skip":
                continue
            if verdict == "eligible":
                need_solve = False

        if need_solve:
            sols_strict, _n1, h1 = solve_puzzle_prism(
                rows,
                cols,
                endpoints,
                chosen_prisms,
                fill_all=True,
                forbid_self_touch=True,
                max_solutions=2,
                max_nodes=20000,
            )
            if h1 or len(sols_strict) != 1 or sols_strict[0] != sol:
                if cache is not None:
                    cache.record_solve(
                        bkey,
                        psig,
                        solutions_strict=len(sols_strict),
                        strict_capped=bool(h1),
                        max_nodes=20000,
                    )
                continue

            sols_loose, _n2, h2 = solve_puzzle_prism(
                rows,
                cols,
                endpoints,
                chosen_prisms,
                fill_all=True,
                forbid_self_touch=False,
                max_solutions=2,
                max_nodes=20000,
            )
            if cache is not None:
                cache.record_solve(
                    bkey,
                    psig,
                    solutions_strict=1,
                    solutions_loose=len(sols_loose),
                    loose_capped=bool(h2),
                    max_nodes=20000,
                )
            if h2 or len(sols_loose) != 1:
                continue

        return {
            "rows": rows,
            "cols": cols,
            "num_colors": num_colors,
            "fill_all": True,
            "forbid_self_touch": True,
            "puzzle": puzzle,
            "solutions": [sol],
            "endpoints": {
                str(c): [[p1[0], p1[1]], [p2[0], p2[1]]] for c, (p1, p2) in endpoints.items()
            },
            "prism_nodes": chosen_prisms,
            "extra_tlvs": [(TLV_PRISM_NODES, encode_prism_nodes_tlv(chosen_prisms))],
        }
    return None


def generate_prism_pack(
    output_path: Path,
    count: int = 15,
    rows: int = 6,
    cols: int = 6,
    seed: int = 20260402,
    title: str = "Color Prisms",
    cache: CacheSession | None = None,
) -> list[dict]:
    """Generate and write a verified FLPK v2 Color Prisms pack."""
    rng = random.Random(seed)
    levels: list[dict] = []
    seen_sigs: set[bytes | str] = set()
    color_cycle = [4, 5, 5, 6, 5]
    owns_cache = cache is None
    session = (
        cache
        if cache is not None
        else CacheSession(pack_id=normalize_pack_id(output_path), replace_pack=True)
    )
    try:
        attempts = 0
        max_attempts = count * 80
        while len(levels) < count and attempts < max_attempts:
            num_colors = color_cycle[attempts % len(color_cycle)]
            attempts += 1
            lvl = generate_prism_puzzle(
                rows=rows,
                cols=cols,
                num_colors=num_colors,
                rng=rng,
                min_prisms=1 if len(levels) < (count // 2) else 2,
                max_prisms=3,
                min_path_len=3,
                require_prism_disambiguation=True,
                max_attempts=40,
                cache=session,
            )
            if lvl is None:
                continue
            eps: dict[int, tuple[Coord, Coord]] = {
                int(k): ((int(v[0][0]), int(v[0][1])), (int(v[1][0]), int(v[1][1])))
                for k, v in lvl["endpoints"].items()
            }
            sig = canonical_endpoint_signature(rows, cols, eps)
            ckey = canonical_corpus_dedupe_key(lvl)
            if sig in seen_sigs or session.has_emitted(ckey):
                continue
            seen_sigs.add(sig)
            session.record_emitted(ckey)
            levels.append(lvl)

        if len(levels) < count:
            raise RuntimeError(f"Only generated {len(levels)}/{count} Color Prisms levels")
        if owns_cache and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(session.pack_id, session._session_emitted)
    finally:
        if owns_cache:
            session.close()

    levels.sort(key=lambda item: compute_fun_score(item) + 1.5 * len(item["prism_nodes"]))
    pack_levels = [{k: v for k, v in lvl.items() if k != "prism_nodes"} for lvl in levels]
    raw = encode_pack_v2(pack_levels, title=title, fill_all=True, forbid_self_touch=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(output_path, "wb", compresslevel=9) as f:
        f.write(raw)
    return levels
