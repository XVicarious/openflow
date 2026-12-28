"""Tests for large board scramble generators, partial-fill unique generator, and generated FLPK v2 packs."""

from __future__ import annotations

import gzip
import random
import subprocess
import sys
from pathlib import Path

import pytest

from openflow.geometry import Coord, verify_solution_paths
from openflow.graph_shapes import (
    build_cube6_board,
    build_ring_board,
    build_torus3d_board,
    canon_hex_d6,
    solve_graph_puzzle_sat,
    verify_graph_solution,
)
from openflow.large_boards import (
    build_hex_r5_board,
    generate_graph_puzzle_scramble,
    generate_unique_graph_puzzle_scramble,
    graph_level_to_pack_dict,
)
from openflow.pack import (
    EMPTY_BYTE,
    ENDPOINT_BIT,
    TLV_TOPO_MESH3D,
    VERSION_V2,
    VOID_BYTE,
    _decode_pack_to_dicts,
    compute_fun_score,
    decode_pack,
    encode_pack_v2,
)
from openflow.partial_fill import generate_partition_partial_unique
from openflow.solvers import sat_available, solve_puzzle_sat

PACKS_DIR = Path(__file__).resolve().parent.parent / "packs"
SAT_REQUIRED = pytest.mark.skipif(not sat_available(), reason="python-sat not installed")


def _extract_grid_endpoints(puzzle: list[list[int]]) -> dict[int, tuple[Coord, Coord]]:
    buckets: dict[int, list[Coord]] = {}
    for r, row in enumerate(puzzle):
        for c, v in enumerate(row):
            if v >= 0:
                buckets.setdefault(v, []).append((r, c))
    eps: dict[int, tuple[Coord, Coord]] = {}
    for col, pts in buckets.items():
        assert len(pts) == 2, f"Color {col} has {len(pts)} endpoints, expected 2"
        eps[col] = (pts[0], pts[1])
    return eps


def _extract_graph_cells(rec: dict) -> tuple[list[int], dict[int, tuple[int, int]]]:
    cells = rec["cells"]
    sol: list[int] = []
    ep_buckets: dict[int, list[int]] = {}
    for idx, b in enumerate(cells):
        if b in (VOID_BYTE, EMPTY_BYTE):
            sol.append(-1)
            continue
        col = b & 0x7F
        sol.append(col)
        if b & ENDPOINT_BIT:
            ep_buckets.setdefault(col, []).append(idx)
    eps: dict[int, tuple[int, int]] = {}
    for col, pts in ep_buckets.items():
        assert len(pts) == 2, f"Graph color {col} has {len(pts)} endpoints, expected 2"
        eps[col] = (pts[0], pts[1])
    return sol, eps


def test_pure_stdlib_imports() -> None:
    """Importing openflow.large_boards and openflow.partial_fill must not import pysat."""
    code = (
        "import sys, openflow.large_boards, openflow.partial_fill; "
        "assert not any(m == 'pysat' or m.startswith('pysat.') for m in sys.modules)"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


def test_build_hex_r5_board() -> None:
    board = build_hex_r5_board()
    assert board.name == "hex-r5"
    assert board.num_cells == 91
    assert len(board.polygons) == 91
    assert len(board.centers) == 91
    assert len(board.edges) == 240
    # Degrees on a radius-5 hex honeycomb are 3 (6 corners), 4 (24 border), 6 (61 interior).
    degs = sorted(len(ns) for ns in board.adj)
    assert degs.count(3) == 6
    assert degs.count(4) == 24
    assert degs.count(6) == 61
    # Connectedness check
    seen = {0}
    stack = [0]
    while stack:
        u = stack.pop()
        for v in board.adj[u]:
            if v not in seen:
                seen.add(v)
                stack.append(v)
    assert len(seen) == 91


@pytest.mark.parametrize("num_colors,forbid_self_touch", [(9, True), (11, True), (12, True), (10, False)])
def test_generate_graph_puzzle_scramble_hex_r5(num_colors: int, forbid_self_touch: bool) -> None:
    board = build_hex_r5_board()
    rng = random.Random(1234 + num_colors)
    res = generate_graph_puzzle_scramble(
        board, num_colors, forbid_self_touch=forbid_self_touch, rng=rng, min_path_len=3, steps=91 * 20
    )
    assert res is not None
    sol, eps = res
    assert len(sol) == 91
    assert len(eps) == num_colors
    ok, reason = verify_graph_solution(board, sol, eps, fill_all=True, forbid_self_touch=forbid_self_touch)
    assert ok, reason
    for c in range(num_colors):
        assert sol.count(c) >= 3


@pytest.mark.parametrize("num_colors", [10, 12])
def test_generate_graph_puzzle_scramble_cube6_4(num_colors: int) -> None:
    board = build_cube6_board(4)
    assert board.num_cells == 96
    rng = random.Random(5678 + num_colors)
    res = generate_graph_puzzle_scramble(
        board, num_colors, forbid_self_touch=True, rng=rng, min_path_len=3, steps=96 * 20
    )
    assert res is not None
    sol, eps = res
    assert len(sol) == 96
    assert len(eps) == num_colors
    ok, reason = verify_graph_solution(board, sol, eps, fill_all=True, forbid_self_touch=True)
    assert ok, reason
    for c in range(num_colors):
        assert sol.count(c) >= 3


def test_generate_graph_puzzle_scramble_general_boards_and_edge_cases() -> None:
    rng = random.Random(77)
    for board, nc in ((build_torus3d_board(8, 5), 6), (build_ring_board(3, 8), 5)):
        res = generate_graph_puzzle_scramble(board, nc, forbid_self_touch=True, rng=rng, min_path_len=3)
        assert res is not None
        sol, eps = res
        ok, reason = verify_graph_solution(board, sol, eps, fill_all=True, forbid_self_touch=True)
        assert ok, reason

    hex_b = build_hex_r5_board()
    assert generate_graph_puzzle_scramble(hex_b, 0, True, rng) is None
    assert generate_graph_puzzle_scramble(hex_b, 40, True, rng, min_path_len=3) is None
    assert generate_graph_puzzle_scramble(hex_b, 10, True, rng, min_path_len=1) is None


@SAT_REQUIRED
def test_generate_unique_graph_puzzle_scramble_and_v2_roundtrip() -> None:
    rng = random.Random(9001)
    for board, nc in ((build_hex_r5_board(), 11), (build_cube6_board(4), 11)):
        res = generate_unique_graph_puzzle_scramble(board, nc, rng, steps=board.num_cells * 25)
        assert res is not None
        sol, eps = res
        sols, _ = solve_graph_puzzle_sat(board, eps, fill_all=True, forbid_self_touch=True, max_solutions=2)
        assert len(sols) == 1 and sols[0] == sol
        lvl_dict = graph_level_to_pack_dict(board, sol, eps)
        raw = encode_pack_v2([lvl_dict], title=f"RT {board.name}", fill_all=True, forbid_self_touch=True)
        dec = decode_pack(raw)
        assert dec["version"] == VERSION_V2
        assert len(dec["levels"]) == 1
        rt_sol, rt_eps = _extract_graph_cells(dec["levels"][0])
        assert rt_sol == sol
        assert {c: tuple(sorted(pair)) for c, pair in rt_eps.items()} == {
            c: tuple(sorted(pair)) for c, pair in eps.items()
        }


@SAT_REQUIRED
@pytest.mark.parametrize("rows,cols,nc", [(6, 6, 4), (6, 6, 5), (8, 8, 7)])
def test_generate_partition_partial_unique(rows: int, cols: int, nc: int) -> None:
    rng = random.Random(31415 + rows * 10 + nc)
    lvl = generate_partition_partial_unique(rows, cols, nc, rng, strict_unique=True)
    assert lvl is not None
    assert lvl["rows"] == rows and lvl["cols"] == cols
    assert lvl["num_colors"] == nc
    assert lvl["fill_all"] is False
    assert 0.72 <= lvl["occupancy"] <= 0.85
    assert lvl["empty_cells"] >= 2

    sol = lvl["solutions"][0]
    puz = lvl["puzzle"]
    walls = lvl["walls"]
    blocked = lvl["blocked"]
    eps = _extract_grid_endpoints(puz)
    assert len(eps) == nc

    ok, reason = verify_solution_paths(
        sol, puz, rows, cols, fill_all=False, forbid_self_touch=True, walls=walls, blocked=blocked
    )
    assert ok, reason

    sols_t, _, hit_t = solve_puzzle_sat(
        rows, cols, eps, fill_all=False, forbid_self_touch=True, max_solutions=2, walls=walls, blocked=blocked
    )
    assert not hit_t and len(sols_t) == 1 and sols_t[0] == sol

    sols_f, _, hit_f = solve_puzzle_sat(
        rows, cols, eps, fill_all=False, forbid_self_touch=False, max_solutions=2, walls=walls, blocked=blocked
    )
    assert not hit_f and len(sols_f) == 1 and sols_f[0] == sol

    # Every retained wall must be strictly necessary for strict uniqueness.
    for idx in range(len(walls)):
        subset = walls[:idx] + walls[idx + 1 :]
        sub_sols, _, _ = solve_puzzle_sat(
            rows, cols, eps, fill_all=False, forbid_self_touch=False, max_solutions=2, walls=subset, blocked=blocked
        )
        assert len(sub_sols) >= 2, f"Wall {walls[idx]} was redundant"


def test_generate_partition_partial_unique_invalid_inputs() -> None:
    rng = random.Random(1)
    assert generate_partition_partial_unique(3, 3, 2, rng) is None
    assert generate_partition_partial_unique(6, 6, 1, rng) is None
    assert generate_partition_partial_unique(6, 6, 12, rng, min_path_len=3) is None


def test_pack_shapes_hex_r5() -> None:
    path = PACKS_DIR / "shapes-hex-r5.flp.gz"
    assert path.is_file()
    with gzip.open(path, "rb") as f:
        dec = decode_pack(f.read())
    assert dec["version"] == VERSION_V2
    assert dec["title"] == "Hexes r=5"
    assert dec["fill_all"] is True
    assert dec["forbid_self_touch"] is True
    assert len(dec["levels"]) >= 10
    assert len(dec["topologies"]) == 1
    assert dec["topologies"][0]["name"] == "hex-r5"
    assert len(dec["topologies"][0]["polygons"]) == 91

    board = build_hex_r5_board()
    has_sat = sat_available()
    seen_d6: set[tuple[int, ...]] = set()
    for i, rec in enumerate(dec["levels"]):
        assert rec["board_kind"] == "topology"
        sol, eps = _extract_graph_cells(rec)
        assert len(eps) == rec["num_colors"]
        ok, reason = verify_graph_solution(board, sol, eps, fill_all=True, forbid_self_touch=True)
        assert ok, f"hex-r5 level {i} invalid: {reason}"
        if has_sat:
            sols, _ = solve_graph_puzzle_sat(
                board, eps, fill_all=True, forbid_self_touch=True, max_solutions=2
            )
            assert len(sols) == 1 and sols[0] == sol, f"hex-r5 level {i} not unique (sols={len(sols)})"
        ep_arr = [-1] * 91
        for c, (s, e) in eps.items():
            ep_arr[s] = c
            ep_arr[e] = c
        key = canon_hex_d6(ep_arr, 5)
        assert key not in seen_d6, f"Duplicate D6 hex-r5 level at {i}"
        seen_d6.add(key)


def test_pack_cube3d_4x4() -> None:
    path = PACKS_DIR / "cube3d-4x4.flp.gz"
    assert path.is_file()
    with gzip.open(path, "rb") as f:
        dec = decode_pack(f.read())
    assert dec["version"] == VERSION_V2
    assert dec["title"] == "3D Cube 4x4"
    assert dec["fill_all"] is True
    assert dec["forbid_self_touch"] is True
    assert len(dec["levels"]) >= 10
    assert len(dec["topologies"]) == 1
    topo = dec["topologies"][0]
    assert topo["name"] == "cube6-4"
    assert len(topo["polygons"]) == 96
    assert any(tag == TLV_TOPO_MESH3D for tag, _flags, _payload in topo.get("tlvs") or [])

    board = build_cube6_board(4)
    has_sat = sat_available()
    for i, rec in enumerate(dec["levels"]):
        assert rec["board_kind"] == "topology"
        sol, eps = _extract_graph_cells(rec)
        assert len(eps) == rec["num_colors"]
        ok, reason = verify_graph_solution(board, sol, eps, fill_all=True, forbid_self_touch=True)
        assert ok, f"cube6-4 level {i} invalid: {reason}"
        if has_sat:
            sols, _ = solve_graph_puzzle_sat(
                board, eps, fill_all=True, forbid_self_touch=True, max_solutions=2
            )
            assert len(sols) == 1 and sols[0] == sol, f"cube6-4 level {i} not unique (sols={len(sols)})"


def test_pack_rainbow_progression() -> None:
    path = PACKS_DIR / "rainbow-progression.flp.gz"
    assert path.is_file()
    with gzip.open(path, "rb") as f:
        dec = decode_pack(f.read())
    assert dec["version"] == VERSION_V2
    assert dec["title"] == "Rainbow Progression (5x5-9x9)"
    assert dec["fill_all"] is True
    assert dec["forbid_self_touch"] is True

    dicts = _decode_pack_to_dicts(dec)
    dims = [(d["rows"], d["cols"]) for d in dicts]
    assert dims.count((5, 5)) == 2
    assert dims.count((6, 6)) == 2
    assert dims.count((7, 7)) == 2
    assert dims.count((8, 8)) >= 2
    assert dims.count((9, 9)) >= 2

    has_sat = sat_available()
    for i, d in enumerate(dicts):
        rows, cols = int(d["rows"]), int(d["cols"])
        sol = d["solutions"][0]
        puz = d["puzzle"]
        eps = _extract_grid_endpoints(puz)
        assert len(eps) == d["num_colors"]
        ok, reason = verify_solution_paths(sol, puz, rows, cols, fill_all=True, forbid_self_touch=True)
        assert ok, f"rainbow level {i} invalid: {reason}"
        if has_sat:
            sols, _, hit = solve_puzzle_sat(
                rows, cols, eps, fill_all=True, forbid_self_touch=True, max_solutions=2
            )
            assert not hit and len(sols) == 1 and sols[0] == sol, f"rainbow level {i} not unique"


def test_pack_extreme_14x16() -> None:
    path = PACKS_DIR / "extreme-14x16.flp.gz"
    assert path.is_file()
    with gzip.open(path, "rb") as f:
        dec = decode_pack(f.read())
    assert dec["version"] == VERSION_V2
    assert dec["title"] == "Extreme 14x14-16x16"
    assert dec["fill_all"] is True
    assert dec["forbid_self_touch"] is True

    dicts = _decode_pack_to_dicts(dec)
    assert len(dicts) >= 12
    sizes = {(d["rows"], d["cols"]) for d in dicts}
    assert sizes == {(14, 14), (15, 15), (16, 16)}

    has_sat = sat_available()
    scores: list[float] = []
    for i, d in enumerate(dicts):
        rows, cols = int(d["rows"]), int(d["cols"])
        sol = d["solutions"][0]
        puz = d["puzzle"]
        eps = _extract_grid_endpoints(puz)
        assert len(eps) == d["num_colors"]
        ok, reason = verify_solution_paths(sol, puz, rows, cols, fill_all=True, forbid_self_touch=True)
        assert ok, f"extreme level {i} invalid: {reason}"
        if has_sat:
            sols, _, hit = solve_puzzle_sat(
                rows, cols, eps, fill_all=True, forbid_self_touch=True, max_solutions=2
            )
            assert not hit and len(sols) == 1 and sols[0] == sol, f"extreme level {i} not unique"
        scores.append(compute_fun_score(d))
    assert min(scores) >= 42.0
    assert sum(scores) / len(scores) >= 44.0


@pytest.mark.parametrize(
    "filename,expected_title,expected_dim",
    [
        ("partial-6x6.flp.gz", "Partial Fill 6x6", 6),
        ("partial-8x8.flp.gz", "Partial Fill 8x8", 8),
    ],
)
def test_packs_partial_fill(filename: str, expected_title: str, expected_dim: int) -> None:
    path = PACKS_DIR / filename
    assert path.is_file()
    with gzip.open(path, "rb") as f:
        dec = decode_pack(f.read())
    assert dec["version"] == VERSION_V2
    assert dec["title"] == expected_title
    assert dec["fill_all"] is False
    assert dec["forbid_self_touch"] is True

    dicts = _decode_pack_to_dicts(dec)
    assert len(dicts) == 15

    has_sat = sat_available()
    for i, d in enumerate(dicts):
        rows, cols = int(d["rows"]), int(d["cols"])
        assert rows == expected_dim and cols == expected_dim
        assert d["fill_all"] is False
        sol = d["solutions"][0]
        puz = d["puzzle"]
        walls = d.get("walls") or []
        blocked = d.get("blocked") or []
        eps = _extract_grid_endpoints(puz)
        assert len(eps) == d["num_colors"]

        total = rows * cols
        colored = sum(1 for row in sol for v in row if v >= 0)
        occ = colored / total
        empty_unblocked = total - len(blocked) - colored
        assert 0.72 <= occ <= 0.85, f"{filename}[{i}] occ={occ:.3f}"
        assert empty_unblocked >= 2, f"{filename}[{i}] empty_unblocked={empty_unblocked}"

        ok, reason = verify_solution_paths(
            sol, puz, rows, cols, fill_all=False, forbid_self_touch=True, walls=walls, blocked=blocked
        )
        assert ok, f"{filename}[{i}] invalid: {reason}"

        if has_sat:
            sols_t, _, hit_t = solve_puzzle_sat(
                rows, cols, eps, fill_all=False, forbid_self_touch=True, max_solutions=2, walls=walls, blocked=blocked
            )
            assert not hit_t and len(sols_t) == 1 and sols_t[0] == sol, (
                f"{filename}[{i}] not unique (no_touch=True)"
            )

            sols_f, _, hit_f = solve_puzzle_sat(
                rows, cols, eps, fill_all=False, forbid_self_touch=False, max_solutions=2, walls=walls, blocked=blocked
            )
            assert not hit_f and len(sols_f) == 1 and sols_f[0] == sol, (
                f"{filename}[{i}] not strictly unique (no_touch=False)"
            )
