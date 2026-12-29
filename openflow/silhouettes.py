"""Party & Animal silhouette mask presets and ASCII / basic SVG mask parser.

Pure stdlib runtime. Masks are returned as sorted flat indices of void/blocked
cells (matching `openflow.geometry.generate_shape_mask`), after iterative
degree-<2 dead-end spur pruning and single-component active-cell validation.
"""

from __future__ import annotations

import gzip
import math
import random
import re
import xml.etree.ElementTree as ET
from collections import deque
from pathlib import Path
from typing import Any

from openflow.cache import (
    CacheSession,
    canonical_corpus_dedupe_key,
    canonical_grid_puzzle_sig,
    grid_board_key,
)
from openflow.geometry import (
    Coord,
    blocked_to_json,
    build_grid_neighbors,
    canonical_endpoint_signature,
    endpoints_to_grid,
    verify_solution_paths,
)
from openflow.pack import compute_fun_score, encode_pack_v2
from openflow.solvers import sat_available, solve_puzzle, solve_puzzle_sat

SILHOUETTE_PRESETS: tuple[str, ...] = (
    "cat",
    "owl",
    "butterfly",
    "crown",
    "heart",
    "goblet",
    "star_grid",
)

# Canonical 8x8 silhouette SVG templates (exact unit-square contours in viewBox 0..8).
# Each silhouette is symmetric, visually distinct, spur-free (every active cell has
# 4-neighbor degree >= 2), and 4-connected across standard grid sizes (>= 6x6).
_PRESET_SVGS: dict[str, str] = {
    "cat": (
        '<svg viewBox="0 0 8 8">'
        '<path d="M0 0 H2 V1 H3 V2 H5 V1 H6 V0 H8 V5 H7 V6 H6 V8 H2 V6 H1 V5 H0 Z"/>'
        "</svg>"
    ),
    "owl": (
        '<svg viewBox="0 0 8 8">'
        '<path d="M0 0 H2 V1 H6 V0 H8 V2 H7 V3 H8 V5 H7 V6 H6 V7 H5 V8 H3 V7 H2 V6 H1 V5 H0 V3 H1 V2 H0 Z"/>'
        "</svg>"
    ),
    "butterfly": (
        '<svg viewBox="0 0 8 8">'
        '<path d="M0 0 H3 V1 H5 V0 H8 V3 H7 V4 H6 V5 H8 V7 H7 V8 H5 V7 H3 V8 H1 V7 H0 V5 H2 V4 H1 V3 H0 Z"/>'
        "</svg>"
    ),
    "crown": (
        '<svg viewBox="0 0 8 8">'
        '<path d="M3 0 H5 V3 H6 V1 H8 V6 H7 V8 H1 V6 H0 V1 H2 V3 H3 Z"/>'
        "</svg>"
    ),
    "heart": (
        '<svg viewBox="0 0 8 8">'
        '<path d="M1 0 H3 V1 H4 V2 H4 V1 H5 V0 H7 V1 H8 V5 H7 V6 H6 V7 H5 V8 H3 V7 H2 V6 H1 V5 H0 V1 H1 Z"/>'
        "</svg>"
    ),
    "goblet": (
        '<svg viewBox="0 0 8 8">'
        '<path d="M0 0 H8 V2 H7 V3 H6 V4 H5 V6 H7 V8 H1 V6 H3 V4 H2 V3 H1 V2 H0 Z"/>'
        "</svg>"
    ),
    "star_grid": (
        '<svg viewBox="0 0 8 8">'
        '<path d="M3 0 H5 V1 H6 V2 H8 V4 H7 V6 H8 V8 H5 V6 H3 V8 H0 V6 H1 V4 H0 V2 H2 V1 H3 Z"/>'
        "</svg>"
    ),
}

_ACTIVE_CHARS = frozenset("#Xx1*@Oo")
_VOID_CHARS = frozenset("._0- ")
_NUM_RE = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_PATH_TOKEN_RE = re.compile(r"[MmLlHhVvZz]|[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


def prune_silhouette_spurs(active: set[int], rows: int, cols: int) -> set[int]:
    """Iteratively prune active cells with 4-neighbor degree < 2 (dead-end spurs)."""
    cur = set(active)
    while cur:
        to_remove: list[int] = []
        for u in cur:
            r, c = divmod(u, cols)
            deg = 0
            if r > 0 and (u - cols) in cur:
                deg += 1
            if r + 1 < rows and (u + cols) in cur:
                deg += 1
            if c > 0 and (u - 1) in cur:
                deg += 1
            if c + 1 < cols and (u + 1) in cur:
                deg += 1
            if deg < 2:
                to_remove.append(u)
        if not to_remove:
            break
        cur.difference_update(to_remove)
    return cur


def validate_silhouette_mask(blocked: list[int], rows: int, cols: int) -> tuple[bool, str]:
    """Validate that active cells are non-empty, spur-free (deg >= 2), and 4-connected."""
    if rows < 2 or cols < 2:
        return False, "grid_too_small"
    total = rows * cols
    blocked_set = set(blocked)
    if any(u < 0 or u >= total for u in blocked_set):
        return False, "blocked_out_of_range"
    active = {u for u in range(total) if u not in blocked_set}
    if not active:
        return False, "no_active_cells"

    for u in active:
        r, c = divmod(u, cols)
        deg = 0
        if r > 0 and (u - cols) in active:
            deg += 1
        if r + 1 < rows and (u + cols) in active:
            deg += 1
        if c > 0 and (u - 1) in active:
            deg += 1
        if c + 1 < cols and (u + 1) in active:
            deg += 1
        if deg < 2:
            return False, f"spur_cell_{u}"

    start = min(active)
    seen = {start}
    stack = [start]
    while stack:
        u = stack.pop()
        r, c = divmod(u, cols)
        for nr, nc in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)):
            if 0 <= nr < rows and 0 <= nc < cols:
                v = nr * cols + nc
                if v in active and v not in seen:
                    seen.add(v)
                    stack.append(v)
    if len(seen) != len(active):
        return False, "disconnected_active_cells"
    return True, "ok"


def _parse_float(raw: str | None, default: float = 0.0) -> float:
    if raw is None:
        return default
    m = _NUM_RE.search(raw)
    return float(m.group(0)) if m else default


def _point_on_segment(
    px: float,
    py: float,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    eps: float = 1e-9,
) -> bool:
    dx, dy = x2 - x1, y2 - y1
    cross = (px - x1) * dy - (py - y1) * dx
    if abs(cross) > eps * max(1.0, math.hypot(dx, dy)):
        return False
    return (
        min(x1, x2) - eps <= px <= max(x1, x2) + eps
        and min(y1, y2) - eps <= py <= max(y1, y2) + eps
    )


def _point_in_polygon(px: float, py: float, poly: list[tuple[float, float]]) -> bool:
    n = len(poly)
    if n < 3:
        return False
    inside = False
    x1, y1 = poly[-1]
    for x2, y2 in poly:
        if _point_on_segment(px, py, x1, y1, x2, y2):
            return True
        if (y1 > py) != (y2 > py):
            x_int = x1 + (py - y1) * (x2 - x1) / (y2 - y1)
            if px < x_int:
                inside = not inside
        x1, y1 = x2, y2
    return inside


def _parse_points_attr(raw: str) -> list[tuple[float, float]]:
    nums = [float(tok) for tok in _NUM_RE.findall(raw)]
    if len(nums) < 6 or len(nums) % 2 != 0:
        raise ValueError(f"Invalid SVG points attribute: {raw!r}")
    return [(nums[i], nums[i + 1]) for i in range(0, len(nums), 2)]


def _parse_svg_path_subpaths(d: str) -> list[list[tuple[float, float]]]:
    """Parse basic SVG path commands (M/m, L/l, H/h, V/v, Z/z) into polygon subpaths."""
    tokens = _PATH_TOKEN_RE.findall(d)
    if not tokens:
        raise ValueError("Empty SVG path 'd' attribute")

    subpaths: list[list[tuple[float, float]]] = []
    cur_poly: list[tuple[float, float]] = []
    cx = cy = 0.0
    sx = sy = 0.0
    cmd: str | None = None
    i = 0
    n = len(tokens)

    def next_float() -> float:
        nonlocal i
        if i >= n or tokens[i].isalpha():
            raise ValueError(f"Expected coordinate number in SVG path near token {i}")
        val = float(tokens[i])
        i += 1
        return val

    while i < n:
        tok = tokens[i]
        if tok.isalpha():
            cmd = tok
            i += 1
        elif cmd is None:
            raise ValueError(f"SVG path must start with a command, got {tok!r}")

        if cmd in ("M", "m"):
            if cur_poly:
                subpaths.append(cur_poly)
                cur_poly = []
            x = next_float()
            y = next_float()
            if cmd == "m":
                cx += x
                cy += y
            else:
                cx, cy = x, y
            sx, sy = cx, cy
            cur_poly.append((cx, cy))
            # Per SVG spec, subsequent coordinate pairs after M/m are implicit L/l.
            cmd = "l" if cmd == "m" else "L"
        elif cmd in ("L", "l"):
            x = next_float()
            y = next_float()
            if cmd == "l":
                cx += x
                cy += y
            else:
                cx, cy = x, y
            cur_poly.append((cx, cy))
        elif cmd in ("H", "h"):
            x = next_float()
            cx = (cx + x) if cmd == "h" else x
            cur_poly.append((cx, cy))
        elif cmd in ("V", "v"):
            y = next_float()
            cy = (cy + y) if cmd == "v" else y
            cur_poly.append((cx, cy))
        elif cmd in ("Z", "z"):
            cx, cy = sx, sy
            if cur_poly:
                subpaths.append(cur_poly)
                cur_poly = []
            cmd = None
        else:
            raise ValueError(f"Unsupported SVG path command: {cmd!r}")

    if cur_poly:
        subpaths.append(cur_poly)
    return [p for p in subpaths if len(p) >= 3]


def _parse_svg_active_cells(spec: str, rows: int, cols: int) -> set[int]:
    """Rasterize basic SVG shapes into active cell indices on a `rows x cols` grid."""
    stripped = spec.strip()
    try:
        root = ET.fromstring(stripped)
    except ET.ParseError:
        try:
            root = ET.fromstring(f"<svg>{stripped}</svg>")
        except ET.ParseError as exc:
            raise ValueError(f"Malformed SVG silhouette spec: {exc}") from exc

    def local_tag(elem: ET.Element) -> str:
        return elem.tag.rsplit("}", 1)[-1].lower()

    # Collect shape predicates and bounding coordinates.
    shape_tests: list[Any] = []
    xs: list[float] = []
    ys: list[float] = []

    for elem in root.iter():
        tag = local_tag(elem)
        if tag == "rect":
            rx = _parse_float(elem.attrib.get("x"), 0.0)
            ry = _parse_float(elem.attrib.get("y"), 0.0)
            rw = _parse_float(elem.attrib.get("width"), 0.0)
            rh = _parse_float(elem.attrib.get("height"), 0.0)
            if rw <= 0 or rh <= 0:
                continue
            xs.extend((rx, rx + rw))
            ys.extend((ry, ry + rh))

            def _in_rect(
                px: float,
                py: float,
                x0: float = rx,
                y0: float = ry,
                x1: float = rx + rw,
                y1: float = ry + rh,
            ) -> bool:
                return x0 - 1e-9 <= px <= x1 + 1e-9 and y0 - 1e-9 <= py <= y1 + 1e-9

            shape_tests.append(_in_rect)
        elif tag == "circle":
            ccx = _parse_float(elem.attrib.get("cx"), 0.0)
            ccy = _parse_float(elem.attrib.get("cy"), 0.0)
            rad = _parse_float(elem.attrib.get("r"), 0.0)
            if rad <= 0:
                continue
            xs.extend((ccx - rad, ccx + rad))
            ys.extend((ccy - rad, ccy + rad))

            def _in_circle(
                px: float,
                py: float,
                x0: float = ccx,
                y0: float = ccy,
                r2: float = rad * rad,
            ) -> bool:
                dx = px - x0
                dy = py - y0
                return dx * dx + dy * dy <= r2 + 1e-9

            shape_tests.append(_in_circle)
        elif tag in ("polygon", "polyline"):
            pts = _parse_points_attr(elem.attrib.get("points", ""))
            for x, y in pts:
                xs.append(x)
                ys.append(y)

            def _in_poly(px: float, py: float, poly: list[tuple[float, float]] = pts) -> bool:
                return _point_in_polygon(px, py, poly)

            shape_tests.append(_in_poly)
        elif tag == "path":
            d_attr = elem.attrib.get("d", "")
            subpaths = _parse_svg_path_subpaths(d_attr)
            if not subpaths:
                continue
            for poly in subpaths:
                for x, y in poly:
                    xs.append(x)
                    ys.append(y)

            def _in_path(
                px: float,
                py: float,
                polys: list[list[tuple[float, float]]] = subpaths,
            ) -> bool:
                # Even-odd fill across subpaths supports both disjoint rings and interior cutouts.
                hits = sum(1 for poly in polys if _point_in_polygon(px, py, poly))
                return (hits % 2) == 1

            shape_tests.append(_in_path)

    if not shape_tests:
        raise ValueError("SVG silhouette spec contains no supported shapes")

    # Resolve viewBox -> width/height -> tight shape bounding box.
    vx = vy = 0.0
    vw = vh = 0.0
    if local_tag(root) == "svg" and "viewBox" in root.attrib:
        vb_nums = [float(tok) for tok in _NUM_RE.findall(root.attrib["viewBox"])]
        if len(vb_nums) != 4 or vb_nums[2] <= 0 or vb_nums[3] <= 0:
            raise ValueError(f"Invalid SVG viewBox: {root.attrib['viewBox']!r}")
        vx, vy, vw, vh = vb_nums
    elif local_tag(root) == "svg" and "width" in root.attrib and "height" in root.attrib:
        vw = _parse_float(root.attrib.get("width"), 0.0)
        vh = _parse_float(root.attrib.get("height"), 0.0)
        if vw <= 0 or vh <= 0:
            raise ValueError("Invalid SVG width/height")
    else:
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        vx, vy = min_x, min_y
        vw, vh = max(max_x - min_x, 1e-6), max(max_y - min_y, 1e-6)

    active: set[int] = set()
    for r in range(rows):
        py = vy + ((r + 0.5) / rows) * vh
        for c in range(cols):
            px = vx + ((c + 0.5) / cols) * vw
            if any(fn(px, py) for fn in shape_tests):
                active.add(r * cols + c)
    return active


def _parse_ascii_active_cells(spec: str, rows: int, cols: int) -> set[int]:
    """Parse an ASCII `#/.` grid into active cell indices on a `rows x cols` grid."""
    raw_lines = [line.strip() for line in spec.strip().splitlines() if line.strip()]
    if not raw_lines:
        raise ValueError("Empty ASCII silhouette grid")

    # Support space-separated single-character grids like "# # . #".
    if all(" " in line and all(len(tok) == 1 for tok in line.split()) for line in raw_lines):
        grid_lines = ["".join(line.split()) for line in raw_lines]
    else:
        grid_lines = raw_lines

    src_r = len(grid_lines)
    src_c = len(grid_lines[0])
    if src_c == 0 or any(len(line) != src_c for line in grid_lines):
        raise ValueError("ASCII silhouette grid rows must have equal non-zero width")

    parsed: list[list[bool]] = []
    for line in grid_lines:
        row_flags: list[bool] = []
        for ch in line:
            if ch in _ACTIVE_CHARS:
                row_flags.append(True)
            elif ch in _VOID_CHARS:
                row_flags.append(False)
            else:
                raise ValueError(f"Unsupported character {ch!r} in ASCII silhouette grid")
        parsed.append(row_flags)

    active: set[int] = set()
    if src_r == rows and src_c == cols:
        for r in range(rows):
            for c in range(cols):
                if parsed[r][c]:
                    active.add(r * cols + c)
    else:
        for r in range(rows):
            sr = min(src_r - 1, int(((r + 0.5) * src_r) / rows))
            for c in range(cols):
                sc = min(src_c - 1, int(((c + 0.5) * src_c) / cols))
                if parsed[sr][sc]:
                    active.add(r * cols + c)
    return active


def parse_silhouette_mask(
    spec: str,
    rows: int,
    cols: int,
    *,
    prune_spurs: bool = True,
    require_connected: bool = True,
) -> list[int]:
    """Parse an ASCII `#/.` grid or basic SVG silhouette into sorted blocked cell indices.

    Performs iterative degree-<2 dead-end spur pruning and validates that the
    remaining active cells form a non-empty single 4-connected component.
    """
    if rows < 2 or cols < 2:
        raise ValueError(f"Silhouette grid must be at least 2x2, got {rows}x{cols}")
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError("Silhouette spec must be a non-empty string")

    stripped = spec.strip()
    lowered = stripped.lower()
    is_svg = stripped.startswith("<") or any(
        tag in lowered for tag in ("<svg", "<polygon", "<polyline", "<rect", "<circle", "<path")
    )
    active = (
        _parse_svg_active_cells(stripped, rows, cols)
        if is_svg
        else _parse_ascii_active_cells(stripped, rows, cols)
    )

    if prune_spurs:
        active = prune_silhouette_spurs(active, rows, cols)

    if not active:
        raise ValueError("Silhouette mask has no playable active cells after pruning")

    total = rows * cols
    blocked = sorted(u for u in range(total) if u not in active)

    if require_connected:
        ok, reason = validate_silhouette_mask(blocked, rows, cols)
        if not ok:
            raise ValueError(f"Invalid silhouette mask: {reason}")
    return blocked


def generate_silhouette_mask(rows: int, cols: int, preset: str) -> list[int]:
    """Return sorted void/blocked flat indices for a named Party/Animal silhouette preset."""
    key = preset.strip().lower()
    if key not in _PRESET_SVGS:
        raise ValueError(
            f"Unknown silhouette preset {preset!r}; expected one of {SILHOUETTE_PRESETS}"
        )
    if rows < 6 or cols < 6:
        raise ValueError(
            f"Silhouette preset {key!r} requires at least a 6x6 grid, got {rows}x{cols}"
        )
    return parse_silhouette_mask(_PRESET_SVGS[key], rows, cols)


def _solve_masked_grid(
    rows: int,
    cols: int,
    endpoints: dict[int, tuple[Coord, Coord]],
    blocked: list[int],
    forbid_self_touch: bool,
    max_solutions: int = 2,
) -> tuple[list[list[list[int]]], int, bool]:
    if sat_available():
        return solve_puzzle_sat(
            rows=rows,
            cols=cols,
            endpoints=endpoints,
            fill_all=True,
            forbid_self_touch=forbid_self_touch,
            max_solutions=max_solutions,
            blocked=blocked,
        )
    return solve_puzzle(
        rows=rows,
        cols=cols,
        endpoints=endpoints,
        fill_all=True,
        forbid_self_touch=forbid_self_touch,
        max_solutions=max_solutions,
        max_nodes=120000,
        blocked=blocked,
    )


def _generate_silhouette_partition(
    rows: int,
    cols: int,
    num_colors: int,
    blocked: list[int],
    forbid_self_touch: bool,
    rng: random.Random,
    min_path_len: int = 3,
    restarts: int = 24,
) -> tuple[list[list[int]], dict[int, tuple[Coord, Coord]]] | None:
    """Fast Warnsdorff-cover + rem=0 merge/split/scramble partitioner over masked cells."""
    blocked_set = frozenset(blocked)
    nbrs = build_grid_neighbors(rows, cols, None, None, blocked_set)
    active = [u for u in range(rows * cols) if u not in blocked_set]
    n_active = len(active)
    if num_colors < 1 or n_active < num_colors * min_path_len:
        return None

    _rand = rng.random

    def touches_same(grid: list[int], color: int, cell: int, prev: int) -> bool:
        for ai in nbrs[cell]:
            if ai != prev and grid[ai] == color:
                return True
        return False

    def can_concat(
        grid: list[int],
        paths: list[deque[int]],
        c_dst: int,
        dst_at_head: bool,
        seq: list[int],
    ) -> bool:
        if not forbid_self_touch:
            return True
        tp = paths[c_dst]
        te = tp[-1] if dst_at_head else tp[0]
        for idx, u in enumerate(seq):
            for v in nbrs[u]:
                if grid[v] == c_dst and not (idx == 0 and v == te):
                    return False
        return True

    def drop_empty(grid: list[int], paths: list[deque[int]], o: int) -> None:
        last = len(paths) - 1
        if o != last:
            paths[o] = paths[last]
            for u in paths[o]:
                grid[u] = o
        paths.pop()

    for _ in range(restarts):
        # Step 1: Greedy Warnsdorff self-touch-free cover (guaranteed rem=0).
        grid = [-2 if u in blocked_set else -1 for u in range(rows * cols)]
        paths: list[deque[int]] = []
        rem = n_active
        while rem > 0:
            best_d = 99
            cands: list[int] = []
            for u in active:
                if grid[u] != -1:
                    continue
                d = sum(1 for v in nbrs[u] if grid[v] == -1)
                if d < best_d:
                    best_d = d
                    cands = [u]
                elif d == best_d:
                    cands.append(u)
            start = cands[int(_rand() * len(cands))]
            ci = len(paths)
            p: deque[int] = deque((start,))
            grid[start] = ci
            rem -= 1
            for at_head in (True, False):
                while True:
                    e = p[-1] if at_head else p[0]
                    best_nd = 99
                    ncands: list[int] = []
                    for v in nbrs[e]:
                        if grid[v] != -1:
                            continue
                        if forbid_self_touch and touches_same(grid, ci, v, e):
                            continue
                        d = sum(1 for w in nbrs[v] if grid[w] == -1)
                        if d < best_nd:
                            best_nd = d
                            ncands = [v]
                        elif d == best_nd:
                            ncands.append(v)
                    if not ncands:
                        break
                    nxt = ncands[int(_rand() * len(ncands))]
                    grid[nxt] = ci
                    if at_head:
                        p.append(nxt)
                    else:
                        p.appendleft(nxt)
                    rem -= 1
            paths.append(p)

        # Step 2: Merge/split to exact num_colors, repair min_path_len, and scramble at rem=0.
        for _step in range(n_active * 30):
            k = len(paths)
            if k < num_colors:
                long_cands = [i for i, pp in enumerate(paths) if len(pp) >= 2 * min_path_len]
                if not long_cands:
                    long_cands = [i for i, pp in enumerate(paths) if len(pp) >= 2]
                if long_cands:
                    ci = long_cands[int(_rand() * len(long_cands))]
                    pl = list(paths[ci])
                    lo = min_path_len if len(pl) >= 2 * min_path_len else 1
                    hi = len(pl) - lo
                    cut = lo + int(_rand() * (hi - lo + 1))
                    paths[ci] = deque(pl[:cut])
                    new_p = deque(pl[cut:])
                    new_id = len(paths)
                    paths.append(new_p)
                    for u in new_p:
                        grid[u] = new_id
                    continue

            if k > num_colors and _rand() < 0.5:
                order = sorted(range(k), key=lambda i: (len(paths[i]), _rand()))
                did_reduce = False
                for vid in order[:4]:
                    vp = paths[vid]
                    for vh in (True, False):
                        vu = vp[-1] if vh else vp[0]
                        for ni in nbrs[vu]:
                            ci = grid[ni]
                            if ci < 0 or ci == vid:
                                continue
                            cp = paths[ci]
                            if ni == cp[-1]:
                                ch = True
                            elif ni == cp[0]:
                                ch = False
                            else:
                                continue
                            seq = list(reversed(vp)) if vh else list(vp)
                            if can_concat(grid, paths, ci, ch, seq):
                                if ch:
                                    cp.extend(seq)
                                else:
                                    for u in seq:
                                        cp.appendleft(u)
                                for u in seq:
                                    grid[u] = ci
                                drop_empty(grid, paths, vid)
                                did_reduce = True
                                break
                            if not (forbid_self_touch and touches_same(grid, ci, vu, ni)):
                                if vh:
                                    vp.pop()
                                else:
                                    vp.popleft()
                                grid[vu] = ci
                                if ch:
                                    cp.append(vu)
                                else:
                                    cp.appendleft(vu)
                                if len(vp) == 0:
                                    drop_empty(grid, paths, vid)
                                did_reduce = True
                                break
                        if did_reduce:
                            break
                    if did_reduce:
                        break
                if did_reduce:
                    continue

            k = len(paths)
            short = [i for i in range(k) if len(paths[i]) < min_path_len]
            if (short or k > num_colors or _rand() < 0.12) and _rand() < 0.35:
                ci = short[int(_rand() * len(short))] if short else int(_rand() * k)
                p = paths[ci]
                at_head = _rand() < 0.5
                e = p[-1] if at_head else p[0]
                ns = list(nbrs[e])
                rng.shuffle(ns)
                did_splice = False
                for ni in ns:
                    o = grid[ni]
                    if o < 0 or o == ci or len(paths[o]) < 3:
                        continue
                    opl = list(paths[o])
                    idx = opl.index(ni)
                    if idx == 0 or idx == len(opl) - 1:
                        continue
                    halves = [
                        (opl[:idx], opl[idx:]),
                        (opl[idx + 1 :], list(reversed(opl[: idx + 1]))),
                    ]
                    if _rand() < 0.5:
                        halves.reverse()
                    for keep, seq in halves:
                        if not keep:
                            continue
                        if k == num_colors and len(keep) < min_path_len and len(p) >= min_path_len:
                            continue
                        if can_concat(grid, paths, ci, at_head, seq):
                            if at_head:
                                p.extend(seq)
                            else:
                                for u in seq:
                                    p.appendleft(u)
                            for u in seq:
                                grid[u] = ci
                            paths[o] = deque(keep)
                            did_splice = True
                            break
                    if did_splice:
                        break
                if did_splice:
                    continue

            if k == num_colors and short and _rand() < 0.65:
                ci = short[int(_rand() * len(short))]
            else:
                ci = int(_rand() * k)
            p = paths[ci]
            at_head = _rand() < 0.5
            e = p[-1] if at_head else p[0]
            steals: list[tuple[int, int, bool]] = []
            for ni in nbrs[e]:
                o = grid[ni]
                if o < 0 or o == ci:
                    continue
                if k == num_colors and len(paths[o]) <= min_path_len:
                    if not (len(p) < min_path_len and len(paths[o]) > 2):
                        continue
                op = paths[o]
                if ni == op[-1]:
                    oh = True
                elif ni == op[0]:
                    oh = False
                else:
                    continue
                if forbid_self_touch and touches_same(grid, ci, ni, e):
                    continue
                steals.append((ni, o, oh))
            if steals:
                ni, o, oh = steals[0] if len(steals) == 1 else steals[int(_rand() * len(steals))]
                if oh:
                    paths[o].pop()
                else:
                    paths[o].popleft()
                grid[ni] = ci
                if at_head:
                    p.append(ni)
                else:
                    p.appendleft(ni)
                if len(paths[o]) == 0:
                    drop_empty(grid, paths, o)

        if len(paths) == num_colors and all(len(pp) >= min_path_len for pp in paths):
            sol = [[-1] * cols for _ in range(rows)]
            eps: dict[int, tuple[Coord, Coord]] = {}
            for ci, pp in enumerate(paths):
                for u in pp:
                    r, col = divmod(u, cols)
                    sol[r][col] = ci
                eps[ci] = (divmod(pp[0], cols), divmod(pp[-1], cols))
            return sol, eps

    return None


def generate_silhouette_puzzle(
    rows: int,
    cols: int,
    preset: str,
    num_colors: int,
    rng: random.Random,
    *,
    min_path_len: int = 3,
    forbid_self_touch: bool = True,
    max_attempts: int = 120,
    strict_unique: bool = True,
    cache: CacheSession | None = None,
) -> dict[str, Any] | None:
    """Generate a strictly unique masked Flow puzzle for a named silhouette preset."""
    blocked = generate_silhouette_mask(rows, cols, preset)
    blocked_json = blocked_to_json(blocked, rows, cols)
    bkey = grid_board_key(rows, cols, fill_all=True, mode="standard") if cache is not None else b""

    for _ in range(max_attempts):
        part = _generate_silhouette_partition(
            rows=rows,
            cols=cols,
            num_colors=num_colors,
            blocked=blocked,
            forbid_self_touch=forbid_self_touch,
            rng=rng,
            min_path_len=min_path_len,
        )
        if part is None:
            continue
        sol, eps = part
        puz = endpoints_to_grid(rows, cols, eps)
        ok, _ = verify_solution_paths(
            sol,
            puz,
            rows,
            cols,
            fill_all=True,
            forbid_self_touch=forbid_self_touch,
            blocked=blocked,
        )
        if not ok:
            continue

        psig = (
            canonical_grid_puzzle_sig(rows, cols, eps, blocked=blocked)
            if cache is not None
            else b""
        )
        solve_nodes = 0
        need_solve = True
        if cache is not None:
            verdict, _, _ = cache.evaluate_solve(
                bkey,
                psig,
                uniqueness="unique",
                forbid_self_touch=forbid_self_touch,
                strict_unique=strict_unique,
                max_solver_nodes=120000,
            )
            if verdict == "skip":
                continue
            if verdict == "eligible":
                need_solve = False

        if need_solve:
            sols, solve_nodes, solve_capped = _solve_masked_grid(
                rows, cols, eps, blocked, forbid_self_touch=forbid_self_touch, max_solutions=2
            )
            s_strict = len(sols) if forbid_self_touch else -1
            c_strict = bool(solve_capped) if forbid_self_touch else False
            s_loose = -1 if forbid_self_touch else len(sols)
            c_loose = False if forbid_self_touch else bool(solve_capped)
            if not solve_capped and len(sols) == 1 and strict_unique and forbid_self_touch:
                loose_sols, loose_nodes, loose_capped = _solve_masked_grid(
                    rows, cols, eps, blocked, forbid_self_touch=False, max_solutions=2
                )
                solve_nodes += loose_nodes
                s_loose = len(loose_sols)
                c_loose = bool(loose_capped)
            if cache is not None:
                cache.record_solve(
                    bkey,
                    psig,
                    solutions_strict=s_strict,
                    solutions_loose=s_loose,
                    strict_capped=c_strict,
                    loose_capped=c_loose,
                    max_nodes=120000,
                )
            if solve_capped or len(sols) != 1:
                continue
            if strict_unique and forbid_self_touch and (c_loose or s_loose != 1):
                continue

        level: dict[str, Any] = {
            "rows": rows,
            "cols": cols,
            "num_colors": len(eps),
            "fill_all": True,
            "forbid_self_touch": forbid_self_touch,
            "puzzle": puz,
            "solutions": [sol],
            "blocked": blocked_json,
            "preset": preset,
        }
        turns = 0
        for r in range(rows):
            for c in range(cols):
                v = sol[r][c]
                if v < 0:
                    continue
                has_h = (c > 0 and sol[r][c - 1] == v) or (c + 1 < cols and sol[r][c + 1] == v)
                has_v = (r > 0 and sol[r - 1][c] == v) or (r + 1 < rows and sol[r + 1][c] == v)
                if has_h and has_v:
                    turns += 1
        level["metrics"] = {
            "total_turns": turns,
            "solver_nodes": solve_nodes,
            "fun_score": compute_fun_score(level),
        }
        return level
    return None


def build_party_animals_pack(
    seed: int = 20260402,
    levels_per_preset: int = 3,
    *,
    cache: CacheSession | None = None,
) -> tuple[bytes, list[dict[str, Any]]]:
    """Generate and FLPK v2-encode the 'Party & Animal Shapes' pack across all 7 presets."""
    rng = random.Random(seed)
    # Mix 7x7 and 8x8 silhouettes with varied color counts across all 7 presets.
    preset_configs: dict[str, list[tuple[int, int, int]]] = {
        "cat": [(7, 7, 5), (8, 8, 6), (8, 8, 7)],
        "owl": [(7, 7, 6), (8, 8, 7), (8, 8, 8)],
        "butterfly": [(7, 7, 6), (8, 8, 7), (8, 8, 8)],
        "crown": [(7, 7, 5), (8, 8, 6), (8, 8, 7)],
        "heart": [(7, 7, 6), (8, 8, 7), (8, 8, 8)],
        "goblet": [(7, 7, 6), (8, 8, 6), (8, 8, 7)],
        "star_grid": [(7, 7, 6), (8, 8, 7), (8, 8, 8)],
    }

    levels: list[dict[str, Any]] = []
    seen_sigs: set[tuple[str, bytes]] = set()
    owns_cache = cache is None
    session = (
        cache
        if cache is not None
        else CacheSession(pack_id="shapes-party-animals", replace_pack=True)
    )
    try:
        for preset in SILHOUETTE_PRESETS:
            cfgs = preset_configs[preset]
            label = preset.replace("_", " ").title()
            built = 0
            tries = 0
            while built < levels_per_preset and tries < levels_per_preset * 25:
                tries += 1
                rows, cols, nc = cfgs[built % len(cfgs)]
                lvl = generate_silhouette_puzzle(
                    rows,
                    cols,
                    preset,
                    num_colors=nc,
                    rng=rng,
                    min_path_len=3,
                    forbid_self_touch=True,
                    max_attempts=60,
                    strict_unique=True,
                    cache=session,
                )
                if lvl is None:
                    continue
                eps_dict: dict[int, tuple[Coord, Coord]] = {}
                puz = lvl["puzzle"]
                by_c: dict[int, list[Coord]] = {}
                for r in range(rows):
                    for c in range(cols):
                        v = puz[r][c]
                        if v >= 0:
                            by_c.setdefault(v, []).append((r, c))
                for c, pair in by_c.items():
                    eps_dict[c] = (pair[0], pair[1])
                sig = canonical_endpoint_signature(rows, cols, eps_dict, as_blob=True)
                key = (preset, sig if isinstance(sig, bytes) else bytes(str(sig), "utf-8"))
                ckey = canonical_corpus_dedupe_key(lvl)
                if key in seen_sigs or session.has_emitted(ckey):
                    continue
                seen_sigs.add(key)
                session.record_emitted(ckey)
                built += 1
                lvl["name"] = f"{label} #{built}"
                levels.append(lvl)
            if built < levels_per_preset:
                raise RuntimeError(
                    f"Only generated {built}/{levels_per_preset} unique levels for preset {preset!r}"
                )
        if owns_cache and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(session.pack_id, session._session_emitted)
    finally:
        if owns_cache:
            session.close()

    raw = encode_pack_v2(
        levels,
        title="Party & Animal Shapes",
        fill_all=True,
        forbid_self_touch=True,
        category="shapes",
        tags=["shapes", "silhouettes", "animals", "party"],
    )
    return raw, levels


def write_party_animals_pack(
    output_path: Path | str = "packs/shapes-party-animals.flp.gz",
    seed: int = 20260402,
    levels_per_preset: int = 3,
) -> Path:
    """Build and write gzipped `packs/shapes-party-animals.flp.gz`."""
    raw, _ = build_party_animals_pack(seed=seed, levels_per_preset=levels_per_preset)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(out, "wb", compresslevel=9) as f:
        f.write(raw)
    return out


if __name__ == "__main__":
    written = write_party_animals_pack()
    print(f"Wrote {written} ({written.stat().st_size:,} bytes)")
