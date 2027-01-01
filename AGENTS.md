# OpenFlow
- Edits: atomic, minimal; stage with `git add` (`git diff --check`), show `--stat`, ask before `git commit` (never commit automatically).
- Python: default to stdlib (`python-sat` optional) for edits; native/external deps allowed only in explicit perf proposals or spikes; run `uv run python -m py_compile <files>` and `uv run ruff check <files>`; run `uv run pytest -q <target>` first, full suite only if asked/pre-release.
- Web/JS: `node --check` on touched inline scripts (`flow_player.html`).
- Scope: read only needed files; no broad repo scans unless asked; emit real tool calls or plain prose (no `{ "name": ... }` JSON blocks as final answers).
- Guardrails: never run destructive git commands (`reset --hard`, `checkout --`, force-push); leave `packs/`, `*.flp.gz`, and `.cache/` untouched unless asked.
- Docs: consult `IMPLEMENTATION.md` or `PERF_FINDINGS.md` only when explicitly referenced.
- Failures: stop, paste exact error, never claim done on red checks.
- Replies: brief unless detail requested.

