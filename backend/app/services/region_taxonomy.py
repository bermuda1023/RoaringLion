"""Customer-configurable Area/State -> Firm Region Mapping Taxonomy.

Catastrophe models (RMS RDM / AIR Touchstone) routinely emit results at State,
Area, or CRESTA granularity (e.g. ``US-TX-WS``, ``US-LA-WS``, ``US-AL-WS``),
while each reinsurance firm defines its own Risk Committee regions (e.g.
``US-GULF = [US-TX, US-LA, US-AL, US-MS]``).

Design invariants:
- Persisted in ``DeskPreferenceRecord`` (key ``kraken_region_taxonomy_v1``) so
  zero new ORM tables / Alembic migrations are required (preserves 50 tables).
- Raw area/state-level Simulation Sets stay untouched on disk so underwriters can
  still filter or exclude individual states in Structuring Studio, and changing
  the firm's Region Mapping never requires re-running RMS or AIR.
- Defaults to ``active=False`` with a rich US/Global starter template so fresh
  installs and existing house books remain 100% unchanged until a licensee saves
  and activates their firm's mapping.
- Rejects duplicate area assignments across two different regions (zero double
  counting) and preserves unmapped areas rather than dropping them.
"""

from __future__ import annotations

import csv
import io
import json
import re
import time
from contextvars import ContextVar, Token
from datetime import datetime, timezone
from typing import Any, Literal

import numpy as np

from app.db.database import get_session
from app.db.models import DeskPreferenceRecord
from app.engine.sim_generator import YeltTable, rp_keys_for
from app.models.common import CamelModel
from app.services.actor_identity import current_identity
from app.services.lineage import canonical_hash
from app.services.spreadsheet_safety import SafeCsvWriter, starts_like_formula

REGION_TAXONOMY_PREF_KEY = "kraken_region_taxonomy_v1"

_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,31}$")

# Bound on remote HTTP/Modal workers (which have no DB connection) so regional rollups match API 100%.
_TAXONOMY_OVERRIDE: ContextVar[RegionTaxonomyConfig | None] = ContextVar(
    "kraken_region_taxonomy_override",
    default=None,
)


def bind_region_taxonomy(config: RegionTaxonomyConfig | dict[str, Any] | None) -> Token:
    if isinstance(config, dict):
        parsed = RegionTaxonomyConfig.model_validate(config)
    else:
        parsed = config
    return _TAXONOMY_OVERRIDE.set(parsed)


def reset_region_taxonomy_binding(token: Token) -> None:
    _TAXONOMY_OVERRIDE.reset(token)


class RegionDefinition(CamelModel):
    region_code: str
    label: str
    country: str = ""
    areas: list[str] = []


class RegionTaxonomyConfig(CamelModel):
    active: bool = False
    regions: list[RegionDefinition] = []
    source: Literal["default", "saved"] = "default"
    updated_at: str = ""
    updated_by: str = ""
    version: int = 1


class RegionTaxonomySaveRequest(CamelModel):
    active: bool = True
    regions: list[RegionDefinition] = []


class RegionMappingPreviewRequest(CamelModel):
    keys: list[str] = []
    active: bool | None = None
    regions: list[RegionDefinition] | None = None


class RegionMappingPreviewItem(CamelModel):
    source_key: str
    area: str
    peril: str
    mapped_region: str
    mapped_region_label: str
    mapped_region_peril: str
    matched_rule: bool


class RegionMappingPreviewResponse(CamelModel):
    active: bool
    items: list[RegionMappingPreviewItem]
    grouped_counts: dict[str, int]


def default_region_definitions() -> list[RegionDefinition]:
    """Sensible out-of-the-box US/Global starter taxonomy licensees can customize."""
    return [
        RegionDefinition(
            region_code="US-GULF",
            label="US Gulf",
            country="US",
            areas=["US-TX", "US-LA", "US-AL", "US-MS"],
        ),
        RegionDefinition(
            region_code="US-FL",
            label="Florida",
            country="US",
            areas=["US-FL", "US-FL-TRI"],
        ),
        RegionDefinition(
            region_code="US-SE",
            label="US Southeast",
            country="US",
            areas=["US-SE", "US-GA", "US-SC", "US-NC", "US-VA"],
        ),
        RegionDefinition(
            region_code="US-NE",
            label="US Northeast",
            country="US",
            areas=[
                "US-NE", "US-NY", "US-NJ", "US-MA", "US-CT", "US-RI",
                "US-NH", "US-VT", "US-ME", "US-PA", "US-DE", "US-MD", "US-DC",
            ],
        ),
        RegionDefinition(
            region_code="US-MW",
            label="US Midwest & Plains",
            country="US",
            areas=[
                "US-MW", "US-IL", "US-IN", "US-IA", "US-KS", "US-MI", "US-MN",
                "US-MO", "US-NEB", "US-ND", "US-OH", "US-OK", "US-SD", "US-WI",
                "US-AR", "US-KY", "US-TN", "US-WV",
            ],
        ),
        RegionDefinition(
            region_code="US-CA",
            label="California",
            country="US",
            areas=["US-CA"],
        ),
        RegionDefinition(
            region_code="US-PNW",
            label="Pacific Northwest",
            country="US",
            areas=["US-PNW", "US-WA", "US-OR", "US-ID", "US-AK"],
        ),
        RegionDefinition(
            region_code="US-WEST",
            label="US Mountain & Hawaii",
            country="US",
            areas=["US-AZ", "US-CO", "US-NM", "US-NV", "US-UT", "US-WY", "US-MT", "US-HI"],
        ),
        RegionDefinition(
            region_code="EU-CORE",
            label="Europe",
            country="EU",
            areas=["EU-DE", "EU-UK", "EU-FR", "EU-NL", "EU-BE", "EU-CH", "EU-AT", "EU-IT"],
        ),
        RegionDefinition(
            region_code="JP",
            label="Japan",
            country="JP",
            areas=["JP-KANTO", "JP-TY", "JP-KANSAI"],
        ),
        RegionDefinition(
            region_code="AU",
            label="Australia",
            country="AU",
            areas=["AU-QLD", "AU-NSW", "AU-VIC", "AU-WA"],
        ),
    ]


def _norm_code(raw: str) -> str:
    return re.sub(r"[^A-Z0-9_-]+", "-", (raw or "").strip().upper()).strip("-")


def _validate_regions(raw_regions: list[RegionDefinition]) -> list[RegionDefinition]:
    seen_regions: set[str] = set()
    area_owner: dict[str, str] = {}
    cleaned: list[RegionDefinition] = []

    for r in raw_regions:
        rc = _norm_code(r.region_code)
        if not rc or not _CODE_RE.match(rc):
            raise ValueError(
                f"Invalid region code '{r.region_code}'. Use 1-32 uppercase letters, digits, '-' or '_'."
            )
        if rc in seen_regions:
            raise ValueError(f"Duplicate region code '{rc}' in region taxonomy.")
        seen_regions.add(rc)

        label = (r.label or "").strip() or rc
        country = _norm_code(r.country) if (r.country or "").strip() else ""
        dedup_areas: list[str] = []
        seen_local: set[str] = set()
        for raw_area in r.areas or []:
            ac = _norm_code(raw_area)
            if not ac:
                continue
            if not _CODE_RE.match(ac):
                raise ValueError(f"Invalid area code '{raw_area}' under region '{rc}'.")
            if ac in seen_local:
                continue
            prev_owner = area_owner.get(ac)
            if prev_owner is not None and prev_owner != rc:
                raise ValueError(
                    f"Area '{ac}' is assigned to both '{prev_owner}' and '{rc}'. "
                    "Each state/area may belong to at most one firm region to prevent double-counting."
                )
            area_owner[ac] = rc
            seen_local.add(ac)
            dedup_areas.append(ac)

        cleaned.append(
            RegionDefinition(
                region_code=rc,
                label=label,
                country=country,
                areas=dedup_areas,
            )
        )
    return cleaned


_TAXONOMY_CACHE_VALUE: RegionTaxonomyConfig | None = None
_TAXONOMY_CACHE_TS: float = 0.0
_TAXONOMY_CACHE_TTL_S: float = 2.0


def invalidate_region_taxonomy_cache() -> None:
    global _TAXONOMY_CACHE_VALUE, _TAXONOMY_CACHE_TS
    _TAXONOMY_CACHE_VALUE = None
    _TAXONOMY_CACHE_TS = 0.0


def region_taxonomy_signature(taxonomy: RegionTaxonomyConfig | None = None) -> str:
    """Fast deterministic cache-key token for active region mappings (`'inactive'` when off)."""
    tax = taxonomy if taxonomy is not None else load_region_taxonomy()
    if not tax.active:
        return "inactive"
    return canonical_hash(
        {
            "active": True,
            "v": tax.version,
            "regions": [(r.region_code, list(r.areas)) for r in tax.regions],
        }
    )[:16]


def load_region_taxonomy() -> RegionTaxonomyConfig:
    """Load persisted firm region taxonomy, falling back to inactive default template."""
    global _TAXONOMY_CACHE_VALUE, _TAXONOMY_CACHE_TS
    override = _TAXONOMY_OVERRIDE.get()
    if override is not None:
        return override
    now_mono = time.monotonic()
    if _TAXONOMY_CACHE_VALUE is not None and (now_mono - _TAXONOMY_CACHE_TS) < _TAXONOMY_CACHE_TTL_S:
        return _TAXONOMY_CACHE_VALUE
    try:
        with get_session() as db:
            rec = db.get(DeskPreferenceRecord, REGION_TAXONOMY_PREF_KEY)
            if rec is None or not rec.value_json:
                cfg = RegionTaxonomyConfig(
                    active=False,
                    regions=default_region_definitions(),
                    source="default",
                    version=1,
                )
                _TAXONOMY_CACHE_VALUE = cfg
                _TAXONOMY_CACHE_TS = now_mono
                return cfg
            parsed = json.loads(rec.value_json)
            if not isinstance(parsed, dict):
                raise ValueError("Invalid taxonomy JSON")
            raw_regions = parsed.get("regions")
            regions = (
                [RegionDefinition.model_validate(item) for item in raw_regions]
                if isinstance(raw_regions, list)
                else default_region_definitions()
            )
            cfg = RegionTaxonomyConfig(
                active=bool(parsed.get("active", False)),
                regions=regions,
                source="saved",
                updated_at=str(parsed.get("updated_at") or ""),
                updated_by=str(parsed.get("updated_by") or ""),
                version=max(1, int(parsed.get("version") or 1)),
            )
            _TAXONOMY_CACHE_VALUE = cfg
            _TAXONOMY_CACHE_TS = now_mono
            return cfg
    except Exception:
        return RegionTaxonomyConfig(
            active=False,
            regions=default_region_definitions(),
            source="default",
            version=1,
        )


def save_region_taxonomy(req: RegionTaxonomySaveRequest) -> RegionTaxonomyConfig:
    cleaned = _validate_regions(req.regions)
    invalidate_region_taxonomy_cache()
    prev = load_region_taxonomy()
    actor = current_identity()
    actor_name = ((actor.name or actor.system_job) if actor else "") or "desk"
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    next_ver = (prev.version + 1) if prev.source == "saved" else 1

    doc = {
        "active": bool(req.active),
        "regions": [r.model_dump() for r in cleaned],
        "updated_at": now,
        "updated_by": actor_name,
        "version": next_ver,
    }
    with get_session() as db:
        rec = db.get(DeskPreferenceRecord, REGION_TAXONOMY_PREF_KEY)
        if rec is None:
            db.add(DeskPreferenceRecord(pref_key=REGION_TAXONOMY_PREF_KEY, value_json=json.dumps(doc)))
        else:
            rec.value_json = json.dumps(doc)
        from app.services.audit_trail import record_settings_change

        record_settings_change(
            db,
            summary=f"Region taxonomy saved ({'active' if req.active else 'inactive'}, {len(cleaned)} regions)",
            before={"active": prev.active, "version": prev.version, "regionCount": len(prev.regions)},
            after={"active": bool(req.active), "version": next_ver, "regionCount": len(cleaned)},
        )
        db.commit()

    invalidate_region_taxonomy_cache()
    # Invalidate downstream DAG, Deal Analytics & rollup caches immediately so new region rollups take effect
    try:
        from app.engine.slice_runner import clear_dag_cache
        from app.services.calc_cache import mark_results_stale
        from app.services.deal_analytics_cache import clear_deal_analytics_cache

        clear_dag_cache()
        clear_deal_analytics_cache()
        mark_results_stale()
    except Exception:
        pass

    return RegionTaxonomyConfig(
        active=bool(req.active),
        regions=cleaned,
        source="saved",
        updated_at=now,
        updated_by=actor_name,
        version=next_ver,
    )


def reset_region_taxonomy() -> RegionTaxonomyConfig:
    prev = load_region_taxonomy()
    with get_session() as db:
        rec = db.get(DeskPreferenceRecord, REGION_TAXONOMY_PREF_KEY)
        if rec is not None:
            db.delete(rec)
            from app.services.audit_trail import record_settings_change

            record_settings_change(
                db,
                summary="Region taxonomy reset to default starter template",
                before={"active": prev.active, "version": prev.version},
                after={"active": False, "version": 1},
            )
            db.commit()
    invalidate_region_taxonomy_cache()
    try:
        from app.engine.slice_runner import clear_dag_cache
        from app.services.calc_cache import mark_results_stale
        from app.services.deal_analytics_cache import clear_deal_analytics_cache

        clear_dag_cache()
        clear_deal_analytics_cache()
        mark_results_stale()
    except Exception:
        pass
    return load_region_taxonomy()


def build_area_lookup(regions: list[RegionDefinition]) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    """Build `(area_code -> (region_code, label), region_code -> label)` with safe bare-state aliases."""
    exact: dict[str, tuple[str, str]] = {}
    labels: dict[str, str] = {}
    shorthand_candidates: dict[str, list[tuple[str, str]]] = {}

    for r in regions:
        rc = _norm_code(r.region_code)
        lbl = (r.label or "").strip() or rc
        labels[rc] = lbl
        # Allow a firm region code itself to resolve cleanly as an identity rule
        exact.setdefault(rc, (rc, lbl))
        country = _norm_code(r.country) if r.country else ""
        for raw_a in r.areas:
            ac = _norm_code(raw_a)
            if not ac:
                continue
            exact[ac] = (rc, lbl)
            # If area is "US-TX", also offer bare "TX" alias if unambiguous across regions
            if "-" in ac:
                prefix, suffix = ac.split("-", 1)
                if len(prefix) == 2 and len(suffix) == 2 and suffix.isalpha():
                    shorthand_candidates.setdefault(suffix, []).append((rc, lbl))
            elif country and len(ac) == 2 and ac.isalpha():
                prefixed = f"{country}-{ac}"
                exact.setdefault(prefixed, (rc, lbl))

    for short_key, targets in shorthand_candidates.items():
        if short_key in exact:
            continue
        unique_regions = {t[0] for t in targets}
        if len(unique_regions) == 1:
            exact[short_key] = targets[0]

    return exact, labels


def resolve_region_peril(
    raw_key: str,
    regions: list[RegionDefinition],
    *,
    lookup: tuple[dict[str, tuple[str, str]], dict[str, str]] | None = None,
) -> RegionMappingPreviewItem:
    """Resolve a raw area-peril key (e.g. ``US-TX-WS`` or ``TX-WS``) to a firm region-peril."""
    key = (raw_key or "").strip()
    if not key:
        return RegionMappingPreviewItem(
            source_key="",
            area="",
            peril="",
            mapped_region="",
            mapped_region_label="",
            mapped_region_peril="",
            matched_rule=False,
        )
    exact, _labels = lookup if lookup is not None else build_area_lookup(regions)
    if "-" in key:
        area_raw, peril_raw = key.rsplit("-", 1)
        area = _norm_code(area_raw)
        peril = peril_raw.strip().upper()
    else:
        area = _norm_code(key)
        peril = ""

    hit = exact.get(area)
    if hit is not None:
        rc, lbl = hit
        mapped_rp = f"{rc}-{peril}" if peril else rc
        return RegionMappingPreviewItem(
            source_key=key,
            area=area,
            peril=peril,
            mapped_region=rc,
            mapped_region_label=lbl,
            mapped_region_peril=mapped_rp,
            matched_rule=True,
        )

    fallback_region = key.split("-", 1)[0].upper() if "-" in key else area
    return RegionMappingPreviewItem(
        source_key=key,
        area=area,
        peril=peril,
        mapped_region=fallback_region,
        mapped_region_label=fallback_region,
        mapped_region_peril=key,
        matched_rule=False,
    )


def expand_zone_filters_split(
    zones: list[str],
    taxonomy: RegionTaxonomyConfig | None = None,
) -> tuple[set[str], set[str]]:
    """Expand firm region zone filters safely without colliding bare 2-letter US states with ISO country codes.

    Returns ``(explicit_and_full_zones, bare_area_only_codes)``:
    - ``explicit_and_full_zones`` may match either area prefix (`k.rsplit('-', 1)[0]`) or country (`k.split('-')[0]`).
    - ``bare_area_only_codes`` (e.g. `TX`, `LA`, `CA` derived from `US-TX`, `US-LA`, `US-CA`) match ONLY
      `k.rsplit('-', 1)[0]` so filtering `US-CA` never falsely matches Canadian `CA-BC-EQ` or `US-DE` Germany `DE-*`.
    """
    tax = taxonomy if taxonomy is not None else load_region_taxonomy()
    full_zones = {z.strip() for z in zones if z and z.strip()}
    full_upper = {z.upper() for z in full_zones}
    bare_only: set[str] = set()
    if not tax.active or not full_zones:
        return full_zones | full_upper, bare_only
    # The codes come from the same lookup that maps a loss-table key to its region, so a
    # zone pick (GULF) and the firm-region pair (GULF-WS) always keep the same rows.
    exact, _labels = build_area_lookup(tax.regions)
    picked = {_norm_code(r.region_code) for r in tax.regions} & full_upper
    full_zones |= picked
    full_upper |= picked
    # A two-letter area can also be read as a country code (CA is California and Canada).
    # It is read as a country only when its region does not say which country it is in, or
    # spans several countries (EU).
    # A state code (TX in a US region, or the short form of US-TX) matches a whole area only.
    countries = {
        _norm_code(a)
        for r in tax.regions
        if _norm_code(r.region_code) in picked
        for a in r.areas
        if _norm_code(r.country or "") in ("", "EU", _norm_code(a))
    }
    for area, (region, _label) in exact.items():
        if region not in picked:
            continue
        if len(area) == 2 and area.isalpha() and area not in picked and area not in countries:
            bare_only.add(area)
        else:
            full_zones.add(area)
            full_upper.add(area)
    for r in tax.regions:
        if _norm_code(r.region_code) not in picked:
            continue
        for a in r.areas:
            ac = _norm_code(a)
            if "-" in ac:
                _, suffix = ac.split("-", 1)
                if len(suffix) == 2 and suffix.isalpha():
                    bare_only.add(suffix)
    return full_zones | full_upper, bare_only


def expand_zone_filters(zones: list[str], taxonomy: RegionTaxonomyConfig | None = None) -> set[str]:
    """Backwards-compatible union helper returning all matched zone/area tokens."""
    full_zones, bare_only = expand_zone_filters_split(zones, taxonomy=taxonomy)
    return full_zones | bare_only


def remap_keys_for_ep_splits(
    raw_keys: list[str],
    taxonomy: RegionTaxonomyConfig | None = None,
) -> tuple[list[str], list[str] | None, np.ndarray | None, dict[str, str]]:
    """Map raw area-peril keys onto firm regions for Rust `portfolio_ep_splits`.

    Returns `(mapped_keys, region_names_or_none, rp_id_lut_or_none, region_label_map)`.
    When `taxonomy.active` is False, returns `(raw_keys, None, None, {})` with zero overhead.
    """
    tax = taxonomy if taxonomy is not None else load_region_taxonomy()
    if not tax.active or not raw_keys:
        return raw_keys, None, None, {}

    lookup = build_area_lookup(tax.regions)
    _exact, labels = lookup
    merged_keys: list[str] = []
    merged_region_names: list[str] = []
    merged_index: dict[str, int] = {}
    lut = np.empty(len(raw_keys), dtype=np.int32)
    extra_labels = dict(labels)

    for idx, rk in enumerate(raw_keys):
        res = resolve_region_peril(rk, tax.regions, lookup=lookup)
        target_rp = res.mapped_region_peril or rk
        target_reg = res.mapped_region or (target_rp.split("-", 1)[0] if "-" in target_rp else target_rp)
        if res.mapped_region_label:
            extra_labels.setdefault(target_reg, res.mapped_region_label)
        m_idx = merged_index.get(target_rp)
        if m_idx is None:
            m_idx = len(merged_keys)
            merged_index[target_rp] = m_idx
            merged_keys.append(target_rp)
            merged_region_names.append(target_reg)
        lut[idx] = m_idx

    return merged_keys, merged_region_names, lut, extra_labels


def aggregate_yelt_by_taxonomy(
    yelt: YeltTable,
    *,
    taxonomy: RegionTaxonomyConfig | None = None,
    sim_set_id: str | None = None,
    name: str | None = None,
) -> YeltTable:
    """Aggregate an area/state-level YELT into firm regions, summing multi-area events cleanly.

    A single catastrophe event `(trial_id, day_of_year, event_id)` touching multiple states
    inside the same firm region (e.g. TX + LA + AL -> US-GULF) is summed into ONE occurrence
    row so OEP, AEP, occurrence limits, and TVaR never double-count frequency.
    """
    tax = taxonomy if taxonomy is not None else load_region_taxonomy()
    src_keys = rp_keys_for(yelt)
    lookup = build_area_lookup(tax.regions)

    new_keys: list[str] = []
    new_index: dict[str, int] = {}
    lut = np.empty(len(src_keys), dtype=np.int32)
    for idx, rk in enumerate(src_keys):
        res = resolve_region_peril(rk, tax.regions, lookup=lookup)
        target_rp = res.mapped_region_peril or rk
        m_idx = new_index.get(target_rp)
        if m_idx is None:
            m_idx = len(new_keys)
            new_index[target_rp] = m_idx
            new_keys.append(target_rp)
        lut[idx] = m_idx

    n = len(yelt.losses)
    if n == 0:
        return YeltTable(
            sim_set_id=sim_set_id or yelt.sim_set_id,
            name=name or yelt.name,
            event_catalog_id=yelt.event_catalog_id,
            num_trials=yelt.num_trials,
            currency=yelt.currency,
            trial_ids=yelt.trial_ids.copy(),
            event_ids=yelt.event_ids.copy(),
            day_of_year=yelt.day_of_year.copy(),
            rp_ids=yelt.rp_ids.copy(),
            losses=yelt.losses.copy(),
            content_hash=yelt.content_hash,
            region_peril_keys=new_keys,
        )

    try:
        import roaring_lion_engine as rle
    except Exception:
        rle = None

    if rle is not None and hasattr(rle, "aggregate_yelt_rows_parallel"):
        agg_tr, agg_ev, agg_dy, agg_rp, agg_ls = rle.aggregate_yelt_rows_parallel(
            np.ascontiguousarray(yelt.trial_ids, dtype=np.uint32),
            np.ascontiguousarray(yelt.event_ids, dtype=np.uint64),
            np.ascontiguousarray(yelt.day_of_year, dtype=np.uint16),
            np.ascontiguousarray(yelt.rp_ids, dtype=np.int32),
            np.ascontiguousarray(yelt.losses, dtype=np.float64),
            np.ascontiguousarray(lut, dtype=np.int32),
        )
        agg_tr = np.ascontiguousarray(agg_tr, dtype=np.uint32)
        agg_ev = np.ascontiguousarray(agg_ev, dtype=np.uint64)
        agg_dy = np.ascontiguousarray(agg_dy, dtype=np.uint16)
        agg_rp = np.ascontiguousarray(agg_rp, dtype=np.int32)
        agg_ls = np.ascontiguousarray(agg_ls, dtype=np.float64)
    else:
        safe_rp = np.clip(yelt.rp_ids, 0, max(len(lut) - 1, 0))
        mapped_rps = np.where((yelt.rp_ids >= 0) & (yelt.rp_ids < len(lut)), lut[safe_rp], yelt.rp_ids).astype(np.int32)

        # Sort canonically by (trial_id, day_of_year, event_id, mapped_rp) and reduce identical event-region rows
        order = np.lexsort((mapped_rps, yelt.event_ids, yelt.day_of_year, yelt.trial_ids))
        tr_s = yelt.trial_ids[order]
        dy_s = yelt.day_of_year[order]
        ev_s = yelt.event_ids[order]
        rp_s = mapped_rps[order]
        ls_s = yelt.losses[order]

        change = np.empty(n, dtype=bool)
        change[0] = True
        if n > 1:
            change[1:] = (
                (tr_s[1:] != tr_s[:-1])
                | (dy_s[1:] != dy_s[:-1])
                | (ev_s[1:] != ev_s[:-1])
                | (rp_s[1:] != rp_s[:-1])
            )
        group_starts = np.flatnonzero(change)

        agg_tr = np.ascontiguousarray(tr_s[group_starts], dtype=np.uint32)
        agg_dy = np.ascontiguousarray(dy_s[group_starts], dtype=np.uint16)
        agg_ev = np.ascontiguousarray(ev_s[group_starts], dtype=np.uint64)
        agg_rp = np.ascontiguousarray(rp_s[group_starts], dtype=np.int32)
        agg_ls = np.ascontiguousarray(np.add.reduceat(ls_s, group_starts), dtype=np.float64)

    out_sid = sim_set_id or f"{yelt.sim_set_id}-reg"
    chash = canonical_hash({
        "sim_set_id": out_sid,
        "source_hash": yelt.content_hash,
        "taxonomy_version": tax.version,
        "keys": new_keys,
        "total_events": int(len(agg_ls)),
        "sum_loss": round(float(agg_ls.sum()), 4),
    })
    out_yelt = YeltTable(
        sim_set_id=out_sid,
        name=name or f"{yelt.name} (Firm Regions)",
        event_catalog_id=yelt.event_catalog_id,
        num_trials=yelt.num_trials,
        currency=yelt.currency,
        trial_ids=agg_tr,
        event_ids=agg_ev,
        day_of_year=agg_dy,
        rp_ids=agg_rp,
        losses=agg_ls,
        content_hash=chash,
        region_peril_keys=new_keys,
        peril_vendor_map=dict(yelt.peril_vendor_map) if getattr(yelt, "peril_vendor_map", None) else None,
    )
    return out_yelt


def preview_region_mapping(req: RegionMappingPreviewRequest) -> RegionMappingPreviewResponse:
    saved = load_region_taxonomy()
    regions = _validate_regions(req.regions) if req.regions is not None else saved.regions
    active = saved.active if req.active is None else bool(req.active)
    lookup = build_area_lookup(regions)
    items: list[RegionMappingPreviewItem] = []
    counts: dict[str, int] = {}
    for raw in req.keys:
        if not (raw or "").strip():
            continue
        item = resolve_region_peril(raw, regions, lookup=lookup)
        items.append(item)
        counts[item.mapped_region_peril] = counts.get(item.mapped_region_peril, 0) + 1
    return RegionMappingPreviewResponse(active=active, items=items, grouped_counts=counts)


def export_region_taxonomy_csv(taxonomy: RegionTaxonomyConfig | None = None) -> str:
    tax = taxonomy if taxonomy is not None else load_region_taxonomy()
    buf = io.StringIO()
    # A label is free text. It must open in a spreadsheet as text, never as a formula.
    writer = SafeCsvWriter(buf)
    writer.writerow(["region_code", "label", "country", "area"])
    for r in tax.regions:
        if not r.areas:
            writer.writerow([r.region_code, r.label, r.country, ""])
        else:
            for a in r.areas:
                writer.writerow([r.region_code, r.label, r.country, a])
    return buf.getvalue()


def parse_region_taxonomy_csv(csv_text: str) -> list[RegionDefinition]:
    """Parse flexible CSV (`region_code,label,country,area` or `area,region,label`) into validated RegionDefinitions."""
    if not (csv_text or "").strip():
        raise ValueError("CSV content is empty.")
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    if not reader.fieldnames:
        raise ValueError("CSV header row is missing.")
    norm_headers = {re.sub(r"[^a-z0-9]+", "_", h.strip().lower()).strip("_"): h for h in reader.fieldnames if h}

    def _pick(cands: tuple[str, ...]) -> str | None:
        for c in cands:
            if c in norm_headers:
                return norm_headers[c]
        return None

    reg_col = _pick(("region_code", "region", "firm_region", "target_region"))
    area_col = _pick(("area", "area_code", "state", "state_code", "sub_region", "cresta"))
    label_col = _pick(("label", "region_label", "name", "description"))
    country_col = _pick(("country", "iso_country", "country_code"))
    if not reg_col or not area_col:
        raise ValueError("CSV must contain 'region_code' (or 'region') and 'area' (or 'state') columns.")

    def _label(row: dict[str, Any]) -> str:
        text = (row.get(label_col) or "").strip() if label_col else ""
        # The export puts a single quote in front of formula-like text. Take it off again.
        return text[1:] if text.startswith("'") and starts_like_formula(text[1:]) else text

    grouped: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for row in reader:
        rc = _norm_code(row.get(reg_col) or "")
        if not rc:
            continue
        if rc not in grouped:
            order.append(rc)
            grouped[rc] = {
                "region_code": rc,
                "label": _label(row),
                "country": _norm_code(row.get(country_col) or "") if country_col else "",
                "areas": [],
            }
        elif label_col and not grouped[rc]["label"] and _label(row):
            grouped[rc]["label"] = _label(row)
        raw_area = (row.get(area_col) or "").strip()
        if raw_area:
            for token in re.split(r"[;|,]", raw_area):
                ac = _norm_code(token)
                if ac:
                    grouped[rc]["areas"].append(ac)

    if not order:
        raise ValueError("CSV contained no region mapping rows.")
    defs = [
        RegionDefinition(
            region_code=grouped[rc]["region_code"],
            label=grouped[rc]["label"] or rc,
            country=grouped[rc]["country"],
            areas=grouped[rc]["areas"],
        )
        for rc in order
    ]
    return _validate_regions(defs)
