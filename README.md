# OpenFlow Puzzle Toolkit

Tools for generating, auditing, migrating, packing, viewing, and playing OpenFlow puzzles.

## Files

- `flow_generator.py` — CLI and compatibility wrapper around `openflow/` (parallel generator, solver, SQLite cache, D4 + color-orbit dedupe, optional `python-sat` CEGAR solver, walls, warps, links).
- `openflow/` — Pure-stdlib core package (`geometry.py`, `solvers.py`, `generators.py`, `cache.py`, `pack.py` — includes pack, inspect, audit, and manifest CLI via `flow-pack`).
- `packs/` — 43 pre-generated `.flp.gz` packs spanning Standard, Courtyard (walls), Warps (H & Torus), Links (chain, loop, 2-loop, single-line), and Bridges, indexed in `packs/manifest.json`.
- `flow_player.html` — OpenFlow browser game (includes hidden **Viewer / Curator Mode** in Settings for JSON/JSONL loading, flagging invalid levels, dup counts, and export) with docked desktop sidebars / mobile modals, pack category & level filters, solved checkmarks, perfect-solve (`★`) and min-line link badges, Bridges crossing support, keyboard shortcuts (`P`, `L`, `Z`, `R`, `H`, `S`, `←`/`→`, `Esc`), color palettes, and Web Audio plop sound effects + haptics.
- `manifest.webmanifest`, `service-worker.js`, and `icons/` — install metadata, app icons, and offline app-shell/visited-pack caching for the OpenFlow PWA.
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
uv run flow-pack --audit levels.jsonl.gz --size 5x5
```

### Pack to binary `.flp.gz` / inspect / build manifest

```bash
uv run flow-pack levels.jsonl.gz packs/levels.flp.gz
uv run flow-pack --inspect packs/levels.flp.gz
uv run flow-pack --manifest packs/
```

### Experimental reusable artifact cache

The static cache can catalog full puzzle candidates from existing packs. Artifacts are stored as compressed, content-addressed files with searchable metadata in SQLite; imported solution witnesses do **not** prove uniqueness. Standard grid witnesses are checked with the existing path verifier, while other modes remain unverified and are omitted from the default listing.

```bash
uv run flow-gen cache seed-artifacts packs/
uv run flow-gen cache artifacts --rows 6 --cols 6
uv run flow-gen grid --rows 6 --cols 6 --num-colors 5 --artifact-seeds
uv run flow-gen cache stats
uv run flow-gen cache clear-artifacts standard-6x6
```

`--artifact-seeds` is opt-in and currently supports full-fill, no-self-touch grids without walls, warps, or links. Every fifth roll may start from a compatible same-size partition or embed a smaller compatible partition into the target board, leaving the remaining cells empty for the rewire generator to fill. The generator rewires at least one move before normal solver and uniqueness checks; fresh rolls remain interleaved. This is experimental, not a general speed optimization: an initial 6×6 test ran slower with smaller seeds. `CacheSession.find_artifact_seeds_for()`, `find_smaller_artifact_seeds_for()`, and `get_artifact_seed()` expose retrieval to other generator code; every transformed candidate still needs its applicable validation and uniqueness checks.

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

## Self-Hosting with Docker + PostgreSQL

An optional FastAPI + PostgreSQL backend (`openflow_server/`) serves `flow_player.html` and `packs/` alongside cloud save sync, achievements, Daily/Weekly streaks, and Time Trial leaderboards. Core `openflow/` stays pure stdlib.

```bash
cp .env.example .env   # set DATABASE_URL to your existing Postgres container
docker compose up --build -d
```

For standalone local testing with a bundled Postgres container:

```bash
docker compose --profile with-db up --build
```

When served statically (e.g. GitHub Pages or `file://`), the player automatically stays in offline `localStorage` mode. On HTTPS (or localhost), it can be installed as a PWA; the app shell is available offline and up to six opened hosted packs are cached. API requests remain network-only.

### Reverse Proxy & Content-Security-Policy (CSP)

When hosting under a subpath behind a reverse proxy (e.g. `https://example.com/openflow/`):

- Set `BASE_PATH=/openflow` (`docker-compose.yml` default), forward `Host` (or `X-Forwarded-Host`) and `X-Forwarded-Proto`, and set `COOKIE_SECURE=true` (or `COOKIE_SECURE=auto`) over HTTPS.
- WebAuthn origins are normalized to `scheme://host[:port]` automatically, and bare `/openflow` requests redirect cleanly to `/openflow/`.

Recommended strict CSP header (all fonts, styles, and scripts are self-hosted):

```http
Content-Security-Policy: default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'
```

Optional CSP additions:

- `worker-src 'self' blob:` — enables off-main-thread Web Worker decompression/decoding for large (≥ 16 KB) packs alongside `./service-worker.js`. When omitted or set to `worker-src 'none'`, the player automatically falls back to main-thread decoding.
- `connect-src 'self' https://api.github.com` — lets the header build-version badge compare against the latest upstream commit on GitHub; otherwise it falls back silently to same-origin `./version.json`.

## License

OpenFlow is licensed under the **GNU Affero General Public License v3.0 only** (`AGPL-3.0-only`). See [LICENSE](LICENSE).

Bundled local web fonts (`Inter` and `JetBrains Mono` in `fonts/`) are licensed under the **SIL Open Font License 1.1** (`OFL-1.1`). See [fonts/OFL.txt](fonts/OFL.txt).
