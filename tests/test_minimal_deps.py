"""Regression tests for minimal optional dependencies and python-sat source patching."""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import build_minimal_pysat

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    tomllib: Any = None

REPO_ROOT = Path(__file__).resolve().parents[1]

_SAMPLE_PYSAT_SETUP_PY = """\
import platform
from setuptools import Extension, setup

to_install = ['cadical103', 'cadical153', 'cadical195', 'cadical300',
              'ergo', 'gluecard30', 'gluecard41', 'glucose30', 'glucose41',
              'glucose421', 'kissat404', 'lingeling', 'maplechrono',
              'maplecm', 'maplesat', 'mergesat3', 'minicard', 'minisat22',
              'minisatgh', 'minisatep']

if platform.system() == 'Windows':
    to_install.remove('ergo')

example_scripts = ['bbscan', 'rc2']
allies_scripts = ['approxmc', 'unigen']

pycard_ext = Extension('pycard', sources=['cardenc/pycard.cc'])
pyformula_ext = Extension('pyformula', sources=['formula/pyformula.cc'])
pysolvers_ext = Extension('pysolvers', sources=['solvers/pysolvers.cc'])

setup(
    name='python-sat',
    packages=['pysat', 'pysat.examples', 'pysat.allies'],
    package_dir={'pysat.examples': 'examples', 'pysat.allies': 'allies'},
    version='1.9.dev27',
    ext_modules=[pycard_ext, pyformula_ext, pysolvers_ext],
    scripts=['examples/{0}.py'.format(s) for s in example_scripts] + \\
            ['allies/{0}.py'.format(s) for s in allies_scripts],
    install_requires=['six'],
)
"""


@pytest.mark.skipif(tomllib is None, reason="tomllib requires Python >= 3.11")
def test_pyproject_minimal_runtime_and_split_extras() -> None:
    assert tomllib is not None
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    # Core runtime stays 100% pure stdlib.
    assert data["project"]["dependencies"] == []

    extras = data["project"]["optional-dependencies"]
    server_reqs = extras["server"]
    assert any(r.startswith("fastapi>=") for r in server_reqs)
    assert any(r.startswith("uvicorn>=") for r in server_reqs)
    assert any(r.startswith("psycopg[pool]>=") for r in server_reqs)
    # Heavy/optional C, Rust, bundled-libpq, and test-only packages stay out of base server.
    assert not any("uvicorn[standard]" in r for r in server_reqs)
    assert not any("psycopg[binary" in r for r in server_reqs)
    assert not any(r.startswith("orjson") for r in server_reqs)
    assert not any(r.startswith("httpx") for r in server_reqs)

    assert any(r.startswith("orjson>=") for r in extras["server-accel"])
    assert any(r.startswith("uvicorn[standard]>=") for r in extras["server-accel"])
    assert any(r.startswith("psycopg[binary]>=") for r in extras["server-binary"])

    groups = data["dependency-groups"]
    assert any(isinstance(r, str) and r.startswith("pytest>=") for r in groups["test"])
    assert any(isinstance(r, str) and r.startswith("httpx>=") for r in groups["test"])
    assert not any(
        isinstance(r, str) and r.startswith(("playwright", "pyright", "hypothesis", "pre-commit"))
        for r in groups["test"]
    )
    assert {"include-group": "test"} in groups["dev"]
    assert {"include-group": "lint"} in groups["dev"]


def test_patch_setup_py_strips_unused_solvers_extensions_and_scripts() -> None:
    patched = build_minimal_pysat.patch_setup_py_text(_SAMPLE_PYSAT_SETUP_PY)
    ast.parse(patched)

    assert "to_install = ['cadical195']" in patched
    assert "if platform.system() == 'Windows' and 'ergo' in to_install:" in patched
    assert "ext_modules=[pyformula_ext, pysolvers_ext]" in patched
    assert "packages=['pysat']," in patched
    assert "scripts=[]," in patched
    assert "install_requires=[]," in patched
    assert "mergesat3" not in patched


def test_patch_only_cli_and_glucose_flag(tmp_path: Path) -> None:
    src = tmp_path / "upstream"
    src.mkdir()
    (src / "setup.py").write_text(_SAMPLE_PYSAT_SETUP_PY, encoding="utf-8")
    # Upstream python-sat sdists include relative/dangling symlinks in unused solvers (e.g. kissat404).
    kissat_dir = src / "solvers" / "kissat404" / "src"
    kissat_dir.mkdir(parents=True)
    (kissat_dir / "configure").symlink_to("../missing-configure")
    out = tmp_path / "patched"

    rc = build_minimal_pysat.main(
        ["--source", str(src), "--with-glucose", "--patch-only", str(out)]
    )
    assert rc == 0
    result = (out / "setup.py").read_text(encoding="utf-8")
    assert "to_install = ['cadical195', 'glucose41']" in result

    with pytest.raises(ValueError, match="Unknown python-sat solver"):
        build_minimal_pysat.parse_solver_list("cadical195,not_a_solver")
