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
- [ ] **Bridges pack (`FLAG_HAS_BRIDGES`)**
  - Crossing tiles where two perpendicular flows pass over/under each other without colliding or touching.
  - Needs: FLPK bitmask/coord list, generator placement during/after partition, DFS + SAT 2-layer cell encoding, `verify_solution_paths` crossing check, and over/under pipe rendering in `flow_player.html` & `flow_viewer.html`.
- [ ] **Generate `warps-torus-16x16` pack**
  - Now unlocked by `_init_torus_staircases()`; run 150 unique SAT-verified levels and rebuild `packs/manifest.json`.
- [ ] **Links enhancements**
  - Constructive generator for `links-chain` (currently rejection-sampled like old `links-loop`).
  - Multi-loop mode (e.g., two disjoint closed cycles like `RGBR` + `YTOY`, which the player's min-lines badge already supports).
  - Single-line start/end mode (endpoints surrounded by 3 walls).
- [ ] **Clean up loose root artifacts**
  - Archive or delete one-off `levels-*.jsonl.gz`, `levels.jsonl.gz`, `megapack.jsonl.gz`, and `jons-*` files once no longer needed.

## Medium-Term
- [ ] **Refactor `generate_levels()` further**
  - Extract budget/streak tracking and solver-result recording helpers from `flow_generator.py`.
- [ ] **Player polish**
  - Undo/reset shortcuts (`Z`/`R`), hint shortcut (`H`), touch/pointer tuning for large `15×15`–`16×16` boards (optional zoom/pan or cell highlight), and a "Next Pack" prompt when finishing a pack.
- [ ] **Pack variety**
  - Partial-fill (`fill_all=False`) packs, rectangular boards (`5×8`, `6×10`), and combined packs (e.g., Courtyard + Warps).
- [ ] **Difficulty grading**
  - Label packs/levels by solver nodes, turns, and branching factor.
- [ ] **CI hygiene**
  - Add GitHub Actions workflow running `uv run pytest` and `uv run ruff check` on push.
  - Upgrade actions in `.github/workflows/pages.yml` as Node 24 becomes default.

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
