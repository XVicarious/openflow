# OpenFlow Roadmap

Tracking completed work, near-term features, and future ideas.

## Completed
- Pure-stdlib `openflow/` package (`geometry`, `solvers`, `generators`, `cache`, `pack`) with `flow-gen` and `flow-pack` CLIs.
- Optional `python-sat` CEGAR solver backend (`--solver sat` / `auto`).
- Game modes implemented end-to-end (generator, solvers, verifier, cache/D4 dedupe, FLPK binary format, player):
  - Standard (up to `16×16`)
  - Courtyard walls (`FLAG_HAS_WALLS`)
  - Warps: horizontal, vertical, torus, edges (`FLAG_HAS_WARPS`)
  - Links: pairs, chain, constructive closed loop (`FLAG_HAS_LINKS`)
- 31 pre-generated packs in `packs/` (150 unique SAT-verified levels each) indexed in `packs/manifest.json`.
- Playable web UI (`flow_player.html`) with GitHub Pages deployment, desktop docked sidebars / mobile modals, pack & level filters, solved checkmarks, perfect (`★`) and min-line link badges, keyboard shortcuts, and Web Audio plop sound effects.
- `flow-pack --audit` supporting `.json` / `.jsonl` / `.flp` / `.gz` with duplicate breakdown, feature counts, color histogram, and solution/difficulty metrics.
- Automated `pytest` suite (22 tests, including inline JS `node --check`) and `ruff` linting.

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
- [ ] **Hexes mode (hexagonal grid)**
  - 6-neighbor axial/cube coordinate system replacing 4-neighbor `(r, c)`.
  - New D6 symmetry group (12 transforms) for canonical deduplication.
  - New grid renderer, hit-testing (`cellFromEvent`), and pipe drawing in `flow_player.html` & `flow_viewer.html`.
  - New FLPK flag or format version (`FLPK v2`) for hex geometry.
- [ ] **Odd-grid torus initializer**
  - Support `warps-torus-15x15` cleanly in `rem0_scramble` (currently `_init_torus_staircases` handles even `n × n`).
- [ ] **Daily puzzle / shareable seed URLs**
  - Seeded client-side or pre-generated daily pack with shareable `?pack=...&level=...` links.
