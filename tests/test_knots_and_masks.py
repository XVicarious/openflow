"""Tests for Celtic/Figure-8 crossing knots, silhouette masks, and generated FLPK v2 packs."""

from __future__ import annotations

import gzip
import random
from pathlib import Path

import pytest

from openflow.geometry import (
    Coord,
    canonical_endpoint_signature,
    verify_solution_paths,
)
from openflow.graph_shapes import (
    GraphBoard,
    expand_graph_bridges,
    solve_graph_puzzle_sat,
)
from openflow.knots import (
    build_celtic_knot_board,
    build_figure8_crossing_board,
    generate_graph_bridge_puzzle,
    solve_graph_puzzle_dfs,
    validate_graph_bridges,
    verify_graph_bridge_solution,
)
from openflow.pack import (
    EMPTY_BYTE,
    ENDPOINT_BIT,
    VOID_BYTE,
    decode_pack,
    encode_pack_v2,
)
from openflow.silhouettes import (
    SILHOUETTE_PRESETS,
    generate_silhouette_mask,
    generate_silhouette_puzzle,
    parse_silhouette_mask,
    prune_silhouette_spurs,
    validate_silhouette_mask,
)
from openflow.solvers import sat_available, solve_puzzle, solve_puzzle_sat

PACKS_DIR = Path(__file__).resolve().parent.parent / "packs"


def _is_connected(board: GraphBoard) -> bool:
    if board.num_cells == 0:
        return True
    seen = {0}
    stack = [0]
    while stack:
        u = stack.pop()
        for v in board.adj[u]:
            if v not in seen:
                seen.add(v)
                stack.append(v)
    return len(seen) == board.num_cells


def _board_from_decoded_topo(topo: dict) -> GraphBoard:
    n = len(topo["polygons"])
    edges = tuple(sorted((min(int(u), int(v)), max(int(u), int(v))) for u, v in topo["edges"]))
    adj_lists: list[list[int]] = [[] for _ in range(n)]
    for u, v in edges:
        adj_lists[u].append(v)
        adj_lists[v].append(u)
    return GraphBoard(
        name=str(topo["name"]),
        polygons=tuple(tuple((float(p[0]), float(p[1])) for p in poly) for poly in topo["polygons"]),
        centers=tuple((float(c[0]), float(c[1])) for c in topo["centers"]),
        edges=edges,
        adj=tuple(tuple(sorted(ns)) for ns in adj_lists),
        viewbox=(float(topo["viewbox"][0]), float(topo["viewbox"][1])),
    )


def test_build_celtic_knot_board_topology_and_bridges() -> None:
    board, bridges = build_celtic_knot_board()
    assert board.name == "celtic-knot"
    assert board.num_cells == 32
    assert len(bridges) == 4
    assert _is_connected(board)
    validate_graph_bridges(board, bridges)

    for u, a1, a2, b1, b2 in bridges:
        assert len(board.adj[u]) == 4
        assert set(board.adj[u]) == {a1, a2, b1, b2}

    expanded = expand_graph_bridges(board, bridges)
    assert expanded.num_cells == board.num_cells + len(bridges)
    assert _is_connected(expanded)
    for bi, (u, a1, a2, b1, b2) in enumerate(bridges):
        vb = board.num_cells + bi
        assert set(expanded.adj[u]) == {a1, a2}
        assert set(expanded.adj[vb]) == {b1, b2}


def test_build_figure8_crossing_board_topology_and_waist() -> None:
    for sectors in (6, 8, 10):
        board, bridges = build_figure8_crossing_board(sectors=sectors)
        assert board.name == f"figure8-crossing-{sectors}"
        assert board.num_cells == 4 * sectors + 1
        assert len(bridges) == 1
        assert _is_connected(board)
        validate_graph_bridges(board, bridges)

        u, a1, a2, b1, b2 = bridges[0]
        assert len(board.adj[u]) == 4
        assert set(board.adj[u]) == {a1, a2, b1, b2}
        # Diagonal crossing: a1 (top-left) <-> a2 (bot-right), b1 (top-right) <-> b2 (bot-left).
        cx_u, cy_u = board.centers[u]
        assert board.centers[a1][0] < cx_u and board.centers[a1][1] < cy_u
        assert board.centers[a2][0] > cx_u and board.centers[a2][1] > cy_u
        assert board.centers[b1][0] > cx_u and board.centers[b1][1] < cy_u
        assert board.centers[b2][0] < cx_u and board.centers[b2][1] > cy_u

        expanded = expand_graph_bridges(board, bridges)
        assert expanded.num_cells == board.num_cells + 1
        assert _is_connected(expanded)
        assert set(expanded.adj[u]) == {a1, a2}
        assert set(expanded.adj[board.num_cells]) == {b1, b2}

    for bad_sectors in (2, 3, 5, 7):
        with pytest.raises(ValueError):
            build_figure8_crossing_board(sectors=bad_sectors)


def test_validate_graph_bridges_rejects_invalid() -> None:
    board, bridges = build_celtic_knot_board()
    u, a1, a2, b1, b2 = bridges[0]

    with pytest.raises(ValueError):
        validate_graph_bridges(board, [(999, a1, a2, b1, b2)])
    with pytest.raises(ValueError):
        validate_graph_bridges(board, [bridges[0], bridges[0]])
    with pytest.raises(ValueError):
        validate_graph_bridges(board, [(u, a1, a1, b1, b2)])
    # Degree-2 cell is not a degree-4 crossing.
    deg2 = next(i for i, ns in enumerate(board.adj) if len(ns) == 2)
    with pytest.raises(ValueError):
        validate_graph_bridges(board, [(deg2, 0, 1, 2, 3)])


def test_generate_graph_bridge_puzzle_and_v2_roundtrip() -> None:
    rng = random.Random(1337)
    for builder, nc in (
        (build_celtic_knot_board, 6),
        (lambda: build_figure8_crossing_board(8), 6),
    ):
        board, bridges = builder()
        lvl = generate_graph_bridge_puzzle(
            board,
            bridges,
            num_colors=nc,
            rng=rng,
            min_path_len=3,
            forbid_self_touch=True,
            max_attempts=120,
            require_unique=True,
            strict_unique=True,
        )
        assert lvl is not None, f"failed to generate puzzle for {board.name}"
        assert lvl["num_colors"] == nc
        assert len(lvl["sol"]) == board.num_cells
        assert len(lvl["graph_bridges"]) == len(bridges)

        eps = {int(c): (int(pair[0]), int(pair[1])) for c, pair in lvl["endpoints"].items()}
        assert len(eps) == nc
        ok, reason = verify_graph_bridge_solution(
            board, lvl["sol"], eps, lvl["graph_bridges"], fill_all=True, forbid_self_touch=True
        )
        assert ok, f"{board.name}: {reason}"

        for u, a1, a2, b1, b2, ca, cb in lvl["graph_bridges"]:
            assert ca != cb
            assert lvl["sol"][u] == ca
            assert set(board.adj[u]) == {a1, a2, b1, b2}

        # Verify uniqueness via both SAT (when available) and pure-stdlib DFS.
        expanded = expand_graph_bridges(board, bridges)
        dfs_sols, _, dfs_capped = solve_graph_puzzle_dfs(
            expanded, eps, fill_all=True, forbid_self_touch=True, max_solutions=2
        )
        assert not dfs_capped and len(dfs_sols) == 1
        if sat_available():
            sat_sols, _ = solve_graph_puzzle_sat(
                expanded, eps, fill_all=True, forbid_self_touch=True, max_solutions=2
            )
            assert len(sat_sols) == 1
            assert sat_sols[0] == dfs_sols[0]

        # Round-trip through FLPK v2 binary pack format.
        raw = encode_pack_v2([lvl], title="Test Knots", fill_all=True, forbid_self_touch=True)
        decoded = decode_pack(raw)
        assert decoded["version"] == 2
        assert decoded["has_bridges"] is True
        assert len(decoded["levels"]) == 1
        dl = decoded["levels"][0]
        assert dl["graph_bridges"] == lvl["graph_bridges"]


def test_celtic_knots_pack_audit() -> None:
    pack_path = PACKS_DIR / "celtic-knots.flp.gz"
    assert pack_path.is_file(), f"Missing pack {pack_path}"
    raw = gzip.open(pack_path, "rb").read()
    decoded = decode_pack(raw)

    assert decoded["version"] == 2
    assert decoded["title"] == "Celtic & Infinity Knots"
    assert decoded["has_bridges"] is True
    assert len(decoded["levels"]) >= 12

    topo_names = {t["name"] for t in decoded["topologies"]}
    assert "celtic-knot" in topo_names
    assert "figure8-crossing-8" in topo_names

    boards = [_board_from_decoded_topo(t) for t in decoded["topologies"]]
    seen_sigs: set[tuple[str, tuple[tuple[int, int], ...]]] = set()

    for idx, rec in enumerate(decoded["levels"]):
        assert rec["board_kind"] == "topology"
        board = boards[rec["topology_index"]]
        cells = rec["cells"]
        nc = int(rec["num_colors"])
        gb = rec.get("graph_bridges") or []
        assert len(gb) >= 1, f"level {idx} missing graph_bridges"

        sol = [b & 0x7F for b in cells]
        ep_by_color: dict[int, list[int]] = {}
        for ci, b in enumerate(cells):
            assert b not in (VOID_BYTE, EMPTY_BYTE)
            if b & ENDPOINT_BIT:
                ep_by_color.setdefault(b & 0x7F, []).append(ci)
        assert sorted(ep_by_color.keys()) == list(range(nc)), f"level {idx} bad colors"
        endpoints = {c: (pair[0], pair[1]) for c, pair in ep_by_color.items()}
        for c, pair in ep_by_color.items():
            assert len(pair) == 2, f"level {idx} color {c} has {len(pair)} endpoints"

        ok, reason = verify_graph_bridge_solution(
            board, sol, endpoints, gb, fill_all=True, forbid_self_touch=True
        )
        assert ok, f"level {idx} ({board.name}) failed verification: {reason}"

        raw_bridges = [(u, a1, a2, b1, b2) for u, a1, a2, b1, b2, _, _ in gb]
        expanded = expand_graph_bridges(board, raw_bridges)
        if sat_available():
            sols, _ = solve_graph_puzzle_sat(
                expanded, endpoints, fill_all=True, forbid_self_touch=True, max_solutions=2
            )
            assert len(sols) == 1, f"level {idx} ({board.name}) not unique: {len(sols)} sols"
        else:
            sols, _, capped = solve_graph_puzzle_dfs(
                expanded, endpoints, fill_all=True, forbid_self_touch=True, max_solutions=2
            )
            assert not capped and len(sols) == 1, f"level {idx} ({board.name}) not unique"

        sig = (board.name, tuple(sorted((min(s, e), max(s, e)) for s, e in endpoints.values())))
        assert sig not in seen_sigs, f"duplicate level at index {idx}"
        seen_sigs.add(sig)


def test_silhouette_presets_all_valid_across_sizes() -> None:
    assert SILHOUETTE_PRESETS == (
        "cat",
        "owl",
        "butterfly",
        "crown",
        "heart",
        "goblet",
        "star_grid",
    )
    for preset in SILHOUETTE_PRESETS:
        for rows, cols in ((6, 6), (7, 7), (8, 8), (9, 9), (10, 10), (8, 10)):
            blocked = generate_silhouette_mask(rows, cols, preset)
            assert blocked == sorted(set(blocked))
            assert 0 < len(blocked) < rows * cols
            ok, reason = validate_silhouette_mask(blocked, rows, cols)
            assert ok, f"{preset} {rows}x{cols}: {reason}"

    with pytest.raises(ValueError):
        generate_silhouette_mask(8, 8, "unknown_animal")
    with pytest.raises(ValueError):
        generate_silhouette_mask(5, 5, "cat")


def test_parse_silhouette_mask_ascii_and_spur_pruning() -> None:
    # A 4x4 block with a 2-cell dead-end spur sticking off the top row.
    spec = """
    ..#...
    ..#...
    .####.
    .####.
    .####.
    .####.
    """
    blocked = parse_silhouette_mask(spec, 6, 6)
    active = set(range(36)) - set(blocked)
    expected_active = {r * 6 + c for r in range(2, 6) for c in range(1, 5)}
    assert active == expected_active
    assert validate_silhouette_mask(blocked, 6, 6) == (True, "ok")

    # Space-separated ASCII syntax and resampling to 8x8.
    spaced = "\n".join(
        [
            ". # # .",
            "# # # #",
            "# # # #",
            ". # # .",
        ]
    )
    blk_resampled = parse_silhouette_mask(spaced, 8, 8)
    assert 0 < len(blk_resampled) < 64
    assert validate_silhouette_mask(blk_resampled, 8, 8) == (True, "ok")

    # Direct spur pruner test on a 1-cell-wide line -> empties completely.
    assert prune_silhouette_spurs({0, 1, 2, 3}, 4, 4) == set()

    # Disconnected active components must fail validation.
    disconnected = """
    ##..##
    ##..##
    ......
    ......
    """
    with pytest.raises(ValueError, match="disconnected"):
        parse_silhouette_mask(disconnected, 4, 6)

    # All-void or spur-only grid fails validation.
    with pytest.raises(ValueError, match="no playable active cells"):
        parse_silhouette_mask("....\n####\n....\n....", 4, 4)

    # Unsupported character fails cleanly.
    with pytest.raises(ValueError, match="Unsupported character"):
        parse_silhouette_mask("##?!\n####\n####\n####", 4, 4)


def test_parse_silhouette_mask_svg_primitives() -> None:
    # 1. <rect>
    svg_rect = '<svg viewBox="0 0 100 100"><rect x="0" y="0" width="50" height="100"/></svg>'
    blk_rect = parse_silhouette_mask(svg_rect, 6, 6)
    active_rect = set(range(36)) - set(blk_rect)
    assert active_rect == {r * 6 + c for r in range(6) for c in range(3)}

    # 2. <circle> with XML namespace
    svg_circle = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        '<circle cx="50" cy="50" r="42"/>'
        "</svg>"
    )
    blk_circle = parse_silhouette_mask(svg_circle, 8, 8)
    assert 0 < len(blk_circle) < 64
    assert validate_silhouette_mask(blk_circle, 8, 8) == (True, "ok")

    # 3. <polygon> diamond
    svg_poly = '<polygon points="50,0 100,50 50,100 0,50"/>'
    blk_poly = parse_silhouette_mask(svg_poly, 8, 8)
    assert 0 < len(blk_poly) < 64
    assert validate_silhouette_mask(blk_poly, 8, 8) == (True, "ok")

    # 4. <polyline> triangle/house
    svg_polyline = '<svg viewBox="0 0 100 100"><polyline points="50,5 95,45 95,95 5,95 5,45"/></svg>'
    blk_polyline = parse_silhouette_mask(svg_polyline, 8, 8)
    assert 0 < len(blk_polyline) < 64
    assert validate_silhouette_mask(blk_polyline, 8, 8) == (True, "ok")

    # 5. <path> with M/L/H/V/Z and relative m/l/h/v/z + inner cutout hole (donut)
    svg_path = (
        '<svg viewBox="0 0 100 100">'
        '<path d="M10 10 H90 V90 L10 90 Z m25 25 h30 v30 l-30 0 z"/>'
        "</svg>"
    )
    blk_path = parse_silhouette_mask(svg_path, 8, 8)
    # Center cells should be carved out by the inner subpath hole.
    assert (3 * 8 + 3) in blk_path and (4 * 8 + 4) in blk_path
    assert validate_silhouette_mask(blk_path, 8, 8) == (True, "ok")

    # 6. Disconnected SVG circles must fail single-component validation.
    svg_two = (
        '<svg viewBox="0 0 100 100">'
        '<circle cx="20" cy="50" r="18"/>'
        '<circle cx="80" cy="50" r="18"/>'
        "</svg>"
    )
    with pytest.raises(ValueError, match="disconnected"):
        parse_silhouette_mask(svg_two, 8, 8)

    # 7. Malformed / empty SVG raises ValueError.
    with pytest.raises(ValueError):
        parse_silhouette_mask("<svg><broken", 6, 6)
    with pytest.raises(ValueError):
        parse_silhouette_mask("<svg></svg>", 6, 6)


def test_generate_silhouette_puzzle_single() -> None:
    rng = random.Random(2026)
    lvl = generate_silhouette_puzzle(7, 7, "heart", num_colors=5, rng=rng, max_attempts=100)
    assert lvl is not None
    rows, cols = lvl["rows"], lvl["cols"]
    blocked = [r * cols + c for r, c in lvl["blocked"]]
    ok, reason = verify_solution_paths(
        lvl["solutions"][0],
        lvl["puzzle"],
        rows,
        cols,
        fill_all=True,
        forbid_self_touch=True,
        blocked=blocked,
    )
    assert ok, reason


def test_party_animals_pack_audit() -> None:
    pack_path = PACKS_DIR / "shapes-party-animals.flp.gz"
    assert pack_path.is_file(), f"Missing pack {pack_path}"
    raw = gzip.open(pack_path, "rb").read()
    decoded = decode_pack(raw)

    assert decoded["version"] == 2
    assert decoded["title"] == "Party & Animal Shapes"
    assert decoded["has_shapes"] is True
    assert len(decoded["levels"]) >= 14

    represented_presets: set[str] = set()
    seen_sigs: set[tuple[int, int, tuple[int, ...], bytes]] = set()

    for idx, rec in enumerate(decoded["levels"]):
        assert rec["board_kind"] == "grid"
        rows, cols = int(rec["rows"]), int(rec["cols"])
        nc = int(rec["num_colors"])
        cells = rec["cells"]
        assert len(cells) == rows * cols

        sol = [[-1] * cols for _ in range(rows)]
        puz = [[-1] * cols for _ in range(rows)]
        blocked: list[int] = []
        ep_by_color: dict[int, list[Coord]] = {}

        for ci, b in enumerate(cells):
            r, c = divmod(ci, cols)
            if b == VOID_BYTE:
                blocked.append(ci)
                continue
            assert b != EMPTY_BYTE, f"level {idx} has empty cell {ci}"
            color = b & 0x7F
            sol[r][c] = color
            if b & ENDPOINT_BIT:
                puz[r][c] = color
                ep_by_color.setdefault(color, []).append((r, c))

        assert blocked, f"level {idx} has no silhouette mask cells"
        ok_mask, mask_reason = validate_silhouette_mask(blocked, rows, cols)
        assert ok_mask, f"level {idx} invalid mask: {mask_reason}"

        # Match against the 7 named presets.
        matched = [p for p in SILHOUETTE_PRESETS if generate_silhouette_mask(rows, cols, p) == blocked]
        assert matched, f"level {idx} mask does not match any preset in SILHOUETTE_PRESETS"
        represented_presets.update(matched)

        assert sorted(ep_by_color.keys()) == list(range(nc)), f"level {idx} bad colors"
        endpoints: dict[int, tuple[Coord, Coord]] = {}
        for color, pair in ep_by_color.items():
            assert len(pair) == 2, f"level {idx} color {color} has {len(pair)} endpoints"
            endpoints[color] = (pair[0], pair[1])

        ok_sol, sol_reason = verify_solution_paths(
            sol, puz, rows, cols, fill_all=True, forbid_self_touch=True, blocked=blocked
        )
        assert ok_sol, f"level {idx} failed path verification: {sol_reason}"

        if sat_available():
            sols, _, capped = solve_puzzle_sat(
                rows, cols, endpoints, True, True, max_solutions=2, blocked=blocked
            )
            assert not capped and len(sols) == 1, f"level {idx} not unique (SAT: {len(sols)})"
        else:
            sols, _, capped = solve_puzzle(
                rows, cols, endpoints, True, True, max_solutions=2, max_nodes=250000, blocked=blocked
            )
            assert not capped and len(sols) == 1, f"level {idx} not unique (DFS: {len(sols)})"

        sig = canonical_endpoint_signature(rows, cols, endpoints, as_blob=True)
        key = (rows, cols, tuple(blocked), sig if isinstance(sig, bytes) else bytes(str(sig), "utf-8"))
        assert key not in seen_sigs, f"duplicate level at index {idx}"
        seen_sigs.add(key)

    assert represented_presets == set(SILHOUETTE_PRESETS)
