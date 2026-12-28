"""Tests for 3D Möbius strip (`openflow.mobius3d`) and 3D Voxel layers (`openflow.mode_voxel`)."""

from __future__ import annotations

import gzip
import json
import math
import random
import struct
from pathlib import Path

import pytest

from openflow.graph_shapes import GraphBoard, verify_graph_solution
from openflow.mobius3d import (
    _mobius_point,
    build_mobius3d_board,
    canon_mobius_puzzle,
    generate_mobius_pack,
    generate_mobius_puzzle,
    mobius_seam_edges,
    solve_mobius_puzzle,
    solve_mobius_puzzle_dfs,
)
from openflow.mode_voxel import (
    TLV_LAYER_COUNT,
    build_voxel_neighbors,
    canon_voxel_puzzle,
    decode_layer_count_tlv,
    encode_layer_count_tlv,
    flat_to_voxel,
    generate_voxel_pack,
    generate_voxel_puzzle,
    solve_voxel_puzzle,
    verify_voxel_solution,
    voxel_to_flat,
)
from openflow.pack import (
    EMPTY_BYTE,
    ENDPOINT_BIT,
    TLV_TOPO_MESH3D,
    VERSION_V2,
    VOID_BYTE,
    decode_pack,
)
from openflow.solvers import sat_available

ROOT = Path(__file__).resolve().parents[1]


def _extract_layer_count_from_decoded_level(lvl: dict) -> int:
    """Read layer count whether `decode_pack_v2` parsed `0x8F` natively or kept it in `unknown_tlvs`."""
    if "layer_count" in lvl:
        return int(lvl["layer_count"])
    matches = [payload for tag, payload in (lvl.get("unknown_tlvs") or []) if tag == TLV_LAYER_COUNT]
    assert len(matches) == 1, f"Expected exactly one 0x8F TLV, got {matches!r}"
    return decode_layer_count_tlv(matches[0])


def _extract_grid_level_from_v2(lvl: dict) -> tuple[list[list[int]], dict[int, tuple[int, int]]]:
    rows, cols = int(lvl["rows"]), int(lvl["cols"])
    cells = lvl["cells"]
    sol = [[-1] * cols for _ in range(rows)]
    eps_raw: dict[int, list[int]] = {}
    for idx, b in enumerate(cells):
        r, c = divmod(idx, cols)
        if b in (VOID_BYTE, EMPTY_BYTE):
            continue
        col = b & 0x7F
        sol[r][c] = col
        if b & ENDPOINT_BIT:
            eps_raw.setdefault(col, []).append(idx)
    assert len(eps_raw) == int(lvl["num_colors"])
    eps: dict[int, tuple[int, int]] = {}
    for col, idxs in eps_raw.items():
        assert len(idxs) == 2, f"Color {col} has {len(idxs)} endpoints"
        eps[col] = (idxs[0], idxs[1])
    return sol, eps


def _extract_graph_level_from_v2(lvl: dict) -> tuple[list[int], dict[int, tuple[int, int]]]:
    cells = lvl["cells"]
    sol = [-1 if b in (VOID_BYTE, EMPTY_BYTE) else (b & 0x7F) for b in cells]
    eps_raw: dict[int, list[int]] = {}
    for idx, b in enumerate(cells):
        if b not in (VOID_BYTE, EMPTY_BYTE) and (b & ENDPOINT_BIT):
            eps_raw.setdefault(b & 0x7F, []).append(idx)
    assert len(eps_raw) == int(lvl["num_colors"])
    eps: dict[int, tuple[int, int]] = {}
    for col, idxs in eps_raw.items():
        assert len(idxs) == 2, f"Color {col} has {len(idxs)} endpoints"
        eps[col] = (idxs[0], idxs[1])
    return sol, eps


# ---------------------------------------------------------------------------
# 3D Möbius Strip tests
# ---------------------------------------------------------------------------


def test_mobius3d_geometry_and_seam_matching() -> None:
    u_segs, v_segs, R, half_w = 10, 3, 1.12, 0.42
    board = build_mobius3d_board(u_segs=u_segs, v_segs=v_segs, R=R, half_w=half_w)

    assert board.name == "mobius3d-10x3"
    assert board.num_cells == 30
    assert len(board.edges) == 50
    assert board.mesh3d is not None
    assert board.mesh3d["doubleSided"] is True
    polys3d = board.mesh3d["polys3d"]
    normals3d = board.mesh3d["normals3d"]
    assert len(polys3d) == 30
    assert len(normals3d) == 30

    # Verify unit normals and quad structure.
    for poly, norm in zip(polys3d, normals3d, strict=True):
        assert len(poly) == 4
        nlen = math.sqrt(norm[0] ** 2 + norm[1] ** 2 + norm[2] ** 2)
        assert abs(nlen - 1.0) < 1e-4

    # Exact 4-decimal half-twist seam vertex matching: pt(u_segs, v) == pt(0, v_segs - v).
    for v in range(v_segs + 1):
        p_seam = _mobius_point(u_segs, v, u_segs, v_segs, R, half_w)
        p_zero = _mobius_point(0, v_segs - v, u_segs, v_segs, R, half_w)
        assert p_seam == p_zero, f"Seam mismatch at v={v}: {p_seam} != {p_zero}"

    # Verify every adjacent pair of quads shares at least 2 exact 3D vertices (including seam!).
    for a, b in board.edges:
        verts_a = {tuple(p) for p in polys3d[a]}
        verts_b = {tuple(p) for p in polys3d[b]}
        shared = verts_a & verts_b
        assert len(shared) == 2, f"Adjacent cells ({a}, {b}) share {len(shared)} vertices"


def test_mobius3d_adjacency_and_single_open_boundary() -> None:
    u_segs, v_segs = 10, 3
    board = build_mobius3d_board(u_segs=u_segs, v_segs=v_segs)

    # Half-twist seam adjacency: (u_segs - 1, v) <-> (0, v_segs - 1 - v).
    for v in range(v_segs):
        a = (u_segs - 1) * v_segs + v
        b = v_segs - 1 - v
        assert b in board.adj[a]
        assert a in board.adj[b]

    # Open boundary across v: (u, 0) must NOT wrap to (u, v_segs - 1).
    for u in range(u_segs):
        c0 = u * v_segs
        c_last = u * v_segs + (v_segs - 1)
        assert c_last not in board.adj[c0]
        assert c0 not in board.adj[c_last]

    # Degree distribution: 20 boundary cells of deg 3, 10 interior cells of deg 4.
    degs = sorted(len(ns) for ns in board.adj)
    assert degs.count(3) == 20
    assert degs.count(4) == 10

    # Verify single boundary loop of length 2 * u_segs = 20 along v in {0, v_segs - 1}.
    boundary = {u * v_segs + v for u in range(u_segs) for v in (0, v_segs - 1)}
    visited = set()
    stack = [0]
    while stack:
        cur = stack.pop()
        if cur in visited:
            continue
        visited.add(cur)
        for nb in board.adj[cur]:
            if nb in boundary and nb not in visited:
                stack.append(nb)
    assert visited == boundary


def test_mobius3d_invalid_params_raise() -> None:
    with pytest.raises(ValueError):
        build_mobius3d_board(u_segs=2, v_segs=3)
    with pytest.raises(ValueError):
        build_mobius3d_board(u_segs=10, v_segs=0)
    with pytest.raises(ValueError):
        build_mobius3d_board(R=0.0)
    with pytest.raises(ValueError):
        build_mobius3d_board(half_w=-0.1)


def test_mobius3d_generate_and_solve_dfs_and_sat() -> None:
    board = build_mobius3d_board()
    rng = random.Random(12345)
    res = generate_mobius_puzzle(board, num_colors=6, rng=rng, prefer_sat=False)
    assert res is not None
    sol, eps = res

    ok, msg = verify_graph_solution(board, sol, eps, fill_all=True, forbid_self_touch=True)
    assert ok, msg

    sols_dfs, _nodes, hit_dfs = solve_mobius_puzzle_dfs(
        board, eps, fill_all=True, forbid_self_touch=True, max_solutions=2
    )
    assert not hit_dfs
    assert len(sols_dfs) == 1
    assert sols_dfs[0] == sol

    if sat_available():
        sols_sat, hit_sat = solve_mobius_puzzle(
            board, eps, fill_all=True, forbid_self_touch=True, max_solutions=2, prefer_sat=True
        )
        assert not hit_sat
        assert len(sols_sat) == 1
        assert sols_sat[0] == sol


def test_mobius3d_sample_pack_valid_and_unique() -> None:
    pack_path = ROOT / "packs" / "mobius3d-sample.flp.gz"
    assert pack_path.exists()
    with gzip.open(pack_path, "rb") as f:
        raw = f.read()
    pack = decode_pack(raw)

    assert pack["version"] == VERSION_V2
    assert pack["title"] == "3D Möbius Strip"
    assert pack["fill_all"] is True
    assert pack["forbid_self_touch"] is True
    assert len(pack["topologies"]) == 1
    assert len(pack["levels"]) == 15

    topo = pack["topologies"][0]
    assert topo["name"] == "mobius3d-10x3"
    assert len(topo["polygons"]) == 30
    assert len(topo["edges"]) == 50
    topo_tlvs = {tag: payload for tag, _flags, payload in (topo.get("tlvs") or [])}
    assert TLV_TOPO_MESH3D in topo_tlvs
    mesh3d = json.loads(topo_tlvs[TLV_TOPO_MESH3D].decode("utf-8"))
    assert mesh3d["doubleSided"] is True
    assert len(mesh3d["polys3d"]) == 30
    assert len(mesh3d["normals3d"]) == 30

    # Rebuild GraphBoard from decoded topology to audit every level end-to-end.
    n = len(topo["polygons"])
    adj_lists: list[list[int]] = [[] for _ in range(n)]
    for u, v in topo["edges"]:
        adj_lists[u].append(v)
        adj_lists[v].append(u)
    board = GraphBoard(
        name=topo["name"],
        polygons=tuple(tuple((float(p[0]), float(p[1])) for p in poly) for poly in topo["polygons"]),
        centers=tuple((float(c[0]), float(c[1])) for c in topo["centers"]),
        edges=tuple((int(u), int(v)) for u, v in topo["edges"]),
        adj=tuple(tuple(sorted(ns)) for ns in adj_lists),
        viewbox=(float(topo["viewbox"][0]), float(topo["viewbox"][1])),
        mesh3d=mesh3d,
    )

    seam = mobius_seam_edges(10, 3)
    canons: set[tuple[int, ...]] = set()
    for idx, lvl in enumerate(pack["levels"]):
        assert lvl["board_kind"] == "topology"
        assert lvl["topology_index"] == 0
        sol, eps = _extract_graph_level_from_v2(lvl)
        ok, msg = verify_graph_solution(board, sol, eps, fill_all=True, forbid_self_touch=True)
        assert ok, f"Möbius level {idx} failed verify: {msg}"
        assert any(sol[a] >= 0 and sol[a] == sol[b] for a, b in seam), (
            f"Möbius level {idx} does not cross half-twist seam"
        )
        sols, hit_limit = solve_mobius_puzzle(
            board, eps, fill_all=True, forbid_self_touch=True, max_solutions=2
        )
        assert not hit_limit and len(sols) == 1, f"Möbius level {idx} not unique (sols={len(sols)})"
        assert sols[0] == sol
        canons.add(canon_mobius_puzzle(eps, 10, 3))

    assert len(canons) == 15


def test_generate_mobius_pack_small_roundtrip() -> None:
    raw, levels = generate_mobius_pack(count=2, seed=999, color_counts=(6,), prefer_sat=False)
    assert len(levels) == 2
    dec = decode_pack(raw)
    assert dec["title"] == "3D Möbius Strip"
    assert len(dec["levels"]) == 2


# ---------------------------------------------------------------------------
# 3D Voxel Layers tests
# ---------------------------------------------------------------------------


def test_voxel_coords_and_tlv_roundtrip() -> None:
    for z in range(3):
        for r in range(4):
            for c in range(5):
                idx = voxel_to_flat(z, r, c, 4, 5)
                assert flat_to_voxel(idx, 4, 5) == (z, r, c)

    tag, payload = encode_layer_count_tlv(4)
    assert tag == 0x8F
    assert payload == struct.pack("<B", 4)
    assert decode_layer_count_tlv(payload) == 4

    with pytest.raises(ValueError):
        encode_layer_count_tlv(1)
    with pytest.raises(ValueError):
        encode_layer_count_tlv(256)
    with pytest.raises(ValueError):
        decode_layer_count_tlv(b"")
    with pytest.raises(ValueError):
        decode_layer_count_tlv(b"\x01")
    with pytest.raises(ValueError):
        decode_layer_count_tlv(b"\x03\x00")


def test_build_voxel_neighbors_true_3d_no_false_seam() -> None:
    nbrs3 = build_voxel_neighbors(3, 3, 3)
    assert len(nbrs3) == 27
    # Exact Manhattan distance 1 in 3D for every neighbor edge.
    edge_count = 0
    for u, ns in enumerate(nbrs3):
        z1, r1, c1 = flat_to_voxel(u, 3, 3)
        for v in ns:
            assert u in nbrs3[v]
            z2, r2, c2 = flat_to_voxel(v, 3, 3)
            assert abs(z1 - z2) + abs(r1 - r2) + abs(c1 - c2) == 1
            if u < v:
                edge_count += 1
    assert edge_count == 54

    # Degree distribution on 3x3x3: 8 corners (3), 12 edges (4), 6 face centers (5), 1 center (6).
    degs = sorted(len(ns) for ns in nbrs3)
    assert degs.count(3) == 8
    assert degs.count(4) == 12
    assert degs.count(5) == 6
    assert degs.count(6) == 1

    # Explicitly assert NO false 2D seam between r = H - 1 of layer z and r = 0 of layer z + 1!
    for z in range(2):
        for c in range(3):
            u = voxel_to_flat(z, 2, c, 3, 3)
            v = voxel_to_flat(z + 1, 0, c, 3, 3)
            assert v not in nbrs3[u]
            assert u not in nbrs3[v]
            # True z-neighbor IS present: (z, 2, c) <-> (z + 1, 2, c).
            v_true = voxel_to_flat(z + 1, 2, c, 3, 3)
            assert v_true in nbrs3[u]

    # 4x4x4 edge count = 3 * 4 * 4 * 3 = 144.
    nbrs4 = build_voxel_neighbors(4, 4, 4)
    assert len(nbrs4) == 64
    assert sum(len(ns) for ns in nbrs4) == 288


def test_verify_voxel_solution_rejects_false_2d_seam_and_bad_cases() -> None:
    # 2x2x2 voxel grid (rows=4, cols=2).
    # In flattened 2D rows: layer 0 is rows 0..1, layer 1 is rows 2..3.
    # A path trying to jump from (z=0, r=1, c=0) [row 1, col 0] to (z=1, r=0, c=0) [row 2, col 0]
    # is adjacent in 2D flattened rows, NOT in 3D!
    sol_false_seam = [
        [1, 1],  # z=0, r=0
        [0, 1],  # z=0, r=1 -> cell (0,1,0) has color 0
        [0, 1],  # z=1, r=0 -> cell (1,0,0) has color 0 (NOT 3D adjacent to (0,1,0)!)
        [1, 1],  # z=1, r=1
    ]
    eps_false_seam = {
        0: ((0, 1, 0), (1, 0, 0)),
        1: ((0, 0, 0), (1, 1, 0)),
    }
    ok, msg = verify_voxel_solution(sol_false_seam, eps_false_seam, 2, 2, 2)
    assert not ok
    assert "bad_endpoint_deg" in msg or "disconnected" in msg

    sol_clean = [
        [0, 1],  # z=0, r=0
        [0, 1],  # z=0, r=1
        [0, 1],  # z=1, r=0
        [0, 1],  # z=1, r=1
    ]
    # Valid self-touch-free 2x2x2 paths crossing layers via true 3D z-steps:
    # Color 0: (0,0,0)-(0,0,1)-(0,1,1)-(1,1,1)
    # Color 1: (0,1,0)-(1,1,0)-(1,0,0)-(1,0,1)
    sol_good = [
        [0, 0],  # z=0, r=0: (0,0,0)=0, (0,0,1)=0
        [1, 0],  # z=0, r=1: (0,1,0)=1, (0,1,1)=0
        [1, 1],  # z=1, r=0: (1,0,0)=1, (1,0,1)=1
        [1, 0],  # z=1, r=1: (1,1,0)=1, (1,1,1)=0
    ]
    eps_good = {
        0: ((0, 0, 0), (1, 1, 1)),
        1: ((0, 1, 0), (1, 0, 1)),
    }
    ok_g, msg_g = verify_voxel_solution(sol_good, eps_good, 2, 2, 2, fill_all=True, forbid_self_touch=True)
    assert ok_g, msg_g

    # Verify flat 1D solution + puzzle 2D grid input also works.
    flat_good = [v for row in sol_good for v in row]
    puzzle_good = [
        [0, -1],
        [1, -1],
        [-1, 1],
        [-1, 0],
    ]
    ok_flat, msg_flat = verify_voxel_solution(flat_good, puzzle_good, 2, 2, 2)
    assert ok_flat, msg_flat

    # Unfilled cell rejected under fill_all=True.
    sol_unfilled = [row[:] for row in sol_good]
    sol_unfilled[0][0] = -1
    ok_u, _ = verify_voxel_solution(sol_unfilled, eps_good, 2, 2, 2, fill_all=True)
    assert not ok_u

    # Orphan color rejected.
    sol_orphan = [row[:] for row in sol_good]
    sol_orphan[0][1] = 2
    ok_o, msg_o = verify_voxel_solution(sol_orphan, eps_good, 2, 2, 2)
    assert not ok_o and "orphan_color" in msg_o

    # Blocked voxel respected by neighbors, verifier, and solver.
    # Blocked (0,0,1) and (1,0,1):
    # Color 0: (0,0,0)-(1,0,0)-(1,1,0)
    # Color 1: (0,1,0)-(0,1,1)-(1,1,1)
    sol_blk = [
        [0, -1],
        [1, 1],
        [0, -1],
        [0, 1],
    ]
    eps_blk = {0: ((0, 0, 0), (1, 1, 0)), 1: ((0, 1, 0), (1, 1, 1))}
    blk = {voxel_to_flat(0, 0, 1, 2, 2), voxel_to_flat(1, 0, 1, 2, 2)}
    ok_b, msg_b = verify_voxel_solution(sol_blk, eps_blk, 2, 2, 2, blocked=blk)
    assert ok_b, msg_b
    sols_blk_dfs, _, hit_blk_dfs = solve_voxel_puzzle(
        2, 2, 2, eps_blk, blocked=blk, max_solutions=2, prefer_sat=False
    )
    assert not hit_blk_dfs and len(sols_blk_dfs) == 1 and sols_blk_dfs[0] == sol_blk
    if sat_available():
        sols_blk_sat, _, hit_blk_sat = solve_voxel_puzzle(
            2, 2, 2, eps_blk, blocked=blk, max_solutions=2, prefer_sat=True
        )
        assert not hit_blk_sat and len(sols_blk_sat) == 1 and sols_blk_sat[0] == sol_blk

    # Self-touching 4-cycle rejected under forbid_self_touch=True, accepted under forbid_self_touch=False.
    eps_touch = {
        0: ((0, 0, 0), (1, 0, 0)),
        1: ((0, 0, 1), (1, 0, 1)),
    }
    ok_st, _ = verify_voxel_solution(sol_clean, eps_touch, 2, 2, 2, forbid_self_touch=True)
    assert not ok_st
    ok_nst, msg_nst = verify_voxel_solution(sol_clean, eps_touch, 2, 2, 2, forbid_self_touch=False)
    assert ok_nst, msg_nst


def test_voxel_generate_and_solve_dfs_vs_sat() -> None:
    rng = random.Random(777)
    lvl = generate_voxel_puzzle(3, 3, 3, num_colors=5, rng=rng, prefer_sat=False)
    assert lvl is not None
    assert lvl["rows"] == 9
    assert lvl["cols"] == 3
    assert lvl["extra_tlvs"] == [(0x8F, struct.pack("<B", 3))]

    ok, msg = verify_voxel_solution(lvl["solutions"][0], lvl["endpoints"], 3, 3, 3)
    assert ok, msg

    sols_dfs, _nodes, hit_dfs = solve_voxel_puzzle(
        3, 3, 3, lvl["endpoints"], max_solutions=2, prefer_sat=False
    )
    assert not hit_dfs
    assert len(sols_dfs) == 1
    assert sols_dfs[0] == lvl["solutions"][0]

    if sat_available():
        sols_sat, _confs, hit_sat = solve_voxel_puzzle(
            3, 3, 3, lvl["endpoints"], max_solutions=2, prefer_sat=True
        )
        assert not hit_sat
        assert len(sols_sat) == 1
        assert sols_sat[0] == lvl["solutions"][0]


def test_voxel3d_sample_pack_valid_and_unique() -> None:
    pack_path = ROOT / "packs" / "voxel3d-sample.flp.gz"
    assert pack_path.exists()
    with gzip.open(pack_path, "rb") as f:
        raw = f.read()
    pack = decode_pack(raw)

    assert pack["version"] == VERSION_V2
    assert pack["title"] == "3D Voxel Layers"
    assert pack["fill_all"] is True
    assert pack["forbid_self_touch"] is True
    assert len(pack["levels"]) == 12

    count_3 = 0
    count_4 = 0
    canons_3: set[tuple[int, ...]] = set()
    canons_4: set[tuple[int, ...]] = set()

    for idx, lvl in enumerate(pack["levels"]):
        assert lvl["board_kind"] == "grid"
        layers = _extract_layer_count_from_decoded_level(lvl)
        rows = int(lvl["rows"])
        cols = int(lvl["cols"])
        assert rows % layers == 0
        height = rows // layers
        width = cols

        if (layers, height, width) == (3, 3, 3):
            count_3 += 1
        elif (layers, height, width) == (4, 4, 4):
            count_4 += 1
        else:
            pytest.fail(f"Unexpected voxel dimensions at level {idx}: {layers}x{height}x{width}")

        sol, eps = _extract_grid_level_from_v2(lvl)
        ok, msg = verify_voxel_solution(
            sol, eps, layers, height, width, fill_all=True, forbid_self_touch=True
        )
        assert ok, f"Voxel level {idx} failed verify: {msg}"

        sols, _nodes, hit_limit = solve_voxel_puzzle(
            layers, height, width, eps, fill_all=True, forbid_self_touch=True, max_solutions=2
        )
        assert not hit_limit and len(sols) == 1, f"Voxel level {idx} not unique (sols={len(sols)})"
        assert sols[0] == sol

        ckey = canon_voxel_puzzle(eps, layers, height, width)
        if layers == 3:
            canons_3.add(ckey)
        else:
            canons_4.add(ckey)

    assert count_3 == 8
    assert count_4 == 4
    assert len(canons_3) == 8
    assert len(canons_4) == 4


def test_generate_voxel_pack_small_roundtrip() -> None:
    raw, levels = generate_voxel_pack(count_3x3x3=1, count_4x4x4=0, seed=4242, prefer_sat=False)
    assert len(levels) == 1
    dec = decode_pack(raw)
    assert dec["title"] == "3D Voxel Layers"
    assert len(dec["levels"]) == 1
    assert _extract_layer_count_from_decoded_level(dec["levels"][0]) == 3


def test_pure_stdlib_runtime_no_toplevel_pysat() -> None:
    import ast

    for rel in ("openflow/mobius3d.py", "openflow/mode_voxel.py"):
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("pysat"), f"Top-level pysat import in {rel}"
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert not mod.startswith("pysat"), f"Top-level pysat import in {rel}"


def test_sample_packs_unique_under_pure_stdlib_dfs() -> None:
    # Verify all 15 Möbius levels are unique under pure-stdlib DFS.
    with gzip.open(ROOT / "packs" / "mobius3d-sample.flp.gz", "rb") as f:
        m_pack = decode_pack(f.read())
    board = build_mobius3d_board()
    for idx, lvl in enumerate(m_pack["levels"]):
        sol, eps = _extract_graph_level_from_v2(lvl)
        sols, _nodes, hit_limit = solve_mobius_puzzle_dfs(
            board, eps, fill_all=True, forbid_self_touch=True, max_solutions=2
        )
        assert not hit_limit and len(sols) == 1 and sols[0] == sol, f"Möbius DFS failed at {idx}"

    # Verify all 12 Voxel levels (8 3x3x3 + 4 4x4x4) are unique under pure-stdlib DFS.
    with gzip.open(ROOT / "packs" / "voxel3d-sample.flp.gz", "rb") as f:
        v_pack = decode_pack(f.read())
    for idx, lvl in enumerate(v_pack["levels"]):
        layers = _extract_layer_count_from_decoded_level(lvl)
        height = int(lvl["rows"]) // layers
        width = int(lvl["cols"])
        sol, eps = _extract_grid_level_from_v2(lvl)
        sols, _nodes, hit_limit = solve_voxel_puzzle(
            layers, height, width, eps, fill_all=True, forbid_self_touch=True, max_solutions=2, prefer_sat=False
        )
        assert not hit_limit and len(sols) == 1 and sols[0] == sol, f"Voxel DFS failed at {idx}"
