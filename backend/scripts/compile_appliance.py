#!/usr/bin/env python3
"""Vendor build-stage compiler: converts backend/app into a closed-source binary distribution.

Executed ONLY inside the multi-stage ``Dockerfile.appliance`` builder stage (never shipped to
customers):
1. Compiles proprietary actuarial, optimization, simulation, exposure, adapter, and licensing
   modules (`app/engine/*`, `app/exposure/*`, `app/adapters/*`, `app/services/*`) into native
   stripped C-extension `.so` binaries via Cython 3 (`annotation_typing=False, binding=True`).
2. Compiles declarative SQLAlchemy 2.0 ORM & FastAPI route definitions (`app/db/*`, `app/models/*`,
   `app/main.py`, `app/routes_*.py`, `app/worker_app.py`) into docstring-stripped `.pyc` (`-OO -b`)
   so SQLAlchemy `Mapped[...]` and FastAPI `inspect.signature` introspection remain 100% intact.
3. Deletes ALL `.py`, `.c`, and `__pycache__` source artifacts from `app/` so zero readable source
   code exists anywhere in the final customer container image.
"""

from __future__ import annotations

import compileall
import os
from pathlib import Path
import shutil
import subprocess
import sys

from Cython.Build import cythonize
from setuptools import Distribution, Extension
from setuptools.command.build_ext import build_ext

# Directories whose modules are compiled to native stripped C-extension (.so) binaries
NATIVE_SO_PACKAGES = ("engine", "exposure", "adapters", "services")

# Modules kept on `-OO -b` bytecode because SQLAlchemy 2.0 declarative Mapped[...] inspects Python class dicts
BYTECODE_ONLY_FILES = {
    ("services", "program_watch_store.py"),
}


def _collect_targets(app_dir: Path) -> tuple[list[Path], list[Path]]:
    so_targets: list[Path] = []
    pyc_targets: list[Path] = []
    for py_file in sorted(app_dir.rglob("*.py")):
        rel = py_file.relative_to(app_dir)
        if py_file.name == "__init__.py":
            continue
        parts = rel.parts
        if len(parts) >= 2 and parts[0] in NATIVE_SO_PACKAGES and (parts[0], parts[-1]) not in BYTECODE_ONLY_FILES:
            so_targets.append(py_file)
        else:
            pyc_targets.append(py_file)
    return so_targets, pyc_targets


def _compile_native_extensions(backend_dir: Path, so_targets: list[Path]) -> None:
    if not so_targets:
        return
    extensions: list[Extension] = []
    for py_file in so_targets:
        rel_no_ext = py_file.relative_to(backend_dir).with_suffix("")
        mod_name = ".".join(rel_no_ext.parts)
        extensions.append(
            Extension(
                name=mod_name,
                sources=[str(py_file)],
                extra_compile_args=["-O2", "-g0"],
            )
        )

    ext_modules = cythonize(
        extensions,
        nthreads=max(1, (os.cpu_count() or 2)),
        compiler_directives={
            "language_level": "3",
            "binding": True,
            "annotation_typing": False,
            "always_allow_keywords": True,
        },
    )
    dist = Distribution({"name": "kraken-appliance-native", "ext_modules": ext_modules})
    cmd = build_ext(dist)
    cmd.inplace = 1
    cmd.ensure_finalized()
    cmd.run()

    # Strip symbol metadata from compiled .so binaries
    for so_file in (backend_dir / "app").rglob("*.so"):
        subprocess.run(["strip", "--strip-unneeded", str(so_file)], check=False)


def _compile_stripped_bytecode(pyc_targets: list[Path]) -> None:
    for py_file in pyc_targets:
        ok = compileall.compile_file(str(py_file), force=True, quiet=1, legacy=True, optimize=2)
        if not ok:
            raise RuntimeError(f"Bytecode compilation failed for {py_file}")


def _purge_sources(app_dir: Path, so_targets: list[Path], pyc_targets: list[Path]) -> None:
    for c_file in app_dir.rglob("*.c"):
        c_file.unlink()
    for py_file in so_targets + pyc_targets:
        if py_file.exists():
            py_file.unlink()
    for cache_dir in list(app_dir.rglob("__pycache__")):
        shutil.rmtree(cache_dir, ignore_errors=True)
    # Keep minimal zero-byte __init__.py package markers (strip comments/code from package __init__.py)
    for init_py in app_dir.rglob("__init__.py"):
        if init_py.stat().st_size > 0:
            compileall.compile_file(str(init_py), force=True, quiet=1, legacy=True, optimize=2)
            init_py.unlink()
        else:
            init_py.write_text("", encoding="utf-8")


def main() -> int:
    backend_dir = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
    os.chdir(backend_dir)
    app_dir = backend_dir / "app"
    if not app_dir.is_dir():
        raise RuntimeError(f"Missing app directory: {app_dir}")

    so_targets, pyc_targets = _collect_targets(app_dir)
    print(f"[appliance] Compiling {len(so_targets)} native Cython .so modules and {len(pyc_targets)} stripped .pyc modules...")
    _compile_native_extensions(backend_dir, so_targets)
    _compile_stripped_bytecode(pyc_targets)
    _purge_sources(app_dir, so_targets, pyc_targets)

    remaining_py = [p for p in app_dir.rglob("*.py") if p.name != "__init__.py" or p.stat().st_size > 0]
    if remaining_py:
        raise RuntimeError(f"Source purge incomplete; non-empty .py files remain: {remaining_py}")

    so_count = len(list(app_dir.rglob("*.so")))
    pyc_count = len(list(app_dir.rglob("*.pyc")))
    print(f"[appliance] Success: {so_count} stripped .so binaries, {pyc_count} stripped .pyc files, 0 source .py files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
