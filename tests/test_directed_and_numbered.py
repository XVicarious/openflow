"""Tests for One-Way Arrows (mode_directed) and Numbered Endpoints (mode_numbered)."""

from __future__ import annotations

import gzip
import random
import struct
from pathlib import Path
from typing import Any

import pytest

from openflow.geometry import endpoints_to_grid
from openflow.mode_directed import (
    TLV_DIRECTED_EDGES,
    _canonical_directed_key,
    decode_directed_edges_tlv,
    directed_edges_to_json,
    encode_directed_edges_tlv,
    generate_directed_puzzle,
    normalize_directed_edges,
    solve_puzzle_directed,
    verify_directed_solution,
)
from openflow.mode_numbered import (
    TLV_LENGTH_HINTS,
    _canonical_numbered_key,
    decode_length_hints_tlv,
    encode_length_hints_tlv,
    generate_numbered_puzzle,
    normalize_length_hints,
    solve_puzzle_numbered,
    verify_numbered_solution,
)
from openflow.pack import (
    EMPTY_BYTE,
    ENDPOINT_BIT,
    VERSION_V2,
    VOID_BYTE,
    decode_pack,
    encode_pack_v2,
)
from openflow.solvers import solve_puzzle

PACKS_DIR = Path(__file__).resolve().parent.parent / "packs"


def _extract_grid_level(rec: dict[str, Any]) -> tuple[int, int, list[list[int]], list[list[int]], dict[int, tuple[tuple[int, int], tuple[int, int]]]]:
    rows = int(rec["rows"])
    cols = int(rec["cols"])
    cells: bytes = rec["cells"]
    assert len(cells) == rows * cols
    puzzle = [[-1] * cols for _ in range(rows)]
    sol = [[-1] * cols for _ in range(rows)]
    ep_lists: dict[int, list[tuple[int, int]]] = {}
    for idx, b in enumerate(cells):
        r, c = divmod(idx, cols)
        if b in (VOID_BYTE, EMPTY_BYTE):
            continue
        color = b & 0x7F
        sol[r][c] = color
        if b & ENDPOINT_BIT:
            puzzle[r][c] = color
            ep_lists.setdefault(color, []).append((r, c))
    endpoints: dict[int, tuple[tuple[int, int], tuple[int, int]]] = {}
    for color, pts in ep_lists.items():
        assert len(pts) == 2, f"Color {color} has {len(pts)} endpoints (expected 2)"
        endpoints[color] = (pts[0], pts[1])
    return rows, cols, puzzle, sol, endpoints


def _extract_directed_pairs_from_rec(rec: dict[str, Any], rows: int, cols: int) -> list[tuple[int, int]]:
    if "directed_edges" in rec:
        return normalize_directed_edges(rec["directed_edges"], rows, cols)
    for tag, payload in rec.get("unknown_tlvs") or []:
        if tag == TLV_DIRECTED_EDGES:
            return decode_directed_edges_tlv(payload)
    raise AssertionError("Missing TLV_DIRECTED_EDGES (0x8B) on level")


def _extract_length_hints_from_rec(rec: dict[str, Any]) -> dict[int, int]:
    if "length_hints" in rec:
        return normalize_length_hints(rec["length_hints"])
    for tag, payload in rec.get("unknown_tlvs") or []:
        if tag == TLV_LENGTH_HINTS:
            return decode_length_hints_tlv(payload)
    raise AssertionError("Missing TLV_LENGTH_HINTS (0x8C) on level")


# ---------------------------------------------------------------------------
# Mode Directed (0x8B) unit tests
# ---------------------------------------------------------------------------


def test_normalize_directed_edges_preserves_direction_and_filters() -> None:
    raw = [
        [[0, 0], [0, 1]],
        (0, 1),  # duplicate of [[0,0],[0,1]]
        [[0, 1], [0, 0]],  # opposite direction must be preserved separately
        [[0, 0], [1, 1]],  # diagonal (non-adjacent) -> filtered
        [[0, 0], [0, 0]],  # self-loop -> filtered
        [[-1, 0], [0, 0]],  # out-of-bounds -> filtered
        (1, 5),  # (0,1)->(1,1) on 3x4 -> valid
    ]
    norm = normalize_directed_edges(raw, 3, 4)
    assert norm == [(0, 1), (1, 0), (1, 5)]
    assert directed_edges_to_json(norm, 4) == [
        [[0, 0], [0, 1]],
        [[0, 1], [0, 0]],
        [[0, 1], [1, 1]],
    ]


def test_directed_tlv_roundtrip_and_truncation() -> None:
    pairs = [(0, 1), (7, 6), (12, 18)]
    tag, payload = encode_directed_edges_tlv(pairs, 6, 6)
    assert tag == 0x8B
    assert payload == struct.pack("<H", 3) + struct.pack("<HHHHHH", 0, 1, 7, 6, 12, 18)
    assert decode_directed_edges_tlv(payload) == pairs

    with pytest.raises(ValueError, match="Truncated"):
        decode_directed_edges_tlv(b"\x01")
    with pytest.raises(ValueError, match="Truncated"):
        decode_directed_edges_tlv(payload[:-1])


def test_verify_and_solve_directed_semantics() -> None:
    # 5x5 board with 3 colors that has exactly 2 non-self-touching full solutions:
    #   Sol A (color 1 short, color 2 wraps outer ring)
    #   Sol B (color 2 short, color 1 wraps outer ring)
    rows, cols = 5, 5
    endpoints = {0: ((3, 1), (1, 3)), 1: ((4, 3), (2, 2)), 2: ((4, 4), (3, 2))}
    puzzle = endpoints_to_grid(rows, cols, endpoints)
    sol_a = [
        [2, 2, 2, 2, 2],
        [2, 0, 0, 0, 2],
        [2, 0, 1, 1, 2],
        [2, 0, 2, 1, 2],
        [2, 2, 2, 1, 2],
    ]
    sol_b = [
        [1, 1, 1, 1, 1],
        [1, 0, 0, 0, 1],
        [1, 0, 1, 1, 1],
        [1, 0, 2, 2, 2],
        [1, 1, 1, 1, 2],
    ]
    base_sols, _, _ = solve_puzzle(rows, cols, endpoints, fill_all=True, forbid_self_touch=True, max_solutions=10)
    assert len(base_sols) == 2
    assert sol_a in base_sols and sol_b in base_sols

    # Mandatory gate (2,3)->(3,3) is traversed by color 1 in Sol A, but split between colors 1 & 2 in Sol B.
    arrows_a = [((2, 3), (3, 3))]
    sols, _, hit = solve_puzzle_directed(rows, cols, endpoints, arrows_a, fill_all=True, forbid_self_touch=True, max_solutions=5)
    assert not hit
    assert sols == [sol_a]
    ok, reason = verify_directed_solution(sol_a, puzzle, rows, cols, arrows_a, fill_all=True, forbid_self_touch=True)
    assert ok, reason

    # Reversing the gate to (3,3)->(2,3) STILL uniquely selects Sol A (orientable ep1 -> ep0).
    rev_arrows_a = [((3, 3), (2, 3))]
    sols_rev, _, _ = solve_puzzle_directed(rows, cols, endpoints, rev_arrows_a, fill_all=True, forbid_self_touch=True, max_solutions=5)
    assert sols_rev == [sol_a]
    ok, reason = verify_directed_solution(sol_a, puzzle, rows, cols, rev_arrows_a, fill_all=True, forbid_self_touch=True)
    assert ok, reason

    # Mandatory gate (3,3)->(3,4) uniquely selects Sol B.
    arrows_b = [((3, 3), (3, 4))]
    sols_b, _, _ = solve_puzzle_directed(rows, cols, endpoints, arrows_b, fill_all=True, forbid_self_touch=True, max_solutions=5)
    assert sols_b == [sol_b]

    # Conflicting arrows along color 0's forced path (3,1)->(2,1)->(1,1)->(1,2)->(1,3):
    # (3,1)->(2,1) forces ep0->ep1, while (1,3)->(1,2) forces ep1->ep0 -> impossible!
    conflict_arrows = [((3, 1), (2, 1)), ((1, 3), (1, 2))]
    sols_bad, _, _ = solve_puzzle_directed(rows, cols, endpoints, conflict_arrows, fill_all=True, forbid_self_touch=True, max_solutions=5)
    assert sols_bad == []
    ok, _ = verify_directed_solution(sol_a, puzzle, rows, cols, conflict_arrows, fill_all=True, forbid_self_touch=True)
    assert not ok

    # Mandatory gate between different colors on fill_all=True must fail verification.
    cross_gate = [((1, 0), (1, 1))]
    ok_cross, _ = verify_directed_solution(sol_a, puzzle, rows, cols, cross_gate, fill_all=True, forbid_self_touch=True)
    assert not ok_cross

    # On fill_all=False, untraversed arrows are allowed, while conflicting arrows on a traversed path remain forbidden.
    p_rows, p_cols = 2, 4
    p_eps = {0: ((0, 0), (1, 0)), 1: ((0, 3), (1, 3))}
    p_puz = endpoints_to_grid(p_rows, p_cols, p_eps)
    partial_sol = [[0, -1, -1, 1], [0, -1, -1, 1]]
    unused_arrow = [((0, 1), (1, 1))]
    ok_partial, reason = verify_directed_solution(
        partial_sol, p_puz, p_rows, p_cols, unused_arrow, fill_all=False, forbid_self_touch=True
    )
    assert ok_partial, reason

    # Bidirectional conflict (0,0)->(1,0) and (1,0)->(0,0) forbids stepping between (0,0) and (1,0) even on fill_all=False.
    bidir_block = [((0, 0), (1, 0)), ((1, 0), (0, 0))]
    ok_blocked, _ = verify_directed_solution(
        partial_sol, p_puz, p_rows, p_cols, bidir_block, fill_all=False, forbid_self_touch=True
    )
    assert not ok_blocked
    sols_partial, _, _ = solve_puzzle_directed(
        p_rows, p_cols, p_eps, bidir_block, fill_all=False, forbid_self_touch=True, max_solutions=10
    )
    assert partial_sol not in sols_partial
    for s in sols_partial:
        ok_s, r_s = verify_directed_solution(s, p_puz, p_rows, p_cols, bidir_block, fill_all=False, forbid_self_touch=True)
        assert ok_s, r_s


def test_generate_directed_puzzle_and_pack_roundtrip() -> None:
    rng = random.Random(12345)
    lvl = generate_directed_puzzle(
        5,
        5,
        4,
        rng=rng,
        fill_all=True,
        forbid_self_touch=True,
        min_arrows=3,
        max_arrows=6,
        require_arrows_for_uniqueness=True,
        strict_unique=True,
    )
    assert lvl is not None
    rows, cols = lvl["rows"], lvl["cols"]
    sol = lvl["solutions"][0]
    pairs = normalize_directed_edges(lvl["directed_edges"], rows, cols)
    assert 3 <= len(pairs) <= 6

    # Without arrows, puzzle had multiple solutions (under loose self-touch); with arrows it is strictly unique.
    base_sols, _, _ = solve_puzzle(rows, cols, lvl["endpoints"], fill_all=True, forbid_self_touch=False, max_solutions=2)
    assert len(base_sols) >= 2
    dir_sols, _, _ = solve_puzzle_directed(rows, cols, lvl["endpoints"], pairs, fill_all=True, forbid_self_touch=True, max_solutions=2)
    assert dir_sols == [sol]
    strict_sols, _, _ = solve_puzzle_directed(rows, cols, lvl["endpoints"], pairs, fill_all=True, forbid_self_touch=False, max_solutions=2)
    assert strict_sols == [sol]

    # FLPK v2 binary encode/decode round-trip.
    tlv = encode_directed_edges_tlv(pairs, rows, cols)
    raw = encode_pack_v2(
        [
            {
                "rows": rows,
                "cols": cols,
                "num_colors": lvl["num_colors"],
                "fill_all": True,
                "forbid_self_touch": True,
                "puzzle": lvl["puzzle"],
                "solutions": [sol],
                "extra_tlvs": [tlv],
            }
        ],
        title="Directed Test",
    )
    decoded = decode_pack(raw)
    assert decoded["version"] == VERSION_V2
    rec = decoded["levels"][0]
    r2, c2, puz2, sol2, _ = _extract_grid_level(rec)
    pairs2 = _extract_directed_pairs_from_rec(rec, r2, c2)
    assert pairs2 == pairs
    assert sol2 == sol
    assert puz2 == lvl["puzzle"]


# ---------------------------------------------------------------------------
# Mode Numbered (0x8C) unit tests
# ---------------------------------------------------------------------------


def test_normalize_length_hints_and_tlv_roundtrip() -> None:
    hints = normalize_length_hints({"2": 7, 0: 2, 1: 1, -1: 5, 126: 4, 3: 10})
    assert hints == {0: 2, 2: 7, 3: 10}
    assert list(hints.keys()) == [0, 2, 3]

    tag, payload = encode_length_hints_tlv(hints)
    assert tag == 0x8C
    assert payload == struct.pack("<B", 3) + struct.pack("<BH", 0, 2) + struct.pack("<BH", 2, 7) + struct.pack("<BH", 3, 10)
    assert decode_length_hints_tlv(payload) == hints

    with pytest.raises(ValueError, match="Truncated"):
        decode_length_hints_tlv(b"")
    with pytest.raises(ValueError, match="Truncated"):
        decode_length_hints_tlv(payload[:-1])
    with pytest.raises(ValueError, match="Invalid"):
        decode_length_hints_tlv(struct.pack("<BBH", 1, 0, 1))


def test_verify_and_solve_numbered_semantics() -> None:
    # 5x5 board with 2 distinct full solutions: lengths {0:5, 1:4, 2:16} vs {0:5, 1:16, 2:4}.
    rows, cols = 5, 5
    endpoints = {0: ((3, 1), (1, 3)), 1: ((4, 3), (2, 2)), 2: ((4, 4), (3, 2))}
    puzzle = endpoints_to_grid(rows, cols, endpoints)
    sol_a = [
        [2, 2, 2, 2, 2],
        [2, 0, 0, 0, 2],
        [2, 0, 1, 1, 2],
        [2, 0, 2, 1, 2],
        [2, 2, 2, 1, 2],
    ]
    sol_b = [
        [1, 1, 1, 1, 1],
        [1, 0, 0, 0, 1],
        [1, 0, 1, 1, 1],
        [1, 0, 2, 2, 2],
        [1, 1, 1, 1, 2],
    ]

    sols_a, _, hit = solve_puzzle_numbered(
        rows, cols, endpoints, {0: 5, 1: 4, 2: 16}, fill_all=True, forbid_self_touch=True, max_solutions=5
    )
    assert not hit
    assert sols_a == [sol_a]
    ok, reason = verify_numbered_solution(sol_a, puzzle, rows, cols, {0: 5, 1: 4, 2: 16}, fill_all=True)
    assert ok, reason

    # Wrong hint fails verification.
    ok_bad, _ = verify_numbered_solution(sol_a, puzzle, rows, cols, {0: 5, 1: 16, 2: 4}, fill_all=True)
    assert not ok_bad

    # Partial hint on color 2 only -> uniquely selects Sol B on fill_all=True.
    sols_b, _, _ = solve_puzzle_numbered(rows, cols, endpoints, {2: 4}, fill_all=True, forbid_self_touch=True, max_solutions=5)
    assert sols_b == [sol_b]

    # Impossible parity hint (color 0 Manhattan distance is 4 -> cell count must be odd) -> 0 nodes.
    sols_parity, nodes_parity, _ = solve_puzzle_numbered(rows, cols, endpoints, {0: 4, 1: 4, 2: 17}, fill_all=True)
    assert sols_parity == []
    assert nodes_parity == 0

    # Impossible total sum on fill_all=True -> 0 nodes.
    sols_sum, nodes_sum, _ = solve_puzzle_numbered(rows, cols, endpoints, {0: 5, 1: 4, 2: 14}, fill_all=True)
    assert sols_sum == []
    assert nodes_sum == 0

    # Adjacent endpoints + length_hint=2 tests initial path_len = 2 and fill_all=False leaving empty cells!
    p_rows, p_cols = 2, 4
    p_eps = {0: ((0, 0), (1, 0)), 1: ((0, 3), (1, 3))}
    p_puz = endpoints_to_grid(p_rows, p_cols, p_eps)
    sols_partial, _, _ = solve_puzzle_numbered(
        p_rows, p_cols, p_eps, {0: 2, 1: 2}, fill_all=False, forbid_self_touch=True, max_solutions=5
    )
    expected_partial = [[0, -1, -1, 1], [0, -1, -1, 1]]
    assert sols_partial == [expected_partial]
    ok_p, r_p = verify_numbered_solution(expected_partial, p_puz, p_rows, p_cols, {0: 2, 1: 2}, fill_all=False)
    assert ok_p, r_p


def test_generate_numbered_puzzle_full_and_partial() -> None:
    rng = random.Random(54321)
    lvl_full = generate_numbered_puzzle(
        5,
        5,
        4,
        rng=rng,
        fill_all=True,
        forbid_self_touch=True,
        require_hints_for_uniqueness=True,
        strict_unique=True,
    )
    assert lvl_full is not None
    sol_f = lvl_full["solutions"][0]
    assert all(v >= 0 for row in sol_f for v in row)
    base_f, _, _ = solve_puzzle(5, 5, lvl_full["endpoints"], fill_all=True, forbid_self_touch=False, max_solutions=2)
    assert len(base_f) >= 2
    s_f, _, _ = solve_puzzle_numbered(5, 5, lvl_full["endpoints"], lvl_full["length_hints"], fill_all=True, forbid_self_touch=False, max_solutions=2)
    assert s_f == [sol_f]

    lvl_part = generate_numbered_puzzle(
        6,
        6,
        5,
        rng=rng,
        fill_all=False,
        forbid_self_touch=True,
        min_path_len=3,
        max_path_len=8,
        min_empty_cells=3,
        max_empty_cells=10,
        require_hints_for_uniqueness=True,
        strict_unique=True,
    )
    assert lvl_part is not None
    sol_p = lvl_part["solutions"][0]
    empty_cnt = sum(1 for row in sol_p for v in row if v < 0)
    assert 3 <= empty_cnt <= 10
    s_p, _, _ = solve_puzzle_numbered(
        6, 6, lvl_part["endpoints"], lvl_part["length_hints"], fill_all=False, forbid_self_touch=False, max_solutions=2
    )
    assert s_p == [sol_p]


# ---------------------------------------------------------------------------
# Pack audits: packs/directed-6x6.flp.gz and packs/numbered-6x6.flp.gz
# ---------------------------------------------------------------------------


def test_directed_6x6_pack_audit() -> None:
    pack_path = PACKS_DIR / "directed-6x6.flp.gz"
    assert pack_path.is_file(), f"Missing {pack_path}"
    with gzip.open(pack_path, "rb") as f:
        raw = f.read()
    pack = decode_pack(raw)
    assert pack["version"] == VERSION_V2
    assert pack["title"] == "One-Way Arrows"
    levels = pack["levels"]
    assert len(levels) == 20

    seen_keys: set[tuple[object, ...]] = set()
    for idx, rec in enumerate(levels):
        assert rec["board_kind"] == "grid"
        rows, cols, puzzle, sol, endpoints = _extract_grid_level(rec)
        assert (rows, cols) == (6, 6)
        assert len(endpoints) == rec["num_colors"]
        assert rec["fill_all"] is True

        # Verify raw 0x8B TLV binary format when in unknown_tlvs or decoded field.
        for tag, payload in rec.get("unknown_tlvs") or []:
            if tag == TLV_DIRECTED_EDGES:
                (cnt,) = struct.unpack_from("<H", payload, 0)
                assert len(payload) == 2 + 4 * cnt
        pairs = _extract_directed_pairs_from_rec(rec, rows, cols)
        assert len(pairs) >= 1

        ok, reason = verify_directed_solution(
            sol,
            puzzle,
            rows,
            cols,
            pairs,
            fill_all=bool(rec["fill_all"]),
            forbid_self_touch=bool(rec["forbid_self_touch"]),
        )
        assert ok, f"directed level {idx} failed verify: {reason}"

        sols, _, hit = solve_puzzle_directed(
            rows,
            cols,
            endpoints,
            pairs,
            fill_all=bool(rec["fill_all"]),
            forbid_self_touch=bool(rec["forbid_self_touch"]),
            max_solutions=2,
        )
        assert not hit and sols == [sol], f"directed level {idx} not unique under forbid_self_touch=True"

        strict_sols, _, strict_hit = solve_puzzle_directed(
            rows,
            cols,
            endpoints,
            pairs,
            fill_all=bool(rec["fill_all"]),
            forbid_self_touch=False,
            max_solutions=2,
        )
        assert not strict_hit and strict_sols == [sol], f"directed level {idx} not strictly unique"

        key = _canonical_directed_key(puzzle, pairs, rows, cols)
        assert key not in seen_keys, f"directed level {idx} is a duplicate"
        seen_keys.add(key)


def test_numbered_6x6_pack_audit() -> None:
    pack_path = PACKS_DIR / "numbered-6x6.flp.gz"
    assert pack_path.is_file(), f"Missing {pack_path}"
    with gzip.open(pack_path, "rb") as f:
        raw = f.read()
    pack = decode_pack(raw)
    assert pack["version"] == VERSION_V2
    assert pack["title"] == "Numbered Endpoints"
    levels = pack["levels"]
    assert len(levels) == 20

    fill_true_cnt = 0
    fill_false_cnt = 0
    seen_keys: set[tuple[object, ...]] = set()
    for idx, rec in enumerate(levels):
        assert rec["board_kind"] == "grid"
        rows, cols, puzzle, sol, endpoints = _extract_grid_level(rec)
        assert (rows, cols) == (6, 6)
        assert len(endpoints) == rec["num_colors"]
        l_fill = bool(rec["fill_all"])
        l_nst = bool(rec["forbid_self_touch"])
        if l_fill:
            fill_true_cnt += 1
        else:
            fill_false_cnt += 1
            # Partial deduction levels should actually leave empty cells.
            assert any(v < 0 for row in sol for v in row), f"partial level {idx} has no empty cells"

        for tag, payload in rec.get("unknown_tlvs") or []:
            if tag == TLV_LENGTH_HINTS:
                (cnt,) = struct.unpack_from("<B", payload, 0)
                assert len(payload) == 1 + 3 * cnt
        hints = _extract_length_hints_from_rec(rec)
        assert len(hints) >= 1
        assert all(0 <= c < rec["num_colors"] and ln >= 2 for c, ln in hints.items())

        ok, reason = verify_numbered_solution(
            sol,
            puzzle,
            rows,
            cols,
            hints,
            fill_all=l_fill,
            forbid_self_touch=l_nst,
        )
        assert ok, f"numbered level {idx} failed verify: {reason}"

        sols, _, hit = solve_puzzle_numbered(
            rows,
            cols,
            endpoints,
            hints,
            fill_all=l_fill,
            forbid_self_touch=l_nst,
            max_solutions=2,
        )
        assert not hit and sols == [sol], f"numbered level {idx} not unique under forbid_self_touch={l_nst}"

        strict_sols, _, strict_hit = solve_puzzle_numbered(
            rows,
            cols,
            endpoints,
            hints,
            fill_all=l_fill,
            forbid_self_touch=False,
            max_solutions=2,
        )
        assert not strict_hit and strict_sols == [sol], f"numbered level {idx} not strictly unique"

        key = _canonical_numbered_key(puzzle, hints, l_fill, rows, cols)
        assert key not in seen_keys, f"numbered level {idx} is a duplicate"
        seen_keys.add(key)

    assert fill_true_cnt > 0 and fill_false_cnt > 0, (
        f"Expected mixed fill_all=True/False levels, got {fill_true_cnt}/{fill_false_cnt}"
    )


def test_directed_and_numbered_solver_verifier_consistency() -> None:
    """Every solution returned by both mode solvers must pass its verifier across rule combos."""
    rows, cols = 5, 5
    eps = {0: ((3, 1), (1, 3)), 1: ((4, 3), (2, 2)), 2: ((4, 4), (3, 2))}
    puz = endpoints_to_grid(rows, cols, eps)
    arrows = [((3, 1), (2, 1)), ((2, 3), (3, 3))]
    for fill_all in (True, False):
        for nst in (True, False):
            sols, _, hit = solve_puzzle_directed(
                rows, cols, eps, arrows, fill_all=fill_all, forbid_self_touch=nst, max_solutions=10
            )
            assert not hit
            assert len(sols) >= 1
            for s in sols:
                ok, reason = verify_directed_solution(
                    s, puz, rows, cols, arrows, fill_all=fill_all, forbid_self_touch=nst
                )
                assert ok, f"directed fill_all={fill_all} nst={nst}: {reason}"

    for fill_all, hints in (
        (True, {0: 5, 1: 4, 2: 16}),
        (True, {1: 4}),
        (False, {0: 5, 1: 4}),
    ):
        for nst in (True, False):
            sols, _, hit = solve_puzzle_numbered(
                rows, cols, eps, hints, fill_all=fill_all, forbid_self_touch=nst, max_solutions=10
            )
            assert not hit
            assert len(sols) >= 1
            for s in sols:
                ok, reason = verify_numbered_solution(
                    s, puz, rows, cols, hints, fill_all=fill_all, forbid_self_touch=nst
                )
                assert ok, f"numbered fill_all={fill_all} nst={nst} hints={hints}: {reason}"

