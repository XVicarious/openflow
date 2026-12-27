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
- **3D Cubes & Solids**: isometric `cube-3`, `triple-cube-2`, `cube-stacks`, `cubic-amoeba` (`packs/cubes-sample.flp.gz`), plus **rotatable 3D solids** `cube6-2` (`packs/cube3d-sample.flp.gz`), `cube6-3`, `tetra-s1`, `octa-s1`, and `dodecahedron` (`packs/solids3d-sample.flp.gz`) with 360° rotation-matrix orbit, perspective culling, ghosted back-face dots, unified drag glow, exact 3D-projected joint caps, and true 3D projected ribbon pipes.
- **Additional Shapes & Classic Packs**: `oval-2x12`, `star-6`, `rhombic-4x4` (`packs/shapes-extra-sample.flp.gz`), **Hexes `radius=3` & `radius=4`** with D6 symmetry dedupe (`packs/shapes-hex-r3.flp.gz`, `packs/shapes-hex-r4.flp.gz`), **Inkblot Amoeba** (`packs/shapes-amoeba-7x7.flp.gz`), **Kids** (`packs/kids-4x4.flp.gz`), **Interval** (`packs/interval-5x8.flp.gz`), **Tower** (`packs/tower-9x4.flp.gz`), **Combined Courtyard + Warps** (`packs/combined-walls-warps-6x6.flp.gz`), and **Rainbow Progression** (`packs/rainbow-progression.flp.gz`).
- **In-browser custom level & shape editor** (`#editorModal` inside Settings) with void cutouts and `?custom=` URL-encoded puzzle sharing.
- **Graph bridge expansion** (`expand_graph_bridges()` in `openflow/graph_shapes.py`) for Celtic/Knot crossing nodes.
- `flow-pack --audit` supporting `.json` / `.jsonl` / `.flp` / `.gz` with duplicate breakdown, feature counts, color histogram, and solution/difficulty metrics.
- Automated `pytest` suite (36 tests, including inline JS `node --check`) and `ruff` linting.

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
  - Done: undo/reset/hint shortcuts (`Z`/`R`/`H`), smart single-step hints, touch/wheel zoom & pan, active row/col crosshair highlight, Daily & Weekly puzzles, and "Next Pack" button.
- [x] **Pack variety**
  - Generated rectangular (`interval-5x8`, `tower-9x4`), `kids-4x4`, `shapes-amoeba-7x7`, `shapes-hex-r3`, `shapes-hex-r4`, `combined-walls-warps-6x6`, and `rainbow-progression` packs with FLPK v2 difficulty metrics (**64 packs** total).
  - Remaining: `fill_all=False` partial-fill (needs a stricter uniqueness recipe).
- [x] **Difficulty grading**
  - Pack-level `avg_fun_score` & `difficulty` tiers in `manifest.json`; per-level `TLV_METRICS` in FLPK v2.
- [x] **CI hygiene**
  - Added `.github/workflows/ci.yml` running `uv run ruff check` and `uv run pytest -v` (with Node 22 for inline JS syntax checks and SHA-256 git checkout).
  - Remaining: upgrade actions in `.github/workflows/pages.yml` as Node 24 becomes default.

## Future / Big Ideas
- [ ] **Remaining Long-Term Ideas**
  - **Celtic & Knot** player over/under bridge rendering (backend `expand_graph_bridges()` ready).
  - **Party & Animal** themed silhouettes (custom mask/SVG import).
  - **Constructive large-board generators** for `cube6-4` (96 cells), `hex-r5` (91 cells), and `Extreme 14×14–16×16` packs.
  - **Rainbow** extension (`8×8`–`9×9` levels via `generate_partition_rem0_scramble`).
