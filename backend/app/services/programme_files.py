"""Lazy per-programme folder storage and Legal Contract stage classification.

Folder layout under ``<data_dir>/programme_files``:
    <treaty_year>/<Cedent - Programme>/<Bucket>/[<Stage>/]<filename>

Subfolders are created lazily only when a file is actually saved into that bucket
(and stage). Subsequent files in the same bucket reuse the existing folder.
"""

from __future__ import annotations

import logging
import re
import shutil
from pathlib import Path
from typing import Any

from app.db.database import get_data_dir

logger = logging.getLogger(__name__)

BUCKET_FOLDER_NAMES: dict[str, str] = {
    "SUBMISSION": "Submission",
    "LEGAL_CONTRACT": "Legal Contract",
    "CORRESPONDENCE": "Correspondence",
    "PRICING": "Pricing",
}

CONTRACT_STAGE_FOLDER_NAMES: dict[str, str] = {
    "DRAFT": "Draft",
    "FOT": "FOT",
    "FINAL": "Final",
}

_FOT_RE = re.compile(
    r"\b(?:fot|firm\s+order(?:\s+terms|\s+slip)?|final\s+order\s+terms|order\s+terms)\b",
    re.IGNORECASE,
)
_DRAFT_RE = re.compile(
    r"\b(?:draft|redline|red-line|mark[\s-]?up|specimen|preliminary|proposed\s+wording|"
    r"for\s+review|indicative\s+wording|track(?:ed)?\s+changes|v0\.\d+)\b",
    re.IGNORECASE,
)
_FINAL_RE = re.compile(
    r"\b(?:final(?:\s+contract|\s+wording|\s+slip|\s+agreement)?|executed|fully\s+signed|"
    r"countersigned|signed\s+(?:contract|slip|wording|agreement)|binding\s+agreement|"
    r"treaty\s+wording|contract\s+of\s+reinsurance)\b",
    re.IGNORECASE,
)


def normalize_folder_bucket(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = str(raw).strip().upper().replace(" ", "_").replace("-", "_")
    if not cleaned:
        return None
    if cleaned not in BUCKET_FOLDER_NAMES:
        raise ValueError(
            f"Unknown folder bucket '{raw}'. Expected one of: {', '.join(sorted(BUCKET_FOLDER_NAMES))}."
        )
    return cleaned


def normalize_contract_stage(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = str(raw).strip().upper()
    if not cleaned:
        return None
    if cleaned not in CONTRACT_STAGE_FOLDER_NAMES:
        raise ValueError(
            f"Unknown contract stage '{raw}'. Expected one of: {', '.join(sorted(CONTRACT_STAGE_FOLDER_NAMES))}."
        )
    return cleaned


def _heuristic_contract_stage(filename: str, excerpt: str = "") -> str:
    name = (filename or "").strip()
    body = (excerpt or "")[:6000]

    # Filename cues carry the highest signal when present.
    if _FOT_RE.search(name):
        return "FOT"
    if _DRAFT_RE.search(name):
        return "DRAFT"
    if _FINAL_RE.search(name):
        return "FINAL"

    # Otherwise inspect extracted document text.
    if _FOT_RE.search(body):
        return "FOT"
    if _DRAFT_RE.search(body):
        return "DRAFT"
    if _FINAL_RE.search(body):
        return "FINAL"

    # Safe conservative default so unverified wording is never mislabeled as FINAL.
    return "DRAFT"


def classify_contract_stage(filename: str, excerpt: str = "") -> tuple[str, str]:
    """Classify a legal contract document into (DRAFT | FOT | FINAL, AI | HEURISTIC)."""
    try:
        from app.services.intake_parsers import _provider_ready
        from app.services.llm_router import complete_json_agnostic

        if _provider_ready():
            system_prompt = (
                "You classify reinsurance legal contract documents into exactly one stage: "
                "DRAFT (draft/redline/proposed/preliminary wording), "
                "FOT (Firm Order Terms / firm order slip / authorization), or "
                "FINAL (executed/final/signed treaty wording or final contract). "
                'Respond ONLY with valid JSON: {"stage": "DRAFT" | "FOT" | "FINAL"}.'
            )
            payload = {
                "filename": filename or "",
                "excerpt": (excerpt or "")[:4000],
            }
            parsed, _provider, _err = complete_json_agnostic(
                system_prompt=system_prompt,
                user_payload=payload,
                timeout_s=10.0,
                max_output_tokens=64,
            )
            if isinstance(parsed, dict):
                raw_stage = str(parsed.get("stage") or "").strip().upper()
                if raw_stage in CONTRACT_STAGE_FOLDER_NAMES:
                    return raw_stage, "AI"
    except Exception as exc:  # pragma: no cover - defensive fallback
        logger.debug("AI contract stage classification fell back to heuristic: %s", exc)

    return _heuristic_contract_stage(filename, excerpt), "HEURISTIC"


def programme_files_root() -> Path:
    """Root directory for lazy per-programme folder buckets."""
    return (get_data_dir() / "programme_files").resolve()


def _safe_segment(raw: str, fallback: str, max_len: int = 96) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", str(raw or "")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        return fallback
    return cleaned[:max_len].strip(" .") or fallback


def _safe_filename(filename: str, draft_id: str) -> str:
    base = Path(filename or "").name
    stem = _safe_segment(Path(base).stem, draft_id, max_len=120)
    ext = Path(base).suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,10}", ext or ""):
        ext = ".bin"
    return f"{stem}{ext}"


def _programme_folder_parts(contract: Any) -> tuple[str, str]:
    year = str(getattr(contract, "treaty_year", None) or "Unassigned")
    cedent = getattr(contract, "cedent_name", "") or ""
    prog_name = getattr(contract, "programme_name", "") or ""
    prog_id = getattr(contract, "programme_id", "") or "programme"
    label = f"{cedent} - {prog_name}".strip(" -") if (cedent or prog_name) else prog_id
    return _safe_segment(year, "Unassigned", max_len=16), _safe_segment(label, prog_id, max_len=96)


def _target_path(
    *,
    contract: Any,
    folder_bucket: str,
    contract_stage: str | None,
    filename: str,
    draft_id: str,
) -> Path:
    root = programme_files_root()
    year_seg, prog_seg = _programme_folder_parts(contract)
    bucket_seg = BUCKET_FOLDER_NAMES[folder_bucket]
    parts = [year_seg, prog_seg, bucket_seg]
    if folder_bucket == "LEGAL_CONTRACT" and contract_stage in CONTRACT_STAGE_FOLDER_NAMES:
        parts.append(CONTRACT_STAGE_FOLDER_NAMES[contract_stage])
    safe_name = _safe_filename(filename, draft_id)
    folder = root.joinpath(*parts)
    candidate = folder / safe_name
    return candidate


def _cleanup_empty_dirs(start_dir: Path, stop_root: Path) -> None:
    cur = start_dir.resolve()
    root = stop_root.resolve()
    while cur != root:
        try:
            cur.relative_to(root)
        except ValueError:
            break
        try:
            if cur.is_dir() and not any(cur.iterdir()):
                cur.rmdir()
            else:
                break
        except OSError:
            break
        cur = cur.parent


def write_programme_bucket_file(
    *,
    contract: Any | None,
    folder_bucket: str | None,
    contract_stage: str | None,
    filename: str,
    raw_bytes: bytes,
    draft_id: str,
) -> str | None:
    """Lazily create the target subfolder and write raw bytes into it.

    Returns the POSIX relative path under ``programme_files/``, or ``None`` if no
    programme/bucket was provided (so no empty subfolder is created).
    """
    if contract is None or not folder_bucket or folder_bucket not in BUCKET_FOLDER_NAMES:
        return None
    root = programme_files_root()
    candidate = _target_path(
        contract=contract,
        folder_bucket=folder_bucket,
        contract_stage=contract_stage,
        filename=filename,
        draft_id=draft_id,
    )
    if candidate.exists():
        # Avoid colliding with a different file of the same name in the same bucket.
        suffix_tag = _safe_segment(draft_id[-6:], "dup", max_len=12)
        candidate = candidate.with_name(f"{candidate.stem}_{suffix_tag}{candidate.suffix}")
    candidate.parent.mkdir(parents=True, exist_ok=True)
    candidate.write_bytes(raw_bytes)
    return candidate.resolve().relative_to(root).as_posix()


def move_programme_bucket_file(
    *,
    contract: Any | None,
    old_rel_path: str | None,
    folder_bucket: str | None,
    contract_stage: str | None,
    filename: str,
    draft_id: str,
    fallback_bytes_path: Path | None = None,
) -> str | None:
    """Move an existing bucketed file into a new lazy subfolder (and prune empty old dirs)."""
    root = programme_files_root()
    old_abs: Path | None = None
    if old_rel_path:
        try:
            cand = (root / old_rel_path).resolve()
            cand.relative_to(root)
            if cand.is_file():
                old_abs = cand
        except (ValueError, OSError):
            old_abs = None

    if contract is None or not folder_bucket or folder_bucket not in BUCKET_FOLDER_NAMES:
        if old_abs is not None:
            parent = old_abs.parent
            try:
                old_abs.unlink()
            except OSError:
                pass
            _cleanup_empty_dirs(parent, root)
        return None

    target = _target_path(
        contract=contract,
        folder_bucket=folder_bucket,
        contract_stage=contract_stage,
        filename=filename,
        draft_id=draft_id,
    )
    if old_abs is not None and old_abs == target.resolve():
        return old_abs.relative_to(root).as_posix()

    if target.exists():
        suffix_tag = _safe_segment(draft_id[-6:], "dup", max_len=12)
        target = target.with_name(f"{target.stem}_{suffix_tag}{target.suffix}")

    if old_abs is not None:
        old_parent = old_abs.parent
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old_abs), str(target))
        _cleanup_empty_dirs(old_parent, root)
        return target.resolve().relative_to(root).as_posix()

    if fallback_bytes_path is not None and fallback_bytes_path.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(fallback_bytes_path), str(target))
        return target.resolve().relative_to(root).as_posix()

    # Even if raw bytes were not kept (e.g. YELT/ELT), still return the logical relative path
    # without creating an empty folder on disk.
    return target.relative_to(root).as_posix()
