# OpenFlow Roadmap

Tracking completed work, near-term features, and future ideas.

## Completed
- Pure-stdlib `openflow/` package (`geometry`, `solvers`, `generators`, `cache`, `pack`, `graph_shapes`) with `flow-gen` and `flow-pack` CLIs.
- Optional `python-sat` CEGAR solver backend (`--solver sat` / `auto`).
- Game modes implemented end-to-end (generator, solvers, verifier, cache/D4 dedupe, FLPK binary format, player):
  - Standard (up to `16×16`)
  - Courtyard walls (`FLAG_HAS_WALLS`)
  - Warps: horizontal, vertical, torus (even & odd grids), edges, Möbius, Klein bottle (`FLAG_HAS_WARPS`)
  - Links: pairs, chain, constructive closed loop, single-line, multi-loop (`FLAG_HAS_LINKS`)
  - Bridges (`FLAG_HAS_BRIDGES`)
  - Masked grid Shapes: donut, cross, diamond, corners, lshape (`FLAG_HAS_SHAPES`)
- Prototype polygon/graph Shapes engine (`openflow/graph_shapes.py`, `openflow-graph-v1` JSON) with **Hex**, **Concentric Ring**, **Triangle**, and **Figure-8** boards + native player rendering and hit-testing.
- Pre-generated packs in `packs/` including 7 sample packs for Möbius, Klein, and masked Shapes, plus `graph-shapes-sample.json`, indexed in `packs/manifest.json`.
- Playable web UI (`flow_player.html`) with inlined static Tailwind CSS, layered SVG rendering, incremental level grid updates, cached pack progress, lazy `dupSet`, `?pack=&level=` deep links, viewer/curator mode, settings/palettes/haptics/plops, and GitHub Pages deployment.
- `flow-pack --audit` supporting `.json` / `.jsonl` / `.flp` / `.gz` with duplicate breakdown, feature counts, color histogram, and solution/difficulty metrics.
- Automated `pytest` suite (31 tests, including inline JS `node --check`) and `ruff` linting.

## Near-Term
- [x] **Bridges pack (`FLAG_HAS_BRIDGES`)**
  - Implemented end-to-end: `normalize_bridges` / `verify_bridge_solution`, expanded 2-layer `solve_bridge_puzzle_sat`, `generate_partition_bridges`, FLPK encoding/decoding/audit, and player rendering/axis-locked drag/filter tab.
  - Generated `bridges-6x6` (150/150) and `bridges-8x8` (150/150).
- [x] **Generate `warps-torus-16x16` pack**
  - Generated 40/150 unique SAT-verified levels (100% gen hit rate via `_init_torus_staircases()`; SAT verification is the remaining bottleneck).
- [x] **Links enhancements**
  - Constructive `links-chain` generator (`links-chain-5x5..12x12`, 150/150 each).
  - Multi-loop mode (`links-2loop-6x6`, `links-2loop-8x8`, 150/150 each).
  - Single-line mode with 3-wall outer endpoints (`links-line-6x6`, `links-line-8x8`, 150/150 each).
- [x] **Clean up loose root artifacts**
  - Archived old one-off `levels-*.jsonl.gz`, `levels.jsonl.gz`, `levels.flp.gz`, `megapack.jsonl.gz`, and `jons-*` files into `archive/old_runs/`.

## Medium-Term
- [ ] **Refactor `generate_levels()` further**
  - Extract budget/streak tracking and solver-result recording helpers from `flow_generator.py`.
- [ ] **Player polish**
  - Done: undo/reset/hint shortcuts (`Z`/`R`/`H`).
  - Remaining: touch/pointer tuning for large `15×15`–`16×16` boards (optional zoom/pan or cell highlight), and a "Next Pack" prompt when finishing a pack.
- [ ] **Pack variety**
  - Partial-fill (`fill_all=False`) packs, rectangular boards (`5×8`, `6×10`), and combined packs (e.g., Courtyard + Warps).
- [ ] **Difficulty grading**
  - Label packs/levels by solver nodes, turns, and branching factor.
- [x] **CI hygiene**
  - Added `.github/workflows/ci.yml` running `uv run ruff check` and `uv run pytest -v` (with Node 22 for inline JS syntax checks and SHA-256 git checkout).
  - Remaining: upgrade actions in `.github/workflows/pages.yml` as Node 24 becomes default.

## Future / Big Ideas
- [ ] **3D Cubes & Multi-Face Boards (`GraphBoard` extensions)**
  - Isometric 3-face **Cube** (and **Cube Mania**) boards where flows wrap across the 3 visible edges.
  - **Triple Cube**, **Cube Stacks**, and **Cubic Amoeba** (irregular cut-out cube silhouettes).
  - Full 6-face rotatable/net Cube, Pyramid, and Octahedron topologies.
- [ ] **More *Flow Free: Shapes* Layouts (`GraphBoard` + Bridges)**
  - **Oval** & **Infinity** tracks (extended polar/spline loops).
  - **Celtic** & **Knot** boards (crossing loops using graph-level bridge edges).
  - **Polygon** & **Star** tilings (mixed degree cells, Cairo/rhombic grids).
  - **Party** & **Animal** themed silhouettes (custom mask/SVG import).
- [ ] **Classic *Flow Free* Wiki Pack Varieties**
  - **Inkblot** / **Amoeba** (organic random connected shape masks via flood-grown cutouts).
  - **Rainbow** (color-progression/ordered difficulty packs).
  - **Interval** & **Tower** (rectangular and tall narrow strips with structured wall/corridor layouts).
  - **Extreme** & **Mega Mania** (high-node/high-branching `14×14–16×16` packs).
  - **Kids Pack** (friendly `4×4`–`5×5` low-color packs).
- [ ] **Game Modes & Player Features**
  - **Time Trial mode** (solve as many puzzles as possible before the clock runs out).
  - **Daily / Weekly puzzles** (deterministic date-seeded challenges + streak tracking).
  - **Smart single-step Hints** (highlight one forced segment instead of full `Peek`).
  - **Achievements & completion stats** (stars, min-line badges, time-trial bests).
- [ ] **Format & Community Tooling**
  - **`FLPK v2`** binary format for compact `GraphBoard` packs (hex, rings, triangles, cubes).
  - **In-browser custom shape & level editor** with URL-encoded puzzle sharing.
  - **Full Hexes mode**: D6 symmetry deduplication + large `radius=3..5` packs.
