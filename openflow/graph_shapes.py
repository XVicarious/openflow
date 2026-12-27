"""General graph/polygon board engine for Flow Free: Shapes-style non-grid puzzles.

Runtime is pure stdlib; optional `python-sat` is used only in `solve_graph_puzzle_sat`.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Any

Point = tuple[float, float]


@dataclass(frozen=True)
class GraphBoard:
    """Explicit graph of polygonal cells with SVG coordinates and adjacency."""

    name: str
    polygons: tuple[tuple[Point, ...], ...]
    centers: tuple[Point, ...]
    edges: tuple[tuple[int, int], ...]
    adj: tuple[tuple[int, ...], ...]
    viewbox: tuple[float, float]
    face_ids: tuple[int, ...] | None = None
    edge_kinds: tuple[int, ...] | None = None
    mesh3d: dict[str, Any] | None = None

    @property
    def num_cells(self) -> int:
        return len(self.polygons)


def _finalize_board(
    name: str,
    raw_polys: list[list[Point]],
    raw_centers: list[Point],
    raw_edges: set[tuple[int, int]],
    pad: float = 28.0,
    target_span: float = 600.0,
    face_ids: list[int] | None = None,
    edge_kinds_map: dict[tuple[int, int], int] | None = None,
) -> GraphBoard:
    """Normalize coordinates into [pad..width-pad, pad..height-pad] and build adj."""
    xs = [x for poly in raw_polys for x, _ in poly]
    ys = [y for poly in raw_polys for _, y in poly]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span = max(max_x - min_x, max_y - min_y, 1e-6)
    scale = (target_span - 2 * pad) / span
    w = (max_x - min_x) * scale + 2 * pad
    h = (max_y - min_y) * scale + 2 * pad

    def tx(x: float, y: float) -> Point:
        return (round((x - min_x) * scale + pad, 2), round((y - min_y) * scale + pad, 2))

    polys = tuple(tuple(tx(x, y) for x, y in poly) for poly in raw_polys)
    centers = tuple(tx(cx, cy) for cx, cy in raw_centers)
    n = len(polys)
    edges = tuple(sorted((min(u, v), max(u, v)) for u, v in raw_edges if u != v and 0 <= u < n and 0 <= v < n))
    adj_lists: list[list[int]] = [[] for _ in range(n)]
    for u, v in edges:
        adj_lists[u].append(v)
        adj_lists[v].append(u)
    adj = tuple(tuple(sorted(ns)) for ns in adj_lists)
    e_kinds = (
        tuple(edge_kinds_map.get(e, 0) for e in edges)
        if edge_kinds_map is not None
        else None
    )
    return GraphBoard(
        name=name,
        polygons=polys,
        centers=centers,
        edges=edges,
        adj=adj,
        viewbox=(round(w, 2), round(h, 2)),
        face_ids=tuple(face_ids) if face_ids is not None else None,
        edge_kinds=e_kinds,
    )


def build_hex_board(radius: int = 2) -> GraphBoard:
    """Build a pointy-top hexagonal honeycomb of the given axial radius."""
    coords: list[tuple[int, int]] = []
    for q in range(-radius, radius + 1):
        r1 = max(-radius, -q - radius)
        r2 = min(radius, -q + radius)
        for r in range(r1, r2 + 1):
            coords.append((q, r))
    idx_map = {qr: i for i, qr in enumerate(coords)}
    size = 1.0
    sqrt3 = math.sqrt(3.0)
    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    for q, r in coords:
        cx = size * sqrt3 * (q + r / 2.0)
        cy = size * 1.5 * r
        raw_centers.append((cx, cy))
        poly = [
            (
                cx + size * math.cos(math.radians(60 * k - 30)),
                cy + size * math.sin(math.radians(60 * k - 30)),
            )
            for k in range(6)
        ]
        raw_polys.append(poly)
    hex_dirs = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, -1), (-1, 1))
    edges: set[tuple[int, int]] = set()
    for i, (q, r) in enumerate(coords):
        for dq, dr in hex_dirs:
            j = idx_map.get((q + dq, r + dr))
            if j is not None and i < j:
                edges.add((i, j))
    return _finalize_board(f"hex-r{radius}", raw_polys, raw_centers, edges)


def _wedge_poly(cx: float, cy: float, r_in: float, r_out: float, a0: float, a1: float, arc_steps: int = 6) -> list[Point]:
    pts: list[Point] = []
    for k in range(arc_steps + 1):
        a = a0 + (a1 - a0) * (k / arc_steps)
        pts.append((cx + r_out * math.cos(a), cy + r_out * math.sin(a)))
    for k in range(arc_steps, -1, -1):
        a = a0 + (a1 - a0) * (k / arc_steps)
        pts.append((cx + r_in * math.cos(a), cy + r_in * math.sin(a)))
    return pts


def build_ring_board(rings: int = 3, sectors: int = 8) -> GraphBoard:
    """Build a concentric polar ring board of annular wedge cells."""
    r_base = 1.0
    r_step = 0.85
    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    edges: set[tuple[int, int]] = set()
    for ri in range(rings):
        r_in = r_base + ri * r_step
        r_out = r_in + r_step
        r_mid = (r_in + r_out) / 2.0
        for si in range(sectors):
            a0 = 2.0 * math.pi * si / sectors - math.pi / 2.0
            a1 = 2.0 * math.pi * (si + 1) / sectors - math.pi / 2.0
            a_mid = (a0 + a1) / 2.0
            raw_polys.append(_wedge_poly(0.0, 0.0, r_in, r_out, a0, a1))
            raw_centers.append((r_mid * math.cos(a_mid), r_mid * math.sin(a_mid)))
    for ri in range(rings):
        for si in range(sectors):
            u = ri * sectors + si
            v_next = ri * sectors + ((si + 1) % sectors)
            edges.add((min(u, v_next), max(u, v_next)))
            if ri + 1 < rings:
                v_out = (ri + 1) * sectors + si
                edges.add((min(u, v_out), max(u, v_out)))
    return _finalize_board(f"ring-{rings}x{sectors}", raw_polys, raw_centers, edges)


def build_triangle_board(side: int = 5) -> GraphBoard:
    """Build an equilateral triangle tiling of `side**2` up/down triangular cells."""
    h = math.sqrt(3.0) / 2.0
    coords: list[tuple[int, int]] = []
    for r in range(side):
        n_cols = 2 * r + 1
        for c in range(n_cols):
            coords.append((r, c))
    idx_map = {rc: i for i, rc in enumerate(coords)}
    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    for r, c in coords:
        x_base = (side - 1 - r) * 0.5 + c * 0.5
        y_top = r * h
        if c % 2 == 0:
            # Up-pointing triangle
            p0 = (x_base + 0.5, y_top)
            p1 = (x_base, y_top + h)
            p2 = (x_base + 1.0, y_top + h)
        else:
            # Down-pointing triangle
            p0 = (x_base, y_top)
            p1 = (x_base + 1.0, y_top)
            p2 = (x_base + 0.5, y_top + h)
        raw_polys.append([p0, p1, p2])
        raw_centers.append(((p0[0] + p1[0] + p2[0]) / 3.0, (p0[1] + p1[1] + p2[1]) / 3.0))
    edges: set[tuple[int, int]] = set()
    for i, (r, c) in enumerate(coords):
        # Horizontal neighbors share a slanted edge in the same row.
        for dc in (-1, 1):
            j = idx_map.get((r, c + dc))
            if j is not None and i < j:
                edges.add((i, j))
        # Up-pointing triangles share their flat base with the down triangle below.
        if c % 2 == 0:
            j = idx_map.get((r + 1, c + 1))
            if j is not None and i < j:
                edges.add((i, j))
    return _finalize_board(f"tri-s{side}", raw_polys, raw_centers, edges)


def build_figure8_board(sectors: int = 8) -> GraphBoard:
    """Build two concentric rings joined into a vertical figure-8 with shared waist edges."""
    r_in = 0.85
    r_out = 1.65
    r_mid = (r_in + r_out) / 2.0
    offset_y = r_out
    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    edges: set[tuple[int, int]] = set()
    # Two lobes: top (center y = -offset_y) and bottom (center y = +offset_y), 2 rings each.
    for lobe, cy in enumerate((-offset_y, offset_y)):
        base = lobe * 2 * sectors
        for _ri, (ri_in, ri_out) in enumerate(((r_in, r_in + 0.42), (r_in + 0.42, r_out))):
            rm = (ri_in + ri_out) / 2.0
            for si in range(sectors):
                a0 = 2.0 * math.pi * si / sectors - math.pi / 2.0
                a1 = 2.0 * math.pi * (si + 1) / sectors - math.pi / 2.0
                am = (a0 + a1) / 2.0
                raw_polys.append(_wedge_poly(0.0, cy, ri_in, ri_out, a0, a1))
                raw_centers.append((rm * math.cos(am), cy + rm * math.sin(am)))
        for ri in range(2):
            for si in range(sectors):
                u = base + ri * sectors + si
                v = base + ri * sectors + ((si + 1) % sectors)
                edges.add((min(u, v), max(u, v)))
                if ri == 0:
                    vo = base + sectors + si
                    edges.add((min(u, vo), max(u, vo)))
    # Connect outer ring bottom of top lobe to outer ring top of bottom lobe.
    top_outer = sectors
    bot_outer = 3 * sectors
    # Sector index at angle +pi/2 (bottom) is sectors // 4; at -pi/2 (top) is 0.
    top_s0 = sectors // 4
    top_s1 = (sectors // 4 - 1) % sectors
    bot_s0 = 0
    bot_s1 = sectors - 1
    edges.add((top_outer + top_s0, bot_outer + bot_s0))
    edges.add((top_outer + top_s1, bot_outer + bot_s1))
    _ = r_mid
    return _finalize_board(f"figure8-{sectors}", raw_polys, raw_centers, edges)


def _build_voxel_surface(voxels: set[tuple[int, int, int]], name: str) -> GraphBoard:
    """Project the visible isometric faces (+z top, +y left, +x right) of a voxel set."""
    cos30 = math.sqrt(3.0) / 2.0
    sin30 = 0.5

    def proj(pt3: tuple[int, int, int]) -> Point:
        x, y, z = pt3
        return ((x - y) * cos30, (x + y) * sin30 - z)

    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    face_ids: list[int] = []
    edge_owners: dict[tuple[tuple[int, int, int], tuple[int, int, int]], list[int]] = {}

    # Deterministic order for stable topology encoding
    for x, y, z in sorted(voxels):
        candidates: list[tuple[int, list[tuple[int, int, int]]]] = []
        if (x, y, z + 1) not in voxels:
            # Top face (+z)
            candidates.append((0, [(x, y, z + 1), (x + 1, y, z + 1), (x + 1, y + 1, z + 1), (x, y + 1, z + 1)]))
        if (x, y + 1, z) not in voxels:
            # Left face (+y)
            candidates.append((1, [(x, y + 1, z), (x, y + 1, z + 1), (x + 1, y + 1, z + 1), (x + 1, y + 1, z)]))
        if (x + 1, y, z) not in voxels:
            # Right face (+x)
            candidates.append((2, [(x + 1, y, z), (x + 1, y + 1, z), (x + 1, y + 1, z + 1), (x + 1, y, z + 1)]))
        for fid, verts3 in candidates:
            idx = len(raw_polys)
            pts2 = [proj(v) for v in verts3]
            raw_polys.append(pts2)
            raw_centers.append((sum(p[0] for p in pts2) / 4.0, sum(p[1] for p in pts2) / 4.0))
            face_ids.append(fid)
            for k in range(4):
                a, b = verts3[k], verts3[(k + 1) % 4]
                ekey = (a, b) if a < b else (b, a)
                edge_owners.setdefault(ekey, []).append(idx)

    raw_edges: set[tuple[int, int]] = set()
    edge_kinds_map: dict[tuple[int, int], int] = {}
    for owners in edge_owners.values():
        if len(owners) == 2:
            u, v = (owners[0], owners[1]) if owners[0] < owners[1] else (owners[1], owners[0])
            raw_edges.add((u, v))
            # Mark fold seams joining two different face orientations with edge_kind = 2
            edge_kinds_map[(u, v)] = 2 if face_ids[u] != face_ids[v] else 0

    return _finalize_board(
        name,
        raw_polys,
        raw_centers,
        raw_edges,
        face_ids=face_ids,
        edge_kinds_map=edge_kinds_map,
    )


def build_cube_board(size: int = 3) -> GraphBoard:
    """Build an isometric 3-face cube board of `3 * size**2` cells."""
    voxels = {(x, y, z) for x in range(size) for y in range(size) for z in range(size)}
    return _build_voxel_surface(voxels, f"cube-{size}")


def build_triple_cube(size: int = 2) -> GraphBoard:
    """Build three joined isometric cubes arranged in an L-cluster."""
    voxels: set[tuple[int, int, int]] = set()
    for bx, by, bz in ((0, 0, 0), (size, 0, 0), (0, size, 0)):
        for x in range(bx, bx + size):
            for y in range(by, by + size):
                for z in range(bz, bz + size):
                    voxels.add((x, y, z))
    return _build_voxel_surface(voxels, f"triple-cube-{size}")


def build_cube_stacks() -> GraphBoard:
    """Build a stepped 3D stack of isometric cubes."""
    voxels: set[tuple[int, int, int]] = set()
    for x in range(3):
        for y in range(3):
            voxels.add((x, y, 0))
    for x in range(2):
        for y in range(2):
            voxels.add((x, y, 1))
    voxels.add((0, 0, 2))
    return _build_voxel_surface(voxels, "cube-stacks")


def build_cubic_amoeba() -> GraphBoard:
    """Build an irregular organic cut-out 3D isometric cube."""
    voxels = {(x, y, z) for x in range(3) for y in range(3) for z in range(3)}
    for cutout in ((2, 2, 2), (2, 1, 2), (2, 2, 1), (0, 2, 2)):
        voxels.discard(cutout)
    return _build_voxel_surface(voxels, "cubic-amoeba")


def build_cube6_board(size: int = 2) -> GraphBoard:
    """Build a full closed 6-face rotatable 3D cube board of `6 * size**2` cells."""
    # Cube spans [-1, 1]^3 with origin at center.
    # Each face specifies (face_id, outward_normal, origin_corner, u_dir, v_dir)
    # ordered so u x v points outward (CCW from outside).
    face_defs: list[tuple[int, tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]] = [
        (0, (0, 0, 1), (-1, -1, 1), (1, 0, 0), (0, 1, 0)),     # +z front
        (1, (0, 0, -1), (1, -1, -1), (-1, 0, 0), (0, 1, 0)),   # -z back
        (2, (1, 0, 0), (1, -1, 1), (0, 0, -1), (0, 1, 0)),     # +x right
        (3, (-1, 0, 0), (-1, -1, -1), (0, 0, 1), (0, 1, 0)),   # -x left
        (4, (0, 1, 0), (-1, 1, 1), (1, 0, 0), (0, 0, -1)),     # +y top
        (5, (0, -1, 0), (-1, -1, -1), (1, 0, 0), (0, 0, 1)),   # -y bottom
    ]
    step = 2.0 / size

    def qkey(pt: tuple[float, float, float]) -> tuple[int, int, int]:
        return (round(pt[0] * 1000), round(pt[1] * 1000), round(pt[2] * 1000))

    polys3d: list[list[list[float]]] = []
    normals3d: list[list[float]] = []
    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    face_ids: list[int] = []
    edge_owners: dict[tuple[tuple[int, int, int], tuple[int, int, int]], list[int]] = {}

    for fid, norm, orig, udir, vdir in face_defs:
        for ui in range(size):
            for vi in range(size):
                verts3: list[tuple[float, float, float]] = []
                for du, dv in ((0, 0), (1, 0), (1, 1), (0, 1)):
                    su = (ui + du) * step
                    sv = (vi + dv) * step
                    verts3.append(
                        (
                            round(orig[0] + udir[0] * su + vdir[0] * sv, 4),
                            round(orig[1] + udir[1] * su + vdir[1] * sv, 4),
                            round(orig[2] + udir[2] * su + vdir[2] * sv, 4),
                        )
                    )
                idx = len(polys3d)
                polys3d.append([list(v) for v in verts3])
                normals3d.append([float(norm[0]), float(norm[1]), float(norm[2])])
                face_ids.append(fid)
                # Initial 2D placeholder projection (yaw/pitch recomputed live in player)
                pts2 = [(v[0] * 150.0, -v[1] * 150.0) for v in verts3]
                raw_polys.append(pts2)
                raw_centers.append((sum(p[0] for p in pts2) / 4.0, sum(p[1] for p in pts2) / 4.0))
                for k in range(4):
                    a, b = qkey(verts3[k]), qkey(verts3[(k + 1) % 4])
                    ek = (a, b) if a < b else (b, a)
                    edge_owners.setdefault(ek, []).append(idx)

    raw_edges: set[tuple[int, int]] = set()
    edge_kinds_map: dict[tuple[int, int], int] = {}
    for owners in edge_owners.values():
        if len(owners) == 2:
            u, v = (owners[0], owners[1]) if owners[0] < owners[1] else (owners[1], owners[0])
            raw_edges.add((u, v))
            edge_kinds_map[(u, v)] = 2 if face_ids[u] != face_ids[v] else 0

    edges = tuple(sorted(raw_edges))
    n = len(polys3d)
    adj_lists: list[list[int]] = [[] for _ in range(n)]
    for u, v in edges:
        adj_lists[u].append(v)
        adj_lists[v].append(u)
    return GraphBoard(
        name=f"cube6-{size}",
        polygons=tuple(tuple(p) for p in raw_polys),
        centers=tuple(raw_centers),
        edges=edges,
        adj=tuple(tuple(sorted(ns)) for ns in adj_lists),
        viewbox=(600.0, 600.0),
        face_ids=tuple(face_ids),
        edge_kinds=tuple(edge_kinds_map.get(e, 0) for e in edges),
        mesh3d={"polys3d": polys3d, "normals3d": normals3d},
    )


def verify_graph_solution(
    board: GraphBoard,
    sol: list[int],
    endpoints: dict[int, tuple[int, int]],
    fill_all: bool = True,
    forbid_self_touch: bool = True,
) -> tuple[bool, str]:
    n = board.num_cells
    if len(sol) != n:
        return False, "size_mismatch"
    if fill_all and any(v < 0 for v in sol):
        return False, "unfilled"
    for c, (s, e) in endpoints.items():
        if sol[s] != c or sol[e] != c:
            return False, f"endpoint_mismatch_c{c}"
    colors = {v for v in sol if v >= 0}
    for c in colors:
        cells = [i for i, v in enumerate(sol) if v == c]
        cell_set = set(cells)
        if c not in endpoints:
            return False, f"orphan_color_{c}"
        s, e = endpoints[c]
        if s not in cell_set or e not in cell_set:
            return False, f"missing_endpoint_c{c}"
        adj = {u: [v for v in board.adj[u] if v in cell_set] for u in cells}
        if any(len(ns) > 2 for ns in adj.values()):
            return False, f"branch_color_{c}"
        if len(adj[s]) != 1 or len(adj[e]) != 1:
            return False, f"bad_endpoint_deg_{c}"
        for u in cells:
            if u != s and u != e and len(adj[u]) != 2:
                return False, f"bad_mid_deg_{c}"
        # Connectivity
        seen = {s}
        stack = [s]
        while stack:
            cur = stack.pop()
            for nxt in adj[cur]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        if len(seen) != len(cells):
            return False, f"disconnected_c{c}"
    if forbid_self_touch:
        # Already guaranteed when every cell has degree 2 (endpoints 1) in induced subgraph!
        pass
    return True, "ok"


def generate_graph_puzzle(
    board: GraphBoard,
    num_colors: int,
    forbid_self_touch: bool,
    rng: random.Random,
    min_path_len: int = 3,
    max_nodes: int = 40000,
) -> tuple[list[int], dict[int, tuple[int, int]]] | None:
    """Partition all cells of `board` into `num_colors` self-touch-free paths."""
    n = board.num_cells
    adj = board.adj
    if num_colors < 1 or n < num_colors * min_path_len:
        return None
    grid = [-1] * n
    paths: list[list[int]] = []
    nodes = 0
    capped = False

    def touches_same_color(u: int, c: int, prev: int) -> bool:
        if not forbid_self_touch:
            return False
        for v in adj[u]:
            if v != prev and grid[v] == c:
                return True
        return False

    def pick_start() -> int:
        best_deg = 99
        cands: list[int] = []
        for u in range(n):
            if grid[u] != -1:
                continue
            deg = sum(1 for v in adj[u] if grid[v] == -1)
            if deg < best_deg:
                best_deg = deg
                cands = [u]
            elif deg == best_deg:
                cands.append(u)
        return cands[int(rng.random() * len(cands))] if cands else -1

    def extend_path(c: int, path: list[int], remaining: int) -> bool:
        nonlocal nodes, capped
        if capped:
            return False
        nodes += 1
        if nodes > max_nodes:
            capped = True
            return False
        cur_len = len(path)
        colors_left = num_colors - 1 - c
        min_rem_needed = colors_left * min_path_len
        if colors_left == 0:
            if remaining == 0 and cur_len >= min_path_len:
                paths.append(path[:])
                return True
            if remaining == 0:
                return False
        if cur_len >= min_path_len and remaining >= min_rem_needed:
            if cur_len >= max(min_path_len, (n // num_colors) - 1) or rng.random() < 0.35:
                paths.append(path[:])
                if build_color(c + 1, remaining):
                    return True
                paths.pop()
        if remaining <= min_rem_needed:
            return False
        # Quick dead-end check: reject if any empty cell has 0 empty neighbors
        # and is not adjacent to current path head (except the last cell we're filling).
        if remaining > 1:
            head_nbrs = set(adj[path[-1]])
            for w in range(n):
                if grid[w] == -1 and w not in head_nbrs:
                    if not any(grid[z] == -1 for z in adj[w]):
                        return False
        u = path[-1]
        choices = [v for v in adj[u] if grid[v] == -1 and not touches_same_color(v, c, u)]
        if not choices:
            return False
        # Warnsdorff ordering (with random tie-break): visit constrained cells first.
        choices.sort(key=lambda v: (sum(1 for w in adj[v] if grid[w] == -1), rng.random()))
        for v in choices:
            grid[v] = c
            path.append(v)
            if extend_path(c, path, remaining - 1):
                return True
            path.pop()
            grid[v] = -1
        return False

    def build_color(c: int, remaining: int) -> bool:
        if c == num_colors:
            return remaining == 0
        start = pick_start()
        if start < 0:
            return False
        grid[start] = c
        ok = extend_path(c, [start], remaining - 1)
        if not ok:
            grid[start] = -1
        return ok

    if not build_color(0, n):
        return None
    sol = [-1] * n
    eps: dict[int, tuple[int, int]] = {}
    for c, p in enumerate(paths):
        for u in p:
            sol[u] = c
        eps[c] = (p[0], p[-1])
    return sol, eps


def _at_least_k(lits: list[int], k: int) -> list[list[int]]:
    from itertools import combinations

    if k <= 0:
        return []
    n = len(lits)
    if k > n:
        return [[]]
    return [list(comb) for comb in combinations(lits, n - k + 1)]


def _at_most_k(lits: list[int], k: int) -> list[list[int]]:
    from itertools import combinations

    if k >= len(lits):
        return []
    return [[-v for v in comb] for comb in combinations(lits, k + 1)]


def solve_graph_puzzle_sat(
    board: GraphBoard,
    endpoints: dict[int, tuple[int, int]],
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    max_solutions: int = 2,
    solver_name: str = "cadical195",
) -> tuple[list[list[int]], bool]:
    """Solve any GraphBoard puzzle using python-sat with lazy cycle elimination."""
    from pysat.solvers import Solver

    n = board.num_cells
    orig_colors = sorted(endpoints.keys())
    num_colors = len(orig_colors)
    ep_color: dict[int, int] = {}
    for ci, orig_c in enumerate(orig_colors):
        s, e = endpoints[orig_c]
        ep_color[s] = ci
        ep_color[e] = ci

    next_var = 1

    def new_var() -> int:
        nonlocal next_var
        v = next_var
        next_var += 1
        return v

    x = [[new_var() for _ in range(num_colors)] for _ in range(n)]
    edge_var: dict[tuple[int, int], int] = {}
    inc: list[list[int]] = [[] for _ in range(n)]
    for u, v in board.edges:
        ev = new_var()
        edge_var[(u, v)] = ev
        inc[u].append(ev)
        inc[v].append(ev)

    clauses: list[list[int]] = []
    for i in range(n):
        xi = x[i]
        fixed_c = ep_color.get(i)
        if fixed_c is not None:
            for c in range(num_colors):
                clauses.append([xi[c] if c == fixed_c else -xi[c]])
        else:
            for c1 in range(num_colors):
                for c2 in range(c1 + 1, num_colors):
                    clauses.append([-xi[c1], -xi[c2]])
            if fill_all:
                clauses.append(list(xi))

    for i in range(n):
        if i in ep_color:
            clauses.extend(_at_least_k(inc[i], 1))
            clauses.extend(_at_most_k(inc[i], 1))
        elif fill_all:
            clauses.extend(_at_least_k(inc[i], 2))
            clauses.extend(_at_most_k(inc[i], 2))
        else:
            for ev in inc[i]:
                clauses.append([-ev, *x[i]])
            clauses.extend(_at_most_k(inc[i], 2))

    for (u, v), ev in edge_var.items():
        xu, xv = x[u], x[v]
        for c in range(num_colors):
            clauses.append([-ev, -xu[c], xv[c]])
            clauses.append([-ev, xu[c], -xv[c]])
            if forbid_self_touch:
                clauses.append([-xu[c], -xv[c], ev])

    try:
        sat = Solver(name=solver_name, bootstrap_with=clauses)
    except Exception:
        sat = Solver(name="g4", bootstrap_with=clauses)

    solutions: list[list[int]] = []
    try:
        while len(solutions) < max_solutions:
            if not sat.solve():
                break
            model = sat.get_model()
            assert model is not None
            pos = {v for v in model if v > 0}
            active_edges = [(u, v) for (u, v), ev in edge_var.items() if ev in pos]
            # Check for disconnected cycles.
            e_adj: list[list[int]] = [[] for _ in range(n)]
            for u, v in active_edges:
                e_adj[u].append(v)
                e_adj[v].append(u)
            visited = [False] * n
            cycles: list[list[tuple[int, int]]] = []
            for start in range(n):
                if visited[start] or not e_adj[start]:
                    continue
                comp: list[int] = []
                stack = [start]
                visited[start] = True
                while stack:
                    cur = stack.pop()
                    comp.append(cur)
                    for nxt in e_adj[cur]:
                        if not visited[nxt]:
                            visited[nxt] = True
                            stack.append(nxt)
                if not any(u in ep_color for u in comp):
                    comp_set = set(comp)
                    cyc_edges = [(u, v) for u, v in active_edges if u in comp_set and v in comp_set]
                    cycles.append(cyc_edges)
            if cycles:
                for cyc in cycles:
                    sat.add_clause([-edge_var[e] for e in cyc])
                continue
            sol = [-1] * n
            for i in range(n):
                for ci in range(num_colors):
                    if x[i][ci] in pos:
                        sol[i] = orig_colors[ci]
                        break
            solutions.append(sol)
            block: list[int] = []
            for i in range(n):
                for ci in range(num_colors):
                    lit = x[i][ci]
                    block.append(-lit if lit in pos else lit)
            sat.add_clause(block)
    finally:
        sat.delete()
    return solutions, False


def export_graph_pack(
    title: str,
    levels: list[tuple[GraphBoard, list[int], dict[int, tuple[int, int]]]],
    fill_all: bool = True,
    forbid_self_touch: bool = True,
) -> dict[str, Any]:
    """Serialize graph-shape levels into `openflow-graph-v1` JSON."""
    out_levels: list[dict[str, Any]] = []
    for board, sol, eps in levels:
        entry: dict[str, Any] = {
            "shape": board.name,
            "viewbox": list(board.viewbox),
            "polygons": [[list(pt) for pt in poly] for poly in board.polygons],
            "centers": [list(c) for c in board.centers],
            "edges": [list(e) for e in board.edges],
            "num_colors": len(eps),
            "endpoints": {str(c): [s, e] for c, (s, e) in sorted(eps.items())},
            "sol": sol,
        }
        if board.face_ids is not None:
            entry["face_ids"] = list(board.face_ids)
        if board.edge_kinds is not None:
            entry["edge_kinds"] = list(board.edge_kinds)
        if board.mesh3d is not None:
            entry["mesh3d"] = board.mesh3d
        out_levels.append(entry)
    return {
        "format": "openflow-graph-v1",
        "title": title,
        "fill_all": fill_all,
        "forbid_self_touch": forbid_self_touch,
        "levels": out_levels,
    }
