# Flow Game Level Toolkit

Tools for generating, auditing, migrating, packing, viewing, and playing Flow Free / Numberlink puzzles.

## Files

- `flow_generator.py` — Parallel level generator and solver with SQLite caching, D4 + color-orbit deduplication, optional `python-sat` CEGAR solver, walls (Courtyard), warps (horizontal/vertical/torus/edges), and links (pairs/chain/constructive loop). Every config key can be overridden via CLI flags.
- `audit.py` — Checks a levels file (`.json` / `.jsonl` / `.gz`) for exact, color-relabeled, and D4 + color-orbit duplicates.
- `migrate.py` — Verifies paths, backfills `metrics`, and optionally deduplicates a legacy `levels.json` file (creates a byte-identical `.bak` backup).
- `pack_levels.py` — Converts JSON/JSONL(.gz) levels into compact binary `FLPK` v1 (`.flp` / `.flp.gz`) packs, inspects packs, and atomically writes `packs/manifest.json`.
- `packs/` — 31 pre-generated `.flp.gz` packs (150 unique SAT-verified levels each) spanning Standard, Courtyard (walls), Warps (H & Torus), and Links Loop, indexed in `packs/manifest.json`.
- `profile.sh` — Runs `cProfile` on `flow_generator.generate_partition`.
- `flow_viewer.html` — Browser-based level viewer and validator (supports drag-and-drop).
- `flow_player.html` — Playable browser client with docked desktop sidebars / mobile modals, pack category & level filters, solved checkmarks, perfect-solve (`★`) and min-line link badges, keyboard shortcuts (`P`, `L`, `←`/`→`, `Esc`), and Web Audio plop sound effects with mute toggle.
- `config.json` / `jons-config.json` — Generator configuration files.
- `configs/` — Benchmark configuration presets (`bench_01`–`bench_07` and `README.txt`).

## Setup (uv)

Runtime uses only the Python standard library; `dev` installs `pytest` and `ruff`.

```bash
uv sync
uv sync --extra sat   # optional: installs python-sat for --solver sat / auto
uv run pytest
uv run ruff check
```

## Common Commands

### Generate levels

Uses `config.json` by default; any option can be overridden on the CLI (`uv run flow-gen --help` or `python3 flow_generator.py --help` lists all 34 flags):

```bash
uv run flow-gen --rows 5 --cols 8 --num-colors 4-6 --num-levels 150 --output levels-5x8.jsonl.gz
```

Use `--no-<flag>` for booleans (e.g., `--no-use-cache`, `--no-fill-all`, `--no-debug`) and `none`/`auto` to clear nullable options (e.g., `--max-path-len none`, `--seed none`, `--workers auto`, `--output none`).

### Audit an existing levels file

```bash
uv run flow-gen --check levels.jsonl.gz
uv run flow-audit levels.jsonl.gz --size 5x5
```

### Migrate legacy `levels.json`

```bash
uv run flow-migrate levels.json --dedupe orbit --drop-invalid
```

### Pack to binary `.flp.gz` / inspect / build manifest

```bash
uv run flow-pack levels.jsonl.gz packs/levels.flp.gz
uv run flow-pack --inspect packs/levels.flp.gz
uv run flow-pack --manifest packs/
```

### Host on GitHub Pages

`flow_player.html` automatically fetches `./packs/manifest.json` when served over HTTP(S), shows all hosted packs in the **Packs** picker, remembers the last played pack in `localStorage`, and supports direct links via `?pack=<id-or-url>`.

1. Put your `.flp` / `.flp.gz` packs in `packs/` (`.gitignore` allows `packs/*.flp` and `packs/*.flp.gz`).
2. Enable **Settings → Pages → Source: GitHub Actions** in your repository.
3. Push to `master` — [.github/workflows/pages.yml](.github/workflows/pages.yml) deploys `flow_player.html` as `index.html`, generates `packs/manifest.json`, and publishes `packs/`.

Local preview:

```bash
uv run flow-pack --manifest packs/
python3 -m http.server 8000
# open http://localhost:8000/flow_player.html
```

### Profile partition generation

```bash
bash profile.sh
```
