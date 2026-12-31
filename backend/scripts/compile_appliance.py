#!/usr/bin/env python3
"""Vendor build-stage compiler: converts backend/app into a closed-source binary distribution.

Executed ONLY inside the multi-stage ``Dockerfile.appliance`` builder stage (never shipped to
customers):
1. Locks ``app/services/licensing.py`` (`APPLIANCE_LOCKED = True` + baked-in vendor Ed25519
   public key) BEFORE compilation so env vars (`KRAKEN_REQUIRE_LICENSE=0` or
   `KRAKEN_LICENSE_PUBLIC_KEY=...`) can never disable or spoof enterprise licensing.
2. Compiles proprietary actuarial, optimization, simulation, exposure, adapter, and licensing
   modules (`app/engine/*`, `app/exposure/*`, `app/adapters/*`, `app/services/*`) into native
   stripped C-extension `.so` binaries via Cython 3 (`annotation_typing=False, binding=True`).
   Modules defining Pydantic v2 models or SQLAlchemy 2.0 `Mapped[...]` tables are safely routed
   to `-OO -b` stripped bytecode if needed so FastAPI/Pydantic/SQLAlchemy introspection remains
   100% deterministic.
3. Deletes ALL `.py`, `.c`, and `__pycache__` source artifacts from `app/` so zero readable source
   code exists anywhere in the final customer container image.
"""

from __future__ import annotations

import argparse
import compileall
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

# Directories whose modules are compiled to native stripped C-extension (.so) binaries
NATIVE_SO_PACKAGES = ("engine", "exposure", "adapters", "services")

# Modules kept on `-OO -b` bytecode because SQLAlchemy 2.0 declarative Mapped[...] inspects Python class dicts
BYTECODE_ONLY_FILES = {
    ("services", "program_watch_store.py"),
}


def _patch_appliance_licensing(backend_dir: Path, vendor_public_key: str, *, allow_dev_key: bool) -> None:
    lic_path = backend_dir / "app" / "services" / "licensing.py"
    text = lic_path.read_text(encoding="utf-8")

    key = vendor_public_key.strip()
    if not key:
        if not allow_dev_key:
            raise RuntimeError(
                "KRAKEN_VENDOR_PUBLIC_KEY build-arg is required for customer appliance builds "
                "(pass --allow-dev-key ONLY for internal CI smoke tests)."
            )
    else:
        raw_key = bytes.fromhex(key)
        if len(raw_key) != 32:
            raise RuntimeError("KRAKEN_VENDOR_PUBLIC_KEY must be exactly 64 hex chars (32-byte Ed25519 public key)")
        # Validate that the public key lies on the Ed25519 curve, is non-torsion, and is not the dev placeholder key
        sys.path.insert(0, str(backend_dir))
        try:
            from app.services.licensing import DEFAULT_VENDOR_PUBLIC_KEY_HEX, is_valid_ed25519_public_key

            if not allow_dev_key and key.lower() == DEFAULT_VENDOR_PUBLIC_KEY_HEX.strip().lower():
                raise RuntimeError(
                    "Refusing to bake placeholder DEFAULT_VENDOR_PUBLIC_KEY_HEX into customer appliance "
                    "(pass --allow-dev-key ONLY for internal CI smoke tests)."
                )
            if not is_valid_ed25519_public_key(raw_key):
                raise RuntimeError(
                    "KRAKEN_VENDOR_PUBLIC_KEY is not a valid prime-order Ed25519 public key (off-curve or low-order torsion point)."
                )
        finally:
            if sys.path and sys.path[0] == str(backend_dir):
                sys.path.pop(0)
        text, n_key = re.subn(
            r'DEFAULT_VENDOR_PUBLIC_KEY_HEX\s*=\s*\(\s*"[0-9a-fA-F]+"\s*\)',
            f'DEFAULT_VENDOR_PUBLIC_KEY_HEX = (\n    "{key.lower()}"\n)',
            text,
        )
        if n_key != 1:
            raise RuntimeError(f"Expected 1 DEFAULT_VENDOR_PUBLIC_KEY_HEX match in licensing.py, got {n_key}")

    text, n_lock = re.subn(r"\bAPPLIANCE_LOCKED\s*=\s*False\b", "APPLIANCE_LOCKED = True", text)
    if n_lock != 1:
        raise RuntimeError(f"Expected 1 APPLIANCE_LOCKED = False match in licensing.py, got {n_lock}")

    lic_path.write_text(text, encoding="utf-8")
    print(
        f"[appliance] Baked APPLIANCE_LOCKED=True "
        f"({'custom vendor Ed25519 key' if key else 'DEV placeholder key -- CI only'}) into licensing.py"
    )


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
    from Cython.Build import cythonize
    from setuptools import Distribution, Extension
    from setuptools.command.build_ext import build_ext

    extensions: list[Extension] = []
    for py_file in so_targets:
        rel_no_ext = py_file.relative_to(backend_dir).with_suffix("")
        mod_name = ".".join(rel_no_ext.parts)
        extensions.append(
            Extension(
                name=mod_name,
                sources=[str(py_file)],
                # -O1 keeps full native ELF binary IP protection while compiling large Cython
                # modules (e.g. optimizer.py) 3-4x faster; heavy inner loops run in Rust (--release -O3).
                extra_compile_args=["-O1", "-g0"],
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
    cmd.parallel = max(1, (os.cpu_count() or 2))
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
    parser = argparse.ArgumentParser(description="Compile closed-source Kraken binary appliance")
    parser.add_argument("backend_dir", nargs="?", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--vendor-public-key", default="", help="64-char hex Ed25519 vendor public key to bake in")
    parser.add_argument(
        "--allow-dev-key",
        action="store_true",
        help="Allow building with placeholder key for internal CI verification only",
    )
    args = parser.parse_args()

    backend_dir = Path(args.backend_dir).resolve()
    os.chdir(backend_dir)
    app_dir = backend_dir / "app"
    if not app_dir.is_dir():
        raise RuntimeError(f"Missing app directory: {app_dir}")

    _patch_appliance_licensing(backend_dir, args.vendor_public_key, allow_dev_key=args.allow_dev_key)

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
