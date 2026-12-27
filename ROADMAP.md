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
- Playable web UI (`flow_player.html`) with inlined static Tailwind CSS, layered SVG rendering, incremental level grid updates, cached pack progress, lazy `dupSet`, `?pack=&level=` deep links, **smart single-step hints**, **Daily puzzle & streaks**, **Time Trial mode**, **stats & achievements**, **touch/wheel zoom & pan**, viewer/curator mode, settings/palettes/haptics/plops, and GitHub Pages deployment.
- **`FLPK v2`** binary format (`openflow/pack.py` + `flow_player.html`) with deduplicated `topologies[]`, quantized `uint16` vertices, inline `VOID_BYTE` (`0x7E`) masks, pack/level TLV extensions, and `TLV_TOPO_MESH3D`.
- **3D Cubes**: isometric `cube-3`, `triple-cube-2`, `cube-stacks`, `cubic-amoeba` (`packs/cubes-sample.flp.gz`), plus **rotatable 6-face 3D Cube** `cube6-2` with perspective culling, ghosted back-face dots, and true 3D projected ribbon pipes (`packs/cube3d-sample.flp.gz`).
- `flow-pack --audit` supporting `.json` / `.jsonl` / `.flp` / `.gz` with duplicate breakdown, feature counts, color histogram, and solution/difficulty metrics.
- Automated `pytest` suite (34 tests, including inline JS `node --check`) and `ruff` linting.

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
- [x] **Refactor `generate_levels()` further**
  - Extracted `_log_solver_outcome()` and `_advance_cache_streak()` helpers in `flow_generator.py`.
- [x] **Player polish**
  - Done: undo/reset/hint shortcuts (`Z`/`R`/`H`), smart single-step hints, touch/wheel zoom & pan, and "Next Pack" button.
  - Remaining: optional cell highlight on large `15×15`–`16×16` boards.
- [ ] **Pack variety**
  - Partial-fill (`fill_all=False`) packs, rectangular boards (`5×8`, `6×10`), and combined packs (e.g., Courtyard + Warps).
- [ ] **Difficulty grading**
  - Label packs/levels by solver nodes, turns, and branching factor.
- [x] **CI hygiene**
  - Added `.github/workflows/ci.yml` running `uv run ruff check` and `uv run pytest -v` (with Node 22 for inline JS syntax checks and SHA-256 git checkout).
  - Remaining: upgrade actions in `.github/workflows/pages.yml` as Node 24 becomes default.

## Future / Big Ideas
- [ ] **More 3D Solids & Larger Cubes (`GraphBoard` + `mesh3d`)**
  - Larger rotatable 6-face cubes (`3×3`, `4×4`).
  - Rotatable **Pyramid / Tetrahedron**, **Octahedron**, and **Dodecahedron** topologies.
- [ ] **More *Flow Free: Shapes* Layouts (`GraphBoard` + Bridges)**
  - **Oval** track (figure-8 currently on back burner pending cleaner crossing UX).
  - **Celtic** & **Knot** boards (crossing loops using graph-level bridge edges).
  - **Polygon** & **Star** tilings (mixed degree cells, Cairo/rhombic grids).
  - **Party** & **Animal** themed silhouettes (custom mask/SVG import).
- [ ] **Classic *Flow Free* Wiki Pack Varieties**
  - **Inkblot** / **Amoeba** (organic random connected shape masks via flood-grown cutouts).
  - **Rainbow** (color-progression/ordered difficulty packs).
  - **Interval** & **Tower** (rectangular and tall narrow strips with structured wall/corridor layouts).
  - **Extreme** & **Mega Mania** (high-node/high-branching `14×14–16×16` packs).
  - **Kids Pack** (friendly `4×4`–`5×5` low-color packs).
- [ ] **Format & Community Tooling**
  - **In-browser custom shape & level editor** with URL-encoded puzzle sharing.
  - **Full Hexes mode**: D6 symmetry deduplication + large `radius=3..5` packs.
  - **Weekly puzzles** (extend Daily picker with weekly challenge + leaderboard/history).
