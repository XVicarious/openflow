"""General graph/polygon board engine for non-grid path puzzles.

Runtime is pure stdlib; optional `python-sat` is used only in `solve_graph_puzzle_sat`.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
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
    layer_z: tuple[int, ...] | None = None
    required_edges: tuple[int, ...] | None = None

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


def hex_axial_coords(radius: int) -> list[tuple[int, int]]:
    """Return pointy-top axial (q, r) coordinates in the same order as `build_hex_board`."""
    coords: list[tuple[int, int]] = []
    for q in range(-radius, radius + 1):
        r1 = max(-radius, -q - radius)
        r2 = min(radius, -q + radius)
        for r in range(r1, r2 + 1):
            coords.append((q, r))
    return coords


def canon_hex_d6(values: list[int], radius: int) -> tuple[int, ...]:
    """Canonicalize a hex-board cell array under D6 symmetry (12 rotations/reflections) and color relabeling."""
    coords = hex_axial_coords(radius)
    idx_map = {qr: i for i, qr in enumerate(coords)}

    def relabel(seq: list[int]) -> tuple[int, ...]:
        remap: dict[int, int] = {}
        nxt = 0
        out: list[int] = []
        for v in seq:
            if v < 0:
                out.append(v)
            else:
                if v not in remap:
                    remap[v] = nxt
                    nxt += 1
                out.append(remap[v])
        return tuple(out)

    best: tuple[int, ...] | None = None
    for reflect in (False, True):
        for rot in range(6):
            mapped: list[int] = []
            for q, r in coords:
                x, y, z = q, -q - r, r
                if reflect:
                    x, y = y, x
                for _ in range(rot):
                    x, y, z = -z, -x, -y
                mapped.append(values[idx_map[(x, z)]])
            cand = relabel(mapped)
            if best is None or cand < best:
                best = cand
    assert best is not None
    return best


def build_hex_board(radius: int = 2) -> GraphBoard:
    """Build a pointy-top hexagonal honeycomb of the given axial radius."""
    coords = hex_axial_coords(radius)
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


def _finalize_mesh3d_board(
    name: str,
    polys3d: list[list[list[float]]],
    normals3d: list[list[float]],
    raw_polys: list[list[Point]],
    raw_centers: list[Point],
    face_ids: list[int],
    raw_edges: set[tuple[int, int]],
    edge_kinds_map: dict[tuple[int, int], int],
    default_edge_kind: int = 0,
    viewbox: tuple[float, float] = (600.0, 600.0),
) -> GraphBoard:
    """Shared finalizer for rotatable 3D surface `GraphBoard` builders."""
    edges = tuple(sorted(raw_edges))
    n = len(polys3d)
    adj_lists: list[list[int]] = [[] for _ in range(n)]
    for u, v in edges:
        adj_lists[u].append(v)
        adj_lists[v].append(u)
    return GraphBoard(
        name=name,
        polygons=tuple(tuple(p) for p in raw_polys),
        centers=tuple(raw_centers),
        edges=edges,
        adj=tuple(tuple(sorted(ns)) for ns in adj_lists),
        viewbox=viewbox,
        face_ids=tuple(face_ids),
        edge_kinds=tuple(edge_kinds_map.get(e, default_edge_kind) for e in edges),
        mesh3d={"polys3d": polys3d, "normals3d": normals3d},
    )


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

    return _finalize_mesh3d_board(
        f"cube6-{size}",
        polys3d,
        normals3d,
        raw_polys,
        raw_centers,
        face_ids,
        raw_edges,
        edge_kinds_map,
        default_edge_kind=0,
    )


def _subdivide_triangle(
    a: tuple[float, float, float],
    b: tuple[float, float, float],
    c: tuple[float, float, float],
) -> list[list[tuple[float, float, float]]]:
    def mid(p: tuple[float, float, float], q: tuple[float, float, float]) -> tuple[float, float, float]:
        return ((p[0] + q[0]) * 0.5, (p[1] + q[1]) * 0.5, (p[2] + q[2]) * 0.5)

    ab, bc, ca = mid(a, b), mid(b, c), mid(c, a)
    return [[a, ab, ca], [ab, b, bc], [ca, bc, c], [ab, bc, ca]]


def _build_polyhedron_board(
    name: str,
    faces: list[tuple[int, list[tuple[float, float, float]]]],
    target_r: float = 1.48,
) -> GraphBoard:
    """Build a closed rotatable 3D polyhedron GraphBoard from parent-tagged face loops."""
    # Scale vertices uniformly so max vertex radius matches target_r.
    max_r = max(
        math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
        for _, f in faces
        for v in f
    )
    scale = target_r / max(max_r, 1e-6)

    def qkey(pt: tuple[float, float, float]) -> tuple[int, int, int]:
        return (round(pt[0] * 1000), round(pt[1] * 1000), round(pt[2] * 1000))

    polys3d: list[list[list[float]]] = []
    normals3d: list[list[float]] = []
    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    face_ids: list[int] = []
    edge_owners: dict[tuple[tuple[int, int, int], tuple[int, int, int]], list[int]] = {}

    for fid, raw_verts in faces:
        verts = [(round(v[0] * scale, 4), round(v[1] * scale, 4), round(v[2] * scale, 4)) for v in raw_verts]
        cx = sum(v[0] for v in verts) / len(verts)
        cy = sum(v[1] for v in verts) / len(verts)
        cz = sum(v[2] for v in verts) / len(verts)
        ux, uy, uz = verts[1][0] - verts[0][0], verts[1][1] - verts[0][1], verts[1][2] - verts[0][2]
        vx, vy, vz = verts[2][0] - verts[0][0], verts[2][1] - verts[0][1], verts[2][2] - verts[0][2]
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        nlen = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        nx, ny, nz = nx / nlen, ny / nlen, nz / nlen
        if nx * cx + ny * cy + nz * cz < 0:
            nx, ny, nz = -nx, -ny, -nz
            verts = list(reversed(verts))
        idx = len(polys3d)
        polys3d.append([list(v) for v in verts])
        normals3d.append([round(nx, 5), round(ny, 5), round(nz, 5)])
        face_ids.append(fid)
        pts2 = [(v[0] * 150.0, -v[1] * 150.0) for v in verts]
        raw_polys.append(pts2)
        raw_centers.append((sum(p[0] for p in pts2) / len(pts2), sum(p[1] for p in pts2) / len(pts2)))
        k_len = len(verts)
        for k in range(k_len):
            a, b = qkey(verts[k]), qkey(verts[(k + 1) % k_len])
            ek = (a, b) if a < b else (b, a)
            edge_owners.setdefault(ek, []).append(idx)

    raw_edges: set[tuple[int, int]] = set()
    edge_kinds_map: dict[tuple[int, int], int] = {}
    for owners in edge_owners.values():
        if len(owners) == 2:
            u, v = (owners[0], owners[1]) if owners[0] < owners[1] else (owners[1], owners[0])
            raw_edges.add((u, v))
            edge_kinds_map[(u, v)] = 2 if face_ids[u] != face_ids[v] else 0

    return _finalize_mesh3d_board(
        name,
        polys3d,
        normals3d,
        raw_polys,
        raw_centers,
        face_ids,
        raw_edges,
        edge_kinds_map,
        default_edge_kind=0,
    )


def build_tetrahedron_board(subdiv: int = 1) -> GraphBoard:
    """Build a rotatable tetrahedron (`4 * 4**subdiv` triangular cells)."""
    verts = [(1.0, 1.0, 1.0), (1.0, -1.0, -1.0), (-1.0, 1.0, -1.0), (-1.0, -1.0, 1.0)]
    tris = [(0, 1, 2), (0, 2, 3), (0, 3, 1), (1, 3, 2)]
    faces: list[tuple[int, list[tuple[float, float, float]]]] = []
    for fid, (i, j, k) in enumerate(tris):
        cur = [[verts[i], verts[j], verts[k]]]
        for _ in range(subdiv):
            nxt: list[list[tuple[float, float, float]]] = []
            for a, b, c in cur:
                nxt.extend(_subdivide_triangle(a, b, c))
            cur = nxt
        for t in cur:
            faces.append((fid, t))
    return _build_polyhedron_board(f"tetra-s{subdiv}", faces, target_r=1.55)


def build_octahedron_board(subdiv: int = 1) -> GraphBoard:
    """Build a rotatable octahedron (`8 * 4**subdiv` triangular cells)."""
    verts = [
        (1.0, 0.0, 0.0), (-1.0, 0.0, 0.0),
        (0.0, 1.0, 0.0), (0.0, -1.0, 0.0),
        (0.0, 0.0, 1.0), (0.0, 0.0, -1.0),
    ]
    tris = [
        (0, 2, 4), (2, 1, 4), (1, 3, 4), (3, 0, 4),
        (2, 0, 5), (1, 2, 5), (3, 1, 5), (0, 3, 5),
    ]
    faces: list[tuple[int, list[tuple[float, float, float]]]] = []
    for fid, (i, j, k) in enumerate(tris):
        cur = [[verts[i], verts[j], verts[k]]]
        for _ in range(subdiv):
            nxt: list[list[tuple[float, float, float]]] = []
            for a, b, c in cur:
                nxt.extend(_subdivide_triangle(a, b, c))
            cur = nxt
        for t in cur:
            faces.append((fid, t))
    return _build_polyhedron_board(f"octa-s{subdiv}", faces, target_r=1.52)


def build_dodecahedron_board() -> GraphBoard:
    """Build a rotatable 12-face regular dodecahedron (pentagonal cells)."""
    phi = (1.0 + math.sqrt(5.0)) / 2.0
    inv = 1.0 / phi
    verts = [
        (sx, sy, sz) for sx in (-1.0, 1.0) for sy in (-1.0, 1.0) for sz in (-1.0, 1.0)
    ] + [
        (0.0, sy * inv, sz * phi) for sy in (-1.0, 1.0) for sz in (-1.0, 1.0)
    ] + [
        (sx * inv, sy * phi, 0.0) for sx in (-1.0, 1.0) for sy in (-1.0, 1.0)
    ] + [
        (sx * phi, 0.0, sz * inv) for sx in (-1.0, 1.0) for sz in (-1.0, 1.0)
    ]
    # Find the 12 pentagonal face planes from edge graph (shortest nonzero distance).
    n = len(verts)
    edge_len = 2.0 * inv
    tol = 0.05
    adj: list[list[int]] = [[] for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            d = math.dist(verts[i], verts[j])
            if abs(d - edge_len) < tol:
                adj[i].append(j)
                adj[j].append(i)
    # Collect unique 5-cycles that are coplanar (regular faces).
    seen_sets: set[frozenset[int]] = set()
    faces: list[tuple[int, list[tuple[float, float, float]]]] = []

    def dist_to_plane(p: tuple[float, float, float], nvec: tuple[float, float, float], d0: float) -> float:
        return abs(p[0] * nvec[0] + p[1] * nvec[1] + p[2] * nvec[2] - d0)

    def dfs(start: int, path: list[int]) -> None:
        if len(path) == 5:
            if start in adj[path[-1]]:
                fs = frozenset(path)
                if fs not in seen_sets:
                    a, b, c = verts[path[0]], verts[path[1]], verts[path[2]]
                    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
                    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
                    nx = uy * vz - uz * vy
                    ny = uz * vx - ux * vz
                    nz = ux * vy - uy * vx
                    nlen = math.sqrt(nx * nx + ny * ny + nz * nz)
                    if nlen > 1e-6:
                        nv = (nx / nlen, ny / nlen, nz / nlen)
                        d0 = a[0] * nv[0] + a[1] * nv[1] + a[2] * nv[2]
                        if all(dist_to_plane(verts[idx], nv, d0) < 0.05 for idx in path):
                            seen_sets.add(fs)
                            faces.append((len(faces), [verts[idx] for idx in path]))
            return
        cur = path[-1]
        for nxt in adj[cur]:
            if nxt > start and nxt not in path:
                dfs(start, path + [nxt])

    for i in range(n):
        dfs(i, [i])
    return _build_polyhedron_board("dodecahedron", faces, target_r=1.48)


    for i in range(n):
        dfs(i, [i])
    return _build_polyhedron_board("dodecahedron", faces, target_r=1.48)


def build_torus3d_board(major_segs: int = 8, minor_segs: int = 5, R: float = 1.05, r: float = 0.44) -> GraphBoard:
    """Build a closed rotatable 3D torus donut (`major_segs * minor_segs` quad cells)."""
    def pt(u: int, v: int) -> tuple[float, float, float]:
        theta = 2.0 * math.pi * (u % major_segs) / major_segs
        phi = 2.0 * math.pi * (v % minor_segs) / minor_segs
        rr = R + r * math.cos(phi)
        return (rr * math.cos(theta), r * math.sin(phi), rr * math.sin(theta))

    polys3d: list[list[list[float]]] = []
    normals3d: list[list[float]] = []
    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    face_ids: list[int] = []
    edges: set[tuple[int, int]] = set()
    edge_kinds_map: dict[tuple[int, int], int] = {}

    for u in range(major_segs):
        for v in range(minor_segs):
            idx = u * minor_segs + v
            verts = [pt(u, v), pt(u + 1, v), pt(u + 1, v + 1), pt(u, v + 1)]
            tm = 2.0 * math.pi * (u + 0.5) / major_segs
            pm = 2.0 * math.pi * (v + 0.5) / minor_segs
            nx = math.cos(pm) * math.cos(tm)
            ny = math.sin(pm)
            nz = math.cos(pm) * math.sin(tm)
            polys3d.append([[round(x, 4), round(y, 4), round(z, 4)] for x, y, z in verts])
            normals3d.append([round(nx, 5), round(ny, 5), round(nz, 5)])
            face_ids.append(u % 3)
            pts2 = [(x * 150.0, -y * 150.0) for x, y, _ in verts]
            raw_polys.append(pts2)
            raw_centers.append((sum(p[0] for p in pts2) / 4.0, sum(p[1] for p in pts2) / 4.0))
            u_next = ((u + 1) % major_segs) * minor_segs + v
            v_next = u * minor_segs + ((v + 1) % minor_segs)
            for nb in (u_next, v_next):
                e = (min(idx, nb), max(idx, nb))
                edges.add(e)
                edge_kinds_map[e] = 2

    return _finalize_mesh3d_board(
        f"torus3d-{major_segs}x{minor_segs}",
        polys3d,
        normals3d,
        raw_polys,
        raw_centers,
        face_ids,
        edges,
        edge_kinds_map,
        default_edge_kind=2,
    )


def build_oval_board(rings: int = 2, sectors: int = 12, stretch_x: float = 1.65) -> GraphBoard:
    """Build an elliptical/oval concentric track of annular wedge cells."""
    r_base = 0.75
    r_step = 0.72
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
            am = (a0 + a1) / 2.0
            poly = _wedge_poly(0.0, 0.0, r_in, r_out, a0, a1, arc_steps=5)
            raw_polys.append([(x * stretch_x, y) for x, y in poly])
            raw_centers.append((r_mid * math.cos(am) * stretch_x, r_mid * math.sin(am)))
    for ri in range(rings):
        for si in range(sectors):
            u = ri * sectors + si
            v_next = ri * sectors + ((si + 1) % sectors)
            edges.add((min(u, v_next), max(u, v_next)))
            if ri + 1 < rings:
                v_out = (ri + 1) * sectors + si
                edges.add((min(u, v_out), max(u, v_out)))
    return _finalize_board(f"oval-{rings}x{sectors}", raw_polys, raw_centers, edges)


def build_star_board(points: int = 6) -> GraphBoard:
    """Build a star-shaped polygon board: central polygon + inner ring + outer star tips."""
    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    edges: set[tuple[int, int]] = set()
    r_hub = 0.9
    r_mid = 1.75
    r_tip = 2.85
    # Cell 0: central regular `points`-gon
    hub_poly = [
        (r_hub * math.cos(2 * math.pi * k / points - math.pi / 2), r_hub * math.sin(2 * math.pi * k / points - math.pi / 2))
        for k in range(points)
    ]
    raw_polys.append(hub_poly)
    raw_centers.append((0.0, 0.0))
    # Ring 1: `points` inner trapezoids (indices 1..points)
    for k in range(points):
        a0 = 2 * math.pi * k / points - math.pi / 2
        a1 = 2 * math.pi * (k + 1) / points - math.pi / 2
        am = (a0 + a1) / 2
        p0 = (r_hub * math.cos(a0), r_hub * math.sin(a0))
        p1 = (r_hub * math.cos(a1), r_hub * math.sin(a1))
        p2 = (r_mid * math.cos(a1), r_mid * math.sin(a1))
        p3 = (r_mid * math.cos(a0), r_mid * math.sin(a0))
        raw_polys.append([p0, p1, p2, p3])
        rc = (r_hub + r_mid) * 0.5
        raw_centers.append((rc * math.cos(am), rc * math.sin(am)))
        edges.add((0, 1 + k))
        edges.add((min(1 + k, 1 + (k + 1) % points), max(1 + k, 1 + (k + 1) % points)))
    # Ring 2: `points` triangular star points (indices points+1..2*points)
    for k in range(points):
        a0 = 2 * math.pi * k / points - math.pi / 2
        a1 = 2 * math.pi * (k + 1) / points - math.pi / 2
        am = (a0 + a1) / 2
        p0 = (r_mid * math.cos(a0), r_mid * math.sin(a0))
        p1 = (r_mid * math.cos(a1), r_mid * math.sin(a1))
        tip = (r_tip * math.cos(am), r_tip * math.sin(am))
        raw_polys.append([p0, p1, tip])
        raw_centers.append(((p0[0] + p1[0] + tip[0]) / 3.0, (p0[1] + p1[1] + tip[1]) / 3.0))
        edges.add((1 + k, points + 1 + k))
    return _finalize_board(f"star-{points}", raw_polys, raw_centers, edges)


def build_diamond_tiling_board(rows: int = 4, cols: int = 4) -> GraphBoard:
    """Build a rhombic/diamond grid board with staggered diamond cells."""
    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    idx_map: dict[tuple[int, int], int] = {}
    for r in range(rows):
        for c in range(cols):
            cx = c * 2.0 + (1.0 if r % 2 else 0.0)
            cy = r * 1.0
            idx_map[(r, c)] = len(raw_polys)
            raw_polys.append([(cx, cy - 1.0), (cx + 1.0, cy), (cx, cy + 1.0), (cx - 1.0, cy)])
            raw_centers.append((cx, cy))
    edges: set[tuple[int, int]] = set()
    for (r, c), u in idx_map.items():
        if r % 2 == 0:
            nbrs = ((r - 1, c - 1), (r - 1, c), (r + 1, c - 1), (r + 1, c))
        else:
            nbrs = ((r - 1, c), (r - 1, c + 1), (r + 1, c), (r + 1, c + 1))
        for nr, nc in nbrs:
            v = idx_map.get((nr, nc))
            if v is not None and u < v:
                edges.add((u, v))
    return _finalize_board(f"rhombic-{rows}x{cols}", raw_polys, raw_centers, edges)


def build_celtic_knot_board() -> tuple[GraphBoard, list[tuple[int, int, int, int, int]]]:
    """Build a 2-ring woven Celtic knot topology with crossing bridge metadata."""
    b = build_oval_board(rings=2, sectors=8, stretch_x=1.45)
    # Mark two opposite outer-inner pairs as crossing bridge cells (node, a1, a2, b1, b2)
    bridges: list[tuple[int, int, int, int, int]] = []
    for si in (0, 4):
        u = si
        a1 = (si - 1) % 8
        a2 = (si + 1) % 8
        b1 = 8 + si
        b2 = (si + 4) % 8
        bridges.append((u, a1, a2, b1, b2))
    return b, bridges


def build_capsule_board(sectors: int = 12, straight_len: int = 3) -> GraphBoard:
    """Build a stadium/capsule 2-track loop board (straightaways + semicircular ends)."""
    assert sectors % 2 == 0
    half_s = sectors // 2
    r_in, r_step = 0.85, 0.72
    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    edges: set[tuple[int, int]] = set()
    half_w = straight_len * 0.55

    # Build 2 concentric closed loops (ri=0 inner, ri=1 outer).
    per_ring = 2 * straight_len + sectors
    for ri in range(2):
        ri_in = r_in + ri * r_step
        ri_out = ri_in + r_step
        ri_mid = (ri_in + ri_out) * 0.5
        # Top straight (left -> right)
        for k in range(straight_len):
            x0 = -half_w + (2 * half_w) * (k / straight_len)
            x1 = -half_w + (2 * half_w) * ((k + 1) / straight_len)
            raw_polys.append([(x0, -ri_out), (x1, -ri_out), (x1, -ri_in), (x0, -ri_in)])
            raw_centers.append(((x0 + x1) * 0.5, -ri_mid))
        # Right semicircle (-pi/2 -> +pi/2)
        for k in range(half_s):
            a0 = -math.pi * 0.5 + math.pi * (k / half_s)
            a1 = -math.pi * 0.5 + math.pi * ((k + 1) / half_s)
            am = (a0 + a1) * 0.5
            raw_polys.append(_wedge_poly(half_w, 0.0, ri_in, ri_out, a0, a1, arc_steps=4))
            raw_centers.append((half_w + ri_mid * math.cos(am), ri_mid * math.sin(am)))
        # Bottom straight (right -> left)
        for k in range(straight_len):
            x0 = half_w - (2 * half_w) * (k / straight_len)
            x1 = half_w - (2 * half_w) * ((k + 1) / straight_len)
            raw_polys.append([(x0, ri_in), (x1, ri_in), (x1, ri_out), (x0, ri_out)])
            raw_centers.append(((x0 + x1) * 0.5, ri_mid))
        # Left semicircle (+pi/2 -> +3pi/2)
        for k in range(half_s):
            a0 = math.pi * 0.5 + math.pi * (k / half_s)
            a1 = math.pi * 0.5 + math.pi * ((k + 1) / half_s)
            am = (a0 + a1) * 0.5
            raw_polys.append(_wedge_poly(-half_w, 0.0, ri_in, ri_out, a0, a1, arc_steps=4))
            raw_centers.append((-half_w + ri_mid * math.cos(am), ri_mid * math.sin(am)))

    for ri in range(2):
        base = ri * per_ring
        for i in range(per_ring):
            u = base + i
            v = base + ((i + 1) % per_ring)
            edges.add((min(u, v), max(u, v)))
            if ri == 0:
                vo = per_ring + i
                edges.add((min(u, vo), max(u, vo)))
    return _finalize_board(f"capsule-{straight_len}-{sectors}", raw_polys, raw_centers, edges)


def build_trihex_board() -> GraphBoard:
    """Build a Kagome/trihex tiling: central hexagon surrounded by alternating triangles & hexagons."""
    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    edges: set[tuple[int, int]] = set()
    # Hex side length = 1.0, circumradius = 1.0, apothem = sqrt(3)/2
    sqrt3 = math.sqrt(3.0)
    # Place 1 center hex + 6 surrounding triangles + 6 outer hexes sharing edges with the triangles.
    def hex_poly(cx: float, cy: float) -> list[Point]:
        return [(cx + math.cos(math.radians(60 * k)), cy + math.sin(math.radians(60 * k))) for k in range(6)]

    raw_polys.append(hex_poly(0.0, 0.0))
    raw_centers.append((0.0, 0.0))
    # 6 triangles attached to the 6 edges of the center hex
    tri_ids: list[int] = []
    for k in range(6):
        a0 = math.radians(60 * k)
        a1 = math.radians(60 * (k + 1))
        p0 = (math.cos(a0), math.sin(a0))
        p1 = (math.cos(a1), math.sin(a1))
        am = (a0 + a1) * 0.5
        apex = ((sqrt3) * math.cos(am), (sqrt3) * math.sin(am))
        tid = len(raw_polys)
        raw_polys.append([p0, p1, apex])
        raw_centers.append(((p0[0] + p1[0] + apex[0]) / 3.0, (p0[1] + p1[1] + apex[1]) / 3.0))
        tri_ids.append(tid)
        edges.add((0, tid))
    # 6 outer hexagons nestled between adjacent triangles (distance 2 from origin along vertex angles)
    outer_ids: list[int] = []
    for k in range(6):
        ang = math.radians(60 * k)
        cx = 2.0 * math.cos(ang)
        cy = 2.0 * math.sin(ang)
        hid = len(raw_polys)
        raw_polys.append(hex_poly(cx, cy))
        raw_centers.append((cx, cy))
        outer_ids.append(hid)
        edges.add((min(tri_ids[k], hid), max(tri_ids[k], hid)))
        t_prev = tri_ids[(k - 1) % 6]
        edges.add((min(t_prev, hid), max(t_prev, hid)))
    return _finalize_board("trihex-13", raw_polys, raw_centers, edges)


def build_quatrefoil_overpass_board() -> GraphBoard:
    """Build a 2-layer 4-lobe clover/quatrefoil knot with central `layer_z` overpasses."""
    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    layer_z: list[int] = []
    edges: set[tuple[int, int]] = set()
    edge_kinds_map: dict[tuple[int, int], int] = {}

    def add_rect(x: float, y: float, w: float, h: float, z: int) -> int:
        idx = len(raw_polys)
        raw_polys.append([(x, y), (x + w, y), (x + w, y + h), (x, y + h)])
        raw_centers.append((x + w * 0.5, y + h * 0.5))
        layer_z.append(z)
        return idx

    # Two concentric crossing loops: horizontal (underpass) and vertical (overpass) + 4 lobe arcs.
    h_row = [add_rect(float(x), 2.5, 1.0, 1.0, 0) for x in range(6)]
    for i in range(5):
        edges.add((h_row[i], h_row[i + 1]))
    v_col = [add_rect(2.5, float(y), 1.0, 1.0, 1 if y in (2, 3) else 0) for y in range(6)]
    for i in range(5):
        edges.add((v_col[i], v_col[i + 1]))
    # Connect outer ends into a 4-lobe quatrefoil frame
    lobe_defs = [
        (0.0, 0.0, h_row[0], v_col[0], [(0.0, 1.5), (0.0, 0.5), (1.0, 0.0), (1.5, 0.0)]),
        (5.0, 0.0, h_row[5], v_col[0], [(5.0, 1.5), (5.0, 0.5), (4.0, 0.0), (3.5, 0.0)]),
        (0.0, 5.0, h_row[0], v_col[5], [(0.0, 3.5), (0.0, 4.5), (1.0, 5.0), (1.5, 5.0)]),
        (5.0, 5.0, h_row[5], v_col[5], [(5.0, 3.5), (5.0, 4.5), (4.0, 5.0), (3.5, 5.0)]),
    ]
    for _lx, _ly, h_end, v_end, pts in lobe_defs:
        prev = h_end
        for px, py in pts:
            cur = add_rect(px, py, 1.0, 1.0, 0)
            edges.add((min(prev, cur), max(prev, cur)))
            prev = cur
        edges.add((min(prev, v_end), max(prev, v_end)))

    for u, v in edges:
        if layer_z[u] != layer_z[v]:
            edge_kinds_map[(u, v)] = 2
    base = _finalize_board("quatrefoil-overpass", raw_polys, raw_centers, edges, edge_kinds_map=edge_kinds_map)
    return GraphBoard(
        name=base.name,
        polygons=base.polygons,
        centers=base.centers,
        edges=base.edges,
        adj=base.adj,
        viewbox=base.viewbox,
        face_ids=base.face_ids,
        edge_kinds=base.edge_kinds,
        mesh3d=base.mesh3d,
        layer_z=tuple(layer_z),
    )


def build_overpass_weave_board() -> GraphBoard:
    """Build an original 2-layer woven cross/knot board using separate `layer_z` nodes.

    A horizontal strip (`layer_z=0` underpass in the center) and a vertical strip
    (`layer_z=1` overpass in the center) cross over each other without sharing a node.
    An outer ring links all four arms so flows can weave both over and under.
    """
    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    layer_z: list[int] = []
    edges: set[tuple[int, int]] = set()
    edge_kinds_map: dict[tuple[int, int], int] = {}

    def add_rect(x: float, y: float, w: float, h: float, z: int) -> int:
        idx = len(raw_polys)
        raw_polys.append([(x, y), (x + w, y), (x + w, y + h), (x, y + h)])
        raw_centers.append((x + w * 0.5, y + h * 0.5))
        layer_z.append(z)
        return idx

    # Two overlapping 5-cell ribbons centered at (2.5, 2.5):
    # Horizontal ribbon (y=2..3, x=0..4) — center cell (x=2) is underpass (layerZ=0).
    h_ids = [add_rect(float(x), 2.0, 1.0, 1.0, 0) for x in range(5)]
    for i in range(4):
        edges.add((h_ids[i], h_ids[i + 1]))
    # Vertical ribbon (x=2..3, y=0..4) — center cell (y=2) is overpass (layerZ=1).
    v_ids = [add_rect(2.0, float(y), 1.0, 1.0, 1 if y == 2 else 0) for y in range(5)]
    for i in range(4):
        edges.add((v_ids[i], v_ids[i + 1]))

    # Four L-shaped corner bridges connecting the arms into a woven loop.
    corners = [
        (0.0, 0.0, h_ids[0], v_ids[0]),  # top-left
        (4.0, 0.0, h_ids[4], v_ids[0]),  # top-right
        (0.0, 4.0, h_ids[0], v_ids[4]),  # bottom-left
        (4.0, 4.0, h_ids[4], v_ids[4]),  # bottom-right
    ]
    for cx0, cy0, h_end, v_end in corners:
        # Two cells per corner quadrant to form smooth square tracks.
        if cx0 == 0.0 and cy0 == 0.0:
            a = add_rect(0.0, 1.0, 1.0, 1.0, 0)
            b = add_rect(1.0, 0.0, 1.0, 1.0, 0)
            c = add_rect(0.0, 0.0, 1.0, 1.0, 0)
        elif cx0 == 4.0 and cy0 == 0.0:
            a = add_rect(4.0, 1.0, 1.0, 1.0, 0)
            b = add_rect(3.0, 0.0, 1.0, 1.0, 0)
            c = add_rect(4.0, 0.0, 1.0, 1.0, 0)
        elif cx0 == 0.0 and cy0 == 4.0:
            a = add_rect(0.0, 3.0, 1.0, 1.0, 0)
            b = add_rect(1.0, 4.0, 1.0, 1.0, 0)
            c = add_rect(0.0, 4.0, 1.0, 1.0, 0)
        else:
            a = add_rect(4.0, 3.0, 1.0, 1.0, 0)
            b = add_rect(3.0, 4.0, 1.0, 1.0, 0)
            c = add_rect(4.0, 4.0, 1.0, 1.0, 0)
        for u, v in ((h_end, a), (a, c), (c, b), (b, v_end)):
            edges.add((min(u, v), max(u, v)))

    # Mark edges entering/leaving the elevated overpass cell.
    for u, v in edges:
        if layer_z[u] != layer_z[v]:
            edge_kinds_map[(u, v)] = 2

    base = _finalize_board("weave-overpass", raw_polys, raw_centers, edges, edge_kinds_map=edge_kinds_map)
    return GraphBoard(
        name=base.name,
        polygons=base.polygons,
        centers=base.centers,
        edges=base.edges,
        adj=base.adj,
        viewbox=base.viewbox,
        face_ids=base.face_ids,
        edge_kinds=base.edge_kinds,
        mesh3d=base.mesh3d,
        layer_z=tuple(layer_z),
    )


def expand_graph_bridges(
    board: GraphBoard,
    bridges: list[tuple[int, int, int, int, int]],
) -> GraphBoard:
    """Expand crossing nodes `(u, a1, a2, b1, b2)` into two independent virtual nodes for solving."""
    polys = list(board.polygons)
    centers = list(board.centers)
    edge_set = set(board.edges)
    face_ids = list(board.face_ids) if board.face_ids is not None else None
    layer_z = list(board.layer_z) if board.layer_z is not None else None
    removed_edges: set[tuple[int, int]] = set()

    for u, _a1, _a2, b1, b2 in bridges:
        vb = len(polys)
        polys.append(board.polygons[u])
        centers.append(board.centers[u])
        if face_ids is not None:
            face_ids.append(board.face_ids[u])  # type: ignore[index]
        if layer_z is not None:
            layer_z.append(board.layer_z[u])  # type: ignore[index]
        for nb in (b1, b2):
            e_old = (min(u, nb), max(u, nb))
            edge_set.discard(e_old)
            removed_edges.add(e_old)
            edge_set.add((min(vb, nb), max(vb, nb)))

    total = len(polys)
    edges = tuple(sorted(edge_set))
    req_edges: tuple[int, ...] | None = None
    if board.required_edges is not None:
        e_idx_map = {e: i for i, e in enumerate(edges)}
        mapped_req = [
            e_idx_map[board.edges[ei]]
            for ei in board.required_edges
            if board.edges[ei] not in removed_edges and board.edges[ei] in e_idx_map
        ]
        req_edges = tuple(mapped_req) if mapped_req else None
    adj_lists: list[list[int]] = [[] for _ in range(total)]
    for u, v in edges:
        if 0 <= u < total and 0 <= v < total:
            adj_lists[u].append(v)
            adj_lists[v].append(u)
    return GraphBoard(
        name=f"{board.name}-expanded",
        polygons=tuple(polys),
        centers=tuple(centers),
        edges=edges,
        adj=tuple(tuple(sorted(ns)) for ns in adj_lists),
        viewbox=board.viewbox,
        face_ids=tuple(face_ids) if face_ids is not None else None,
        edge_kinds=None,
        mesh3d=None,
        layer_z=tuple(layer_z) if layer_z is not None else None,
        required_edges=req_edges,
    )


def verify_graph_solution(
    board: GraphBoard,
    sol: list[int],
    endpoints: dict[int, tuple[int, int]],
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    edge_walls: Sequence[int] | set[int] | None = None,
) -> tuple[bool, str]:
    n = board.num_cells
    if len(sol) != n:
        return False, "size_mismatch"
    if fill_all and any(v < 0 for v in sol):
        return False, "unfilled"
    for c, (s, e) in endpoints.items():
        if sol[s] != c or sol[e] != c:
            return False, f"endpoint_mismatch_c{c}"
    walled_pairs: set[tuple[int, int]] = set()
    if edge_walls:
        for ei in edge_walls:
            if 0 <= ei < len(board.edges):
                u, v = board.edges[ei]
                walled_pairs.add((u, v))
                walled_pairs.add((v, u))
    colors = {v for v in sol if v >= 0}
    for c in colors:
        cells = [i for i, v in enumerate(sol) if v == c]
        cell_set = set(cells)
        if c not in endpoints:
            return False, f"orphan_color_{c}"
        s, e = endpoints[c]
        if s not in cell_set or e not in cell_set:
            return False, f"missing_endpoint_c{c}"
        adj = {
            u: [v for v in board.adj[u] if v in cell_set and (u, v) not in walled_pairs]
            for u in cells
        }
        if forbid_self_touch:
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
    if board.required_edges:
        for ei in board.required_edges:
            u, v = board.edges[ei]
            if sol[u] < 0 or sol[u] != sol[v]:
                return False, f"required_edge_unmet_{ei}"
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
    _rand = rng.random
    min_cut_len = max(min_path_len, (n // num_colors) - 1)

    def pick_start() -> int:
        best_deg = 99
        cands: list[int] = []
        for u in range(n):
            if grid[u] != -1:
                continue
            deg = 0
            for v in adj[u]:
                if grid[v] == -1:
                    deg += 1
            if deg < best_deg:
                best_deg = deg
                cands = [u]
            elif deg == best_deg:
                cands.append(u)
        return cands[int(_rand() * len(cands))] if cands else -1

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
            if cur_len >= min_cut_len or _rand() < 0.35:
                paths.append(path[:])
                if build_color(c + 1, remaining):
                    return True
                paths.pop()
        if remaining <= min_rem_needed:
            return False
        u = path[-1]
        adj_u = adj[u]
        # Quick dead-end check: reject if any empty cell has 0 empty neighbors
        # and is not adjacent to current path head (except the last cell we're filling).
        if remaining > 1:
            for w in range(n):
                if grid[w] != -1 or w in adj_u:
                    continue
                has_empty = False
                for z in adj[w]:
                    if grid[z] == -1:
                        has_empty = True
                        break
                if not has_empty:
                    return False
        choices: list[int] = []
        for v in adj_u:
            if grid[v] != -1:
                continue
            if forbid_self_touch:
                bad = False
                for w in adj[v]:
                    if w != u and grid[w] == c:
                        bad = True
                        break
                if bad:
                    continue
            choices.append(v)
        if not choices:
            return False
        # Warnsdorff ordering (with random tie-break): visit constrained cells first.
        if len(choices) > 1:
            scored: list[tuple[int, float, int]] = []
            for v in choices:
                deg = 0
                for w in adj[v]:
                    if grid[w] == -1:
                        deg += 1
                scored.append((deg, _rand(), v))
            scored.sort()
            choices = [item[2] for item in scored]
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


def generate_unique_graph_puzzle(
    board: GraphBoard,
    num_colors: int,
    rng: random.Random,
    *,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    strict_unique: bool = False,
    min_path_len: int = 3,
    max_attempts: int = 80,
    max_nodes: int = 40000,
    prefer_sat: bool = True,
    cache: Any = None,
) -> tuple[list[int], dict[int, tuple[int, int]]] | None:
    """Generate a verified, uniquely-solvable puzzle on any ``GraphBoard`` using ``CacheSession``."""
    from openflow.cache import canonical_graph_puzzle_sig, graph_board_key
    from openflow.knots import solve_graph_puzzle_dfs
    from openflow.solvers import sat_available

    bkey = (
        graph_board_key(
            board.name,
            board.num_cells,
            board.edges,
            fill_all=fill_all,
            required_edges=board.required_edges,
        )
        if cache is not None
        else b""
    )
    use_sat = prefer_sat and sat_available()

    for _ in range(max_attempts):
        part = generate_graph_puzzle(
            board,
            num_colors=num_colors,
            forbid_self_touch=forbid_self_touch,
            rng=rng,
            min_path_len=min_path_len,
            max_nodes=max_nodes,
        )
        if part is None:
            continue
        sol, eps = part
        ok, _ = verify_graph_solution(
            board, sol, eps, fill_all=fill_all, forbid_self_touch=forbid_self_touch
        )
        if not ok:
            continue
        psig = canonical_graph_puzzle_sig(board.num_cells, eps) if cache is not None else b""
        if cache is not None:
            verdict, _, _ = cache.evaluate_solve(
                bkey,
                psig,
                uniqueness="unique",
                forbid_self_touch=forbid_self_touch,
                strict_unique=strict_unique,
                max_solver_nodes=250000,
            )
            if verdict == "skip":
                continue
            if verdict == "eligible":
                return sol, eps

        if use_sat:
            sols, capped = solve_graph_puzzle_sat(
                board,
                eps,
                fill_all=fill_all,
                forbid_self_touch=forbid_self_touch,
                max_solutions=2,
            )
        else:
            sols, _nodes, capped = solve_graph_puzzle_dfs(
                board,
                eps,
                fill_all=fill_all,
                forbid_self_touch=forbid_self_touch,
                max_solutions=2,
            )
        s_strict = len(sols) if forbid_self_touch else -1
        c_strict = bool(capped) if forbid_self_touch else False
        s_loose = -1 if forbid_self_touch else len(sols)
        c_loose = False if forbid_self_touch else bool(capped)
        if not capped and len(sols) == 1 and strict_unique and forbid_self_touch:
            if use_sat:
                l_sols, l_capped = solve_graph_puzzle_sat(
                    board,
                    eps,
                    fill_all=fill_all,
                    forbid_self_touch=False,
                    max_solutions=2,
                )
            else:
                l_sols, _ln, l_capped = solve_graph_puzzle_dfs(
                    board,
                    eps,
                    fill_all=fill_all,
                    forbid_self_touch=False,
                    max_solutions=2,
                )
            s_loose = len(l_sols)
            c_loose = bool(l_capped)

        if cache is not None:
            cache.record_solve(
                bkey,
                psig,
                solutions_strict=s_strict,
                solutions_loose=s_loose,
                strict_capped=c_strict,
                loose_capped=c_loose,
                max_nodes=250000,
            )
        if capped or len(sols) != 1:
            continue
        if strict_unique and forbid_self_touch and (c_loose or s_loose != 1):
            continue
        return sol, eps
    return None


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
    max_nodes: int = 250000,
    max_cegar_rounds: int = 256,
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
    if board.required_edges:
        for ei in board.required_edges:
            clauses.append([edge_var[board.edges[ei]]])

    try:
        sat = Solver(name=solver_name, bootstrap_with=clauses)
    except Exception:
        sat = Solver(name="g4", bootstrap_with=clauses)

    solutions: list[list[int]] = []
    conflicts = 0
    cegar_rounds = 0
    hit_limit = False
    try:
        while len(solutions) < max_solutions:
            if max_nodes > 0:
                sat.conf_budget(max(1000, max_nodes - conflicts))
                res = sat.solve_limited(expect_interrupt=True)
            else:
                res = sat.solve()
            stats = sat.accum_stats()
            if stats:
                conflicts = int(stats.get("conflicts", conflicts))
            if res is None:
                hit_limit = True
                break
            if not res:
                break
            model = sat.get_model()
            if model is None:
                break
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
                if max_cegar_rounds > 0 and cegar_rounds >= max_cegar_rounds:
                    hit_limit = True
                    break
                cegar_rounds += 1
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
    return solutions, hit_limit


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
        if board.layer_z is not None:
            entry["layer_z"] = list(board.layer_z)
        if board.required_edges is not None:
            entry["required_edges"] = list(board.required_edges)
        out_levels.append(entry)
    return {
        "format": "openflow-graph-v1",
        "title": title,
        "fill_all": fill_all,
        "forbid_self_touch": forbid_self_touch,
        "levels": out_levels,
    }


def _build_celtic_knot_graph() -> GraphBoard:
    from openflow.knots import build_celtic_knot_board

    return build_celtic_knot_board()[0]


def _build_figure8_crossing_8_graph() -> GraphBoard:
    from openflow.knots import build_figure8_crossing_board

    return build_figure8_crossing_board(8)[0]


def _build_mobius3d_10x3_graph() -> GraphBoard:
    from openflow.mobius3d import build_mobius3d_board

    return build_mobius3d_board(10, 3)


GRAPH_BOARD_BUILDERS: dict[str, Any] = {
    "hex-r2": lambda: build_hex_board(2),
    "hex-r3": lambda: build_hex_board(3),
    "hex-r4": lambda: build_hex_board(4),
    "hex-r5": lambda: build_hex_board(5),
    "ring-3x8": lambda: build_ring_board(3, 8),
    "oval-2x12": lambda: build_oval_board(2, 12),
    "tri-s5": lambda: build_triangle_board(5),
    "star-6": lambda: build_star_board(6),
    "rhombic-4x4": lambda: build_diamond_tiling_board(4, 4),
    "figure8-8": lambda: build_figure8_board(8),
    "celtic-knot": _build_celtic_knot_graph,
    "figure8-crossing-8": _build_figure8_crossing_8_graph,
    "cube-3": lambda: build_cube_board(3),
    "triple-cube-2": lambda: build_triple_cube(2),
    "cube-stacks": build_cube_stacks,
    "cubic-amoeba": build_cubic_amoeba,
    "cube6-2": lambda: build_cube6_board(2),
    "cube6-3": lambda: build_cube6_board(3),
    "cube6-4": lambda: build_cube6_board(4),
    "tetra-s1": lambda: build_tetrahedron_board(1),
    "octa-s1": lambda: build_octahedron_board(1),
    "dodecahedron": build_dodecahedron_board,
    "torus3d-8x5": lambda: build_torus3d_board(8, 5),
    "mobius3d-10x3": _build_mobius3d_10x3_graph,
    "weave-overpass": build_overpass_weave_board,
    "capsule-3-12": lambda: build_capsule_board(12, 3),
    "trihex-13": build_trihex_board,
    "quatrefoil-overpass": build_quatrefoil_overpass_board,
}
