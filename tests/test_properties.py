"""Hypothesis property-based tests for invariants and fuzz robustness."""

from __future__ import annotations

import string

import pytest

from openflow import cache, geometry, graph_shapes, pack
from openflow_server import achievements, db

pytest.importorskip("hypothesis", reason="hypothesis optional dev dependency not installed")
from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

_COLOR = st.integers(min_value=-1, max_value=5)


def _grid_strategy(min_dim: int = 2, max_dim: int = 6):
    return st.integers(min_value=min_dim, max_value=max_dim).flatmap(
        lambda rows: st.integers(min_value=min_dim, max_value=max_dim).flatmap(
            lambda cols: st.tuples(
                st.just(rows),
                st.just(cols),
                st.lists(
                    st.lists(_COLOR, min_size=cols, max_size=cols),
                    min_size=rows,
                    max_size=rows,
                ),
            )
        )
    )


@settings(max_examples=80, deadline=None)
@given(data=_grid_strategy(), t=st.integers(min_value=0, max_value=7), perm_seed=st.permutations(range(6)))
def test_canonical_board_key_d4_and_color_invariant(
    data: tuple[int, int, list[list[int]]], t: int, perm_seed: list[int]
) -> None:
    rows, cols, grid = data
    if rows != cols and t not in (0, 2, 4, 5):
        t = (0, 2, 4, 5)[t % 4]
    transformed = [[-1] * cols for _ in range(rows)]
    for r in range(rows):
        for c in range(cols):
            sr, sc = geometry._transform_coord(r, c, rows, cols, t)
            v = grid[sr][sc]
            transformed[r][c] = perm_seed[v] if v >= 0 else -1
    assert geometry.canonical_board_key(transformed, rows, cols) == geometry.canonical_board_key(grid, rows, cols)


@settings(max_examples=60, deadline=None)
@given(
    values=st.lists(st.integers(min_value=-1, max_value=4), min_size=19, max_size=19),
    reflect=st.booleans(),
    rot=st.integers(min_value=0, max_value=5),
    perm=st.permutations(range(5)),
)
def test_canon_hex_d6_invariant(values: list[int], reflect: bool, rot: int, perm: list[int]) -> None:
    radius = 2
    coords = graph_shapes.hex_axial_coords(radius)
    idx_map = {qr: i for i, qr in enumerate(coords)}
    transformed: list[int] = []
    for q, r in coords:
        x, y, z = q, -q - r, r
        if reflect:
            x, y = y, x
        for _ in range(rot):
            x, y, z = -z, -x, -y
        v = values[idx_map[(x, z)]]
        transformed.append(perm[v] if v >= 0 else v)
    assert graph_shapes.canon_hex_d6(transformed, radius) == graph_shapes.canon_hex_d6(values, radius)


@settings(max_examples=80, deadline=None)
@given(
    rows=st.integers(min_value=2, max_value=6),
    cols=st.integers(min_value=2, max_value=6),
    data=st.data(),
)
def test_normalizers_idempotent_and_json_roundtrip(rows: int, cols: int, data: st.DataObject) -> None:
    n = rows * cols
    edges = data.draw(
        st.lists(
            st.tuples(st.integers(0, n - 1), st.integers(0, n - 1)),
            max_size=10,
        )
    )
    w1 = geometry.normalize_walls(edges, rows, cols)
    assert w1 == geometry.normalize_walls(w1, rows, cols)
    assert w1 == geometry.normalize_walls(geometry.walls_to_json(w1, cols), rows, cols)

    wp1 = geometry.normalize_warps(edges, rows, cols)
    assert wp1 == geometry.normalize_warps(wp1, rows, cols)

    lk1 = geometry.normalize_links(edges, rows, cols)
    assert lk1 == geometry.normalize_links(lk1, rows, cols)

    raw_blk = data.draw(st.lists(st.integers(0, n - 1), max_size=n - 1))
    b1 = geometry.normalize_blocked(raw_blk, rows, cols)
    assert b1 == geometry.normalize_blocked(geometry.blocked_to_json(b1, rows, cols), rows, cols)


@settings(max_examples=60, deadline=None)
@given(
    data=_grid_strategy(2, 5),
    title=st.text(alphabet=string.ascii_letters + string.digits + " -_", max_size=24),
    fill_all=st.booleans(),
    no_touch=st.booleans(),
    lvl_fill=st.booleans(),
    lvl_no_touch=st.booleans(),
    extra_tag=st.integers(min_value=0xA0, max_value=0xFE),
    extra_payload=st.binary(max_size=16),
)
def test_flpk_v1_v2_roundtrip_properties(
    data: tuple[int, int, list[list[int]]],
    title: str,
    fill_all: bool,
    no_touch: bool,
    lvl_fill: bool,
    lvl_no_touch: bool,
    extra_tag: int,
    extra_payload: bytes,
) -> None:
    rows, cols, sol = data
    lvl_v1 = {
        "rows": rows,
        "cols": cols,
        "puzzle": [[-1] * cols for _ in range(rows)],
        "solutions": [sol],
    }
    raw1 = pack.encode_pack([lvl_v1], title, fill_all, no_touch)
    dec1 = pack.decode_pack(raw1)
    assert dec1["version"] == 1
    assert dec1["title"] == title
    assert dec1["fill_all"] is fill_all
    assert dec1["forbid_self_touch"] is no_touch
    dicts1 = pack._decode_pack_to_dicts(dec1)
    assert dicts1[0]["solutions"][0] == sol

    lvl_v2 = {
        "rows": rows,
        "cols": cols,
        "fill_all": lvl_fill,
        "forbid_self_touch": lvl_no_touch,
        "puzzle": [[-1] * cols for _ in range(rows)],
        "solutions": [sol],
        "extra_tlvs": [(extra_tag, extra_payload)],
    }
    raw2 = pack.encode_pack_v2([lvl_v2], title, fill_all, no_touch)
    dec2 = pack.decode_pack(raw2)
    assert dec2["version"] == 2
    assert dec2["levels"][0]["fill_all"] is lvl_fill
    assert dec2["levels"][0]["forbid_self_touch"] is lvl_no_touch
    assert dec2["levels"][0]["unknown_tlvs"] == [(extra_tag, extra_payload)]
    dicts2 = pack._decode_pack_to_dicts(dec2)
    assert dicts2[0]["solutions"][0] == sol


@settings(max_examples=120, deadline=None)
@given(blob=st.binary(max_size=128))
def test_decode_pack_fuzz_raises_only_value_error(blob: bytes) -> None:
    try:
        pack.decode_pack(blob)
    except ValueError:
        pass


@settings(max_examples=100, deadline=None)
@given(
    status=st.sampled_from(["accepted", "unsolvable", "rejected_not_unique", "rejected_not_multi", ""]),
    sols_found=st.integers(0, 5),
    capped=st.booleans(),
    prev_nodes=st.integers(0, 100000),
    cur_nodes=st.integers(0, 100000),
    emitted=st.booleans(),
    uniqueness=st.sampled_from(["any", "unique", "multi"]),
    ignore_accepted=st.booleans(),
)
def test_should_skip_cached_algebraic_invariants(
    status: str,
    sols_found: int,
    capped: bool,
    prev_nodes: int,
    cur_nodes: int,
    emitted: bool,
    uniqueness: str,
    ignore_accepted: bool,
) -> None:
    entry = {
        "status": status,
        "solutions_found": sols_found,
        "capped": capped,
        "max_solver_nodes": prev_nodes,
        "emitted": emitted,
    }
    skip, reason = cache.should_skip_cached(entry, uniqueness, cur_nodes, ignore_accepted=ignore_accepted)
    assert isinstance(skip, bool) and reason
    if ignore_accepted and (emitted or status == "accepted"):
        assert skip is False
    elif emitted:
        assert skip is True
    elif capped and cur_nodes > prev_nodes:
        assert skip is False
    elif status == "unsolvable":
        assert skip is True


@settings(max_examples=80, deadline=None)
@given(
    a=st.fixed_dictionaries({
        "total_solved": st.integers(0, 600),
        "packs_touched": st.integers(0, 25),
        "perfect_count": st.integers(0, 25),
        "best_streak": st.integers(0, 40),
        "weekly_count": st.integers(0, 10),
        "best_trial_score": st.integers(0, 20),
    }),
    deltas=st.fixed_dictionaries({
        "total_solved": st.integers(0, 50),
        "packs_touched": st.integers(0, 5),
        "perfect_count": st.integers(0, 5),
        "best_streak": st.integers(0, 10),
        "weekly_count": st.integers(0, 3),
        "best_trial_score": st.integers(0, 5),
    }),
)
def test_achievements_monotonic(a: dict[str, int], deltas: dict[str, int]) -> None:
    b = {k: a[k] + deltas[k] for k in a}
    sa = set(achievements.evaluate_achievements(**a))
    sb = set(achievements.evaluate_achievements(**b))
    assert sa <= sb


@settings(max_examples=12, deadline=None)
@given(
    pw=st.text(min_size=1, max_size=40),
    other=st.text(min_size=1, max_size=40),
)
def test_password_scrypt_roundtrip_property(pw: str, other: str) -> None:
    h = db.hash_password(pw)
    assert db.verify_password(pw, h) is True
    if pw != other:
        assert db.verify_password(other, h) is False
