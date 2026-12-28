# OpenFlow Workspace Rules

## Git Commit Workflow
- Make atomic changes: keep each change minimal, self-contained, and focused on a single logical commit.
- After making and verifying a change, stage the relevant files with `git add`.
- Do NOT run `git commit` automatically. Summarize the staged changes and prompt the user to review and explicitly approve before committing.
- Repository uses branch `master` and SHA-256 object format.

## Verification
- Python changes: run `uv run pytest -v` and `uv run ruff check`.
- Keep runtime pure stdlib; `python-sat` stays optional (`--extra sat`).
- HTML/JS changes (e.g. `flow_player.html`): syntax-check inline scripts with `node --check`.

## Communication
- Keep explanations brief unless the user explicitly asks for detail.
