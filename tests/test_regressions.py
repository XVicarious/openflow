"""Deep regression test suite covering every OpenFlow subsystem and live pack."""

from __future__ import annotations

import gzip
import json
import math
import os
import random
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

import flow_generator
from openflow import cache, generators, geometry, graph_shapes, pack, solvers
from openflow_server import achievements, db

ROOT = Path(__file__).resolve().parent.parent
PACKS_DIR = ROOT / "packs"
HAS_NODE = shutil.which("node") is not None


def _require_pysat() -> None:
    pytest.importorskip("pysat", reason="python-sat optional extra not installed")


def _load_pack_bytes(pf: Path) -> bytes:
    raw = pf.read_bytes()
    return gzip.decompress(raw) if pf.name.lower().endswith(".gz") else raw


# =============================================================================
# 1. LIVE PACK CORPUS (ALL 67 PACKS) & MANIFEST PARITY
# =============================================================================


def test_all_live_packs_decode_and_invariants() -> None:
    pfiles = sorted(PACKS_DIR.glob("*.flp.gz"))
    assert len(pfiles) >= 67
    fixture_mega = ROOT / "tests" / "fixtures" / "mega-5x5.flp.gz"
    assert fixture_mega.is_file()
    total_levels = 0
    for pf in [*pfiles, fixture_mega]:
        dec = pack.decode_pack(_load_pack_bytes(pf))
        assert dec["version"] in (1, 2), pf.name
        assert dec["title"], pf.name
        levels = dec["levels"]
        assert levels, f"Empty pack: {pf.name}"
        total_levels += len(levels)

        if dec["version"] == 1:
            for idx, rec in enumerate(levels):
                rows, cols, num_colors, cells = rec[0], rec[1], rec[2], rec[3]
                assert 1 <= rows <= 255 and 1 <= cols <= 255
                assert 1 <= num_colors <= 127
                assert len(cells) == rows * cols
                ep_counts: dict[int, int] = {}
                for b in cells:
                    c = b & 0x7F
                    if c != pack.EMPTY_BYTE:
                        assert c < num_colors or dec.get("has_bridges"), f"{pf.name}[{idx}] color {c}>={num_colors}"
                    if b & pack.ENDPOINT_BIT:
                        ep_counts[c] = ep_counts.get(c, 0) + 1
                assert all(v == 2 for v in ep_counts.values()), f"{pf.name}[{idx}] bad endpoints: {ep_counts}"
        else:
            topos = dec["topologies"]
            for t in topos:
                n = len(t["polygons"])
                assert len(t["centers"]) == n
                assert t["viewbox"][0] > 0 and t["viewbox"][1] > 0
                for u, v in t["edges"]:
                    assert 0 <= u < n and 0 <= v < n and u != v
            for idx, lvl in enumerate(levels):
                if lvl["board_kind"] == "grid":
                    n = lvl["rows"] * lvl["cols"]
                else:
                    n = len(topos[lvl["topology_index"]]["polygons"])
                assert len(lvl["cells"]) == n, f"{pf.name}[{idx}] cell length mismatch"
                ep_counts = {}
                for b in lvl["cells"]:
                    if b == pack.VOID_BYTE or b == pack.EMPTY_BYTE:
                        continue
                    c = b & 0x7F
                    if b & pack.ENDPOINT_BIT:
                        ep_counts[c] = ep_counts.get(c, 0) + 1
                assert all(v == 2 for v in ep_counts.values()), f"{pf.name}[{idx}] bad v2 endpoints: {ep_counts}"

    assert total_levels >= 29000


def test_manifest_matches_disk_exactly() -> None:
    disk = json.loads((PACKS_DIR / "manifest.json").read_text(encoding="utf-8"))
    built = pack.build_manifest(PACKS_DIR)
    assert built["version"] == disk["version"]
    assert {p["id"] for p in built["packs"]} == {p["id"] for p in disk["packs"]}
    by_disk = {p["id"]: p for p in disk["packs"]}
    for bp in built["packs"]:
        assert bp == by_disk[bp["id"]], f"Manifest drift on {bp['id']}"


# =============================================================================
# 2. FLPK V1 / V2 FORMAT & AUDIT REGRESSIONS
# =============================================================================


def test_flpk_v1_all_features_roundtrip_and_limits() -> None:
    lvl = {
        "rows": 3,
        "cols": 3,
        "num_colors": 2,
        "puzzle": [[0, -1, 1], [-1, -1, -1], [0, -1, 1]],
        "solutions": [[[0, 0, 1], [0, -1, 1], [0, -1, 1]]],
        "walls": [[[0, 0], [0, 1]]],
        "warps": [[[0, 0], [2, 2]]],
        "links": [[[0, 0], [0, 2]]],
        "bridges": [[1, 1]],
        "bridge_colors": {"1,1": [0, 1]},
        "blocked": [[2, 1]],
    }
    raw = pack.encode_pack([lvl], "AllFeat", fill_all=False, forbid_self_touch=True)
    dec = pack.decode_pack(raw)
    assert dec["version"] == 1
    assert dec["title"] == "AllFeat"
    assert dec["fill_all"] is False
    assert dec["forbid_self_touch"] is True
    assert all(dec[k] for k in ("has_walls", "has_warps", "has_links", "has_bridges", "has_shapes"))
    rec = dec["levels"][0]
    assert len(rec) == 9
    assert rec[4] != b""
    assert rec[5] == [[[0, 0], [2, 2]]]
    assert rec[6] == [[[0, 0], [0, 2]]]
    assert rec[7] == [(4, 0, 1)]
    assert rec[8] == [7]

    # Reject >= 128 colors (color 127 collides with EMPTY_BYTE 0x7F)
    bad_sol128 = [[i for i in range(128)]]
    with pytest.raises(ValueError, match="7-bit limit"):
        pack.encode_pack([{"rows": 1, "cols": 128, "num_colors": 128, "solutions": [bad_sol128]}], "x", True, True)

    # Error handling on corrupt v1 inputs
    with pytest.raises(ValueError, match="too short"):
        pack.decode_pack(b"FLPK")
    with pytest.raises(ValueError, match="Bad magic"):
        pack.decode_pack(b"NOPE" + b"\x00" * 16)
    with pytest.raises(ValueError, match="Unsupported FLPK version"):
        pack.decode_pack(struct.pack("<4sBBIHI", b"FLPK", 99, 0, 0, 0, 0))
    with pytest.raises(ValueError, match="Trailing bytes"):
        pack.decode_pack(raw + b"\x00")
    with pytest.raises(ValueError, match="Truncated"):
        pack.decode_pack(raw[:-2])


def test_flpk_v2_all_tlvs_unknown_preservation_and_void() -> None:
    board = graph_shapes.build_hex_board(2)
    sol = [-1] * board.num_cells
    sol[0], sol[1], sol[2] = 0, 0, 0
    eps = {0: (0, 2)}
    exported = graph_shapes.export_graph_pack("hex-v2", [(board, sol, eps)])
    g_lvl = exported["levels"][0]
    g_lvl["blocked"] = [board.num_cells - 1]
    g_lvl["edge_walls"] = [0, 1]
    g_lvl["warps"] = [[0, 3, 2]]
    g_lvl["links"] = [[0, 2]]
    g_lvl["graph_bridges"] = [(4, 0, 1, 2, 3, 0, 1)]
    g_lvl["metrics"] = {"total_turns": 7, "solver_nodes": 123, "fun_score": 48.25}
    g_lvl["par_moves"] = 5
    g_lvl["target_time_s"] = 42
    g_lvl["mode"] = "chain"
    g_lvl["name"] = "Alpha"
    g_lvl["extra_tlvs"] = [(0xFE, b"future-payload")]

    grid_lvl = {
        "rows": 2,
        "cols": 2,
        "num_colors": 1,
        "fill_all": False,
        "forbid_self_touch": False,
        "puzzle": [[0, -1], [0, -1]],
        "solutions": [[[0, 0], [0, -1]]],
        "blocked": [[1, 1]],
        "walls": [[[0, 0], [1, 0]]],
        "warps": [[[0, 1], [1, 0], 3]],
        "links": [[[0, 0], [1, 0]]],
        "bridges": [[0, 1]],
        "bridge_colors": {"0,1": [0, 0]},
    }
    raw = pack.encode_pack_v2(
        [g_lvl, grid_lvl],
        title="V2Full",
        fill_all=True,
        forbid_self_touch=True,
        category="test-cat",
        tags=["a", "b"],
        author_notes={"k": "v"},
        palette_hint="pastel",
    )
    dec = pack.decode_pack(raw)
    assert dec["version"] == 2
    assert dec["meta"] == {
        "category": "test-cat",
        "tags": ["a", "b"],
        "author_notes": {"k": "v"},
        "palette_hint": "pastel",
    }
    gl = dec["levels"][0]
    assert gl["board_kind"] == "topology"
    assert gl["cells"][-1] == pack.VOID_BYTE
    assert gl["edge_walls"] == [0, 1]
    assert gl["warps"] == [[0, 3, 2]]
    assert gl["links"] == [[0, 2]]
    assert gl["graph_bridges"] == [(4, 0, 1, 2, 3, 0, 1)]
    assert gl["metrics"]["fun_score"] == 48.25
    assert gl["metrics"]["difficulty_tier"] == 2
    assert gl["par_moves"] == 5 and gl["target_time_s"] == 42
    assert gl["mode"] == "chain" and gl["name"] == "Alpha"
    assert gl["unknown_tlvs"] == [(0xFE, b"future-payload")]

    rl = dec["levels"][1]
    assert rl["board_kind"] == "grid"
    assert rl["fill_all"] is False and rl["forbid_self_touch"] is False
    assert rl["cells"][3] == pack.VOID_BYTE
    assert rl["warps"] == [[[0, 1], [1, 0], 3]]
    assert rl["bridges"] == [(1, 0, 0)]


def test_difficulty_label_and_audit_d4_dedupe() -> None:
    assert pack.difficulty_label(0.0) == "Very Easy"
    assert pack.difficulty_label(24.99) == "Very Easy"
    assert pack.difficulty_label(25.0) == "Easy"
    assert pack.difficulty_label(37.99) == "Easy"
    assert pack.difficulty_label(38.0) == "Medium"
    assert pack.difficulty_label(51.99) == "Medium"
    assert pack.difficulty_label(52.0) == "Hard"
    assert pack.difficulty_label(65.99) == "Hard"
    assert pack.difficulty_label(66.0) == "Expert"
    assert pack.difficulty_label(79.99) == "Expert"
    assert pack.difficulty_label(80.0) == "Master"

    base = {
        "rows": 3,
        "cols": 3,
        "num_colors": 2,
        "puzzle": [[0, -1, 1], [-1, -1, -1], [0, -1, 1]],
        "solutions": [[[0, -1, 1], [0, -1, 1], [0, -1, 1]]],
    }
    rot90 = {
        "rows": 3,
        "cols": 3,
        "num_colors": 2,
        "puzzle": [[0, -1, 0], [-1, -1, -1], [1, -1, 1]],
        "solutions": [[[0, 0, 0], [-1, -1, -1], [1, 1, 1]]],
    }
    relabeled = {
        "rows": 3,
        "cols": 3,
        "num_colors": 2,
        "puzzle": [[1, -1, 0], [-1, -1, -1], [1, -1, 0]],
        "solutions": [[[1, -1, 1], [1, -1, 0], [1, -1, 0]]],
    }
    res = pack.audit_levels([base, rot90, relabeled])
    assert res["total"] == 3
    assert res["unique_exact"] == 3
    assert res["unique_color"] == 2
    assert res["unique_d4"] == 1
    assert res["dup_exact"] == 0
    assert res["dup_color"] == 1
    assert res["dup_d4"] == 1


def test_flpk_v2_color_126_rejected() -> None:
    lvl = {
        "rows": 1,
        "cols": 3,
        "num_colors": 127,
        "puzzle": [[126, -1, 126]],
        "solutions": [[[126, 126, 126]]],
    }
    with pytest.raises(ValueError, match="0x7E"):
        pack.encode_pack_v2([lvl], "c126", True, True)


def test_decode_pack_to_dicts_v2_all_packs() -> None:
    checked = 0
    for pf in sorted(PACKS_DIR.glob("*.flp.gz")):
        dec = pack.decode_pack(_load_pack_bytes(pf))
        if dec["version"] != 2:
            continue
        dicts = pack._decode_pack_to_dicts(dec)
        assert len(dicts) == len(dec["levels"]), pf.name
        res = pack.audit_levels(dicts)
        assert res["total"] == len(dicts), pf.name
        checked += 1
    assert checked >= 16


def test_decode_pack_to_dicts_v1_blocked_all_shape_packs() -> None:
    # 1. Explicit FLPK v1 round-trip with blocked shape cells (independent of packs/ v1->v2 migration)
    sol_grid = [[-1] * 6 for _ in range(6)]
    sol_grid[1][1] = 0
    sol_grid[1][2] = 0
    v1_lvl = {
        "rows": 6,
        "cols": 6,
        "num_colors": 1,
        "fill_all": False,
        "forbid_self_touch": True,
        "blocked": [[0, 0], [0, 5], [5, 0], [5, 5]],
        "endpoints": {"0": [[1, 1], [1, 2]]},
        "solutions": [sol_grid],
    }
    v1_raw = pack.encode_pack([v1_lvl], "V1 Shape Test", False, True)
    v1_dec = pack.decode_pack(v1_raw)
    assert v1_dec["version"] == 1 and v1_dec.get("has_shapes")
    assert pack._decode_pack_to_dicts(v1_dec)[0]["blocked"] == [[0, 0], [0, 5], [5, 0], [5, 5]]

    # 2. Live shape sample packs (v1 or v2) must all preserve blocked masks
    checked = 0
    for pf in sorted(PACKS_DIR.glob("shapes-*-6x6-sample.flp.gz")):
        dec = pack.decode_pack(_load_pack_bytes(pf))
        dicts = pack._decode_pack_to_dicts(dec)
        assert dicts and dicts[0].get("blocked"), pf.name
        checked += 1
    assert checked >= 5


def test_manifest_v2_graph_scores_nonzero() -> None:
    manifest = pack.build_manifest(PACKS_DIR)
    zeros = [p["id"] for p in manifest["packs"] if p["avg_fun_score"] <= 0.0]
    assert zeros == []


def test_topology_key_includes_tlv_contents() -> None:
    k1 = pack._topology_key({
        "name": "same", "viewbox": [100, 100], "centers": [[10, 10]], "polygons": [[[0, 0]]],
        "edges": [], "tlvs": [(pack.TLV_TOPO_LAYER_Z, b"\x00")],
    })
    k2 = pack._topology_key({
        "name": "same", "viewbox": [100, 100], "centers": [[10, 10]], "polygons": [[[0, 0]]],
        "edges": [], "tlvs": [(pack.TLV_TOPO_LAYER_Z, b"\x01")],
    })
    assert k1 != k2


def test_decode_pack_v1_title_bounds() -> None:
    bad = struct.pack("<4sBBIHI", b"FLPK", 1, 0, 0, 100, 0) + b"abc"
    with pytest.raises(ValueError, match="Truncated"):
        pack.decode_pack(bad)


def test_decode_pack_v2_short_tlv_payload() -> None:
    body = struct.pack("<BBBBBH", 0, pack.V2_LVL_HAS_TLVS, 1, 2, 2, 1)
    lvl_bytes = struct.pack("<BBBB", 0x80, 0x80, 0x7F, 0x7F)
    # TLV_WARPS with truncated 1-byte payload (needs >= 2 bytes for count)
    tlv = pack._pack_tlv(pack.TLV_WARPS, b"\x01")
    hdr = pack.V2_HEADER_STRUCT.pack(pack.MAGIC, 2, 3, 1, 0, 0, 0, 0)
    raw = hdr + body[:3] + body[3:5] + lvl_bytes + body[5:7] + tlv
    with pytest.raises(ValueError):
        pack.decode_pack(raw)
    with pytest.raises(ValueError):
        pack.decode_walls_bitmask(4, 4, b"\x00")


def _build_raw_v2_grid_with_tlv(tag: int, payload: bytes, rows: int = 2, cols: int = 2) -> bytes:
    """Build a minimal valid FLPK v2 grid pack with one custom level TLV."""
    n_cells = rows * cols
    cells = bytearray([pack.EMPTY_BYTE] * n_cells)
    cells[0] = 0x80
    cells[1] = 0x80
    tlv = pack._pack_tlv(tag, payload)
    lvl_rec = struct.pack("<BBBBB", pack.V2_BOARD_GRID, pack.V2_LVL_HAS_TLVS, 1, rows, cols)
    lvl_rec += bytes(cells) + struct.pack("<H", 1) + tlv
    hdr = pack.V2_HEADER_STRUCT.pack(pack.MAGIC, 2, 3, 1, 0, 0, 0, 0)
    return hdr + lvl_rec


def test_flpk_v2_novel_tlvs_roundtrip_dicts_and_fun_scores() -> None:
    board = graph_shapes.build_hex_board(2)
    sol = [-1] * board.num_cells
    sol[0], sol[1], sol[2] = 0, 0, 0
    eps = {0: (0, 2)}
    g_base = graph_shapes.export_graph_pack("hex-novel", [(board, sol, eps)])["levels"][0]

    g_rich = dict(g_base)
    g_rich["graph_bridges"] = [(4, 0, 1, 2, 3, 0, 1)]
    g_rich["mode"] = "one_stroke"
    g_rich["directed_edges"] = [[0, 1], [1, 0], [0, 1]]  # duplicate (0,1) dropped, reverse (1,0) kept
    g_rich["length_hints"] = {"1": 4, 0: 3}
    g_rich["prism_nodes"] = [(2, 0, 5), (1, 0, 4)]  # unsorted -> sorted by cell_idx
    g_rich["mirror_axis"] = 3
    g_rich["layer_count"] = 2

    grid_base = {
        "rows": 4,
        "cols": 2,
        "num_colors": 2,
        "puzzle": [[0, -1], [0, -1], [1, -1], [1, -1]],
        "solutions": [[[0, 0], [0, 0], [1, 1], [1, 1]]],
    }
    grid_rich = {
        **grid_base,
        "mode": "blind",
        "directed_edges": [[[0, 1], [0, 0]], [[0, 0], [0, 1]], [[0, 1], [0, 0]]],
        "length_hints": {"1": 4, 0: 4},
        "prism_nodes": [(5, 1, 3), (1, 0, 2)],
        "mirror_axis": 2,
        "layer_count": 2,
    }
    grid_zen = {**grid_base, "mode": "zen", "mirror_axis": 1}

    raw = pack.encode_pack_v2([g_base, g_rich, grid_base, grid_rich, grid_zen], title="NovelV2")
    dec = pack.decode_pack(raw)
    assert dec["version"] == 2
    assert dec["has_bridges"] is True

    topos = dec["topologies"]
    g_base_dec, g_rich_dec, r_base_dec, r_rich_dec, r_zen_dec = dec["levels"]

    assert g_rich_dec["graph_bridges"] == [(4, 0, 1, 2, 3, 0, 1)]
    assert g_rich_dec["mode"] == "one_stroke"
    assert g_rich_dec["directed_edges"] == [[0, 1], [1, 0]]
    assert g_rich_dec["length_hints"] == {0: 3, 1: 4}
    assert g_rich_dec["prism_nodes"] == [(1, 0, 4), (2, 0, 5)]
    assert g_rich_dec["mirror_axis"] == 3
    assert g_rich_dec["layer_count"] == 2

    assert r_rich_dec["mode"] == "blind"
    assert r_rich_dec["directed_edges"] == [[[0, 1], [0, 0]], [[0, 0], [0, 1]]]
    assert r_rich_dec["length_hints"] == {0: 4, 1: 4}
    assert r_rich_dec["prism_nodes"] == [(1, 0, 2), (5, 1, 3)]
    assert r_rich_dec["mirror_axis"] == 2
    assert r_rich_dec["layer_count"] == 2
    assert r_zen_dec["mode"] == "zen"
    assert r_zen_dec["mirror_axis"] == 1

    # _decode_pack_to_dicts preserves all new fields
    dicts = pack._decode_pack_to_dicts(dec)
    assert dicts[1]["graph_bridges"] == [(4, 0, 1, 2, 3, 0, 1)]
    assert dicts[1]["mode"] == "one_stroke"
    assert dicts[1]["directed_edges"] == [[0, 1], [1, 0]]
    assert dicts[1]["length_hints"] == {0: 3, 1: 4}
    assert dicts[1]["prism_nodes"] == [(1, 0, 4), (2, 0, 5)]
    assert dicts[1]["mirror_axis"] == 3
    assert dicts[1]["layer_count"] == 2
    assert dicts[3]["directed_edges"] == [[[0, 1], [0, 0]], [[0, 0], [0, 1]]]
    assert dicts[3]["length_hints"] == {0: 4, 1: 4}
    assert dicts[3]["prism_nodes"] == [(1, 0, 2), (5, 1, 3)]
    assert dicts[3]["mirror_axis"] == 2
    assert dicts[3]["layer_count"] == 2

    # Fun-score bonuses on grid_rich: +1.2*2 (directed) +1.0*2 (hints) +4.0*2 (prisms) +5.0 (H-mirror) +12.0 (2 layers) = +29.4
    expected_grid_delta = round(1.2 * 2 + 1.0 * 2 + 4.0 * 2 + 5.0 + 12.0, 2)
    assert round(pack.compute_fun_score(dicts[3]) - pack.compute_fun_score(dicts[2]), 2) == expected_grid_delta
    assert round(
        pack._compute_v2_level_fun_score(r_rich_dec, topos)
        - pack._compute_v2_level_fun_score(r_base_dec, topos),
        2,
    ) == expected_grid_delta

    # Topology level g_rich has rot180 mirror (+12.0 vs +5.0), one_stroke (+10.0), and 1 graph_bridge (+4.0) = +50.4
    expected_topo_delta = round(1.2 * 2 + 1.0 * 2 + 4.0 * 2 + 12.0 + 12.0 + 10.0 + 4.0, 2)
    assert round(
        pack._compute_v2_level_fun_score(g_rich_dec, topos)
        - pack._compute_v2_level_fun_score(g_base_dec, topos),
        2,
    ) == expected_topo_delta


def test_flpk_v2_novel_tlvs_validation_and_truncation() -> None:
    base_lvl = {
        "rows": 3,
        "cols": 2,
        "num_colors": 1,
        "puzzle": [[0, -1], [0, -1], [-1, -1]],
        "solutions": [[[0, 0], [0, 0], [-1, -1]]],
    }

    # Encode validation errors
    with pytest.raises(ValueError, match="length_hints"):
        pack.encode_pack_v2([{**base_lvl, "length_hints": {126: 3}}], "bad")
    with pytest.raises(ValueError, match="length_hints"):
        pack.encode_pack_v2([{**base_lvl, "length_hints": {0: 1}}], "bad")
    with pytest.raises(ValueError, match="prism_nodes"):
        pack.encode_pack_v2([{**base_lvl, "prism_nodes": [(99, 0, 1)]}], "bad")
    with pytest.raises(ValueError, match="prism_nodes"):
        pack.encode_pack_v2([{**base_lvl, "prism_nodes": [(0, 0, 126)]}], "bad")
    with pytest.raises(ValueError, match="Invalid TLV_MIRROR_AXIS"):
        pack.encode_pack_v2([{**base_lvl, "mirror_axis": 0}], "bad")
    with pytest.raises(ValueError, match="Invalid TLV_MIRROR_AXIS"):
        pack.encode_pack_v2([{**base_lvl, "mirror_axis": 4}], "bad")
    with pytest.raises(ValueError, match="Invalid TLV_LAYER_COUNT"):
        pack.encode_pack_v2([{**base_lvl, "layer_count": 1}], "bad")
    with pytest.raises(ValueError, match="Invalid TLV_LAYER_COUNT"):
        pack.encode_pack_v2([{**base_lvl, "layer_count": 2}], "bad")  # rows=3 not divisible by 2

    # Decode truncation / invalid payload errors for every new TLV
    cases = [
        (pack.TLV_GRAPH_BRIDGES, b"\x01", "Truncated TLV_GRAPH_BRIDGES"),
        (pack.TLV_GRAPH_BRIDGES, struct.pack("<H", 1) + b"\x00" * 10, "Truncated TLV_GRAPH_BRIDGES"),
        (pack.TLV_MODE, b"", "Truncated TLV_MODE"),
        (pack.TLV_DIRECTED_EDGES, b"\x01", "Truncated TLV_DIRECTED_EDGES"),
        (pack.TLV_DIRECTED_EDGES, struct.pack("<H", 1) + b"\x00\x00", "Truncated TLV_DIRECTED_EDGES"),
        (pack.TLV_DIRECTED_EDGES, struct.pack("<HHH", 1, 0, 0), "Invalid TLV_DIRECTED_EDGES"),
        (pack.TLV_DIRECTED_EDGES, struct.pack("<HHH", 1, 0, 99), "Invalid TLV_DIRECTED_EDGES"),
        (pack.TLV_LENGTH_HINTS, b"", "Truncated TLV_LENGTH_HINTS"),
        (pack.TLV_LENGTH_HINTS, b"\x01\x00\x02", "Truncated TLV_LENGTH_HINTS"),
        (pack.TLV_LENGTH_HINTS, struct.pack("<BBH", 1, 126, 3), "Invalid TLV_LENGTH_HINTS"),
        (pack.TLV_LENGTH_HINTS, struct.pack("<BBH", 1, 0, 1), "Invalid TLV_LENGTH_HINTS"),
        (pack.TLV_PRISM_NODES, b"", "Truncated TLV_PRISM_NODES"),
        (pack.TLV_PRISM_NODES, b"\x01\x00\x00\x00", "Truncated TLV_PRISM_NODES"),
        (pack.TLV_PRISM_NODES, struct.pack("<BHBB", 1, 99, 0, 1), "Invalid TLV_PRISM_NODES"),
        (pack.TLV_PRISM_NODES, struct.pack("<BHBB", 1, 0, 0, 126), "Invalid TLV_PRISM_NODES"),
        (pack.TLV_MIRROR_AXIS, b"", "Invalid TLV_MIRROR_AXIS"),
        (pack.TLV_MIRROR_AXIS, b"\x00", "Invalid TLV_MIRROR_AXIS"),
        (pack.TLV_MIRROR_AXIS, b"\x04", "Invalid TLV_MIRROR_AXIS"),
        (pack.TLV_MIRROR_AXIS, b"\x01\x02", "Invalid TLV_MIRROR_AXIS"),
        (pack.TLV_LAYER_COUNT, b"", "Invalid TLV_LAYER_COUNT"),
        (pack.TLV_LAYER_COUNT, b"\x01", "Invalid TLV_LAYER_COUNT"),
        (pack.TLV_LAYER_COUNT, b"\x03", "Invalid TLV_LAYER_COUNT"),  # rows=2 not divisible by 3
        (pack.TLV_LAYER_COUNT, b"\x02\x02", "Invalid TLV_LAYER_COUNT"),
    ]
    for tag, payload, match_re in cases:
        raw = _build_raw_v2_grid_with_tlv(tag, payload, rows=2, cols=2)
        with pytest.raises(ValueError, match=match_re):
            pack.decode_pack(raw)


# =============================================================================
# 3. GEOMETRY, WARPS, SHAPES, VERIFICATION
# =============================================================================


@pytest.mark.parametrize("mode", ["horizontal", "vertical", "torus", "mobius", "klein", "edges"])
def test_generate_warps_all_modes_valid(mode: str) -> None:
    rng = random.Random(123)
    warps = geometry.generate_warps(6, 6, mode, warp_count=4, rng=rng)
    assert warps
    for u, v in warps:
        assert 0 <= u < 36 and 0 <= v < 36 and u < v
    nbrs = geometry.build_grid_neighbors(6, 6, warps=set(warps))
    for u, v in warps:
        assert v in nbrs[u] and u in nbrs[v]


def test_mobius_and_klein_twist_exact_mapping() -> None:
    mob = set(geometry.generate_warps(4, 4, "mobius", 0, random.Random(0)))
    # Top-left (0,0)=0 twists to bottom-right (3,3)=15 or left-right twist (0,3)=3 <-> (3,0)=12
    assert len(mob) == 4
    assert (0, 15) in mob or (3, 12) in mob
    klein = set(geometry.generate_warps(4, 4, "klein", 0, random.Random(0)))
    assert len(klein) == 8


def test_shape_presets_and_amoeba_invariants() -> None:
    for preset in geometry.SHAPE_PRESETS:
        mask = geometry.generate_shape_mask(6, 6, preset)
        assert geometry.normalize_blocked(geometry.blocked_to_json(mask, 6, 6), 6, 6) == sorted(set(mask))
        assert len(mask) < 36
    # On >=6x6 boards, all named shape presets must produce pairwise-distinct void masks
    named = [p for p in geometry.SHAPE_PRESETS if p != "none"]
    for n in (6, 7, 8, 10):
        masks = {p: tuple(geometry.generate_shape_mask(n, n, p)) for p in named}
        assert len(set(masks.values())) == len(named), f"collision on {n}x{n}: {masks}"
        # Cross arms must be >=2 cells wide so no active cell becomes a degree-1 spur
        cross_void = set(masks["cross"])
        for u in range(n * n):
            if u in cross_void:
                continue
            r, c = divmod(u, n)
            deg = sum(
                1
                for nr, nc in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1))
                if 0 <= nr < n and 0 <= nc < n and (nr * n + nc) not in cross_void
            )
            assert deg >= 2
    m1 = geometry.generate_amoeba_mask(8, 8, 0.70, random.Random(99))
    m2 = geometry.generate_amoeba_mask(8, 8, 0.70, random.Random(99))
    assert m1 == m2
    ms = set(m1)
    active = [u for u in range(64) if u not in ms]
    nbrs = geometry.build_grid_neighbors(8, 8, blocked=ms)
    seen = {active[0]}
    st = [active[0]]
    while st:
        cur = st.pop()
        for nx in nbrs[cur]:
            if nx not in seen:
                seen.add(nx)
                st.append(nx)
    assert seen == set(active)


def test_canonical_board_key_d4_and_color_invariance() -> None:
    grid = [[0, 0, 1], [2, 0, 1], [2, 2, 1]]
    k0 = geometry.canonical_board_key(grid, 3, 3)
    # 90 deg CW + swap colors 0<->2
    rot = [[2, 2, 0], [2, 0, 0], [1, 1, 1]]
    swap = {0: 2, 2: 0, 1: 1}
    rot_swap = [[swap[v] for v in row] for row in rot]
    assert geometry.canonical_board_key(rot_swap, 3, 3) == k0


@pytest.mark.parametrize(
    ("rows", "cols", "grid", "constraints", "expected"),
    [
        (
            3,
            3,
            [[-1, 3, 4], [-1, -1, -1], [-1, -1, -1]],
            {},
            "6eea63a2a39c4cb880c79ae499bb7d0247e8b6240bfa2135b1d79e7ec4358f89",
        ),
        (
            3,
            3,
            [[2, 0, 2], [3, 0, -1], [-1, 3, 3]],
            {"walls": [(0, 1), (0, 3)]},
            "00c257f0ffac52e595cfca24412277057cf2b5f984690ae38458ec69e62db3ab",
        ),
        (
            3,
            3,
            [[2, 0, 0], [2, -1, 3], [3, 1, 0]],
            {"warps": [(7, 8)]},
            "94c725d6191c3754594d8f078e36de33bfd6f95407c7b2b4f6ffe5950d5171be",
        ),
        (
            3,
            3,
            [[1, -1, -1], [-1, 1, 4], [-1, -1, -1]],
            {"links": [(2, 5), (6, 7)]},
            "ab4d4452db184055236c7db486c64b1f4b58e649eff8f24143b17c6ebb467839",
        ),
        (
            4,
            6,
            [
                [1, -1, -1, 1, 1, 1],
                [3, -1, 4, -1, 4, 3],
                [-1, 3, 2, -1, -1, -1],
                [-1, -1, 0, -1, -1, 0],
            ],
            {},
            "29697781b721f25683d0d45152369c8b5cd50142fc5947cc530923f86c211a07",
        ),
        (
            5,
            5,
            [
                [1, 2, 1, 0, 1],
                [-1, 3, 3, 2, 2],
                [3, 2, 3, 2, -1],
                [2, 1, 1, 0, 1],
                [-1, 0, 0, 0, 2],
            ],
            {"walls": [(0, 1), (0, 5)]},
            "cfbd16a6b950def3495aa2524c7142174e04981f1cdcabf9f94e8761bfab15e1",
        ),
    ],
)
def test_canonical_board_key_golden_parity(
    rows: int,
    cols: int,
    grid: list[list[int]],
    constraints: dict,
    expected: str,
) -> None:
    assert geometry.canonical_board_key(grid, rows, cols, **constraints) == expected


@pytest.mark.parametrize(
    ("level", "expected"),
    [
        (
            {
                "rows": 3,
                "cols": 3,
                "fill_all": True,
                "forbid_self_touch": True,
                "puzzle": [[2, 0, 2], [3, 0, -1], [-1, 3, 3]],
                "solutions": [[[2, 2, 2], [3, 0, 0], [-1, 3, 3]]],
                "walls": [[[0, 0], [0, 1]], [[0, 0], [1, 0]]],
            },
            "47797791cb60e3b96cdd699b03d55cb3",
        ),
        (
            {
                "rows": 4,
                "cols": 6,
                "fill_all": True,
                "forbid_self_touch": True,
                "puzzle": [
                    [-1, 0, 2, 2, 0, -1],
                    [3, -1, 2, 3, 1, 1],
                    [3, 3, 1, 0, 2, 1],
                    [2, 1, 1, 1, 0, -1],
                ],
                "solutions": [
                    [
                        [-1, 0, 0, 0, 0, -1],
                        [3, -1, 2, 3, 1, 1],
                        [3, 3, 1, 0, 2, 1],
                        [2, 1, 1, 1, 0, -1],
                    ]
                ],
                "warps": [[[0, 5], [1, 5]]],
            },
            "90657a3ed796c880edf95c117d4d6a46",
        ),
        (
            {
                "rows": 3,
                "cols": 3,
                "fill_all": True,
                "forbid_self_touch": True,
                "puzzle": [[1, -1, -1], [-1, 1, 4], [-1, -1, -1]],
                "solutions": [[[1, -1, -1], [-1, 1, 4], [-1, -1, -1]]],
                "links": [[[0, 2], [1, 1]], [[2, 0], [2, 1]]],
            },
            "b8443b5543ff154f5bd79f90fad5314c",
        ),
    ],
)
def test_canonical_corpus_key_golden_parity(level: dict, expected: str) -> None:
    assert cache.canonical_corpus_dedupe_key(level) == expected


def test_fixed_seed_pack_golden_parity(tmp_path: Path) -> None:
    script = tmp_path / "parity_run.py"
    script.write_text(
        """
import gzip
import hashlib
import json
import sys

import flow_generator as fg
from openflow import cli_registry
from openflow.cache import canonical_corpus_dedupe_key


def main(cache_db: str, out: str) -> None:
    cfg = {
        "rows": 5, "cols": 5, "num_colors": "4", "color_sampling": "cycle",
        "fill_all": True, "forbid_self_touch": True, "uniqueness": "unique",
        "strict_unique": True, "min_path_len": 3, "max_path_len": None,
        "num_levels": 6, "max_solutions_to_find": 2,
        "max_gen_attempts": 2000, "max_total_rolls": None, "max_seconds": None,
        "max_gen_nodes": 200000, "max_solver_nodes": 300000,
        "flood_prune": True, "solver": "auto", "max_cache_streak": 20000,
        "max_seed_rotations": 8, "seed": 4242, "rotate_seed": False,
        "workers": 1, "use_cache": True, "cache_file": cache_db,
        "output_file": out,
        "wall_mode": "none", "wall_count": None,
        "warp_mode": "none", "warp_count": None, "warp_step": 30,
        "link_mode": "none", "link_count": None,
    }
    lvls = fg.generate_levels(cfg)
    cli_registry.write_generated_output(
        lvls, out, title="Regression 5x5",
        fill_all=True, forbid_self_touch=True, sort_by_difficulty=False,
    )
    print(json.dumps({
        "sigs": [lvl["sig"] for lvl in lvls],
        "ckeys": [canonical_corpus_dedupe_key(lvl) for lvl in lvls],
        "levels_json_sha": hashlib.sha256(
            json.dumps(lvls, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "pack_raw_sha": hashlib.sha256(gzip.open(out, "rb").read()).hexdigest(),
    }))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
""",
        encoding="utf-8",
    )
    env = {**os.environ, "PYTHONHASHSEED": "0"}
    res = subprocess.run(
        [
            sys.executable,
            str(script),
            str(tmp_path / "fixed_seed.db"),
            str(tmp_path / "fixed_seed.flp.gz"),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    result = json.loads(res.stdout)
    assert result["sigs"] == [
        "8301124b45b11586",
        "b909d0ab8ef0a645",
        "c3b56e6c34cd7bef",
        "5d2eccb324b82791",
        "275be1f7425dcff5",
        "f188c43be3ed1f9a",
    ]
    assert result["ckeys"] == [
        "731e9f4d7234f3b0727f5431dd3f3e81",
        "7580aaccfb8db28ce418b3a4a979319c",
        "aa62016208e3ab09376413c9de7de46a",
        "4cf1fa9d59e9c7e74fe37db72cb10d6e",
        "9be79f12022babbb975e8f90eb822da2",
        "d9ac1facb9e99db524e25122ce4fa35c",
    ]
    assert result["levels_json_sha"] == (
        "1ac993bde6aae9675f318749d97bc048f64f4eb625a4d017fb3efa823df1c47d"
    )
    assert result["pack_raw_sha"] == (
        "5d67662cfa7e2e3db9801707c9bc941ebf99c57b38f25c2e69fe5ac037aba5b3"
    )


def test_normalize_helpers_and_color_range() -> None:
    assert geometry.normalize_walls([[[0, 0], [0, 2]], [[0, 1], [0, 0]]], 3, 3) == [(0, 1)]
    assert geometry.walls_to_json([(0, 1)], 3) == [[[0, 0], [0, 1]]]
    assert geometry.normalize_bridges(3, 3, [[1, 1], 4, [9, 9]]) == [4]
    assert geometry.bridges_to_json([4], 3) == [[1, 1]]
    assert geometry.parse_color_range("auto", 5, 5, True, 3) == (4, 5)
    assert geometry.parse_color_range("4-6", 6, 6, True, 3) == (4, 6)
    assert geometry.parse_color_range("99", 5, 5, True, 3) == (8, 8)  # clamps to area // min_path_len
    with pytest.raises(ValueError):
        geometry.parse_color_range("not-a-range", 5, 5, True, 3)
    k_a = geometry.color_rules_key(6, 6, 5, 5, True, True, "none", None, "none", None, "none", None)
    k_b = geometry.color_rules_key(6, 6, 5, 5, True, True, "random", 4, "none", None, "none", None)
    assert k_a != k_b


def test_verify_solution_paths_and_bridge_verification() -> None:
    puz = [[0, -1, 1], [-1, -1, -1], [0, -1, 1]]
    sol_ok = [[0, -1, 1], [0, -1, 1], [0, -1, 1]]
    assert geometry.verify_solution_paths(sol_ok, puz, 3, 3, False, True)[0] is True
    assert geometry.verify_solution_paths(sol_ok, puz, 3, 3, True, True)[0] is False
    # Blocked cell respected
    assert geometry.verify_solution_paths(sol_ok, puz, 3, 3, True, True, blocked=[[0, 1], [1, 1], [2, 1]])[0] is True
    assert geometry.verify_solution_paths([[0, -1, 1], [0, 0, 1], [0, -1, 1]], puz, 3, 3, False, True, blocked=[[1, 1]])[0] is False
    # Wall blocks path
    assert geometry.verify_solution_paths(sol_ok, puz, 3, 3, False, True, walls=[[[0, 0], [1, 0]]])[0] is False

    # Simple 3x3 cross bridge: color 0 runs row 1 (1,0)-(1,1)-(1,2), color 1 runs col 1 (0,1)-(1,1)-(2,1)
    bs = [[-1, 1, -1], [0, 0, 0], [-1, 1, -1]]
    b_eps = {0: ((1, 0), (1, 2)), 1: ((0, 1), (2, 1))}
    ok, msg = geometry.verify_bridge_solution(bs, {"1,1": [0, 1]}, b_eps, 3, 3, [4], fill_all=False, forbid_self_touch=True)
    assert ok, msg


def test_verify_solution_paths_allows_self_touch_and_checks_endpoints() -> None:
    puz = [[0, -1], [0, -1]]
    sol = [[0, 0], [0, 0]]
    assert geometry.verify_solution_paths(sol, puz, 2, 2, True, False)[0] is True
    assert geometry.verify_solution_paths(sol, puz, 2, 2, True, True)[0] is False
    # Reject wrong endpoint count (1 endpoint instead of 2)
    assert geometry.verify_solution_paths([[0, 0], [-1, -1]], [[0, -1], [-1, -1]], 2, 2, False, True)[0] is False


# =============================================================================
# 4. GRID GENERATORS & SOLVERS (BACKTRACK vs SAT PARITY)
# =============================================================================


def test_generators_rem0_and_links_and_bridges() -> None:
    rng = random.Random(42)
    for rows, cols, colors, mode in [
        (8, 8, 8, "none"),
        (8, 8, 8, "torus"),
        (7, 7, 7, "torus"),
        (6, 6, 6, "mobius"),
        (6, 6, 6, "klein"),
    ]:
        warps = set(geometry.generate_warps(rows, cols, mode, 0, random.Random(1))) if mode != "none" else None
        res, _, _ = generators.generate_partition_rem0_scramble(rows, cols, colors, True, True, 3, None, rng, warps=warps)
        assert res is not None, f"rem0 failed for {rows}x{cols} {mode}"
        sol, eps = res
        puz = geometry.endpoints_to_grid(rows, cols, eps)
        ok, msg = geometry.verify_solution_paths(sol, puz, rows, cols, True, True, warps=warps)
        assert ok, f"rem0 invalid for {rows}x{cols} {mode}: {msg}"

    # Links generators
    for fn in (
        generators.generate_partition_links_loop,
        generators.generate_partition_links_chain,
        generators.generate_partition_links_single_line,
        generators.generate_partition_links_multi_loop,
    ):
        found = None
        for seed in range(10):
            res = fn(6, 6, 4, True, True, 3, None, random.Random(seed))
            if res[0] is not None:
                found = res[0]
                break
        assert found is not None, f"{fn.__name__} failed"

    # Bridges generator
    b_out = None
    for seed in range(10):
        b_eps, b_list, b_pair = generators.generate_partition_bridges(6, 6, 5, 2, True, True, random.Random(seed))
        if b_eps is not None and b_pair is not None:
            b_out = (b_eps, b_list, b_pair[0], b_pair[1])
            break
    assert b_out is not None
    b_eps, b_list, b_sol, b_colors = b_out
    ok, msg = geometry.verify_bridge_solution(b_sol, b_colors, b_eps, 6, 6, b_list, True, True)
    assert ok, msg


def test_solver_backtrack_vs_sat_parity() -> None:
    _require_pysat()
    cases = [
        # (rows, cols, eps, fill_all, no_touch, walls, warps, blocked)
        (4, 4, {0: ((0, 0), (3, 0)), 1: ((0, 1), (3, 1)), 2: ((0, 2), (3, 3))}, True, True, None, None, None),
        (4, 4, {0: ((0, 0), (0, 3)), 1: ((3, 0), (3, 3))}, False, True, None, None, None),
        (3, 3, {0: ((0, 0), (2, 2)), 1: ((0, 2), (2, 0))}, True, True, None, None, None),  # unsolvable planar
        (3, 3, {0: ((0, 0), (2, 0)), 1: ((0, 2), (2, 2))}, True, True, None, None, [[1, 1]]),
        (3, 3, {0: ((0, 0), (0, 2))}, False, True, [[[0, 0], [0, 1]]], None, None),
        (3, 3, {0: ((0, 0), (2, 2))}, False, True, None, [[[0, 0], [2, 2]]], None),
        (2, 2, {0: ((0, 0), (1, 0))}, True, False, None, None, None),
    ]
    for idx, (r, c, eps, fa, nst, walls, warps, blocked) in enumerate(cases):
        s_bt, _, cap_bt = solvers.solve_puzzle(r, c, eps, fa, nst, 2, 50000, True, walls=walls, warps=warps, blocked=blocked)
        s_sat, _, cap_sat = solvers.solve_puzzle_sat(r, c, eps, fa, nst, 2, walls=walls, warps=warps, blocked=blocked)
        assert not cap_bt and not cap_sat
        assert len(s_bt) == len(s_sat), f"case {idx}: bt={len(s_bt)} sat={len(s_sat)}"


def test_compute_scaled_budgets_monotonic() -> None:
    g5, s5 = generators.compute_scaled_budgets(5, 5, 10000, 20000, True)
    g10, s10 = generators.compute_scaled_budgets(10, 10, 10000, 20000, True)
    assert g10 >= g5 and s10 >= s5
    assert generators.compute_scaled_budgets(10, 10, 10000, 20000, False) == (10000, 20000)


# =============================================================================
# 5. GRAPH SHAPES, 3D BOARDS, D6 CANONICALIZATION, REQUIRED EDGES
# =============================================================================


def test_all_graph_board_builders_invariants() -> None:
    assert len(graph_shapes.GRAPH_BOARD_BUILDERS) >= 24
    for name, builder in graph_shapes.GRAPH_BOARD_BUILDERS.items():
        b = builder()
        n = b.num_cells
        assert n > 0 and len(b.centers) == n and len(b.adj) == n, name
        assert b.viewbox[0] > 0 and b.viewbox[1] > 0, name
        assert len(b.edges) == len(set(b.edges)), f"Duplicate edge in {name}"
        for u, v in b.edges:
            assert 0 <= u < v < n, name
            assert v in b.adj[u] and u in b.adj[v], name
        for poly in b.polygons:
            assert len(poly) >= 3, name
        if b.face_ids is not None:
            assert len(b.face_ids) == n, name
        if b.edge_kinds is not None:
            assert len(b.edge_kinds) == len(b.edges), name
        if b.layer_z is not None:
            assert len(b.layer_z) == n, name
        if b.required_edges is not None:
            assert all(0 <= ei < len(b.edges) for ei in b.required_edges), name
        if b.mesh3d is not None:
            assert len(b.mesh3d["polys3d"]) == n, name
            for nx, ny, nz in b.mesh3d["normals3d"]:
                mag = math.sqrt(nx * nx + ny * ny + nz * nz)
                assert abs(mag - 1.0) < 1e-2, f"Bad normal magnitude in {name}: {mag}"


def test_canon_hex_d6_full_12_symmetry_and_color_perm() -> None:
    radius = 3
    coords = graph_shapes.hex_axial_coords(radius)
    idx_map = {qr: i for i, qr in enumerate(coords)}
    hb = graph_shapes.build_hex_board(radius)
    res = graph_shapes.generate_graph_puzzle(hb, 6, True, random.Random(1), min_path_len=3, max_nodes=40000)
    assert res is not None
    sol, _ = res
    base_key = graph_shapes.canon_hex_d6(sol, radius)
    max_c = max(sol)
    for reflect in (False, True):
        for rot in range(6):
            transformed = []
            for q, r in coords:
                x, y, z = q, -q - r, r
                if reflect:
                    x, y = y, x
                for _ in range(rot):
                    x, y, z = -z, -x, -y
                v = sol[idx_map[(x, z)]]
                transformed.append((max_c - v) if v >= 0 else v)
            assert graph_shapes.canon_hex_d6(transformed, radius) == base_key


def test_graph_sat_required_edges_and_verification() -> None:
    from dataclasses import replace

    _require_pysat()
    base = graph_shapes.build_trihex_board()
    res = graph_shapes.generate_graph_puzzle(base, 2, True, random.Random(3), min_path_len=3, max_nodes=40000)
    assert res is not None
    sol, eps = res
    # Pick an edge actually traversed by `sol` and mark it required.
    req_idx = next(ei for ei, (u, v) in enumerate(base.edges) if sol[u] == sol[v])
    b = replace(base, required_edges=(req_idx,))
    assert graph_shapes.verify_graph_solution(b, sol, eps, True, True) == (True, "ok")
    sat_sols, _ = graph_shapes.solve_graph_puzzle_sat(b, eps, True, True, max_solutions=2)
    assert sat_sols
    for s in sat_sols:
        assert graph_shapes.verify_graph_solution(b, s, eps, True, True) == (True, "ok")
    # Pick an edge NOT traversed by `sol` (if any) and confirm verifier rejects it.
    unmet = [ei for ei, (u, v) in enumerate(base.edges) if sol[u] != sol[v]]
    if unmet:
        b_bad = replace(base, required_edges=(unmet[0],))
        assert graph_shapes.verify_graph_solution(b_bad, sol, eps, True, True)[0] is False


def test_verify_graph_solution_respects_self_touch_flag() -> None:
    b = graph_shapes.build_hex_board(1)
    # Center cell 3 touches 0,1,2,4,5,6; color 0 uses all 7 cells with self-touches
    sol = [0] * b.num_cells
    assert graph_shapes.verify_graph_solution(b, sol, {0: (0, 6)}, True, False)[0] is True
    assert graph_shapes.verify_graph_solution(b, sol, {0: (0, 6)}, True, True)[0] is False


def test_expand_graph_bridges_extends_face_ids_and_layer_z() -> None:
    from dataclasses import replace

    b = replace(graph_shapes.build_cube_board(2), layer_z=tuple(range(graph_shapes.build_cube_board(2).num_cells)))
    assert b.face_ids is not None
    u = next(i for i, adj in enumerate(b.adj) if len(adj) >= 4)
    ns = b.adj[u]
    exp = graph_shapes.expand_graph_bridges(b, [(u, ns[0], ns[1], ns[2], ns[3])])
    assert exp.face_ids is not None and len(exp.face_ids) == exp.num_cells
    assert exp.layer_z is not None and len(exp.layer_z) == exp.num_cells


# =============================================================================
# 6. SQLITE CACHE & DECISION TABLE
# =============================================================================


def test_sqlite_cache_persistence_and_file_formats(tmp_path: Path) -> None:
    sample = [{"rows": 3, "cols": 3, "puzzle": [[0, -1, 0], [-1, -1, -1], [-1, -1, -1]], "solutions": [[[0, 0, 0], [-1, -1, -1], [-1, -1, -1]]]}]
    for name in ("a.json", "a.jsonl", "a.json.gz", "a.jsonl.gz"):
        p = tmp_path / name
        cache.save_levels_file(p, sample)
        assert cache.load_levels_file(p) == sample

    dbp = tmp_path / "cache.db"
    sc = cache.SQLiteCache(str(dbp))
    rkey = "6x6|f1|n1"
    assert sc.get_and_bump_run_count(rkey) == 0
    assert sc.get_and_bump_run_count(rkey) == 1
    sig1 = b"\x01" * 16
    sig2 = b"\x02" * 16
    sc.upsert_entry(rkey, sig1, "accepted", 1, False, 50000, True)
    sc.upsert_entry(rkey, sig2, "unsolvable", 0, True, 10000, False)
    sc.seed_emitted_keys(rkey, {"k1", "k2"})
    assert sc.seed_emitted_keys(rkey, {"k2", "k3"}) == 1
    sc.flush()
    sc.close()

    sc2 = cache.SQLiteCache(str(dbp))
    assert sc2.count_entries(rkey) == 2
    assert sc2.load_skippable_sigs(rkey, "unique", 50000) == {sig1}  # sig2 retries (capped & higher budget)
    assert sc2.load_skippable_sigs(rkey, "unique", 10000) == {sig1, sig2}
    assert sc2.load_skippable_sigs(rkey, "unique", 50000, ignore_accepted=True) == set()
    assert sc2.has_emitted_key(rkey, "k1") and sc2.count_emitted_keys(rkey) == 3
    sc2.close()


def test_should_skip_cached_matrix() -> None:
    assert cache.should_skip_cached({"status": "accepted", "emitted": True, "solutions_found": 1}, "unique", 50000)[0] is True
    assert cache.should_skip_cached({"status": "accepted", "emitted": True, "solutions_found": 1}, "unique", 50000, ignore_accepted=True)[0] is False
    assert cache.should_skip_cached({"status": "unsolvable", "capped": True, "max_solver_nodes": 1000}, "unique", 2000)[0] is False
    assert cache.should_skip_cached({"status": "unsolvable", "capped": False, "max_solver_nodes": 1000}, "unique", 2000)[0] is True
    assert cache.should_skip_cached({"status": "rejected_not_unique", "solutions_found": 2, "capped": False}, "multi", 1000)[0] is False
    assert cache.should_skip_cached({"status": "rejected_not_unique", "solutions_found": 2, "capped": False}, "any", 1000)[0] is False
    assert cache.should_skip_cached({"status": "rejected_not_multi", "solutions_found": 1, "capped": False}, "multi", 1000)[0] is True


def test_should_skip_cached_unique_retries_rejected_not_multi() -> None:
    skip, reason = cache.should_skip_cached(
        {"status": "rejected_not_multi", "solutions_found": 1, "capped": False, "emitted": False},
        "unique",
        50000,
    )
    assert skip is False and reason == "retry_unique_eligible"


# =============================================================================
# 7. FLOW_GENERATOR HELPERS & CLI CONTRACT
# =============================================================================


def test_flow_generator_pure_helpers() -> None:
    assert flow_generator._classify_solve_status([], "unique") == "unsolvable"
    assert flow_generator._classify_solve_status([1], "unique") == "accepted"
    assert flow_generator._classify_solve_status([1, 2], "unique") == "rejected_not_unique"
    assert flow_generator._classify_solve_status([1], "multi") == "rejected_not_multi"
    assert flow_generator._classify_solve_status([1, 2], "multi") == "accepted"
    assert flow_generator._classify_solve_status([1], "any") == "accepted"

    assert flow_generator._streak_action(5, 10, 1, True, 0, 2) == "continue"
    assert flow_generator._streak_action(10, 10, 1, True, 0, 2) == "rotate"
    assert flow_generator._streak_action(10, 10, 1, True, 2, 2) == "stop"
    assert flow_generator._streak_action(10, 0, 1, True, 0, 2) == "continue"

    act, streak, rots, seed = flow_generator._advance_cache_streak(10, 10, 42, True, 0, 2)
    assert (act, streak, rots, seed) == ("rotate", 0, 1, 43)

    assert flow_generator._format_duration(0) == "0s"
    assert flow_generator._format_duration(125) == "2m05s"
    pc = flow_generator._parse_generation_config({"rows": 6, "cols": 6, "uniqueness": "unique", "max_solutions_to_find": 1})
    assert pc["max_solutions"] == 2

    parser = flow_generator.build_parser()
    args = parser.parse_args(["--rows", "6", "--cols", "6", "--colors", "5", "--warp-mode", "mobius", "--link-mode", "single_line"])
    merged = flow_generator.apply_cli_overrides({"rows": 5, "cols": 5}, args)
    assert merged["rows"] == 6 and merged["warp_mode"] == "mobius" and merged["link_mode"] == "single_line"


def test_admin_solver_backtrack_accepted_by_generator() -> None:
    parser = flow_generator.build_parser()
    args = parser.parse_args(["--solver", "backtrack"])
    merged = flow_generator.apply_cli_overrides({"rows": 5, "cols": 5}, args)
    assert merged["solver"] == "dfs"
    pc = flow_generator._parse_generation_config({"rows": 5, "cols": 5, "solver": "backtrack"})
    assert pc["solver_backend"] == "dfs"


def test_cli_no_strict_unique_honored() -> None:
    parser = flow_generator.build_parser()
    args = parser.parse_args(["--no-strict-unique"])
    merged = flow_generator.apply_cli_overrides({"rows": 5, "cols": 5, "strict_unique": True}, args)
    assert merged["strict_unique"] is False


# =============================================================================
# 8. SERVER PURE HELPERS, ACHIEVEMENTS, SCHEMA & CONTRACTS
# =============================================================================


def test_server_password_tokens_and_achievements() -> None:
    h1 = db.hash_password("s3cr3t-pass!")
    h2 = db.hash_password("s3cr3t-pass!")
    assert h1 != h2  # distinct salts
    assert db.verify_password("s3cr3t-pass!", h1) is True
    assert db.verify_password("wrong-pass!", h1) is False
    for bad in ("", "nonsense", "bcrypt$1$2$3$aa$bb", "scrypt$x$8$1$aa$bb"):
        assert db.verify_password("x", bad) is False

    raw, hsh = db.new_session_token()
    assert raw != hsh and db.hash_session_token(raw) == hsh

    # Exact threshold boundaries for all 32 achievements (27 active v1.0 + 5 dormant challenge badges)
    expected_codes = {a.code for a in achievements.CATALOG}
    assert len(expected_codes) == 32
    assert len(achievements.V1_CATALOG) == 27
    assert all(not a.code.startswith("sprinter_") for a in achievements.CATALOG)
    zero = achievements.evaluate_achievements(
        total_solved=0, packs_touched=0, perfect_count=0, best_streak=0, weekly_count=0, best_trial_score=0
    )
    assert zero == []
    just_below = achievements.evaluate_achievements(
        total_solved=9, packs_touched=4, perfect_count=9, best_streak=2, weekly_count=0, best_trial_score=4
    )
    assert just_below == ["first_flow", "perfect_1"]
    all_hit = set(
        achievements.evaluate_achievements(
            total_solved=2500,
            packs_touched=30,
            perfect_count=150,
            best_streak=30,
            weekly_count=4,
            best_trial_score=15,
            min_line_count=25,
            packs_cleared=5,
            packs_perfected=1,
            sample_packs_touched=5,
            walls_solved=25,
            warps_solved=25,
            links_solved=25,
            bridges_solved=25,
            giant_solved=25,
        )
    )
    assert all_hit == expected_codes

    # Client flow_player.html V1_ACHIEVEMENTS & 6-tier difficulty filter stay in 1-to-1 sync
    html = (ROOT / "flow_player.html").read_text(encoding="utf-8")
    js_pairs = [
        (m.group(1), int(m.group(2)))
        for m in re.finditer(r"\{\s*code:\s*'([a-z0-9_]+)'[^}]*?target:\s*(\d+)\s*\}", html)
    ]
    assert js_pairs == [(a.code, a.target) for a in achievements.V1_CATALOG]
    for tier_name in pack.DIFFICULTY_TIERS:
        assert f'<option value="{tier_name}">{tier_name}</option>' in html
    assert "· Streak:" not in html
    assert "Streak 3+" not in html


def test_schema_sql_and_admin_html_syntax() -> None:
    sql = db.SCHEMA_PATH.read_text(encoding="utf-8")
    for tbl in (
        "players", "sessions", "packs", "level_progress", "daily_state",
        "weekly_completions", "time_trial_runs", "achievements", "player_settings", "site_metrics_daily",
    ):
        assert f"CREATE TABLE IF NOT EXISTS {tbl}" in sql
    if HAS_NODE:
        admin_html = (ROOT / "openflow_server" / "static" / "admin.html").read_text(encoding="utf-8")
        m = re.search(r"<script>([\s\S]*?)</script>", admin_html)
        assert m is not None
        res = subprocess.run(["node", "--check", "-"], input=m.group(1), text=True, capture_output=True)
        assert res.returncode == 0, res.stderr


def test_admin_promote_pack_containment_and_escaping() -> None:
    app_src = (ROOT / "openflow_server" / "app.py").read_text(encoding="utf-8")
    fn = app_src.split("def admin_promote_pack", 1)[1].split("\n    @app.", 1)[0]
    assert "resolve()" in fn and "fullmatch" in fn
    admin_html = (ROOT / "openflow_server" / "static" / "admin.html").read_text(encoding="utf-8")
    assert "const esc =" in admin_html and "${esc(p.title)}" in admin_html and "${esc(p.display_name)}" in admin_html
    assert "data-uname=" in admin_html


# =============================================================================
# 9. PLAYER JS ENGINE PARITY (ALL 67 PACKS + PURE MATH / HINTS / DATES)
# =============================================================================


@pytest.mark.skipif(not HAS_NODE, reason="node not available")
def test_player_js_all_67_packs_and_pure_functions() -> None:
    script = r"""
const fs = require('fs');
const vm = require('vm');
const zlib = require('zlib');
const path = require('path');

const html = fs.readFileSync('flow_player.html', 'utf8');
const scripts = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/gi)].map(m => m[1]);
const src = scripts[scripts.length - 1];
const stubEl = () => ({
  textContent: '', innerHTML: '', value: '', checked: false, style: {},
  classList: { add(){}, remove(){}, toggle(){}, contains(){ return false; } },
  addEventListener(){}, setAttribute(){}, appendChild(){},
  querySelector(){ return null; }, querySelectorAll(){ return []; },
  getBoundingClientRect(){ return { left:0, top:0, width:600, height:600 }; },
});
const ctx = {
  console, Math, Date, JSON, Array, Object, Set, Map, Number, String, Boolean, Error,
  Uint8Array, DataView, ArrayBuffer, TextDecoder, TextEncoder, RegExp, parseInt, parseFloat, isNaN, isFinite,
  localStorage: { getItem(){ return null; }, setItem(){}, removeItem(){} },
  location: { search: '', href: 'http://localhost/' },
  document: { getElementById: stubEl, querySelector: stubEl, querySelectorAll: () => [], addEventListener(){}, createElement: stubEl, body: stubEl },
  window: { addEventListener(){}, devicePixelRatio: 1, matchMedia: () => ({ matches: false, addEventListener(){} }) },
  navigator: {}, URLSearchParams, fetch: async () => ({ ok: false }),
  requestAnimationFrame(){}, setTimeout, clearTimeout, setInterval, clearInterval,
};
ctx.window.document = ctx.document;
ctx.window.location = ctx.location;
vm.createContext(ctx);
// Stop before auto-boot side effects
vm.runInContext(src.replace(/\n\s*boot\(\);?\s*\n/, '\n'), ctx);

// 1. Decode all live packs (>= 67)
const packFiles = fs.readdirSync('packs').filter(f => f.endsWith('.flp.gz')).sort();
if (packFiles.length < 67) throw new Error('Expected >= 67 packs, got ' + packFiles.length);
let totalLvls = 0;
for (const pf of packFiles) {
  const raw = zlib.gunzipSync(fs.readFileSync(path.join('packs', pf)));
  const ab = raw.buffer.slice(raw.byteOffset, raw.byteOffset + raw.byteLength);
  const p = ctx.decodeFlpk(ab);
  if (!p.levels.length) throw new Error('Empty pack: ' + pf);
  for (let i = 0; i < p.levels.length; i++) {
    const l = p.levels[i];
    if (l.sol.length !== l.rows * l.cols) throw new Error(pf + '[' + i + '] sol len mismatch');
    for (const [ck, pair] of Object.entries(l.endpoints)) {
      if (pair.length !== 2) throw new Error(pf + '[' + i + '] color ' + ck + ' ep len ' + pair.length);
    }
    if (l.linkPairs.length && Object.keys(l.linkPartner).length < 2) {
      throw new Error(pf + '[' + i + '] missing linkPartner');
    }
    if (l.graph) {
      const n = l.graph.polygons.length;
      for (const [u, v] of l.graph.edges) {
        if (!l.graph.adj[u].includes(v) || !l.graph.adj[v].includes(u)) {
          throw new Error(pf + '[' + i + '] asym adj');
        }
      }
      if (l.graph.mesh3d && l.graph.mesh3d.polys3d.length !== n) {
        throw new Error(pf + '[' + i + '] mesh3d len mismatch');
      }
    }
    totalLvls++;
  }
}

// 2. 3D rotation matrix stability over 10k steps
let m = ctx.makeRotMat(0.3, 0.2);
const step = ctx.makeRotMat(0.013, 0.007);
for (let i = 0; i < 10000; i++) m = ctx.orthoMat3(ctx.mulMat3(step, m));
const det = m[0]*(m[4]*m[8]-m[5]*m[7]) - m[1]*(m[3]*m[8]-m[5]*m[6]) + m[2]*(m[3]*m[7]-m[4]*m[6]);
if (Math.abs(det - 1.0) > 1e-12) throw new Error('3D rot drift: ' + det);

// 3. pointInPolygon concave test
const concave = [[0,0],[10,0],[10,10],[5,4],[0,10]];
if (!ctx.pointInPolygon(5, 2, concave)) throw new Error('concave inside failed');
if (ctx.pointInPolygon(5, 8, concave)) throw new Error('concave notch failed');

// 4. reconstructSolutionPath + computeNextStepHint on grid pack
const gRaw = zlib.gunzipSync(fs.readFileSync('packs/kids-4x4.flp.gz'));
const gPack = ctx.decodeFlpk(gRaw.buffer.slice(gRaw.byteOffset, gRaw.byteOffset + gRaw.byteLength));
const lvl0 = gPack.levels[0];
const c0 = Number(Object.keys(lvl0.endpoints)[0]);
const sp = ctx.reconstructSolutionPath(lvl0, c0);
if (!sp || sp.length < 2) throw new Error('grid reconstructSolutionPath failed');
vm.runInContext('paths = {};', ctx);
const hUnstarted = ctx.computeNextStepHint(lvl0);
if (!hUnstarted || hUnstarted.started !== false) throw new Error('hint unstarted failed');
vm.runInContext(`paths = { ${c0}: [${sp[0]}, ${sp[1]}] };`, ctx);
const hFwd = ctx.computeNextStepHint(lvl0);
if (!hFwd || hFwd.started !== true || hFwd.color !== c0 || hFwd.from !== sp[1]) throw new Error('hint fwd failed');
const rev = sp.slice().reverse();
vm.runInContext(`paths = { ${c0}: [${rev[0]}, ${rev[1]}] };`, ctx);
const hRev = ctx.computeNextStepHint(lvl0);
if (!hRev || hRev.started !== true || hRev.color !== c0 || hRev.from !== rev[1]) throw new Error('hint rev failed');

// 5. isAdjacent grid & graph
if (!ctx.isAdjacent(4, 0, 1) || ctx.isAdjacent(4, 3, 4)) throw new Error('isAdjacent grid failed');
const hexRaw = zlib.gunzipSync(fs.readFileSync('packs/shapes-hex-r3.flp.gz'));
const hexPack = ctx.decodeFlpk(hexRaw.buffer.slice(hexRaw.byteOffset, hexRaw.byteOffset + hexRaw.byteLength));
const hl = hexPack.levels[0];
const [hu, hv] = hl.graph.edges[0];
if (!ctx.isAdjacent(hl, hu, hv)) throw new Error('isAdjacent graph failed');

console.log(JSON.stringify({ ok: true, packs: packFiles.length, levels: totalLvls, det }));
"""
    res = subprocess.run(["node", "-e", script], cwd=ROOT, text=True, capture_output=True)
    assert res.returncode == 0, res.stderr + res.stdout
    info = json.loads(res.stdout.strip().splitlines()[-1])
    assert info["ok"] is True and info["packs"] >= 67


@pytest.mark.skipif(not HAS_NODE, reason="node not available")
def test_js_reconstruct_solution_path_graph_boards() -> None:
    script = r"""
const fs = require('fs'), vm = require('vm'), zlib = require('zlib');
const html = fs.readFileSync('flow_player.html', 'utf8');
const src = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/gi)].map(m => m[1]).pop();
const stub = () => ({ textContent:'', innerHTML:'', value:'', style:{}, classList:{add(){},remove(){},toggle(){},contains(){return false;}}, addEventListener(){}, setAttribute(){}, appendChild(){}, querySelector(){return null;}, querySelectorAll(){return [];}, getBoundingClientRect(){return {left:0,top:0,width:600,height:600};} });
const ctx = { console, Math, Date, JSON, Array, Object, Set, Map, Number, String, Boolean, Error, Uint8Array, DataView, ArrayBuffer, TextDecoder, TextEncoder, RegExp, parseInt, parseFloat, isNaN, isFinite, localStorage:{getItem(){return null;},setItem(){},removeItem(){}}, location:{search:'',href:'http://localhost/'}, document:{getElementById:stub,querySelector:stub,querySelectorAll:()=>[],addEventListener(){},createElement:stub,body:stub}, window:{addEventListener(){},devicePixelRatio:1,matchMedia:()=>({matches:false,addEventListener(){}})}, navigator:{}, URLSearchParams, fetch:async()=>({ok:false}), requestAnimationFrame(){}, setTimeout, clearTimeout, setInterval, clearInterval };
ctx.window.document = ctx.document; ctx.window.location = ctx.location;
vm.createContext(ctx);
vm.runInContext(src.replace(/\n\s*boot\(\);?\s*\n/, '\n'), ctx);
for (const pf of ['packs/shapes-hex-r3.flp.gz', 'packs/cube3d-sample.flp.gz', 'packs/torus3d-sample.flp.gz']) {
  const raw = zlib.gunzipSync(fs.readFileSync(pf));
  const lvl = ctx.decodeFlpk(raw.buffer.slice(raw.byteOffset, raw.byteOffset + raw.byteLength)).levels[0];
  for (const c of Object.keys(lvl.endpoints)) {
    const p = ctx.reconstructSolutionPath(lvl, Number(c));
    if (!p || p.length < 2) { console.error('FAIL', pf, c, p); process.exit(1); }
    for (let i = 1; i < p.length; i++) {
      if (!ctx.isAdjacent(lvl, p[i - 1], p[i])) { console.error('NON-ADJ', pf, c, p[i - 1], p[i]); process.exit(1); }
    }
  }
}
"""
    res = subprocess.run(["node", "-e", script], cwd=ROOT, text=True, capture_output=True)
    assert res.returncode == 0, res.stderr


@pytest.mark.skipif(not HAS_NODE, reason="node not available")
def test_js_decode_flpk_v2_bounds_and_rule_override() -> None:
    raw = pack.encode_pack_v2(
        [{
            "rows": 2, "cols": 2, "num_colors": 1,
            "fill_all": False, "forbid_self_touch": False,
            "puzzle": [[0, -1], [0, -1]], "solutions": [[[0, 0], [0, -1]]],
        }],
        title="RuleOvr", fill_all=True, forbid_self_touch=True,
    )
    script = r"""
const fs = require('fs'), vm = require('vm');
const html = fs.readFileSync('flow_player.html', 'utf8');
const src = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/gi)].map(m => m[1]).pop();
const stub = () => ({ textContent:'', innerHTML:'', value:'', style:{}, classList:{add(){},remove(){},toggle(){},contains(){return false;}}, addEventListener(){}, setAttribute(){}, appendChild(){}, querySelector(){return null;}, querySelectorAll(){return [];}, getBoundingClientRect(){return {left:0,top:0,width:600,height:600};} });
const ctx = { console, Math, Date, JSON, Array, Object, Set, Map, Number, String, Boolean, Error, Uint8Array, DataView, ArrayBuffer, TextDecoder, TextEncoder, RegExp, parseInt, parseFloat, isNaN, isFinite, localStorage:{getItem(){return null;},setItem(){},removeItem(){}}, location:{search:'',href:'http://localhost/'}, document:{getElementById:stub,querySelector:stub,querySelectorAll:()=>[],addEventListener(){},createElement:stub,body:stub}, window:{addEventListener(){},devicePixelRatio:1,matchMedia:()=>({matches:false,addEventListener(){}})}, navigator:{}, URLSearchParams, fetch:async()=>({ok:false}), requestAnimationFrame(){}, setTimeout, clearTimeout, setInterval, clearInterval };
ctx.window.document = ctx.document; ctx.window.location = ctx.location;
vm.createContext(ctx);
vm.runInContext(src.replace(/\n\s*boot\(\);?\s*\n/, '\n'), ctx);
const rawHex = process.argv[1];
const buf = Buffer.from(rawHex, 'hex');
const dec = ctx.decodeFlpk(buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength));
if (dec.fillAll !== true || dec.levels[0].fillAll !== false || dec.levels[0].forbidSelfTouch !== false) process.exit(1);
// Truncate inside level cells -> must throw Truncated error
let threw = false;
try { ctx.decodeFlpk(buf.subarray(0, buf.length - 1).buffer.slice(buf.byteOffset, buf.byteOffset + buf.length - 1)); } catch (e) { threw = /Truncated/.test(e.message); }
if (!threw) process.exit(2);
"""
    res = subprocess.run(["node", "-e", script, raw.hex()], cwd=ROOT, text=True, capture_output=True)
    assert res.returncode == 0, res.stderr


@pytest.mark.skipif(not HAS_NODE, reason="node not available")
def test_js_decode_flpk_v2_novel_tlvs_and_worker_isolation() -> None:
    board = graph_shapes.build_hex_board(2)
    sol = [-1] * board.num_cells
    sol[0], sol[1], sol[2] = 0, 0, 0
    eps = {0: (0, 2)}
    g_lvl = graph_shapes.export_graph_pack("hex-js", [(board, sol, eps)])["levels"][0]
    g_lvl["graph_bridges"] = [(4, 0, 1, 2, 3, 0, 1)]
    g_lvl["mode"] = "one_stroke"
    g_lvl["directed_edges"] = [[0, 1], [1, 0]]
    g_lvl["length_hints"] = {0: 3}
    g_lvl["prism_nodes"] = [(1, 0, 4)]
    g_lvl["mirror_axis"] = 3
    g_lvl["layer_count"] = 2

    grid_lvl = {
        "rows": 4,
        "cols": 2,
        "num_colors": 2,
        "puzzle": [[0, -1], [0, -1], [1, -1], [1, -1]],
        "solutions": [[[0, 0], [0, 0], [1, 1], [1, 1]]],
        "mode": "blind",
        "directed_edges": [[[0, 0], [0, 1]], [[1, 0], [1, 1]]],
        "length_hints": {0: 4, 1: 4},
        "prism_nodes": [(1, 0, 2), (5, 1, 3)],
        "mirror_axis": 1,
        "layer_count": 2,
    }
    plain_lvl = {
        "rows": 2,
        "cols": 2,
        "num_colors": 1,
        "puzzle": [[0, -1], [0, -1]],
        "solutions": [[[0, 0], [0, 0]]],
    }
    zen_lvl = {**plain_lvl, "mode": "zen"}

    raw_valid = pack.encode_pack_v2([g_lvl, grid_lvl, plain_lvl, zen_lvl], title="JsNovelV2")
    bad_cases = [
        _build_raw_v2_grid_with_tlv(pack.TLV_GRAPH_BRIDGES, b"\x01"),
        _build_raw_v2_grid_with_tlv(pack.TLV_GRAPH_BRIDGES, struct.pack("<H", 1) + b"\x00" * 10),
        _build_raw_v2_grid_with_tlv(pack.TLV_MODE, b""),
        _build_raw_v2_grid_with_tlv(pack.TLV_DIRECTED_EDGES, b"\x01"),
        _build_raw_v2_grid_with_tlv(pack.TLV_DIRECTED_EDGES, struct.pack("<H", 1) + b"\x00\x00"),
        _build_raw_v2_grid_with_tlv(pack.TLV_DIRECTED_EDGES, struct.pack("<HHH", 1, 0, 0)),
        _build_raw_v2_grid_with_tlv(pack.TLV_LENGTH_HINTS, b""),
        _build_raw_v2_grid_with_tlv(pack.TLV_LENGTH_HINTS, b"\x01\x00\x02"),
        _build_raw_v2_grid_with_tlv(pack.TLV_LENGTH_HINTS, struct.pack("<BBH", 1, 126, 3)),
        _build_raw_v2_grid_with_tlv(pack.TLV_PRISM_NODES, b""),
        _build_raw_v2_grid_with_tlv(pack.TLV_PRISM_NODES, b"\x01\x00\x00\x00"),
        _build_raw_v2_grid_with_tlv(pack.TLV_PRISM_NODES, struct.pack("<BHBB", 1, 99, 0, 1)),
        _build_raw_v2_grid_with_tlv(pack.TLV_MIRROR_AXIS, b""),
        _build_raw_v2_grid_with_tlv(pack.TLV_MIRROR_AXIS, b"\x04"),
        _build_raw_v2_grid_with_tlv(pack.TLV_LAYER_COUNT, b""),
        _build_raw_v2_grid_with_tlv(pack.TLV_LAYER_COUNT, b"\x01"),
        _build_raw_v2_grid_with_tlv(pack.TLV_LAYER_COUNT, b"\x03"),
    ]

    script = r"""
const fs = require('fs'), vm = require('vm');
const html = fs.readFileSync('flow_player.html', 'utf8');
const src = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/gi)].map(m => m[1]).pop();
const stub = () => ({ textContent:'', innerHTML:'', value:'', style:{}, classList:{add(){},remove(){},toggle(){},contains(){return false;}}, addEventListener(){}, setAttribute(){}, appendChild(){}, querySelector(){return null;}, querySelectorAll(){return [];}, getBoundingClientRect(){return {left:0,top:0,width:600,height:600};} });
const ctx = { console, Math, Date, JSON, Array, Object, Set, Map, Number, String, Boolean, Error, Uint8Array, DataView, ArrayBuffer, TextDecoder, TextEncoder, RegExp, parseInt, parseFloat, isNaN, isFinite, localStorage:{getItem(){return null;},setItem(){},removeItem(){}}, location:{search:'',href:'http://localhost/'}, document:{getElementById:stub,querySelector:stub,querySelectorAll:()=>[],addEventListener(){},createElement:stub,body:stub}, window:{addEventListener(){},devicePixelRatio:1,matchMedia:()=>({matches:false,addEventListener(){}})}, navigator:{}, URLSearchParams, fetch:async()=>({ok:false}), requestAnimationFrame(){}, setTimeout, clearTimeout, setInterval, clearInterval };
ctx.window.document = ctx.document; ctx.window.location = ctx.location;
vm.createContext(ctx);
vm.runInContext(src.replace(/\n\s*boot\(\);?\s*\n/, '\n'), ctx);

// Build an isolated worker-like VM context mirroring getPackDecodeWorker()
const workerSrc = [
  'const FLAG_FILL_ALL = 1;',
  'const FLAG_FORBID_SELF_TOUCH = 2;',
  'const FLAG_HAS_WALLS = 4;',
  'const FLAG_HAS_WARPS = 8;',
  'const FLAG_HAS_LINKS = 16;',
  'const FLAG_HAS_BRIDGES = 32;',
  'const FLAG_HAS_SHAPES = 64;',
  'const EMPTY_BYTE = 0x7F;',
  'const ENDPOINT_BIT = 0x80;',
  ctx.wallKey.toString(),
  ctx.decodeFlpk.toString(),
  ctx.decodeFlpkV2.toString(),
].join('\n');
const workerCtx = { Math, JSON, Array, Object, Set, Map, Number, String, Boolean, Error, Uint8Array, DataView, ArrayBuffer, TextDecoder };
vm.createContext(workerCtx);
vm.runInContext(workerSrc, workerCtx);

const payload = JSON.parse(process.argv[1]);
const toAb = (hex) => { const b = Buffer.from(hex, 'hex'); return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength); };

for (const fn of [ctx.decodeFlpk, workerCtx.decodeFlpk]) {
  const p = fn(toAb(payload.valid));
  if (!p.hasBridges) throw new Error('expected hasBridges=true');
  const [gl, rl, pl, zl] = p.levels;

  const gb = gl.graphBridges[4];
  if (!gb || JSON.stringify(gb) !== JSON.stringify({ a: [0, 1], b: [2, 3], colors: [0, 1] })) {
    throw new Error('bad graphBridges: ' + JSON.stringify(gl.graphBridges));
  }
  if (gl.modeId !== 6 || gl.mode !== 'one_stroke') throw new Error('bad mode on graph lvl');
  if (JSON.stringify(gl.directedPairs) !== '[[0,1],[1,0]]') throw new Error('bad graph directedPairs');
  if (!gl.directedSet.has('0->1') || !gl.directedSet.has('1->0')) throw new Error('bad graph directedSet');
  if (gl.lengthHints[0] !== 3) throw new Error('bad graph lengthHints');
  if (JSON.stringify(gl.prismNodes[1]) !== '[0,4]') throw new Error('bad graph prismNodes');
  if (gl.mirrorAxis !== 3 || gl.layerCount !== 2) throw new Error('bad graph mirror/layers');

  if (rl.modeId !== 7 || rl.mode !== 'blind') throw new Error('bad mode on grid lvl');
  if (JSON.stringify(rl.directedPairs) !== '[[0,1],[2,3]]') throw new Error('bad grid directedPairs');
  if (!rl.directedSet.has('0->1') || rl.directedSet.has('1->0')) throw new Error('bad grid directedSet');
  if (rl.lengthHints[0] !== 4 || rl.lengthHints[1] !== 4) throw new Error('bad grid lengthHints');
  if (JSON.stringify(rl.prismNodes[1]) !== '[0,2]' || JSON.stringify(rl.prismNodes[5]) !== '[1,3]') {
    throw new Error('bad grid prismNodes');
  }
  if (rl.mirrorAxis !== 1 || rl.layerCount !== 2) throw new Error('bad grid mirror/layers');

  if (pl.mirrorAxis !== 0 || pl.layerCount !== 1 || pl.modeId !== 0 || pl.mode !== 'standard') {
    throw new Error('bad defaults on plain lvl');
  }
  if (pl.directedPairs.length !== 0 || pl.directedSet.size !== 0) throw new Error('non-empty default directed');
  if (zl.modeId !== 8 || zl.mode !== 'zen') throw new Error('bad zen mode');

  for (let i = 0; i < payload.bad.length; i++) {
    let threw = false;
    try { fn(toAb(payload.bad[i])); } catch { threw = true; }
    if (!threw) throw new Error('expected bad case ' + i + ' to throw');
  }
}
"""
    arg = json.dumps({"valid": raw_valid.hex(), "bad": [b.hex() for b in bad_cases]})
    res = subprocess.run(["node", "-e", script, arg], cwd=ROOT, text=True, capture_output=True)
    assert res.returncode == 0, res.stderr + res.stdout


def test_solver_cpsat_parity_if_installed() -> None:
    pytest.importorskip("ortools")
    import random

    from openflow.generators import generate_partition, generate_walls_for_solution, generate_warps
    from openflow.solvers import cpsat_available, solve_puzzle, solve_puzzle_cpsat

    assert cpsat_available() is True

    # 1. Standard 5x5 fill_all + forbid_self_touch
    res, _, _ = generate_partition(5, 5, 4, True, True, 3, None, random.Random(11), max_nodes=40000)
    assert res is not None
    sol_grid, eps = res
    s_dfs, _, _ = solve_puzzle(5, 5, eps, True, True, max_solutions=2)
    s_cp, _, _ = solve_puzzle_cpsat(5, 5, eps, True, True, max_solutions=2)
    assert len(s_cp) == len(s_dfs) >= 1
    assert {tuple(tuple(r) for r in g) for g in s_cp} == {tuple(tuple(r) for r in g) for g in s_dfs}

    # 2. With walls and warps
    walls = generate_walls_for_solution(5, 5, "random", 4, sol_grid, random.Random(3))
    s_dfs_w, _, _ = solve_puzzle(5, 5, eps, True, True, max_solutions=2, walls=walls)
    s_cp_w, _, _ = solve_puzzle_cpsat(5, 5, eps, True, True, max_solutions=2, walls=walls)
    assert len(s_cp_w) == len(s_dfs_w)

    warps = generate_warps(5, 5, "horizontal", None, random.Random(4))
    res_w, _, _ = generate_partition(5, 5, 4, True, True, 3, None, random.Random(21), max_nodes=40000, warps=set(warps))
    assert res_w is not None
    _, eps_w = res_w
    s_dfs_wp, _, _ = solve_puzzle(5, 5, eps_w, True, True, max_solutions=2, warps=warps)
    s_cp_wp, _, _ = solve_puzzle_cpsat(5, 5, eps_w, True, True, max_solutions=2, warps=warps)
    assert len(s_cp_wp) == len(s_dfs_wp) >= 1

    # 3. Partial fill (fill_all=False) + self-touch allowed + blocked corner
    blocked = {(0, 0)}
    eps_small = {0: ((0, 1), (2, 1)), 1: ((0, 2), (2, 2))}
    s_dfs_p, _, _ = solve_puzzle(3, 3, eps_small, False, False, max_solutions=2, blocked=blocked)
    s_cp_p, _, _ = solve_puzzle_cpsat(3, 3, eps_small, False, False, max_solutions=2, blocked=blocked)
    assert len(s_cp_p) == len(s_dfs_p) >= 1

    # 4. CLI accepts --solver cpsat
    import flow_generator as fg

    parser = fg.build_parser()
    merged = fg.apply_cli_overrides({"rows": 5, "cols": 5}, parser.parse_args(["--solver", "cpsat"]))
    assert merged["solver"] == "cpsat"


def test_rich_cli_ui_progress_and_audit_table(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("rich")
    from rich.console import Console

    from openflow.cli_ui import RichProgressReporter, render_audit_report, rich_available

    monkeypatch.delenv("OPENFLOW_PLAIN_CLI", raising=False)
    assert rich_available() is True

    con = Console(record=True, width=100)
    rep = RichProgressReporter(target=5, description="Gen 5x5", console=con)
    rep.update(
        accepted=3,
        rate=1.5,
        total_rolls=10,
        cache_hits=2,
        cache_streak=1,
        part_fail=1,
        rejected=4,
        orbit_dup=0,
    )
    rep.close()
    assert "Gen 5x5" in con.export_text()

    audit_res = {
        "total": 10,
        "by_size": {"5x5": 10},
        "by_colors": {4: 10},
        "unique_exact": 10,
        "dup_exact": 0,
        "unique_color": 10,
        "dup_color": 0,
        "unique_d4": 9,
        "dup_d4": 1,
        "fill_all_count": 10,
        "forbid_self_touch_count": 10,
        "wall_levels": 0,
        "warp_levels": 0,
        "link_levels": 0,
        "bridge_levels": 0,
        "sol_present": True,
        "unique_sol": 10,
        "multi_sol": 0,
        "avg_empty": 0.0,
        "avg_turns": 12.5,
        "avg_solver_nodes": 42.0,
        "avg_fun_score": 68.5,
    }
    con2 = Console(record=True, width=100)
    assert render_audit_report(audit_res, console=con2) is True
    out = con2.export_text()
    assert "OpenFlow Pack Audit" in out
    assert "68.50" in out

    monkeypatch.setenv("OPENFLOW_PLAIN_CLI", "1")
    assert rich_available() is False
    assert render_audit_report(audit_res, console=con2) is False


@pytest.mark.skipif(not HAS_NODE, reason="node not available")
def test_js_player_fuzz_validation_guards() -> None:
    script = r"""
const fs = require('fs');
const vm = require('vm');
const html = fs.readFileSync('flow_player.html', 'utf8');
const src = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/gi)].map(m => m[1]).pop();
const stub = () => ({ textContent:'', innerHTML:'', value:'', style:{}, dataset:{}, classList:{add(){},remove(){},toggle(){},contains(){return false;}}, addEventListener(){}, setAttribute(){}, appendChild(){}, querySelector(){return stub();}, querySelectorAll(){return [];}, getBoundingClientRect(){return {left:0,top:0,width:600,height:600};} });
const ctx = { console, Math, Date, JSON, Array, Object, Set, Map, Number, String, Boolean, Error, RangeError, TypeError, Uint8Array, DataView, ArrayBuffer, TextDecoder, TextEncoder, RegExp, parseInt, parseFloat, isNaN, isFinite, localStorage:{getItem(){return null;},setItem(){},removeItem(){}}, location:{search:'',href:'http://localhost/'}, document:{getElementById:stub,querySelector:stub,querySelectorAll:()=>[],addEventListener(){},createElement:stub,body:stub}, window:{addEventListener(){},devicePixelRatio:1,matchMedia:()=>({matches:false,addEventListener(){}})}, navigator:{}, URLSearchParams, fetch:async()=>({ok:false}), requestAnimationFrame(){}, setTimeout, clearTimeout, setInterval, clearInterval };
ctx.window.document = ctx.document; ctx.window.location = ctx.location;
vm.createContext(ctx);
vm.runInContext(src.replace(/\n\s*boot\(\);?\s*\n/, '\n'), ctx);

const expectThrow = (fn, re, label) => {
  try { fn(); } catch (e) {
    if (e instanceof RangeError || e instanceof TypeError) throw new Error(`${label}: unexpected ${e.name}: ${e.message}`);
    if (!re.test(e.message)) throw new Error(`${label}: wrong message: ${e.message}`);
    return;
  }
  throw new Error(`${label}: did not throw`);
};

// 1. FLPK v1 rejects 0x0 dims
const b0 = new Uint8Array(19);
b0.set([0x46, 0x4C, 0x50, 0x4B, 1, 3, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]);
expectThrow(() => ctx.decodeFlpk(b0.buffer), /Invalid level 1 dimensions/, 'v1_0x0');

// 2. FLPK v1 rejects endpoint byte 0xFF (color ID 127 == EMPTY_BYTE)
const b127 = new Uint8Array(23);
b127.set([0x46, 0x4C, 0x50, 0x4B, 1, 3, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 2, 1, 0xFF, 0x7F, 0x7F, 0xFF]);
expectThrow(() => ctx.decodeFlpk(b127.buffer), /Invalid level 1 color ID 127/, 'v1_color_127');

// 3. loadCustomLevelObj rejects negative, oversized, and length-mismatched inputs without throwing RangeError
if (ctx.loadCustomLevelObj({ r: -1, c: 5, p: [0, 0] }) !== false) throw new Error('custom negative accepted');
if (ctx.loadCustomLevelObj({ r: 1000, c: 1000, p: [0, 0] }) !== false) throw new Error('custom huge accepted');
if (ctx.loadCustomLevelObj({ r: 2, c: 2, p: [0, -1] }) !== false) throw new Error('custom short p accepted');

// 4. decodeJsonLevels rejects non-array JSON primitives/objects cleanly (no RangeError)
const td = new TextEncoder();
for (const bad of ['{}', '123', '[{"rows":0,"cols":0,"puzzle":[]}]', '[{"rows":2,"cols":2,"puzzle":"bad"}]']) {
  expectThrow(() => ctx.decodeJsonLevels(td.encode(bad).buffer, 'fuzz'), /No levels|Invalid JSON level/, `json_${bad}`);
}
"""
    res = subprocess.run(["node", "-e", script], cwd=ROOT, text=True, capture_output=True)
    assert res.returncode == 0, res.stderr + res.stdout


@pytest.mark.skipif(not HAS_NODE, reason="node not available")
def test_js_transparent_gunzip_and_file_protocol_guards() -> None:
    script = r"""
const fs = require('fs');
const vm = require('vm');
const zlib = require('zlib');
const html = fs.readFileSync('flow_player.html', 'utf8');
const src = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/gi)].map(m => m[1]).pop();
const stub = () => ({ textContent:'', innerHTML:'', value:'', style:{}, dataset:{}, classList:{add(){},remove(){},toggle(){},contains(){return false;}}, addEventListener(){}, setAttribute(){}, appendChild(){}, querySelector(){return stub();}, querySelectorAll(){return [];}, getBoundingClientRect(){return {left:0,top:0,width:600,height:600};} });

(async () => {
  // 1. decodePackBufferMain detects gzip solely by magic bytes (0x1F 0x8B), not .gz suffix
  let fetchCalls = 0;
  let swCalls = 0;
  const loadListeners = [];
  const ctx = {
    console, Math, Date, JSON, Array, Object, Set, Map, Number, String, Boolean, Error, RangeError, TypeError,
    Uint8Array, DataView, ArrayBuffer, TextDecoder, TextEncoder, RegExp, parseInt, parseFloat, isNaN, isFinite,
    DecompressionStream, Blob, Response, URL, URLSearchParams, AbortController,
    localStorage: { getItem(){ return null; }, setItem(){}, removeItem(){} },
    location: { protocol: 'file:', search: '', pathname: '/tmp/flow_player.html', href: 'file:///tmp/flow_player.html' },
    document: { getElementById: stub, querySelector: stub, querySelectorAll: () => [], addEventListener(){}, createElement: stub, body: stub },
    window: { addEventListener(ev, fn){ if (ev === 'load') loadListeners.push(fn); }, devicePixelRatio: 1, matchMedia: () => ({ matches: false, addEventListener(){} }) },
    navigator: { serviceWorker: { register(){ swCalls++; return Promise.resolve(); } } },
    fetch: async () => { fetchCalls++; throw new Error('unexpected fetch on file://'); },
    requestAnimationFrame(){}, setTimeout, clearTimeout, setInterval, clearInterval,
  };
  ctx.window.document = ctx.document;
  ctx.window.location = ctx.location;
  vm.createContext(ctx);
  vm.runInContext(src.replace(/\n\s*boot\(\);?\s*\n/, '\n'), ctx);

  for (const pf of ['packs/kids-4x4.flp.gz', 'packs/shapes-hex-r3.flp.gz']) {
    const gz = fs.readFileSync(pf);
    const raw = zlib.gunzipSync(gz);
    const gzAb = gz.buffer.slice(gz.byteOffset, gz.byteOffset + gz.byteLength);
    const rawAb = raw.buffer.slice(raw.byteOffset, raw.byteOffset + raw.byteLength);
    const decGz = await ctx.decodePackBufferMain(gzAb, pf);
    const decRawWithGzName = await ctx.decodePackBufferMain(rawAb, pf);
    if (decGz.levels.length !== decRawWithGzName.levels.length || decGz.title !== decRawWithGzName.title) {
      throw new Error(`Transparent gunzip mismatch on ${pf}`);
    }
  }

  // 2. file:// guards prevent service worker registration and network fetches
  for (const fn of loadListeners) fn();
  const man = await ctx.fetchManifest();
  if (!Array.isArray(man) || man.length !== 0) throw new Error('fetchManifest did not return [] on file://');
  await ctx.checkBuildVersion();
  await ctx.probeServer();
  let apiRejected = false;
  try {
    await ctx.apiFetch('/api/health');
  } catch (err) {
    apiRejected = /file:\/\//.test(String(err.message));
  }
  if (!apiRejected) throw new Error('apiFetch did not fail fast on file://');
  if (fetchCalls !== 0) throw new Error(`Expected 0 fetch calls on file://, got ${fetchCalls}`);
  if (swCalls !== 0) throw new Error(`Expected 0 serviceWorker.register calls on file://, got ${swCalls}`);
})().catch((err) => { console.error(err); process.exit(1); });
"""
    res = subprocess.run(["node", "-e", script], cwd=ROOT, text=True, capture_output=True)
    assert res.returncode == 0, res.stderr + res.stdout


def test_progressive_warps_difficulty_curve_and_variety() -> None:
    from openflow import cli_registry

    # 1. FlowFree 30-level warp ramp: 1 warp for 0..29, 2 for 30..59, 3 for 60..89, 4 for 90..119, 5 for 120..149
    counts = [geometry.progressive_warp_count(i, 5, 5, step_levels=30) for i in (0, 29, 30, 59, 60, 89, 90, 119, 120, 149)]
    assert counts == [1, 1, 2, 2, 3, 3, 4, 4, 5, 5]

    # 2. Direction & position variety on 1-warp and 2-warp draws
    rng = random.Random(2026)
    seen_dirs_1: set[str] = set()
    seen_pos_1: set[tuple[int, int]] = set()
    for _ in range(30):
        w = geometry.generate_warps(6, 6, "progressive", 1, rng)
        assert len(w) == 1
        u, v = w[0]
        is_h = {u % 6, v % 6} == {0, 5}
        seen_dirs_1.add("h" if is_h else "v")
        seen_pos_1.add((u, v))
    assert seen_dirs_1 == {"h", "v"}
    assert len(seen_pos_1) >= 6

    seen_mix_2: set[tuple[int, int]] = set()
    for _ in range(40):
        w2 = geometry.generate_warps(6, 6, "progressive", 2, rng)
        assert len(w2) == 2
        nh = sum(1 for u, v in w2 if {u % 6, v % 6} == {0, 5})
        seen_mix_2.add((nh, 2 - nh))
    assert (1, 1) in seen_mix_2
    assert len(seen_mix_2) >= 2

    # 3. End-to-end progressive generation + difficulty sort preserves warp-count tiers
    lvls = cli_registry.run_grid(
        {
            "rows": 5,
            "cols": 5,
            "warp_mode": "progressive",
            "warp_step": 2,
            "count": 6,
            "seed": 42,
            "workers": 1,
            "solver": "dfs",
            "use_cache": False,
        }
    )
    assert [len(lv["warps"]) for lv in lvls] == [1, 1, 2, 2, 3, 3]
    for lv in lvls:
        sol0 = lv["solutions"][0]
        assert any(sol0[p1[0]][p1[1]] == sol0[p2[0]][p2[1]] >= 0 for p1, p2 in lv["warps"])
    ordered = cli_registry.sort_levels_by_difficulty(lvls)
    assert [len(lv["warps"]) for lv in ordered] == [1, 1, 2, 2, 3, 3]
    assert cli_registry.PRESETS["warps-h-5x5"].params["warp_mode"] == "progressive"


@pytest.mark.skipif(not HAS_NODE, reason="node not available")
def test_js_player_crack_overlay_deferred_lock_undo_links_and_mobius() -> None:
    script = r"""
const fs = require('fs'), vm = require('vm'), zlib = require('zlib');
const html = fs.readFileSync('flow_player.html', 'utf8');
const src = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/gi)].map(m => m[1]).pop();

let fakeNow = 1000;
const elements = new Map();
function makeEl(id = '') {
  const listeners = {};
  const classes = new Set();
  const children = new Map();
  const el = {
    id,
    textContent: '',
    innerHTML: '',
    value: '',
    title: '',
    disabled: false,
    dataset: {},
    style: {},
    className: '',
    classList: {
      add(...cs) { cs.forEach((c) => classes.add(c)); },
      remove(...cs) { cs.forEach((c) => classes.delete(c)); },
      toggle(c, force) {
        const on = force === undefined ? !classes.has(c) : Boolean(force);
        if (on) classes.add(c); else classes.delete(c);
        return on;
      },
      contains(c) { return classes.has(c); },
    },
    addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
    click() { (listeners.click || []).forEach((fn) => fn({ preventDefault(){} })); },
    setAttribute() {},
    appendChild() {},
    setPointerCapture() {},
    querySelector(sel) {
      if (sel.startsWith('#')) {
        const cid = sel.slice(1);
        if (this.innerHTML.includes(`id="${cid}"`)) {
          return getEl(cid);
        }
      }
      return null;
    },
    querySelectorAll() { return []; },
    getBoundingClientRect() { return { left: 0, top: 0, width: 600, height: 600 }; },
    _listeners: listeners,
  };
  return el;
}
const getEl = (id) => {
  if (!elements.has(id)) elements.set(id, makeEl(id));
  return elements.get(id);
};

const ctx = {
  console, Math, Date, JSON, Array, Object, Set, Map, Number, String, Boolean, Error,
  Uint8Array, DataView, ArrayBuffer, TextDecoder, TextEncoder, RegExp, parseInt, parseFloat, isNaN, isFinite,
  performance: { now: () => fakeNow },
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  location: { protocol: 'http:', search: '', href: 'http://localhost/' },
  document: {
    getElementById: getEl,
    querySelector: () => makeEl(),
    querySelectorAll: () => [],
    addEventListener() {},
    createElement: () => makeEl(),
    createDocumentFragment: () => makeEl(),
    body: makeEl('body'),
  },
  window: { addEventListener() {}, devicePixelRatio: 1, matchMedia: () => ({ matches: false, addEventListener() {} }) },
  navigator: {},
  URLSearchParams,
  fetch: async () => ({ ok: false }),
  requestAnimationFrame() {},
  setTimeout: () => 1,
  clearTimeout() {},
  setInterval: () => 1,
  clearInterval() {},
};
ctx.window.document = ctx.document;
ctx.window.location = ctx.location;
vm.createContext(ctx);
vm.runInContext(src.replace(/\n\s*boot\(\);?\s*\n/, '\n'), ctx);

function loadPackGz(rel) {
  const raw = zlib.gunzipSync(fs.readFileSync(rel));
  const dec = ctx.decodeFlpk(raw.buffer.slice(raw.byteOffset, raw.byteOffset + raw.byteLength));
  ctx.setPack(dec, rel);
  return dec;
}

function cellEvent(lvl, cellIdx) {
  const pad = ctx.gridBoardPad(lvl);
  const cell = 100;
  const vbW = lvl.cols * cell + pad * 2;
  const vbH = lvl.rows * cell + pad * 2;
  const scale = Math.min(600 / vbW, 600 / vbH);
  const offX = (600 - vbW * scale) * 0.5;
  const offY = (600 - vbH * scale) * 0.5;
  const r = Math.floor(cellIdx / lvl.cols), c = cellIdx % lvl.cols;
  const vx = pad + c * cell + 50, vy = pad + r * cell + 50;
  return { clientX: offX + vx * scale, clientY: offY + vy * scale, pointerId: 1, button: 0 };
}

function dragCells(lvl, cells) {
  fakeNow += 500;
  ctx.onPointerDown(cellEvent(lvl, cells[0]));
  for (let i = 1; i < cells.length; i++) {
    ctx.onPointerMove(cellEvent(lvl, cells[i]));
  }
  ctx.onPointerUp();
}

// 1. Color-matched crack warning + seamless curved path joining
loadPackGz('packs/kids-4x4.flp.gz');
let lvl = ctx.currentLevel();
const colors4 = Object.keys(lvl.endpoints).map(Number);
const sp0 = ctx.reconstructSolutionPath(lvl, colors4[0]);
const crack0 = ctx.blockedCrackColors(ctx.colorHex(colors4[0]));
const crack1 = ctx.blockedCrackColors(ctx.colorHex(colors4[1]));
if (crack0.fissure === crack1.fissure) throw new Error('Crack fissure colors did not adapt to pipe hue');
vm.runInContext(`paths[${colors4[0]}] = ${JSON.stringify(sp0)}; blockedColor = ${colors4[0]}; renderBoard();`, ctx);
const gridDyn = getEl('layerDyn').innerHTML;
if (!gridDyn.includes('flow-blocked-pattern') || gridDyn.includes('stroke-dasharray') || !gridDyn.includes(crack0.fissure)) {
  throw new Error('Expected color-matched non-dashed crack overlay on 2D grid');
}
vm.runInContext('blockedColor = -1;', ctx);

loadPackGz('packs/celtic-knots.flp.gz');
const ringIdx = vm.runInContext(`pack.levels.findIndex((lv) => lv.graph && (lv.graph.shape.startsWith('ring-') || lv.graph.shape.startsWith('figure8-')))`, ctx);
if (ringIdx < 0) throw new Error('Expected curved ring/figure8 level in celtic-knots');
ctx.loadLevel(ringIdx);
lvl = ctx.currentLevel();
let arcColor = -1, arcPath = null;
for (const ck of Object.keys(lvl.endpoints)) {
  const cp = ctx.reconstructSolutionPath(lvl, Number(ck));
  if (cp && cp.length >= 4) { arcColor = Number(ck); arcPath = cp; break; }
}
vm.runInContext(`paths = { ${arcColor}: ${JSON.stringify(arcPath)} }; blockedColor = ${arcColor}; renderBoard();`, ctx);
const curvedDyn = getEl('layerDyn').innerHTML;
if (!curvedDyn.includes('flow-blocked-pattern')) throw new Error('Missing crack group on curved graph');
const mainPipeMatches = (curvedDyn.match(/stroke-linecap="round" stroke-linejoin="round"/g) || []).length;
const crackSubPaths = (curvedDyn.match(/opacity="0\.92"/g) || []).length;
if (crackSubPaths < 2) throw new Error('Expected multiple crack marks along multi-step curved path');
if (mainPipeMatches >= arcPath.length + crackSubPaths * 2) {
  throw new Error('Curved graph segments were not joined into continuous runs');
}
vm.runInContext('blockedColor = -1;', ctx);

// 2. Deferred flow locking: completed flow stays editable until the next flow starts
loadPackGz('packs/kids-4x4.flp.gz');
ctx.loadLevel(0);
lvl = ctx.currentLevel();
const cA = Number(Object.keys(lvl.endpoints)[0]);
const cB = Number(Object.keys(lvl.endpoints)[1]);
const pathA = ctx.reconstructSolutionPath(lvl, cA);
const pathB = ctx.reconstructSolutionPath(lvl, cB);
vm.runInContext('lockCompleted = true;', ctx);
dragCells(lvl, pathA);
if (!ctx.isColorComplete(lvl, cA)) throw new Error('cA should be complete');
if (ctx.isFlowLocked(lvl, cA)) throw new Error('Just-completed flow cA locked prematurely before next flow started');
dragCells(lvl, pathA.slice(1));
if (!ctx.isColorComplete(lvl, cA)) throw new Error('Editing just-completed flow cA failed');
dragCells(lvl, pathB.slice(0, 2));
if (!ctx.isFlowLocked(lvl, cA)) throw new Error('cA should lock once cB starts');
const beforeLockedTap = JSON.stringify(vm.runInContext('paths', ctx));
fakeNow += 500;
ctx.onPointerDown(cellEvent(lvl, pathA[0]));
if (JSON.stringify(vm.runInContext('paths', ctx)) !== beforeLockedTap) {
  throw new Error('Locked flow cA was modified after cB started');
}
fakeNow += 500;
if (!ctx.performUndo()) throw new Error('Free undo failed');
if (ctx.isFlowLocked(lvl, cA)) throw new Error('Undoing cB should restore cA as editable');
vm.runInContext('lockCompleted = false;', ctx);

// 3. Single free undo per level + 350ms cooldown + Reset->Undo exploit guard
ctx.loadLevel(0);
lvl = ctx.currentLevel();
dragCells(lvl, pathA);
dragCells(lvl, pathB.slice(0, 2));
if (vm.runInContext('moves', ctx) !== 2) throw new Error('Expected 2 moves');
fakeNow = 5000;
if (!ctx.performUndo()) throw new Error('First undo should succeed');
if (vm.runInContext('moves', ctx) !== 1 || !vm.runInContext('freeUndoUsed', ctx)) {
  throw new Error('First undo must refund move count and mark freeUndoUsed');
}
fakeNow = 5150;
if (ctx.performUndo() !== false) throw new Error('Cooldown failed to block double-tap undo');
if (!ctx.isColorComplete(lvl, cA)) throw new Error('Cooldown-blocked undo mutated paths');
dragCells(lvl, pathB.slice(0, 2));
if (vm.runInContext('moves', ctx) !== 2) throw new Error('Expected 2 moves after re-drawing cB');
fakeNow += 500;
if (!ctx.performUndo()) throw new Error('Second undo after cooldown should revert pipes');
if (vm.runInContext('moves', ctx) !== 2) throw new Error('Second undo must NOT refund moves');
if (vm.runInContext(`Boolean(paths[${cB}])`, ctx)) throw new Error('Second undo failed to revert cB pipe');
getEl('btnReset').click();
if (vm.runInContext('moves', ctx) !== 0 || vm.runInContext('freeUndoUsed', ctx) !== false) {
  throw new Error('Fresh reset should clear moves and allow 1 free undo on a fresh run');
}
fakeNow += 500;
if (!ctx.performUndo()) throw new Error('Undoing reset should succeed');
if (vm.runInContext('moves', ctx) !== 2 || vm.runInContext('freeUndoUsed', ctx) !== true) {
  throw new Error('Undoing reset must restore pre-reset moves and freeUndoUsed=true');
}

// 4. Link level finger-lift continuation (mid-flow and across linked endpoint junction)
loadPackGz('packs/links-chain-5x5.flp.gz');
ctx.loadLevel(0);
lvl = ctx.currentLevel();
const [lu, lv] = lvl.linkPairs[0];
const lc1 = lvl.sol[lu], lc2 = lvl.sol[lv];
let lPath1 = ctx.reconstructSolutionPath(lvl, lc1);
if (lPath1[lPath1.length - 1] !== lu) lPath1 = lPath1.slice().reverse();
let lPath2 = ctx.reconstructSolutionPath(lvl, lc2);
if (lPath2[0] !== lv) lPath2 = lPath2.slice().reverse();
const splitAt = Math.max(1, Math.floor(lPath1.length / 2));
dragCells(lvl, lPath1.slice(0, splitAt + 1));
if (vm.runInContext('strokes', ctx) !== 1 || vm.runInContext('moves', ctx) !== 1) {
  throw new Error('Initial partial link stroke should be 1 stroke, 1 move');
}
dragCells(lvl, lPath1.slice(splitAt));
if (vm.runInContext('strokes', ctx) !== 1 || vm.runInContext('moves', ctx) !== 1) {
  throw new Error('Continuing same color after finger lift incremented strokes/moves');
}
dragCells(lvl, lPath2);
if (vm.runInContext('strokes', ctx) !== 1 || vm.runInContext('moves', ctx) !== 2) {
  throw new Error('Continuing across link junction after finger lift should stay 1 stroke and 2 moves');
}

// 5. 3D Mobius strip rendering (uniform inradius-scaled ribbons, 0 NaN/stripe-washout, peek & active joints)
loadPackGz('packs/mobius3d-sample.flp.gz');
ctx.loadLevel(0);
lvl = ctx.currentLevel();
for (const ck of Object.keys(lvl.endpoints)) {
  const mp = ctx.reconstructSolutionPath(lvl, Number(ck));
  vm.runInContext(`paths[${Number(ck)}] = ${JSON.stringify(mp)};`, ctx);
}
for (const [yaw, pitch] of [[-0.65, 0.48], [0.5, -0.6], [1.7, 0.25]]) {
  const mc0 = Number(Object.keys(lvl.endpoints)[0]);
  vm.runInContext(`
    currentLevel().graph._rotMat = makeRotMat(${yaw}, ${pitch});
    currentLevel().graph._rotVer = (currentLevel().graph._rotVer || 0) + 1;
    blockedColor = ${mc0};
    isPeeking = false;
    renderBoard();
  `, ctx);
  const mobHtml = getEl('layerDyn').innerHTML;
  if (mobHtml.includes('flowBlockedStripePat') || mobHtml.includes('NaN')) {
    throw new Error('Broken 3D Mobius SVG output at yaw=' + yaw);
  }
  if (!mobHtml.includes('flow-blocked-pattern')) {
    throw new Error('Missing 3D crack pattern on blocked Mobius pipe');
  }
  vm.runInContext('blockedColor = -1; isPeeking = true; renderBoard();', ctx);
  const peekHtml = getEl('layerDyn').innerHTML;
  if (peekHtml.includes('NaN') || (peekHtml.match(/<polygon /g) || []).length < 80) {
    throw new Error('Expected tiles + ribbons + joint caps in Mobius peek mode');
  }
}

console.log('ALL_5_PLAYER_FIXES_OK');
"""
    res = subprocess.run(["node", "-e", script], cwd=ROOT, text=True, capture_output=True)
    assert res.returncode == 0, res.stderr + res.stdout
    assert "ALL_5_PLAYER_FIXES_OK" in res.stdout


def test_stage1_wall_aware_forbid_self_touch_courtyard_5x5_wrap() -> None:
    """#18: Wrapping (1,1)->(1,0)->(2,0)->(2,1) around horizontal wall (1,1)|(2,1) is valid."""
    rows, cols = 5, 5
    # Horizontal walls across row 1|2 and 2|3 isolate each path cleanly while color 0 wraps
    # (1,1) -> (1,0) -> (2,0) -> (2,1) around the wall separating (1,1) and (2,1).
    walls = [
        [[1, 1], [2, 1]],
        [[0, 1], [1, 1]],
        [[0, 2], [1, 2]],
        [[0, 3], [1, 3]],
        [[2, 1], [3, 1]],
    ]
    sol = [
        [1, 1, 1, 1, 1],
        [0, 0, 2, 2, 1],
        [0, 0, 3, 2, 1],
        [4, 4, 3, 2, 1],
        [4, 3, 3, 2, 1],
    ]
    endpoints = {
        0: ((1, 1), (2, 1)),
        1: ((0, 0), (4, 4)),
        2: ((1, 2), (4, 3)),
        3: ((2, 2), (4, 1)),
        4: ((3, 0), (4, 0)),
    }
    # Give color 4 length >= 3 so every path has >= 3 cells:
    sol[3][1] = 4
    endpoints[4] = ((3, 1), (4, 0))
    puzzle = geometry.endpoints_to_grid(rows, cols, endpoints)

    # 1. Playable-edge validator accepts with walls, rejects color 0 without wall (1,1)|(2,1).
    ok, reason = geometry.verify_solution_paths(
        sol, puzzle, rows, cols, fill_all=True, forbid_self_touch=True, walls=walls
    )
    assert ok, reason
    walls_without_wrap_barrier = [w for w in walls if w != [[1, 1], [2, 1]]]
    ok_no_wall, reason_no_wall = geometry.verify_solution_paths(
        sol,
        puzzle,
        rows,
        cols,
        fill_all=True,
        forbid_self_touch=True,
        walls=walls_without_wrap_barrier,
    )
    assert not ok_no_wall and reason_no_wall == "branch_or_cycle_color_0"

    # 2. Step-level touches_own_path_illegally respects wall (1,1)|(2,1).
    partial = [[-1] * cols for _ in range(rows)]
    partial[1][1] = 0
    partial[1][0] = 0
    partial[2][0] = 0
    assert not geometry.touches_own_path_illegally(
        partial, 0, 2, 1, (2, 0), rows, cols, goal=(2, 2), walls=walls
    )
    assert geometry.touches_own_path_illegally(
        partial, 0, 2, 1, (2, 0), rows, cols, goal=(2, 2), walls=walls_without_wrap_barrier
    )

    # 3. Pure-stdlib DFS solver and SAT solver both find the unique wall-wrapped solution.
    dfs_sols, _, dfs_capped = solvers.solve_puzzle(
        rows, cols, endpoints, fill_all=True, forbid_self_touch=True, max_solutions=2, walls=walls
    )
    assert not dfs_capped and dfs_sols == [sol]
    if solvers.sat_available():
        sat_sols, _, sat_capped = solvers.solve_puzzle_sat(
            rows, cols, endpoints, fill_all=True, forbid_self_touch=True, max_solutions=2, walls=walls
        )
        assert not sat_capped and sat_sols == [sol]

    # 4. Playable-edge turn metrics count exactly 2 turns for color 0 ((1,0) and (2,0)), not (1,1)/(2,1).
    lvl = {
        "rows": rows,
        "cols": cols,
        "puzzle": puzzle,
        "solutions": [sol],
        "endpoints": endpoints,
        "walls": walls,
    }
    metrics = geometry.compute_level_metrics(lvl)
    playable_turns = geometry.count_playable_grid_turns(sol, rows, cols, walls=walls)
    assert metrics["turn_count"] == playable_turns
    # Without the (1,1)|(2,1) wall, raw corner counting would falsely count (1,1) and (2,1) as turns too.
    assert geometry.count_playable_grid_turns(sol, rows, cols, walls=walls_without_wrap_barrier) == playable_turns + 2

    # 5. Graph/topology edge_walls self-touch parity (3-cell triangle wrap u0 -> u1 -> u2 around walled edge u0|u2).
    hex_b = graph_shapes.build_hex_board(1)
    walled_ei = -1
    wrap_seq: tuple[int, int, int] | None = None
    for ei, (u0, u2) in enumerate(hex_b.edges):
        for u1 in hex_b.adj[u0]:
            if u1 != u2 and u2 in hex_b.adj[u1]:
                walled_ei = ei
                wrap_seq = (u0, u1, u2)
                break
        if wrap_seq:
            break
    assert wrap_seq is not None and walled_ei >= 0
    g_sol = [-1] * hex_b.num_cells
    for cell in wrap_seq:
        g_sol[cell] = 0
    g_eps = {0: (wrap_seq[0], wrap_seq[-1])}
    assert not graph_shapes.verify_graph_solution(
        hex_b, g_sol, g_eps, fill_all=False, forbid_self_touch=True
    )[0]
    assert graph_shapes.verify_graph_solution(
        hex_b, g_sol, g_eps, fill_all=False, forbid_self_touch=True, edge_walls=[walled_ei]
    )[0]


@pytest.mark.skipif(not HAS_NODE, reason="node not available")
def test_stage1_js_cut_off_styling_timetrial_anim_and_wall_wrap() -> None:
    """#16 Cut:Off crack suppression, #17 Time Trial pop cleanup, and #18 JS wall-wrap self-touch."""
    script = r"""
const fs = require('fs'), vm = require('vm'), zlib = require('zlib');
const html = fs.readFileSync('flow_player.html', 'utf8');
const src = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/gi)].map(m => m[1]).pop();

let fakeNow = 1000;
let nextTimerId = 1;
const timers = new Map();
const elements = new Map();
function makeEl(id = '') {
  const listeners = {};
  const classes = new Set();
  return {
    id, textContent: '', innerHTML: '', value: '', title: '', disabled: false,
    dataset: {}, style: {}, className: '',
    classList: {
      add(...cs) { cs.forEach((c) => classes.add(c)); },
      remove(...cs) { cs.forEach((c) => classes.delete(c)); },
      toggle(c, force) { const on = force === undefined ? !classes.has(c) : Boolean(force); if (on) classes.add(c); else classes.delete(c); return on; },
      contains(c) { return classes.has(c); },
    },
    addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
    click() { (listeners.click || []).forEach((fn) => fn({ preventDefault(){} })); },
    setAttribute() {}, appendChild() {}, setPointerCapture() {},
    querySelector(sel) {
      if (sel.startsWith('#') && this.innerHTML.includes(`id="${sel.slice(1)}"`)) return getEl(sel.slice(1));
      return null;
    },
    querySelectorAll() { return []; },
    getBoundingClientRect() { return { left: 0, top: 0, width: 600, height: 600 }; },
  };
}
const getEl = (id) => { if (!elements.has(id)) elements.set(id, makeEl(id)); return elements.get(id); };

const ctx = {
  console, Math, Date, JSON, Array, Object, Set, Map, Number, String, Boolean, Error,
  Uint8Array, DataView, ArrayBuffer, TextDecoder, TextEncoder, RegExp, parseInt, parseFloat, isNaN, isFinite,
  performance: { now: () => fakeNow },
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  location: { protocol: 'http:', search: '', href: 'http://localhost/' },
  document: {
    getElementById: getEl, querySelector: () => makeEl(), querySelectorAll: () => [],
    addEventListener() {}, createElement: () => makeEl(), createDocumentFragment: () => makeEl(), body: makeEl('body'),
  },
  window: { addEventListener() {}, devicePixelRatio: 1, matchMedia: () => ({ matches: false, addEventListener() {} }) },
  navigator: {}, URLSearchParams, fetch: async () => ({ ok: false }),
  requestAnimationFrame() {},
  setTimeout(fn, ms) { const id = nextTimerId++; timers.set(id, { fn, due: fakeNow + (ms || 0) }); return id; },
  clearTimeout(id) { timers.delete(id); },
  setInterval: () => 999999,
  clearInterval() {},
};
ctx.window.document = ctx.document;
ctx.window.location = ctx.location;
vm.createContext(ctx);
vm.runInContext(src.replace(/\n\s*boot\(\);?\s*\n/, '\n'), ctx);

function loadPackGz(rel) {
  const raw = zlib.gunzipSync(fs.readFileSync(rel));
  const dec = ctx.decodeFlpk(raw.buffer.slice(raw.byteOffset, raw.byteOffset + raw.byteLength));
  ctx.setPack(dec, rel);
  return dec;
}
function cellEvent(lvl, cellIdx) {
  const pad = ctx.gridBoardPad(lvl);
  const vbW = lvl.cols * 100 + pad * 2, vbH = lvl.rows * 100 + pad * 2;
  const scale = Math.min(600 / vbW, 600 / vbH);
  const offX = (600 - vbW * scale) * 0.5, offY = (600 - vbH * scale) * 0.5;
  const r = Math.floor(cellIdx / lvl.cols), c = cellIdx % lvl.cols;
  return { clientX: offX + (pad + c * 100 + 50) * scale, clientY: offY + (pad + r * 100 + 50) * scale, pointerId: 1, button: 0 };
}
function dragCells(lvl, cells) {
  fakeNow += 500;
  ctx.onPointerDown(cellEvent(lvl, cells[0]));
  for (let i = 1; i < cells.length; i++) ctx.onPointerMove(cellEvent(lvl, cells[i]));
  ctx.onPointerUp();
}

// #16: Cut: Off blocks crossing without displaying flow-blocked-pattern cracks; toggling to Off clears active cracks
loadPackGz('packs/kids-4x4.flp.gz');
ctx.loadLevel(0);
let lvl = ctx.currentLevel();
const colors = Object.keys(lvl.endpoints).map(Number);
const p0 = ctx.reconstructSolutionPath(lvl, colors[0]);
const p1 = ctx.reconstructSolutionPath(lvl, colors[1]);
// Find an adjacent pair (u in p1, v in p0) so dragging colors[1] from u -> v collides with completed colors[0]
let crossFrom = -1, crossInto = -1;
for (const u of p1) {
  for (const v of p0) {
    if (ctx.isAdjacent(lvl, u, v) && !ctx.isWallBetween(lvl, u, v) && ctx.isEndpoint(lvl, v) < 0) {
      crossFrom = u; crossInto = v; break;
    }
  }
  if (crossFrom >= 0) break;
}
if (crossFrom < 0) {
  // Fallback: collide into non-foreign or partial segment
  crossFrom = p1[0];
  for (const v of p0) {
    if (ctx.isAdjacent(lvl, crossFrom, v)) { crossInto = v; break; }
  }
}
dragCells(lvl, p0);
const prefixIdx = p1.indexOf(crossFrom);
const partialP1 = p1.slice(0, prefixIdx + 1);
vm.runInContext(`flowCutMode = 'off';`, ctx);
dragCells(lvl, [...partialP1, crossInto]);
if (vm.runInContext('blockedColor', ctx) !== -1) {
  throw new Error('#16 regression: Cut: Off set blockedColor=' + vm.runInContext('blockedColor', ctx));
}
if (getEl('layerDyn').innerHTML.includes('flow-blocked-pattern')) {
  throw new Error('#16 regression: Cut: Off rendered flow-blocked-pattern cracks');
}
// Toggling Cut: Auto -> On -> Off mid-board clears any active crack flash immediately
vm.runInContext(`flowCutMode = 'on'; blockedColor = ${colors[0]}; renderBoard();`, ctx);
if (!getEl('layerDyn').innerHTML.includes('flow-blocked-pattern')) {
  throw new Error('Expected crack overlay setup before Cut: Off toggle');
}
getEl('btnCutMode').click(); // on -> off
if (vm.runInContext('flowCutMode', ctx) !== 'off' || vm.runInContext('blockedColor', ctx) !== -1) {
  throw new Error('#16 regression: toggling to Cut: Off did not clear blockedColor');
}
if (getEl('layerDyn').innerHTML.includes('flow-blocked-pattern')) {
  throw new Error('#16 regression: crack overlay remained after toggling to Cut: Off');
}

// #17: Time Trial stage transition clears popColors so flow-pop ring never leaks onto next stage
vm.runInContext(`
  timeTrialActive = true;
  timeTrialDuration = 90;
  timeTrialEndsAt = Date.now() + 90000;
  timeTrialScore = 0;
  timeTrialQueue = [0, 1];
  timeTrialQueuePos = 0;
`, ctx);
ctx.loadLevel(0);
lvl = ctx.currentLevel();
for (const ck of Object.keys(lvl.endpoints)) {
  dragCells(lvl, ctx.reconstructSolutionPath(lvl, Number(ck)));
}
if (vm.runInContext('timeTrialScore', ctx) !== 1) {
  throw new Error('Expected Time Trial solve to increment score');
}
if (Object.keys(vm.runInContext('popColors', ctx)).length === 0) {
  throw new Error('Expected popColors on stage 1 immediately at solve');
}
// Advance 185ms (< 380ms pop duration) to trigger advanceTimeTrialLevel()
fakeNow += 185;
for (const [id, t] of [...timers.entries()]) {
  if (t.due <= fakeNow) { timers.delete(id); t.fn(); }
}
if (vm.runInContext('levelIdx', ctx) !== 1) {
  throw new Error('Expected Time Trial to advance to levelIdx 1');
}
if (Object.keys(vm.runInContext('popColors', ctx)).length !== 0) {
  throw new Error('#17 regression: popColors leaked onto next Time Trial stage');
}
if (getEl('layerDyn').innerHTML.includes('flow-pop')) {
  throw new Error('#17 regression: flow-pop animation markup leaked onto next Time Trial stage');
}
ctx.stopTimeTrial(false, { restore: false });

// #18: Courtyard 5x5 wall-wrap (1,1)->(1,0)->(2,0)->(2,1) around wall (1,1)|(2,1) is valid in JS checkSolved
const jsonWallWrap = JSON.stringify([{
  rows: 5, cols: 5, num_colors: 5, fill_all: true, forbid_self_touch: true,
  walls: [[[1,1],[2,1]], [[0,1],[1,1]], [[0,2],[1,2]], [[0,3],[1,3]], [[2,1],[3,1]]],
  puzzle: [
    [ 1, -1, -1, -1, -1],
    [-1,  0,  2, -1, -1],
    [-1,  0,  3, -1, -1],
    [-1,  4, -1, -1, -1],
    [ 4,  3, -1,  2,  1],
  ],
  solutions: [[
    [1, 1, 1, 1, 1],
    [0, 0, 2, 2, 1],
    [0, 0, 3, 2, 1],
    [4, 4, 3, 2, 1],
    [4, 3, 3, 2, 1],
  ]],
}]);
ctx.setPack(ctx.decodeJsonLevels(new TextEncoder().encode(jsonWallWrap).buffer, 'wall-wrap'), 'wall-wrap');
ctx.loadLevel(0);
lvl = ctx.currentLevel();
vm.runInContext(`
  paths = {
    0: [6, 5, 10, 11],
    1: [0, 1, 2, 3, 4, 9, 14, 19, 24],
    2: [7, 8, 13, 18, 23],
    3: [12, 17, 22, 21],
    4: [16, 15, 20],
  };
`, ctx);
if (ctx.hasSelfTouch(lvl) || !ctx.checkSolved()) {
  throw new Error('#18 regression: JS rejected valid wall-wrapped path around (1,1)|(2,1)');
}
// Removing wall 6-11 ((1,1)|(2,1)) makes (1,1) and (2,1) adjacent -> illegal self-touch
lvl.walls.delete('6-11');
if (!ctx.hasSelfTouch(lvl) || ctx.checkSolved()) {
  throw new Error('#18 regression: JS failed to detect self-touch once wall (1,1)|(2,1) was removed');
}
console.log('STAGE1_JS_OK');
"""
    res = subprocess.run(["node", "-e", script], cwd=ROOT, text=True, capture_output=True)
    assert res.returncode == 0, res.stderr + res.stdout
    assert "STAGE1_JS_OK" in res.stdout


def test_stage2_perf_and_solver_regressions(tmp_path: Path) -> None:
    # 1. strict_unique auto-scoping (True below 15x15 non-torus; False on >=225 cells or torus unless explicit)
    assert flow_generator.resolve_grid_strict_unique(12, 12, "none", None) is True
    assert flow_generator.resolve_grid_strict_unique(12, 12, "progressive", None) is True
    assert flow_generator.resolve_grid_strict_unique(15, 15, "none", None) is False
    assert flow_generator.resolve_grid_strict_unique(16, 16, "progressive", None) is False
    assert flow_generator.resolve_grid_strict_unique(8, 8, "torus", None) is False
    assert flow_generator.resolve_grid_strict_unique(16, 16, "torus", True) is True
    assert flow_generator.resolve_grid_strict_unique(6, 6, "none", False) is False
    assert flow_generator._parse_generation_config({"rows": 15, "cols": 15})["strict_unique"] is False
    assert flow_generator._parse_generation_config({"rows": 8, "cols": 8, "warp_mode": "torus"})["strict_unique"] is False
    assert flow_generator._parse_generation_config({"rows": 12, "cols": 12})["strict_unique"] is True

    # 2. _init_valid_strips partial-warp & Klein guard (no broken torus staircases on < 2N or twisted warps)
    rng = random.Random(2027)
    partial_both_axes = {(0, 11), (12, 23), (1, 133), (2, 134)}
    assert generators._init_valid_strips(12, 12, 12, 3, None, rng, warps=partial_both_axes) is None
    klein_5 = set(geometry.generate_warps(5, 5, "klein", None, rng))
    assert len(klein_5) == 10
    assert generators._init_valid_strips(5, 5, 5, 3, None, rng, warps=klein_5) is None
    torus_6 = set(geometry.generate_warps(6, 6, "torus", None, rng))
    assert generators._init_valid_strips(6, 6, 6, 3, None, rng, warps=torus_6) is not None

    for roll_i in range(1, 10):
        w_res = generators._roll_partition_worker(
            roll_i, 9000 + roll_i, 12, 12, 12, True, True, 3, None,
            warp_mode="progressive", warp_count=2, compute_sig=False,
        )
        if w_res["ok"]:
            puz = geometry.endpoints_to_grid(12, 12, w_res["endpoints"])
            ok, msg = geometry.verify_solution_paths(
                w_res["sol"], puz, 12, 12, True, True, warps=w_res["warps"],
            )
            assert ok, f"Broken partial-warp witness on roll {roll_i}: {msg}"

    # 3. Constructive partition cleanups: links-loop, links-chain, bridges, and shape pruning
    loop_part, loop_links, _, _ = generators.generate_partition_links_loop(6, 6, 5, True, True, 3, None, random.Random(11))
    assert loop_part is not None and len(loop_links) == 5
    assert geometry.verify_solution_paths(
        loop_part[0], geometry.endpoints_to_grid(6, 6, loop_part[1]), 6, 6, True, True, links=loop_links,
    )[0]

    chain_part, chain_links, _, _ = generators.generate_partition_links_chain(6, 6, 5, True, True, 3, None, random.Random(12))
    assert chain_part is not None and len(chain_links) == 4
    assert geometry.verify_solution_paths(
        chain_part[0], geometry.endpoints_to_grid(6, 6, chain_part[1]), 6, 6, True, True, links=chain_links,
    )[0]

    b_eps, b_cells, b_sol = generators.generate_partition_bridges(8, 8, 7, 2, True, True, random.Random(13))
    assert b_eps is not None and b_sol is not None and len(b_cells) == 2
    assert geometry.verify_bridge_solution(b_sol[0], b_sol[1], b_eps, 8, 8, b_cells, True, True)[0]

    amoeba_mask = geometry.generate_amoeba_mask(7, 7, rng=random.Random(14))
    sh_part, sh_nodes, _ = generators.generate_partition_shape(7, 7, 6, amoeba_mask, True, True, random.Random(15))
    assert sh_part is not None and sh_nodes < 25000
    assert geometry.verify_solution_paths(
        sh_part[0], geometry.endpoints_to_grid(7, 7, sh_part[1]), 7, 7, True, True, blocked=amoeba_mask,
    )[0]
    # Narrow-neck mask with an unfillable 2-cell dead-end spur prunes immediately instead of spinning max_nodes
    spur_blocked = [u for u in range(25) if u not in {0, 1, 5, 6, 7, 8, 13, 18}]
    spur_part, spur_nodes, spur_capped = generators.generate_partition_shape(
        5, 5, 3, spur_blocked, True, True, random.Random(16), min_path_len=3,
    )
    assert spur_part is None and not spur_capped and spur_nodes < 50

    # 4. Progressive cross-band dedupe (without SQLite cache) & --stats-json per-warp_count telemetry
    stats_path = tmp_path / "prog_stats.json"
    prog_lvls = flow_generator.generate_levels(
        {
            "rows": 5,
            "cols": 5,
            "num_colors": "4-5",
            "fill_all": True,
            "forbid_self_touch": True,
            "uniqueness": "unique",
            "warp_mode": "progressive",
            "warp_step": 1,
            "num_levels": 2,
            "workers": 1,
            "seed": 77,
            "rotate_seed": False,
            "use_cache": False,
            "cache_file": None,
            "stats_json": str(stats_path),
        }
    )
    assert len(prog_lvls) == 2
    ckeys = [cache.canonical_corpus_dedupe_key(lvl) for lvl in prog_lvls]
    assert len(set(ckeys)) == 2
    telemetry = json.loads(stats_path.read_text(encoding="utf-8"))
    assert telemetry["accepted"] == 2
    assert set(telemetry["by_warp_count"]) == {"1", "2"}
    for b_wc in telemetry["by_warp_count"].values():
        for req_k in (
            "part_wall_s",
            "strict_wall_s",
            "loose_wall_s",
            "cegar_rounds",
            "rej_strict",
            "rej_loose",
            "solver_capped",
        ):
            assert req_k in b_wc

    # 5. SAT CEGAR round bounds & >=50-cell graph scramble cutoff (when python-sat is installed)
    if solvers.sat_available():
        from openflow import cli_registry

        # 6x6 loose board with a single perimeter color leaves interior 4x4 free to form disconnected cycles
        cyc_eps = {0: ((0, 0), (0, 1))}
        sat_st: dict[str, int] = {}
        _sols, _conf, hit = solvers.solve_puzzle_sat(
            6, 6, cyc_eps, fill_all=True, forbid_self_touch=False,
            max_solutions=2, max_cegar_rounds=1, stats_out=sat_st,
        )
        assert hit is True and sat_st["cegar_rounds"] == 1

        b_st: dict[str, int] = {}
        _bsols, _bconf, b_hit = solvers.solve_bridge_puzzle_sat(
            6, 6, cyc_eps, [14], fill_all=True, forbid_self_touch=False,
            max_solutions=2, max_cegar_rounds=1, stats_out=b_st,
        )
        assert b_hit is True and b_st["cegar_rounds"] == 1

        hex3 = graph_shapes.build_hex_board(3)
        _gsols, g_hit = graph_shapes.solve_graph_puzzle_sat(
            hex3, {0: (0, 1)}, fill_all=True, forbid_self_touch=False,
            max_solutions=2, max_cegar_rounds=1,
        )
        assert g_hit is True

        # 61-cell hex-r4 uses the >=50-cell MCMC scramble fast path
        hex4_lvls = cli_registry.run_graph(
            {"board": "hex-r4", "count": 1, "num_colors": "6-7", "seed": 31, "use_cache": False, "cache_file": None}
        )
        assert len(hex4_lvls) == 1 and len(hex4_lvls[0]["sol"]) == 61


def test_stage3_level_hash_invariance_and_roundtrip() -> None:
    base_lvl = {
        "level": 1,
        "rows": 6,
        "cols": 6,
        "num_colors": 3,
        "fill_all": True,
        "forbid_self_touch": True,
        "puzzle": [
            [0, -1, -1, -1, -1, 1],
            [-1, -2, -1, -1, -1, -1],
            [-1, -1,  2, -1, -1, -1],
            [-1, -1, -1,  2, -1, -1],
            [-1, -1, -1, -1, -1, -1],
            [0, -1, -1, -1, -1, 1],
        ],
        "solutions": [[
            [0,  0,  0,  1,  1, 1],
            [0, -2,  0,  1,  2, 1],
            [0,  0,  2,  2,  2, 1],
            [0,  0,  1,  2,  1, 1],
            [0,  1,  1,  1,  1, 1],
            [0,  1,  1,  1,  1, 1],
        ]],
        "blocked": [[1, 1]],
        "walls": [[[0, 2], [0, 3]]],
        "warps": [[[0, 0], [0, 5]]],
        "links": [[[0, 0], [5, 0]]],
        "bridges": [[3, 2]],
        "bridge_colors": {"3,2": [0, 1]},
        "mode": "one_stroke",
        "directed_edges": [[[2, 2], [2, 3]]],
        "length_hints": {0: 8, 1: 12},
        "prism_nodes": [[[4, 4], 2, 5]],
        "mirror_axis": 1,
        "layer_count": 2,
    }
    h_base = geometry.compute_level_hash(base_lvl)
    assert len(h_base) == 32 and h_base == h_base.lower()

    # Non-geometry / solution / provenance metadata must NOT affect level_hash
    alt_sol = [
        [0,  2,  2,  2,  1, 1],
        [0, -2,  2,  0,  0, 1],
        [0,  0,  2,  1,  0, 1],
        [0,  1,  1,  2,  0, 1],
        [0,  1,  2,  2,  0, 1],
        [0,  0,  0,  0,  0, 1],
    ]
    noisy = {
        **base_lvl,
        "level": 99,
        "roll": 12345,
        "attempt": 7,
        "name": "Renamed Board",
        "par_moves": 4,
        "target_time_s": 30,
        "metrics": {"total_turns": 18, "solver_nodes": 999, "fun_score": 74.5},
        "bridge_colors": {"3,2": [2, 0]},
        "solutions": [alt_sol],
    }
    assert geometry.compute_level_hash(noisy) == h_base

    # Color ID permutation (swapping color 0 <-> color 1 across puzzle, length_hints, and prism secondary ID)
    swapped_puz = [
        [1 if v == 0 else (0 if v == 1 else v) for v in row]
        for row in base_lvl["puzzle"]
    ]
    color_permuted = {
        **base_lvl,
        "puzzle": swapped_puz,
        "length_hints": {1: 8, 0: 12},
        "prism_nodes": [[[4, 4], 2, 9]],
    }
    assert geometry.compute_level_hash(color_permuted) == h_base

    # FLPK v2 binary encode/decode round-trip (with different pack title) preserves exact level_hash
    v2_raw = pack.encode_pack_v2([noisy], title="Different Pack Title", fill_all=True, forbid_self_touch=True)
    assert pack.pack_level_hashes(v2_raw) == [h_base]
    v2_dicts = pack._decode_pack_to_dicts(pack.decode_pack(v2_raw))
    assert geometry.compute_level_hash(v2_dicts[0]) == h_base

    # Mutating any rule or geometric feature MUST change level_hash
    mutations = [
        {**base_lvl, "fill_all": False},
        {**base_lvl, "forbid_self_touch": False},
        {**base_lvl, "blocked": [[1, 1], [4, 1]]},
        {**base_lvl, "walls": [[[0, 2], [0, 3]], [[1, 2], [1, 3]]]},
        {**base_lvl, "warps": [[[1, 0], [1, 5]]]},
        {**base_lvl, "links": []},
        {**base_lvl, "bridges": [[2, 4]]},
        {**base_lvl, "mode": "standard"},
        {**base_lvl, "directed_edges": [[[2, 3], [2, 2]]]},
        {**base_lvl, "length_hints": {0: 9, 1: 12}},
        {**base_lvl, "prism_nodes": [[[4, 3], 2, 5]]},
        {**base_lvl, "mirror_axis": 2},
        {**base_lvl, "layer_count": 3},
    ]
    seen_hashes = {h_base}
    for mut in mutations:
        mh = geometry.compute_level_hash(mut)
        assert mh not in seen_hashes, f"Unexpected hash collision for mutation: {mut}"
        seen_hashes.add(mh)


@pytest.mark.skipif(not HAS_NODE, reason="node not available")
def test_stage3_js_blake2b_parity_and_client_orphan_reconciliation() -> None:
    import hashlib

    vectors = {
        str(n): hashlib.blake2b(b"x" * n, digest_size=16).hexdigest()
        for n in (0, 1, 3, 63, 64, 127, 128, 129, 255, 256, 257, 1024)
    }
    utf8_vec = hashlib.blake2b("OpenFlow ★ 5×5 → ∞".encode(), digest_size=16).hexdigest()

    sample_packs = [
        pf.name
        for pf in sorted((ROOT / "packs").glob("*.flp.gz"))
        if any(
            pf.name.startswith(prefix)
            for prefix in (
                "kids-4x4",
                "courtyard-5x5",
                "warps-h-5x5",
                "links-chain-5x5",
                "bridges-6x6",
                "shapes-hex-r3",
                "celtic-knots",
                "cube3d",
                "directed",
                "numbered",
                "prism",
                "mirror",
                "partial",
                "one-stroke",
                "voxel",
            )
        )
    ]
    assert len(sample_packs) >= 8
    expected_pack_hashes = {
        fname: pack.pack_level_hashes(gzip.decompress((ROOT / "packs" / fname).read_bytes()))
        for fname in sample_packs
    }

    script = f"""
const fs = require('fs'), vm = require('vm'), zlib = require('zlib'), path = require('path');
const html = fs.readFileSync('flow_player.html', 'utf8');
const src = [...html.matchAll(/<script(?:\\s[^>]*)?>([\\s\\S]*?)<\\/script>/gi)].map(m => m[1]).pop();
const store = new Map();
const els = new Map();
function makeEl(id = '') {{
  const cl = new Set();
  const children = [];
  return {{
    id, textContent: '', innerHTML: '', value: '', title: '', href: '',
    childNodes: children, children,
    dataset: {{}}, style: {{ setProperty() {{}} }},
    classList: {{
      add(...xs) {{ xs.forEach(x => cl.add(x)); }},
      remove(...xs) {{ xs.forEach(x => cl.delete(x)); }},
      toggle(x, f) {{ const on = f === undefined ? !cl.has(x) : Boolean(f); if (on) cl.add(x); else cl.delete(x); return on; }},
      contains(x) {{ return cl.has(x); }},
    }},
    addEventListener() {{}}, setAttribute() {{}}, removeAttribute() {{}},
    appendChild(c) {{ children.push(c); return c; }}, remove() {{}}, click() {{}},
    querySelector: (sel) => (sel && sel.startsWith('#')) ? getEl(sel.slice(1)) : makeEl(), querySelectorAll: () => [],
    getBoundingClientRect() {{ return {{ left: 0, top: 0, width: 600, height: 600 }}; }},
  }};
}}
function getEl(id) {{ if (!els.has(id)) els.set(id, makeEl(id)); return els.get(id); }}
let fakeNow = 1767360000000;
const FakeDate = Object.assign(function(...a) {{ return new Date(...a); }}, {{
  now: () => fakeNow,
  parse: (s) => Date.parse(s),
}});
const ctx = {{
  console, Math, Date: FakeDate, JSON, Array, Object, Set, Map, Number, String, Boolean, Error,
  Uint8Array, DataView, ArrayBuffer, TextDecoder, TextEncoder, RegExp, parseInt, parseFloat, isNaN, isFinite,
  performance: {{ now: () => fakeNow }},
  localStorage: {{
    getItem: (k) => store.has(k) ? store.get(k) : null,
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
    key: (i) => Array.from(store.keys())[i] ?? null,
    get length() {{ return store.size; }},
  }},
  sessionStorage: {{ getItem: () => null, setItem() {{}} }},
  location: {{ search: '', href: 'http://localhost/', protocol: 'http:', pathname: '/' }},
  document: {{
    getElementById: getEl, querySelector: () => makeEl(), querySelectorAll: () => [],
    addEventListener() {{}}, createElement: () => makeEl(), createTextNode: () => makeEl(), createDocumentFragment: () => makeEl(), body: makeEl('body'),
  }},
  window: {{ addEventListener() {{}}, devicePixelRatio: 1, matchMedia: () => ({{ matches: false, addEventListener() {{}} }}) }},
  navigator: {{}}, URLSearchParams, fetch: async () => ({{ ok: false }}),
  requestAnimationFrame() {{}}, setTimeout: () => 1, clearTimeout() {{}}, setInterval: () => 1, clearInterval() {{}},
}};
ctx.window.document = ctx.document;
ctx.window.location = ctx.location;
vm.createContext(ctx);
vm.runInContext(src.replace(/\\n\\s*boot\\(\\);?\\s*\\n/, '\\n'), ctx);

// 1. Verify blake2b128Hex byte-for-byte parity against Python hashlib.blake2b
const vectors = {json.dumps(vectors)};
for (const [lenStr, expected] of Object.entries(vectors)) {{
  const got = ctx.blake2b128Hex('x'.repeat(Number(lenStr)));
  if (got !== expected) throw new Error(`blake2b128Hex mismatch len=${{lenStr}}: ${{got}} !== ${{expected}}`);
}}
if (ctx.blake2b128Hex('OpenFlow ★ 5×5 → ∞') !== {json.dumps(utf8_vec)}) {{
  throw new Error('blake2b128Hex UTF-8 mismatch');
}}

// 2. Verify Python vs JS pack level_hash parity across multi-mode packs
const expectedPacks = {json.dumps(expected_pack_hashes)};
for (const [fname, pyHashes] of Object.entries(expectedPacks)) {{
  const raw = zlib.gunzipSync(fs.readFileSync(path.join('packs', fname)));
  const dec = ctx.decodeFlpk(raw.buffer.slice(raw.byteOffset, raw.byteOffset + raw.byteLength));
  if (dec.levels.length !== pyHashes.length) throw new Error('Length mismatch: ' + fname);
  for (let i = 0; i < pyHashes.length; i++) {{
    if (dec.levels[i].levelHash !== pyHashes[i]) {{
      throw new Error(`Level hash mismatch ${{fname}}[${{i}}]: ${{dec.levels[i].levelHash}} !== ${{pyHashes[i]}}`);
    }}
  }}
}}

// 3. Verify client Option A reconciliation: keep, re-point + conflict rule, orphan archive + Golden Pack preservation, & legacy null-hash backfill
const rawKids = zlib.gunzipSync(fs.readFileSync('packs/kids-4x4.flp.gz'));
const fullKids = ctx.decodeFlpk(rawKids.buffer.slice(rawKids.byteOffset, rawKids.byteOffset + rawKids.byteLength));
const L0 = fullKids.levels[0], L1 = fullKids.levels[1], L2 = fullKids.levels[2], L3 = fullKids.levels[3];
const packV1 = {{ ...fullKids, title: 'Mini Pack', levels: [L0, L1, L2] }};
vm.runInContext(`manifestPacks = [{{ id: 'mini-pack', title: 'Mini Pack', file: 'mini-pack.flp.gz', levels: 3 }}];`, ctx);

// Seed a perfected 3-level pack save (unlocking Golden Pack: pack_perfected_1)
store.set('flow_player_progress_v1::id:mini-pack', JSON.stringify({{
  0: {{ solved: true, hash: L0.levelHash, moves: 4, strokes: 4, perfect: true, solvedAt: 1000 }},
  1: {{ solved: true, hash: L1.levelHash, moves: 5, strokes: 6, perfect: true, solvedAt: 2000 }},
  2: {{ solved: true, hash: L2.levelHash, moves: 4, strokes: 4, perfect: true, solvedAt: 3000 }},
}}));
ctx.setPack(packV1, 'mini-pack');
let achRes = ctx.checkAchievements({{ toast: false }});
if (achRes.stats.totalSolved !== 3 || achRes.stats.packsCleared !== 1 || achRes.stats.packsPerfected !== 1) {{
  throw new Error('Expected perfected mini-pack stats before regeneration: ' + JSON.stringify(achRes.stats));
}}
if (!achRes.unlocked.pack_perfected_1) {{
  throw new Error('Expected pack_perfected_1 (Golden Pack) unlocked before regeneration');
}}

// Simulate pack regeneration:
// - idx 0 stays L0
// - L1 moves from idx 1 -> idx 2, AND inject a conflicting duplicate L1 record at idx 2 with better moves (4 < 5) to verify keep-best conflict resolution
// - L2 is removed (orphaned -> openflow:archived_solves) and replaced by fresh unsolved L3 at idx 1
store.set('flow_player_progress_v1::id:mini-pack', JSON.stringify({{
  0: {{ solved: true, hash: L0.levelHash, moves: 4, strokes: 4, perfect: true, solvedAt: 1000 }},
  1: {{ solved: true, hash: L1.levelHash, moves: 5, strokes: 6, perfect: false, solvedAt: 2000 }},
  2: {{ solved: true, hash: L2.levelHash, moves: 4, strokes: 4, perfect: true, solvedAt: 3000 }},
  99: {{ solved: true, hash: L1.levelHash, moves: 4, strokes: 5, perfect: true, solvedAt: 2500 }},
}}));
const packV2 = {{ ...fullKids, title: 'Mini Pack', levels: [L0, L3, L1] }};
ctx.setPack(packV2, 'mini-pack');
const progV2 = vm.runInContext('progress', ctx);
if (!progV2[0]?.solved || progV2[0].hash !== L0.levelHash) throw new Error('Expected L0 kept at idx 0');
if (progV2[1]?.solved) throw new Error('Expected replaced board L3 at idx 1 to display unsolved');
if (!progV2[2]?.solved || progV2[2].hash !== L1.levelHash || progV2[2].moves !== 4 || progV2[2].strokes !== 5 || !progV2[2].perfect || progV2[2].solvedAt !== 2000) {{
  throw new Error('Expected L1 re-pointed to idx 2 with keep-best conflict merge: ' + JSON.stringify(progV2[2]));
}}
const archived = JSON.parse(store.get('openflow:archived_solves') || '{{}}');
if (!archived['mini-pack'] || !archived['mini-pack'][L2.levelHash]?.perfect) {{
  throw new Error('Expected orphaned L2 archived in openflow:archived_solves');
}}
achRes = ctx.checkAchievements({{ toast: false }});
if (achRes.stats.totalSolved !== 3 || achRes.stats.perfectCount !== 3) {{
  throw new Error('Expected totalSolved=3 and perfectCount=3 preserved via archived_solves: ' + JSON.stringify(achRes.stats));
}}
if (achRes.stats.packsCleared !== 0 || achRes.stats.packsPerfected !== 0) {{
  throw new Error('Expected current packsCleared/packsPerfected to require all current pack hashes solved: ' + JSON.stringify(achRes.stats));
}}
if (!achRes.unlocked.pack_perfected_1) {{
  throw new Error('Expected already-unlocked Golden Pack (pack_perfected_1) never to be revoked');
}}

// 4. Tie-breaker check (same moves -> timeMs / strokes -> earliest solvedAt) & legacy null-hash backfill vs unverifiable archive
const mergedTie = ctx.mergeSolveRecords(
  {{ solved: true, hash: L0.levelHash, moves: 5, strokes: 7, solvedAt: 5000 }},
  {{ solved: true, hash: L0.levelHash, moves: 5, strokes: 5, solvedAt: 8000 }},
);
if (mergedTie.strokes !== 5 || mergedTie.solvedAt !== 5000) {{
  throw new Error('Expected strokes tie-break + earliest solvedAt: ' + JSON.stringify(mergedTie));
}}
store.set('flow_player_progress_v1::id:legacy-pack', JSON.stringify({{
  0: {{ solved: true, moves: 6, strokes: 6, perfect: false }},
  1: {{ solved: true, moves: 1, strokes: 1, perfect: true }}, // impossible 1-move solve on non-linked multi-color L1
}}));
ctx.setPack({{ ...fullKids, title: 'Legacy Pack', levels: [L0, L1] }}, 'legacy-pack');
const legProg = vm.runInContext('progress', ctx);
if (!legProg[0]?.solved || legProg[0].hash !== L0.levelHash) {{
  throw new Error('Expected verifiable legacy null-hash entry at idx 0 to backfill hash');
}}
if (legProg[1]?.solved) {{
  throw new Error('Expected unverifiable legacy null-hash entry at idx 1 not to mark L1 solved');
}}
const archAfterLeg = JSON.parse(store.get('openflow:archived_solves') || '{{}}');
if (!archAfterLeg['legacy-pack']?.['legacy:legacy-pack:1']) {{
  throw new Error('Expected unverifiable legacy entry preserved in archived_solves');
}}
console.log('STAGE3_JS_OK');
"""
    res = subprocess.run(["node", "-e", script], cwd=ROOT, text=True, capture_output=True)
    assert res.returncode == 0, res.stderr + res.stdout
    assert "STAGE3_JS_OK" in res.stdout
