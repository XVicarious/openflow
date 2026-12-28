"""Syntax-check inline JavaScript blocks in HTML files using `node --check`."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_SCRIPT_RE = re.compile(r"<script(?P<attrs>[^>]*)>(?P<body>.*?)</script>", re.IGNORECASE | re.DOTALL)
_SRC_RE = re.compile(r"\bsrc\s*=", re.IGNORECASE)
_TYPE_RE = re.compile(r"""\btype\s*=\s*["']?([^"'\s>]+)""", re.IGNORECASE)
_JS_TYPES = {"text/javascript", "application/javascript", "module"}


def check_html_file(path: Path, node_bin: str) -> list[str]:
    errors: list[str] = []
    text = path.read_text(encoding="utf-8")
    for idx, match in enumerate(_SCRIPT_RE.finditer(text)):
        attrs = match.group("attrs")
        if _SRC_RE.search(attrs):
            continue
        type_match = _TYPE_RE.search(attrs)
        if type_match and type_match.group(1).lower() not in _JS_TYPES:
            continue
        body = match.group("body")
        if not body.strip():
            continue
        is_module = bool(type_match and type_match.group(1).lower() == "module")
        suffix = ".mjs" if is_module else ".js"
        with tempfile.NamedTemporaryFile("w", suffix=suffix, encoding="utf-8", delete=True) as tmp:
            tmp.write(body)
            tmp.flush()
            proc = subprocess.run([node_bin, "--check", tmp.name], capture_output=True, text=True)
        if proc.returncode != 0:
            errors.append(f"{path} script[{idx}] failed `node --check`:\n{proc.stderr.strip()}")
    return errors


def main(argv: list[str]) -> int:
    node_bin = shutil.which("node")
    if not node_bin:
        print("error: `node` not found on PATH; cannot syntax-check inline HTML scripts", file=sys.stderr)
        return 1
    targets = [Path(arg) for arg in argv] if argv else [
        Path("flow_player.html"),
        Path("openflow_server/static/admin.html"),
    ]
    all_errors: list[str] = []
    for path in targets:
        all_errors.extend(check_html_file(path, node_bin))
    if all_errors:
        for err in all_errors:
            print(err, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
