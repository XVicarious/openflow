#!/usr/bin/env python3
"""Build or install a minimal python-sat distribution from source.

Upstream python-sat compiles 20 C/C++ SAT solvers, 3 C++ extensions (pycard,
pyformula, pysolvers), 14 standalone CLI scripts, and pulls ``six``. OpenFlow
only uses ``pysat.solvers.Solver`` with ``cadical195`` (plus ``glucose41`` as
an optional fallback), which loads ``pysolvers`` and ``pyformula`` only.
"""

from __future__ import annotations

import argparse
import ast
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Sequence
from pathlib import Path

DEFAULT_SOLVERS: tuple[str, ...] = ("cadical195",)

KNOWN_SOLVERS: frozenset[str] = frozenset(
    {
        "cadical103",
        "cadical153",
        "cadical195",
        "cadical300",
        "ergo",
        "gluecard30",
        "gluecard41",
        "glucose30",
        "glucose41",
        "glucose421",
        "kissat404",
        "lingeling",
        "maplechrono",
        "maplecm",
        "maplesat",
        "mergesat3",
        "minicard",
        "minisat22",
        "minisatep",
        "minisatgh",
    }
)

_SOLVER_ALIAS_MAP: dict[str, str] = {
    "cadical195": "cadical195",
    "glucose41": "g4",
    "glucose30": "g3",
    "minisat22": "m22",
}


def parse_solver_list(raw: str, *, with_glucose: bool = False) -> list[str]:
    """Parse and validate a comma-separated solver list."""
    items = [part.strip().lower() for part in raw.split(",") if part.strip()]
    if with_glucose and "glucose41" not in items:
        items.append("glucose41")
    if not items:
        raise ValueError("At least one SAT solver must be specified")
    deduped: list[str] = []
    for name in items:
        if name not in KNOWN_SOLVERS:
            known = ", ".join(sorted(KNOWN_SOLVERS))
            raise ValueError(f"Unknown python-sat solver {name!r} (known: {known})")
        if name not in deduped:
            deduped.append(name)
    return deduped


def patch_setup_py_text(
    text: str,
    solvers: Sequence[str] = DEFAULT_SOLVERS,
    *,
    keep_pycard: bool = False,
    keep_scripts: bool = False,
    keep_six: bool = False,
) -> str:
    """Return a patched python-sat setup.py source with unused features removed."""
    solver_list = parse_solver_list(",".join(solvers))
    rendered_solvers = "[" + ", ".join(repr(s) for s in solver_list) + "]"

    out, count = re.subn(
        r"^to_install\s*=\s*\[[^\]]*\]",
        f"to_install = {rendered_solvers}",
        text,
        count=1,
        flags=re.MULTILINE | re.DOTALL,
    )
    if count != 1:
        raise ValueError("Could not locate 'to_install = [...]' in setup.py")

    # Guard Windows 'ergo' removal when 'ergo' is already excluded from to_install.
    out = re.sub(
        r"if\s+platform\.system\(\)\s*==\s*['\"]Windows['\"]\s*:\s*\n\s*to_install\.remove\(['\"]ergo['\"]\)",
        "if platform.system() == 'Windows' and 'ergo' in to_install:\n    to_install.remove('ergo')",
        out,
    )

    if not keep_pycard:
        out, ext_count = re.subn(
            r"ext_modules\s*=\s*\[\s*pycard_ext\s*,\s*pyformula_ext\s*,\s*pysolvers_ext\s*\]",
            "ext_modules=[pyformula_ext, pysolvers_ext]",
            out,
            count=1,
        )
        if ext_count != 1:
            raise ValueError("Could not locate ext_modules list in setup.py")

    if not keep_scripts:
        out = re.sub(
            r"packages\s*=\s*\[\s*['\"]pysat['\"]\s*,\s*['\"]pysat\.examples['\"]\s*,\s*['\"]pysat\.allies['\"]\s*\]\s*,\s*\n"
            r"\s*package_dir\s*=\s*\{[^}]*\}\s*,",
            "packages=['pysat'],",
            out,
            count=1,
        )
        out = re.sub(
            r"scripts\s*=\s*\[[^\]]*\]\s*\+\s*\\?\s*\[[^\]]*\]\s*,",
            "scripts=[],",
            out,
            count=1,
            flags=re.DOTALL,
        )

    if not keep_six:
        out = re.sub(
            r"install_requires\s*=\s*\[\s*['\"]six['\"]\s*\]\s*,",
            "install_requires=[],",
            out,
            count=1,
        )

    ast.parse(out, filename="setup.py")
    return out


def patch_pysat_tree(
    src_dir: Path,
    solvers: Sequence[str] = DEFAULT_SOLVERS,
    *,
    keep_pycard: bool = False,
    keep_scripts: bool = False,
    keep_six: bool = False,
) -> Path:
    """Patch ``setup.py`` inside an extracted python-sat source tree."""
    setup_py = src_dir / "setup.py"
    if not setup_py.is_file():
        raise FileNotFoundError(f"setup.py not found in {src_dir}")
    original = setup_py.read_text(encoding="utf-8")
    patched = patch_setup_py_text(
        original,
        solvers=solvers,
        keep_pycard=keep_pycard,
        keep_scripts=keep_scripts,
        keep_six=keep_six,
    )
    setup_py.write_text(patched, encoding="utf-8")
    return setup_py


def find_cached_sdist(uv_cache_dir: Path | None = None) -> Path | None:
    """Locate an already-extracted python-sat sdist in uv's local cache, if any."""
    base = uv_cache_dir or Path(os.environ.get("UV_CACHE_DIR", Path.home() / ".cache" / "uv"))
    if not base.is_dir():
        return None
    candidates = sorted(base.glob("sdists-*/pypi/python-sat/*/*/src/setup.py"))
    if not candidates:
        return None
    return candidates[-1].parent


def _safe_extract_tarball(archive_path: Path, dest_dir: Path) -> Path:
    """Extract a python-sat sdist tarball safely and return the inner root directory."""
    dest_resolved = dest_dir.resolve()
    with tarfile.open(archive_path, "r:*") as tf:
        for member in tf.getmembers():
            target = (dest_dir / member.name).resolve()
            if dest_resolved not in target.parents and target != dest_resolved:
                raise ValueError(f"Unsafe path in tarball: {member.name!r}")
        if sys.version_info >= (3, 12):
            tf.extractall(dest_dir, filter="data")
        else:
            tf.extractall(dest_dir)
    subdirs = [p for p in dest_dir.iterdir() if p.is_dir() and (p / "setup.py").is_file()]
    if len(subdirs) != 1:
        raise FileNotFoundError(f"Expected single python-sat source root in {archive_path}")
    return subdirs[0]


def prepare_source_tree(
    dest_dir: Path,
    *,
    source: Path | None = None,
    version_spec: str = "python-sat>=1.8",
    python_exe: str = sys.executable,
) -> Path:
    """Copy or download python-sat sdist source into ``dest_dir`` and return its path."""
    if source is not None:
        src = source.expanduser().resolve()
        if src.is_dir():
            out = dest_dir / "python-sat-src"
            shutil.copytree(src, out, symlinks=True)
            return out
        if src.is_file():
            return _safe_extract_tarball(src, dest_dir)
        raise FileNotFoundError(f"Source path does not exist: {src}")

    cached = find_cached_sdist()
    if cached is not None:
        out = dest_dir / "python-sat-src"
        shutil.copytree(cached, out, symlinks=True)
        return out

    dl_dir = dest_dir / "download"
    dl_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        python_exe,
        "-m",
        "pip",
        "download",
        "--no-binary",
        ":all:",
        "--no-deps",
        "-d",
        str(dl_dir),
        version_spec,
    ]
    subprocess.run(cmd, check=True)
    archives = sorted(dl_dir.glob("python*sat*.tar.gz"))
    if not archives:
        raise FileNotFoundError(f"No python-sat sdist archive downloaded into {dl_dir}")
    return _safe_extract_tarball(archives[-1], dest_dir)


def _is_android_env() -> bool:
    return (
        "ANDROID_ROOT" in os.environ
        or "TERMUX_VERSION" in os.environ
        or "android" in platform.platform().lower()
    )


def _build_env() -> dict[str, str]:
    env = dict(os.environ)
    env.setdefault("UV_LINK_MODE", "copy")
    if _is_android_env():
        cxxflags = env.get("CXXFLAGS", "")
        if "fwrite_unlocked" not in cxxflags:
            env["CXXFLAGS"] = f"{cxxflags} -Dfwrite_unlocked=fwrite".strip()
    return env


def install_or_build(
    src_dir: Path,
    *,
    python_exe: str = sys.executable,
    wheel_dir: Path | None = None,
) -> None:
    """Install the patched python-sat tree or build a wheel."""
    env = _build_env()
    uv_bin = shutil.which("uv")
    if wheel_dir is not None:
        wheel_dir.mkdir(parents=True, exist_ok=True)
        if uv_bin:
            cmd = [uv_bin, "build", "--wheel", "--out-dir", str(wheel_dir), str(src_dir)]
        else:
            cmd = [python_exe, "-m", "pip", "wheel", "--no-deps", "-w", str(wheel_dir), str(src_dir)]
        subprocess.run(cmd, check=True, env=env)
        return

    if uv_bin:
        cmd = [
            uv_bin,
            "pip",
            "install",
            "--python",
            python_exe,
            "--no-deps",
            "--reinstall",
            str(src_dir),
        ]
    else:
        cmd = [
            python_exe,
            "-m",
            "pip",
            "install",
            "--no-cache-dir",
            "--no-deps",
            "--force-reinstall",
            str(src_dir),
        ]
    subprocess.run(cmd, check=True, env=env)


def verify_installed_solvers(solvers: Sequence[str], *, python_exe: str = sys.executable) -> None:
    """Run a quick satisfiability smoke test for each compiled solver."""
    names = [_SOLVER_ALIAS_MAP.get(s, s) for s in solvers]
    code = (
        "from pysat.solvers import Solver\n"
        f"for name in {names!r}:\n"
        "    s = Solver(name=name, bootstrap_with=[[1, 2], [-1, 2]])\n"
        "    assert s.solve() is True\n"
        "    s.delete()\n"
    )
    subprocess.run([python_exe, "-c", code], check=True)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--solvers",
        default=",".join(DEFAULT_SOLVERS),
        help="Comma-separated python-sat C/C++ solvers to compile (default: cadical195).",
    )
    parser.add_argument(
        "--with-glucose",
        action="store_true",
        help="Also include glucose41 (OpenFlow's optional 'g4' fallback solver).",
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=None,
        help="Path to an existing python-sat sdist directory or .tar.gz archive.",
    )
    parser.add_argument(
        "--version-spec",
        default="python-sat>=1.8",
        help="Requirement specifier when downloading python-sat sdist via pip.",
    )
    parser.add_argument(
        "--patch-only",
        type=Path,
        default=None,
        metavar="DIR",
        help="Write the patched python-sat source tree to DIR and exit without building.",
    )
    parser.add_argument(
        "--wheel-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help="Build a wheel into DIR instead of installing into the active Python environment.",
    )
    parser.add_argument(
        "--python",
        default=sys.executable,
        help="Target Python interpreter for install/verification (default: sys.executable).",
    )
    parser.add_argument("--keep-pycard", action="store_true", help="Keep the unused pycard C++ extension.")
    parser.add_argument("--keep-scripts", action="store_true", help="Keep pysat.examples/allies and CLI scripts.")
    parser.add_argument("--keep-six", action="store_true", help="Keep the unused six install_requires dependency.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    solvers = parse_solver_list(args.solvers, with_glucose=args.with_glucose)

    with tempfile.TemporaryDirectory(prefix="openflow-min-pysat-") as tmp:
        tmp_path = Path(tmp)
        src_dir = prepare_source_tree(
            tmp_path,
            source=args.source,
            version_spec=args.version_spec,
            python_exe=args.python,
        )
        patch_pysat_tree(
            src_dir,
            solvers=solvers,
            keep_pycard=args.keep_pycard,
            keep_scripts=args.keep_scripts,
            keep_six=args.keep_six,
        )

        if args.patch_only is not None:
            out_dir = args.patch_only.expanduser().resolve()
            if out_dir.exists():
                shutil.rmtree(out_dir)
            shutil.copytree(src_dir, out_dir, symlinks=True)
            print(f"Patched python-sat source written to {out_dir} (solvers: {', '.join(solvers)})")
            return 0

        print(f"Building minimal python-sat with solvers: {', '.join(solvers)}")
        install_or_build(src_dir, python_exe=args.python, wheel_dir=args.wheel_dir)
        if args.wheel_dir is None:
            verify_installed_solvers(solvers, python_exe=args.python)
            print(f"Verified minimal python-sat ({', '.join(solvers)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
