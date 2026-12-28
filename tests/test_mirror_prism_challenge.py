"""Comprehensive tests for Mirror Symmetry, Color Prisms, and One-Stroke Challenge modes."""

from __future__ import annotations

import ast
import gzip
import random
import struct
import sys
from pathlib import Path

import pytest

from openflow.geometry import (
    build_grid_neighbors,
    endpoints_to_grid,
    normalize_links,
    normalize_walls,
)
from openflow.mode_challenges import (
    MODE_BLIND,
    MODE_ONE_STROKE,
    MODE_ZEN,
    decode_mode_tlv,
    encode_mode_tlv,
    generate_one_stroke_puzzle,
    solve_one_stroke_puzzle,
    trace_one_stroke_path,
    verify_one_stroke_solution,
)
from openflow.mode_mirror import (
    MIRROR_AXIS_HORIZONTAL,
    MIRROR_AXIS_ROT180,
    MIRROR_AXIS_VERTICAL,
    decode_mirror_axis_tlv,
    encode_mirror_axis_tlv,
    generate_partition_mirror,
    infer_mirror_partners,
    mirror_cell_index,
    mirror_coord,
    solve_puzzle_mirror,
    verify_mirror_solution,
)
from openflow.mode_prism import (
    MAX_PALETTE_COLORS,
    decode_prism_nodes_tlv,
    encode_prism_nodes_tlv,
    generate_prism_puzzle,
    normalize_prism_nodes,
    solve_puzzle_prism,
    verify_prism_solution,
)
from openflow.pack import (
    ENDPOINT_BIT,
    TLV_MIRROR_AXIS,
    TLV_MODE,
    TLV_PRISM_NODES,
    VERSION_V2,
    _decode_pack_to_dicts,
    audit_levels,
    decode_pack_v2,
)
from openflow.solvers import solve_puzzle

ROOT = Path(__file__).resolve().parent.parent
PACKS_DIR = ROOT / "packs"


def _extract_raw_level_tlvs(raw: bytes) -> list[list[tuple[int, bytes]]]:
    """Parse FLPK v2 raw binary bytes directly to inspect exact per-level TLV payloads."""
    _magic, version, _flags, level_count, topo_count, title_len, meta_len, _res = (
        struct.unpack_from("<4sBBHHHII", raw, 0)
    )
    assert version == VERSION_V2
    assert topo_count == 0
    pos = struct.calcsize("<4sBBHHHII") + title_len + meta_len
    all_tlvs: list[list[tuple[int, bytes]]] = []
    for _ in range(level_count):
        board_kind, l_flags, _num_colors = raw[pos], raw[pos + 1], raw[pos + 2]
        pos += 3
        assert board_kind == 0
        rows, cols = raw[pos], raw[pos + 1]
        pos += 2 + rows * cols
        tlvs: list[tuple[int, bytes]] = []
        if l_flags & (1 << 3):
            (tlv_count,) = struct.unpack_from("<H", raw, pos)
            pos += 2
            for _ in range(tlv_count):
                tag, _tflags, length = struct.unpack_from("<BBI", raw, pos)
                pos += 6
                payload = raw[pos : pos + length]
                pos += length
                tlvs.append((tag, payload))
        all_tlvs.append(tlvs)
    assert pos == len(raw)
    return all_tlvs


def _cells_to_grids_and_endpoints(
    rec: dict,
) -> tuple[list[list[int]], list[list[int]], dict[int, tuple[tuple[int, int], tuple[int, int]]]]:
    rows, cols = int(rec["rows"]), int(rec["cols"])
    cells: bytes = rec["cells"]
    puzzle = [[-1] * cols for _ in range(rows)]
    sol = [[-1] * cols for _ in range(rows)]
    ep_lists: dict[int, list[tuple[int, int]]] = {}
    for idx, b in enumerate(cells):
        r, c = divmod(idx, cols)
        color = b & 0x7F
        sol[r][c] = color
        if b & ENDPOINT_BIT:
            puzzle[r][c] = color
            ep_lists.setdefault(color, []).append((r, c))
    endpoints: dict[int, tuple[tuple[int, int], tuple[int, int]]] = {}
    for col, pts in ep_lists.items():
        assert len(pts) == 2, f"Color {col} has {len(pts)} endpoints"
        endpoints[col] = (pts[0], pts[1])
    return puzzle, sol, endpoints


# ---------------------------------------------------------------------------
# Pure stdlib invariant
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "module_rel",
    [
        "openflow/mode_mirror.py",
        "openflow/mode_prism.py",
        "openflow/mode_challenges.py",
    ],
)
def test_runtime_pure_stdlib(module_rel: str) -> None:
    src = (ROOT / module_rel).read_text(encoding="utf-8")
    tree = ast.parse(src)
    allowed = set(sys.stdlib_module_names) | {"openflow"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                assert top in allowed, f"Non-stdlib import {alias.name!r} in {module_rel}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            assert top in allowed, f"Non-stdlib import {node.module!r} in {module_rel}"


# ---------------------------------------------------------------------------
# Mirror Symmetry unit tests
# ---------------------------------------------------------------------------


def test_mirror_cell_index_and_coord_involution() -> None:
    for rows, cols in ((6, 6), (4, 6), (5, 4)):
        for axis in (MIRROR_AXIS_VERTICAL, MIRROR_AXIS_HORIZONTAL, MIRROR_AXIS_ROT180):
            for idx in range(rows * cols):
                m = mirror_cell_index(idx, rows, cols, axis)
                assert mirror_cell_index(m, rows, cols, axis) == idx
                r, c = divmod(idx, cols)
                mr, mc = mirror_coord(r, c, rows, cols, axis)
                assert mr * cols + mc == m

    assert mirror_cell_index(0, 6, 6, MIRROR_AXIS_VERTICAL) == 5
    assert mirror_cell_index(7, 6, 6, MIRROR_AXIS_VERTICAL) == 10
    assert mirror_cell_index(0, 6, 6, MIRROR_AXIS_HORIZONTAL) == 30
    assert mirror_cell_index(7, 6, 6, MIRROR_AXIS_HORIZONTAL) == 25
    assert mirror_cell_index(0, 6, 6, MIRROR_AXIS_ROT180) == 35
    assert mirror_cell_index(7, 6, 6, MIRROR_AXIS_ROT180) == 28

    with pytest.raises(ValueError):
        mirror_cell_index(0, 6, 6, 0)
    with pytest.raises(ValueError):
        mirror_cell_index(0, 6, 6, 4)
    with pytest.raises(ValueError):
        mirror_cell_index(36, 6, 6, 1)


def test_mirror_axis_tlv_roundtrip_and_bounds() -> None:
    for axis in (1, 2, 3):
        payload = encode_mirror_axis_tlv(axis)
        assert len(payload) == 1
        assert decode_mirror_axis_tlv(payload) == axis
    with pytest.raises(ValueError):
        encode_mirror_axis_tlv(0)
    with pytest.raises(ValueError):
        decode_mirror_axis_tlv(b"")
    with pytest.raises(ValueError):
        decode_mirror_axis_tlv(b"\x01\x02")
    with pytest.raises(ValueError):
        decode_mirror_axis_tlv(b"\x04")


def test_infer_mirror_partners_valid_and_invalid() -> None:
    # Valid vertical mirror pair: color 0 on left, color 1 on right.
    eps = {
        0: ((0, 0), (2, 1)),
        1: ((0, 5), (2, 4)),
        2: ((3, 0), (5, 2)),
        3: ((3, 5), (5, 3)),
    }
    partners = infer_mirror_partners(eps, 6, 6, MIRROR_AXIS_VERTICAL)
    assert partners == {0: 1, 1: 0, 2: 3, 3: 2}
    # Also accepts 2D puzzle grid directly.
    puz = endpoints_to_grid(6, 6, eps)
    assert infer_mirror_partners(puz, 6, 6, MIRROR_AXIS_VERTICAL) == partners

    # Rejects self-mirroring color (twin == c).
    self_mirror = {0: ((0, 0), (0, 5))}
    with pytest.raises(ValueError, match="mirrors onto itself"):
        infer_mirror_partners(self_mirror, 6, 6, MIRROR_AXIS_VERTICAL)

    # Rejects unpaired/asymmetric color.
    asymmetric = {0: ((0, 0), (2, 1)), 1: ((0, 5), (3, 4))}
    with pytest.raises(ValueError):
        infer_mirror_partners(asymmetric, 6, 6, MIRROR_AXIS_VERTICAL)

    # Rejects fixed-point endpoint on odd column grid.
    fixed_ep = {0: ((0, 2), (1, 0)), 1: ((0, 2), (1, 4))}
    with pytest.raises(ValueError):
        infer_mirror_partners(fixed_ep, 5, 5, MIRROR_AXIS_VERTICAL)


def test_mirror_generate_solve_verify_and_midline_crossing() -> None:
    rng = random.Random(12345)
    for axis in (MIRROR_AXIS_VERTICAL, MIRROR_AXIS_HORIZONTAL, MIRROR_AXIS_ROT180):
        part = generate_partition_mirror(
            rows=6,
            cols=6,
            num_colors=6,
            axis=axis,
            fill_all=True,
            forbid_self_touch=True,
            min_path_len=3,
            rng=rng,
            require_midline_crossing=(axis == MIRROR_AXIS_ROT180),
        )
        assert part is not None
        sol, eps = part
        puz = endpoints_to_grid(6, 6, eps)
        ok, reason = verify_mirror_solution(sol, puz, 6, 6, axis)
        assert ok, reason

        sols, _nodes, hit_limit = solve_puzzle_mirror(6, 6, eps, axis=axis, max_solutions=2)
        assert not hit_limit
        assert sol in sols

        # Break symmetry in a copy of sol and confirm verifier catches it.
        bad_sol = [row[:] for row in sol]
        for r in range(6):
            for c in range(6):
                if puz[r][c] == -1:
                    bad_sol[r][c] = (bad_sol[r][c] + 1) % 6
                    break
            else:
                continue
            break
        ok_bad, _ = verify_mirror_solution(bad_sol, puz, 6, 6, axis)
        assert not ok_bad


def test_mirror_rot180_explicit_midline_crossing_solution() -> None:
    # 4x4 board under axis=3 (180-deg rotational): both twin paths cross the midline
    # without colliding with each other!
    # Color 0: (0,0)->(0,1)->(0,2)->(0,3)->(1,3)->(1,2)->(1,1)->(1,0)  (crosses vertical midline)
    # Color 1 (twin): (3,3)->(3,2)->(3,1)->(3,0)->(2,0)->(2,1)->(2,2)->(2,3)
    sol = [
        [0, 0, 0, 0],
        [0, 0, 0, 0],
        [1, 1, 1, 1],
        [1, 1, 1, 1],
    ]
    # Make a non-self-touching 4x4 crossing board with 2 twin pairs (4 colors):
    # 0: (0,0)-(0,1)-(0,2)-(1,2)  [crosses c=1|2!]
    # 1 (twin of 0): (3,3)-(3,2)-(3,1)-(2,1)
    # 2: (1,0)-(1,1)-(2,0)-(3,0)  [wait: (1,1) not adj to (2,0); use valid paths:]
    # 0: (0,0)->(0,1)->(0,2)->(0,3) (crosses vertical midline!)
    # 1: (3,3)->(3,2)->(3,1)->(3,0) (exact 180-deg twin of 0!)
    # 2: (1,0)->(1,1)->(1,2)->(1,3) (crosses vertical midline!)
    # 3: (2,3)->(2,2)->(2,1)->(2,0) (exact 180-deg twin of 2!)
    sol = [
        [0, 0, 0, 0],
        [2, 2, 2, 2],
        [3, 3, 3, 3],
        [1, 1, 1, 1],
    ]
    eps = {
        0: ((0, 0), (0, 3)),
        1: ((3, 0), (3, 3)),
        2: ((1, 0), (1, 3)),
        3: ((2, 0), (2, 3)),
    }
    puz = endpoints_to_grid(4, 4, eps)
    ok, reason = verify_mirror_solution(sol, puz, 4, 4, MIRROR_AXIS_ROT180)
    assert ok, reason
    sols, _, hit_limit = solve_puzzle_mirror(4, 4, eps, MIRROR_AXIS_ROT180, max_solutions=5)
    assert not hit_limit
    assert sol in sols
    # Under axis=1 (vertical), each color mirrors onto itself -> rejected!
    ok_v, _ = verify_mirror_solution(sol, puz, 4, 4, MIRROR_AXIS_VERTICAL)
    assert not ok_v
    sols_v, _, _ = solve_puzzle_mirror(4, 4, eps, MIRROR_AXIS_VERTICAL, max_solutions=2)
    assert sols_v == []


def test_mirror_pack_end_to_end() -> None:
    pack_path = PACKS_DIR / "mirror-6x6.flp.gz"
    assert pack_path.is_file()
    with gzip.open(pack_path, "rb") as f:
        raw = f.read()

    pack = decode_pack_v2(raw)
    assert pack["version"] == VERSION_V2
    assert pack["title"] == "Mirror Symmetry"
    assert pack["fill_all"] is True
    assert pack["forbid_self_touch"] is True
    assert len(pack["levels"]) == 18

    raw_tlvs = _extract_raw_level_tlvs(raw)
    axis_counts = {1: 0, 2: 0, 3: 0}
    rot180_crossings = 0

    for idx, (rec, tlvs) in enumerate(zip(pack["levels"], raw_tlvs, strict=True)):
        assert rec["board_kind"] == "grid"
        assert rec["rows"] == 6 and rec["cols"] == 6
        assert rec["num_colors"] % 2 == 0 and rec["num_colors"] >= 2

        # Exact TLV 0x8E (<B) contract check.
        axis_tlvs = [payload for tag, payload in tlvs if tag == TLV_MIRROR_AXIS]
        assert len(axis_tlvs) == 1, f"Level {idx} missing or duplicate 0x8E TLV"
        axis = decode_mirror_axis_tlv(axis_tlvs[0])
        assert axis in (1, 2, 3)
        axis_counts[axis] += 1

        # Compatible with both pre-merge unknown_tlvs and post-merge mirror_axis.
        if "mirror_axis" in rec:
            assert rec["mirror_axis"] == axis
        else:
            unk = dict(rec.get("unknown_tlvs") or [])
            assert unk[TLV_MIRROR_AXIS] == struct.pack("<B", axis)

        puzzle, sol, endpoints = _cells_to_grids_and_endpoints(rec)
        assert sorted(endpoints.keys()) == list(range(rec["num_colors"]))
        partners = infer_mirror_partners(endpoints, 6, 6, axis)
        assert all(twin != c and partners[twin] == c for c, twin in partners.items())

        ok, reason = verify_mirror_solution(sol, puzzle, 6, 6, axis)
        assert ok, f"Level {idx} failed mirror verify: {reason}"

        sols_strict, _n1, h1 = solve_puzzle_mirror(
            6, 6, endpoints, axis=axis, fill_all=True, forbid_self_touch=True, max_solutions=2
        )
        assert not h1 and len(sols_strict) == 1 and sols_strict[0] == sol

        sols_loose, _n2, h2 = solve_puzzle_mirror(
            6, 6, endpoints, axis=axis, fill_all=True, forbid_self_touch=False, max_solutions=2
        )
        assert not h2 and len(sols_loose) == 1

        if axis == MIRROR_AXIS_ROT180:
            for c in range(rec["num_colors"]):
                cells = [(r, col) for r in range(6) for col in range(6) if sol[r][col] == c]
                if (any(col < 3 for _, col in cells) and any(col >= 3 for _, col in cells)) or (
                    any(r < 3 for r, _ in cells) and any(r >= 3 for r, _ in cells)
                ):
                    rot180_crossings += 1
                    break

    assert axis_counts == {1: 6, 2: 6, 3: 6}
    assert rot180_crossings == 6

    audit = audit_levels(_decode_pack_to_dicts(pack))
    assert audit["total"] == 18
    assert audit["dup_d4"] == 0


# ---------------------------------------------------------------------------
# Color Prisms unit tests
# ---------------------------------------------------------------------------


def test_prism_tlv_roundtrip_and_validation() -> None:
    nodes = [(25, 1, 6), (7, 0, 5)]
    payload = encode_prism_nodes_tlv(nodes)
    assert len(payload) == 1 + 2 * 4
    decoded = decode_prism_nodes_tlv(payload)
    # Must be sorted by prism_cell ascending.
    assert decoded == [(7, 0, 5), (25, 1, 6)]

    # Truncation / malformed checks.
    with pytest.raises(ValueError, match="Truncated TLV_PRISM_NODES"):
        decode_prism_nodes_tlv(b"")
    with pytest.raises(ValueError, match="Truncated TLV_PRISM_NODES"):
        decode_prism_nodes_tlv(b"\x02\x07\x00\x00\x05")

    # Validation checks in normalize_prism_nodes.
    assert normalize_prism_nodes([((1, 1), 0, 5)], 6, 6, num_colors=5) == [(7, 0, 5)]
    with pytest.raises(ValueError):
        normalize_prism_nodes([(7, 0, 4)], 6, 6, num_colors=5)  # c1 < num_colors
    with pytest.raises(ValueError):
        normalize_prism_nodes([(7, 0, MAX_PALETTE_COLORS)], 6, 6, num_colors=5)  # c1 >= 16
    with pytest.raises(ValueError):
        normalize_prism_nodes([(7, 0, 5), (7, 1, 6)], 6, 6, num_colors=5)  # dup cell
    with pytest.raises(ValueError):
        normalize_prism_nodes([(7, 0, 5), (8, 0, 6)], 6, 6, num_colors=5)  # dup c0
    with pytest.raises(ValueError):
        normalize_prism_nodes([(7, 0, 5), (8, 1, 5)], 6, 6, num_colors=5)  # dup c1


def test_prism_solver_disambiguates_multiple_solutions_and_partial_fill() -> None:
    # 5x5 3-color board with exactly 2 standard solutions (fill_all=True, forbid_self_touch=True):
    # Sol A routes color 0 around (0,0) and color 2 directly; Sol B routes color 2 around (0,0).
    eps = {0: ((1, 4), (2, 2)), 1: ((1, 1), (3, 3)), 2: ((0, 4), (2, 3))}
    puz = endpoints_to_grid(5, 5, eps)
    std_sols, _, h_std = solve_puzzle(5, 5, eps, fill_all=True, forbid_self_touch=True, max_solutions=5)
    assert not h_std and len(std_sols) == 2

    # Pin cell (0,0) = flat 0 to color 0 via prism (0, 0, 3) -> forces Sol A only!
    prism_a = [(0, 0, 3)]
    sols_a, _, ha = solve_puzzle_prism(5, 5, eps, prism_a, fill_all=True, forbid_self_touch=True, max_solutions=5)
    assert not ha and len(sols_a) == 1
    assert sols_a[0][0][0] == 0
    ok_a, reason_a = verify_prism_solution(sols_a[0], puz, 5, 5, prism_a)
    assert ok_a, reason_a

    # The other solution fails verify_prism_solution!
    other_sol = std_sols[0] if std_sols[1] == sols_a[0] else std_sols[1]
    ok_other, reason_other = verify_prism_solution(other_sol, puz, 5, 5, prism_a)
    assert not ok_other and "prism_missed" in reason_other

    # Pin cell (0,0) = flat 0 to color 2 via prism (0, 2, 3) -> forces Sol B only!
    prism_b = [(0, 2, 3)]
    sols_b, _, hb = solve_puzzle_prism(5, 5, eps, prism_b, fill_all=True, forbid_self_touch=True, max_solutions=5)
    assert not hb and len(sols_b) == 1
    assert sols_b[0] == other_sol

    # Also test fill_all=False: color 0 MUST still route through its prism cell (0,0)!
    sols_partial, _, hp = solve_puzzle_prism(
        5, 5, eps, prism_a, fill_all=False, forbid_self_touch=True, max_solutions=5
    )
    assert not hp and len(sols_partial) >= 1
    for sp in sols_partial:
        assert sp[0][0] == 0
        ok_p, r_p = verify_prism_solution(sp, puz, 5, 5, prism_a, fill_all=False)
        assert ok_p, r_p

    # Prism on an endpoint cell (1,4)=9 -> unsolvable.
    sols_ep, _, _ = solve_puzzle_prism(5, 5, eps, [(9, 0, 3)])
    assert sols_ep == []


def test_prism_generate_single_puzzle() -> None:
    rng = random.Random(999)
    lvl = generate_prism_puzzle(6, 6, 5, rng)
    assert lvl is not None
    ok, reason = verify_prism_solution(lvl["solutions"][0], lvl["puzzle"], 6, 6, lvl["prism_nodes"])
    assert ok, reason


def test_prism_pack_end_to_end() -> None:
    pack_path = PACKS_DIR / "prism-6x6.flp.gz"
    assert pack_path.is_file()
    with gzip.open(pack_path, "rb") as f:
        raw = f.read()

    pack = decode_pack_v2(raw)
    assert pack["version"] == VERSION_V2
    assert pack["title"] == "Color Prisms"
    assert pack["fill_all"] is True
    assert pack["forbid_self_touch"] is True
    assert len(pack["levels"]) == 15

    raw_tlvs = _extract_raw_level_tlvs(raw)
    for idx, (rec, tlvs) in enumerate(zip(pack["levels"], raw_tlvs, strict=True)):
        assert rec["board_kind"] == "grid"
        assert rec["rows"] == 6 and rec["cols"] == 6
        num_colors = rec["num_colors"]
        assert 2 <= num_colors < MAX_PALETTE_COLORS

        # Exact TLV 0x8D (<B + count * <HBB) contract check.
        prism_tlvs = [payload for tag, payload in tlvs if tag == TLV_PRISM_NODES]
        assert len(prism_tlvs) == 1, f"Level {idx} missing or duplicate 0x8D TLV"
        prisms = decode_prism_nodes_tlv(prism_tlvs[0])
        assert len(prisms) >= 1
        assert [p[0] for p in prisms] == sorted(p[0] for p in prisms)

        # Compatible with both pre-merge unknown_tlvs and post-merge prism_nodes.
        if "prism_nodes" in rec:
            assert [tuple(x) for x in rec["prism_nodes"]] == prisms
        else:
            unk = dict(rec.get("unknown_tlvs") or [])
            assert decode_prism_nodes_tlv(unk[TLV_PRISM_NODES]) == prisms

        puzzle, sol, endpoints = _cells_to_grids_and_endpoints(rec)
        assert sorted(endpoints.keys()) == list(range(num_colors))

        used_c1: set[int] = set()
        for prism_cell, color_ep0, color_ep1 in prisms:
            assert 0 <= prism_cell < 36
            assert 0 <= color_ep0 < num_colors
            assert num_colors <= color_ep1 < MAX_PALETTE_COLORS
            assert color_ep1 not in used_c1
            used_c1.add(color_ep1)
            ep0, ep1 = endpoints[color_ep0]
            assert ep0[0] * 6 + ep0[1] < ep1[0] * 6 + ep1[1]
            pr, pc = divmod(prism_cell, 6)
            assert puzzle[pr][pc] == -1
            assert sol[pr][pc] == color_ep0

        ok, reason = verify_prism_solution(sol, puzzle, 6, 6, prisms)
        assert ok, f"Level {idx} failed prism verify: {reason}"

        sols_strict, _n1, h1 = solve_puzzle_prism(
            6, 6, endpoints, prisms, fill_all=True, forbid_self_touch=True, max_solutions=2
        )
        assert not h1 and len(sols_strict) == 1 and sols_strict[0] == sol

        sols_loose, _n2, h2 = solve_puzzle_prism(
            6, 6, endpoints, prisms, fill_all=True, forbid_self_touch=False, max_solutions=2
        )
        assert not h2 and len(sols_loose) == 1

    audit = audit_levels(_decode_pack_to_dicts(pack))
    assert audit["total"] == 15
    assert audit["dup_d4"] == 0


# ---------------------------------------------------------------------------
# One-Stroke Challenge unit tests
# ---------------------------------------------------------------------------


def test_mode_tlv_roundtrip_and_constants() -> None:
    assert MODE_ONE_STROKE == 6
    assert MODE_BLIND == 7
    assert MODE_ZEN == 8
    payload = encode_mode_tlv(MODE_ONE_STROKE)
    assert payload == b"\x06"
    assert decode_mode_tlv(payload) == MODE_ONE_STROKE
    with pytest.raises(ValueError):
        encode_mode_tlv(256)
    with pytest.raises(ValueError):
        decode_mode_tlv(b"")
    with pytest.raises(ValueError):
        decode_mode_tlv(b"\x06\x07")


def test_one_stroke_verifier_rejects_broken_chains() -> None:
    # Valid 4x4 2-color one-stroke snake:
    # 0: (0,0)->(0,1)->(0,2)->(0,3)->(1,3)->(1,2)->(1,1)->(1,0)
    # 1: (2,0)->(2,1)->(2,2)->(2,3)->(3,3)->(3,2)->(3,1)->(3,0)
    # Link between (1,0)=4 and (2,0)=8.
    sol = [
        [0, 0, 0, 0],
        [0, 0, 0, 0],
        [1, 1, 1, 1],
        [1, 1, 1, 1],
    ]
    eps = {0: ((0, 0), (1, 0)), 1: ((2, 0), (3, 0))}
    puz = endpoints_to_grid(4, 4, eps)
    links = [(4, 8)]

    ok, reason = verify_one_stroke_solution(sol, puz, 4, 4, links, forbid_self_touch=False)
    assert ok, reason
    stroke = trace_one_stroke_path(sol, puz, 4, 4, links, forbid_self_touch=False)
    assert stroke is not None and len(stroke) == 16 and len(set(stroke)) == 16

    # Missing link -> disconnected chain rejected.
    ok_no_link, _ = verify_one_stroke_solution(sol, puz, 4, 4, [], forbid_self_touch=False)
    assert not ok_no_link

    # Link blocked by wall -> rejected.
    ok_walled, _ = verify_one_stroke_solution(
        sol, puz, 4, 4, links, forbid_self_touch=False, walls=[(4, 8)]
    )
    assert not ok_walled

    # Closed loop (0 outer endpoints) -> rejected (needs 2 colors with 2 links).
    eps_loop = {0: ((0, 0), (0, 3)), 1: ((1, 0), (1, 3))}
    sol_loop = [
        [0, 0, 0, 0],
        [1, 1, 1, 1],
    ]
    puz_loop = endpoints_to_grid(2, 4, eps_loop)
    ok_loop, _ = verify_one_stroke_solution(sol_loop, puz_loop, 2, 4, [(0, 4), (3, 7)])
    assert not ok_loop


def test_one_stroke_generate_and_solve() -> None:
    rng = random.Random(777)
    lvl = generate_one_stroke_puzzle(6, 6, 5, rng)
    assert lvl is not None
    ok, reason = verify_one_stroke_solution(
        lvl["solutions"][0],
        lvl["puzzle"],
        6,
        6,
        lvl["links"],
        walls=lvl.get("walls"),
    )
    assert ok, reason
    stroke = trace_one_stroke_path(
        lvl["solutions"][0],
        lvl["puzzle"],
        6,
        6,
        lvl["links"],
        walls=lvl.get("walls"),
    )
    assert stroke is not None and len(stroke) == 36


def test_one_stroke_pack_end_to_end() -> None:
    pack_path = PACKS_DIR / "one-stroke-6x6.flp.gz"
    assert pack_path.is_file()
    with gzip.open(pack_path, "rb") as f:
        raw = f.read()

    pack = decode_pack_v2(raw)
    assert pack["version"] == VERSION_V2
    assert pack["title"] == "One-Stroke Challenge"
    assert pack["fill_all"] is True
    assert pack["forbid_self_touch"] is True
    assert pack["has_links"] is True
    assert len(pack["levels"]) == 15

    raw_tlvs = _extract_raw_level_tlvs(raw)
    for idx, (rec, tlvs) in enumerate(zip(pack["levels"], raw_tlvs, strict=True)):
        assert rec["board_kind"] == "grid"
        assert rec["rows"] == 6 and rec["cols"] == 6
        num_colors = rec["num_colors"]
        assert num_colors >= 2

        # Exact TLV 0x89 (<B mode=6) contract check (and no duplicates).
        mode_tlvs = [payload for tag, payload in tlvs if tag == TLV_MODE]
        assert len(mode_tlvs) == 1, f"Level {idx} missing or duplicate 0x89 TLV"
        assert decode_mode_tlv(mode_tlvs[0]) == MODE_ONE_STROKE
        assert rec.get("mode") in (MODE_ONE_STROKE, "one_stroke")

        links = rec.get("links")
        assert links is not None and len(links) == num_colors - 1
        walls = rec.get("walls")

        puzzle, sol, endpoints = _cells_to_grids_and_endpoints(rec)
        assert sorted(endpoints.keys()) == list(range(num_colors))

        ok, reason = verify_one_stroke_solution(sol, puzzle, 6, 6, links, walls=walls)
        assert ok, f"Level {idx} failed one-stroke verify: {reason}"

        stroke = trace_one_stroke_path(sol, puzzle, 6, 6, links, walls=walls)
        assert stroke is not None and len(stroke) == 36 and len(set(stroke)) == 36
        # Verify every consecutive step in the traced stroke is a legal grid edge.
        wall_set = set(normalize_walls(walls, 6, 6)) if walls else set()
        nbrs = build_grid_neighbors(6, 6, wall_set, None, None)
        for a, b in zip(stroke, stroke[1:], strict=False):
            assert b in nbrs[a], f"Level {idx} non-adjacent stroke step {a}->{b}"
        # Verify all links are traversed along the stroke.
        link_edges = set(normalize_links(links, 6, 6))
        stroke_edges = {(a, b) if a < b else (b, a) for a, b in zip(stroke, stroke[1:], strict=False)}
        assert link_edges.issubset(stroke_edges)

        sols_strict, _n1, h1 = solve_one_stroke_puzzle(
            6, 6, endpoints, links, fill_all=True, forbid_self_touch=True, max_solutions=2, walls=walls
        )
        assert not h1 and len(sols_strict) == 1 and sols_strict[0] == sol

        sols_loose, _n2, h2 = solve_one_stroke_puzzle(
            6, 6, endpoints, links, fill_all=True, forbid_self_touch=False, max_solutions=2, walls=walls
        )
        assert not h2 and len(sols_loose) == 1

        sols_nowalls, _n3, h3 = solve_one_stroke_puzzle(
            6, 6, endpoints, links, fill_all=True, forbid_self_touch=True, max_solutions=2, walls=None
        )
        assert not h3 and len(sols_nowalls) == 1

    audit = audit_levels(_decode_pack_to_dicts(pack))
    assert audit["total"] == 15
    assert audit["dup_d4"] == 0
