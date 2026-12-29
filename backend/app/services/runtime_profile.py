"""Hardware-aware runtime profile for Starter Cloud, Enterprise Cloud, and On-Premise deployments.

When ``KRAKEN_DEPLOYMENT_PROFILE`` is unset (or ``starter_cloud``), every capacity limit stays
on the conservative 2 GB / 1 vCPU baseline so small cloud containers (Render) and existing CI
suites keep identical deterministic behavior.

Setting ``KRAKEN_DEPLOYMENT_PROFILE=onprem`` or ``KRAKEN_DEPLOYMENT_PROFILE=enterprise_cloud``
unlocks multi-core concurrency, large in-RAM YELT & Deal Analytics caches, larger PostgreSQL
connection pools, and skips per-request ``malloc_trim`` page-table churn. Every individual knob
can also be overridden explicitly via environment variables.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
from typing import Literal, Mapping

DeploymentProfileName = Literal["starter_cloud", "enterprise_cloud", "onprem"]

PROFILE_ENV = "KRAKEN_DEPLOYMENT_PROFILE"
HOST_CPU_ENV = "KRAKEN_HOST_CPU_CORES"
HOST_MEM_ENV = "KRAKEN_HOST_MEMORY_GB"
HEAVY_CONCURRENCY_ENV = "KRAKEN_HEAVY_CONCURRENCY"
TRIM_MEMORY_ENV = "KRAKEN_TRIM_MEMORY"
YELT_CACHE_MAX_ENV = "KRAKEN_YELT_CACHE_MAX"
ANALYTICS_CACHE_MAX_ENV = "KRAKEN_DEAL_ANALYTICS_CACHE_MAX"
DB_POOL_SIZE_ENV = "KRAKEN_DB_POOL_SIZE"
DB_MAX_OVERFLOW_ENV = "KRAKEN_DB_MAX_OVERFLOW"

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})


def _positive_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        val = int(text)
    except ValueError:
        return None
    return val if val > 0 else None


def _parse_bool(raw: str | None) -> bool | None:
    if raw is None:
        return None
    norm = raw.strip().lower()
    if norm in _TRUTHY:
        return True
    if norm in _FALSY:
        return False
    return None


def detect_host_cpu_cores(env: Mapping[str, str] | None = None) -> int:
    source = os.environ if env is None else env
    override = _positive_int(source.get(HOST_CPU_ENV))
    if override is not None:
        return override
    return max(1, int(os.cpu_count() or 1))


def detect_host_memory_gb(env: Mapping[str, str] | None = None) -> int:
    """Detect available container/host physical memory in GiB (rounded to nearest int >= 1)."""
    source = os.environ if env is None else env
    override = _positive_int(source.get(HOST_MEM_ENV))
    if override is not None:
        return override

    detected_bytes: int | None = None

    # 1. Linux cgroup v2 / v1 container limit (respects Docker / ECS / Azure Container Apps limits)
    for cg_path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        p = Path(cg_path)
        if p.exists():
            try:
                raw = p.read_text(encoding="utf-8").strip()
                if raw and raw != "max":
                    limit_b = int(raw)
                    # Ignore unlimited sentinel values (~2^63)
                    if 0 < limit_b < (1 << 50):
                        detected_bytes = limit_b
                        break
            except (OSError, ValueError):
                pass

    # 2. Linux /proc/meminfo physical host RAM (cap cgroup limit by physical host RAM)
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        try:
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                if line.startswith("MemTotal:"):
                    parts = line.split()
                    host_b = int(parts[1]) * 1024
                    detected_bytes = min(detected_bytes, host_b) if detected_bytes else host_b
                    break
        except (OSError, ValueError, IndexError):
            pass

    # 3. Windows GlobalMemoryStatusEx fallback
    if detected_bytes is None and os.name == "nt":
        try:
            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(stat)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                detected_bytes = int(stat.ullTotalPhys)
        except Exception:
            pass

    if detected_bytes is None or detected_bytes <= 0:
        return 2
    return max(1, int(round(detected_bytes / (1024 ** 3))))


def resolve_profile_name(env: Mapping[str, str] | None = None) -> DeploymentProfileName:
    source = os.environ if env is None else env
    raw = (source.get(PROFILE_ENV) or "").strip().lower().replace("-", "_")
    if raw in ("onprem", "on_prem", "on_premise", "baremetal", "appliance"):
        return "onprem"
    if raw in ("enterprise_cloud", "enterprise", "aws", "azure", "gcp", "corporate_cloud"):
        return "enterprise_cloud"
    return "starter_cloud"


@dataclass(frozen=True)
class RuntimeProfile:
    profile: DeploymentProfileName
    cpu_cores: int
    memory_gb: int
    heavy_concurrency: int
    trim_memory_after_eval: bool
    yelt_cache_max: int
    deal_analytics_cache_max: int
    db_pool_size: int
    db_max_overflow: int
    recommended_rayon_threads: int


def get_runtime_profile(env: Mapping[str, str] | None = None) -> RuntimeProfile:
    """Resolve effective runtime sizing parameters from profile + hardware + env overrides."""
    source = os.environ if env is None else env
    profile = resolve_profile_name(source)

    if profile == "starter_cloud":
        cpu_cores = _positive_int(source.get(HOST_CPU_ENV)) or 1
        memory_gb = _positive_int(source.get(HOST_MEM_ENV)) or 2
        default_conc = 1
        default_trim = True
        default_yelt_cache = 6
        default_analytics_cache = 64
        default_pool = 5
        default_overflow = 5
    elif profile == "onprem":
        cpu_cores = detect_host_cpu_cores(source)
        memory_gb = detect_host_memory_gb(source)
        # ~16 GB per concurrent full-book NumPy/Rayon evaluation gives comfortable headroom
        default_conc = max(2, min(16, max(1, memory_gb // 16))) if memory_gb >= 16 else max(1, memory_gb // 8)
        default_trim = memory_gb < 8
        default_yelt_cache = 512 if memory_gb >= 64 else max(24, memory_gb * 4)
        default_analytics_cache = 1024 if memory_gb >= 64 else 256
        default_pool = 24
        default_overflow = 36
    else:  # enterprise_cloud
        cpu_cores = detect_host_cpu_cores(source)
        memory_gb = detect_host_memory_gb(source)
        default_conc = max(2, min(12, max(1, memory_gb // 12))) if memory_gb >= 16 else 1
        default_trim = memory_gb < 8
        default_yelt_cache = max(32, min(512, memory_gb * 4)) if memory_gb >= 8 else 12
        default_analytics_cache = 512 if memory_gb >= 16 else 128
        default_pool = 20
        default_overflow = 30

    heavy_concurrency = _positive_int(source.get(HEAVY_CONCURRENCY_ENV)) or default_conc
    trim_override = _parse_bool(source.get(TRIM_MEMORY_ENV))
    trim_memory = default_trim if trim_override is None else trim_override
    yelt_cache_max = _positive_int(source.get(YELT_CACHE_MAX_ENV)) or default_yelt_cache
    analytics_cache_max = _positive_int(source.get(ANALYTICS_CACHE_MAX_ENV)) or default_analytics_cache
    db_pool_size = _positive_int(source.get(DB_POOL_SIZE_ENV)) or default_pool
    db_max_overflow = _positive_int(source.get(DB_MAX_OVERFLOW_ENV)) or default_overflow
    rayon_env = _positive_int(source.get("RAYON_NUM_THREADS"))
    recommended_rayon = rayon_env or max(1, cpu_cores // max(1, heavy_concurrency))

    return RuntimeProfile(
        profile=profile,
        cpu_cores=cpu_cores,
        memory_gb=memory_gb,
        heavy_concurrency=heavy_concurrency,
        trim_memory_after_eval=trim_memory,
        yelt_cache_max=yelt_cache_max,
        deal_analytics_cache_max=analytics_cache_max,
        db_pool_size=db_pool_size,
        db_max_overflow=db_max_overflow,
        recommended_rayon_threads=recommended_rayon,
    )
