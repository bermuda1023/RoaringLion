"""Business audit search. Pages the ledger in the database and never loads it all."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import Field
from sqlalchemy import String, and_, func, literal, or_, select, union_all
from sqlalchemy.orm import Session

from app.db.database import get_session
from app.db.models import FundAssumptionChangeRecord, LineageManifestRecord
from app.models.common import CamelModel
from app.services.lineage import (
    BUSINESS_RUN_TYPES,
    LineageRegistry,
    _placeholder_actor,
    is_business_run_type,
)
from app.services.secret_redaction import redact_secrets

AuditGroup = Literal["business", "routine"]

_SORTS = {
    "createdAt": "created_at",
    "eventType": "event_type",
    "name": "actor_name",
    "deal": "programme_id",
    "layer": "layer_id",
    "summary": "summary",
}

_RATE_KEYS = (
    "rate_change_basis",
    "rate_change_custom_pct",
    "rate_change_note",
    "rate_change_entered_name",
)

_COMMERCIAL = (
    "cedent_name",
    "programme_name",
    "treaty_year",
    "renewal_period",
    "office",
    "underwriter",
    "secondary_underwriter",
    "broker",
    "direction",
    "structure",
    "instrument",
    "placement",
    "inception_date",
    "expiry_date",
    "written_line",
    "signed_line",
    "estimated_signed_line",
    "limit",
    "attachment",
    "deposit_premium",
    "rol",
    "brokerage_pct",
    "currency",
    "sim_set_id",
    "hours_clause",
)

_FUND_FIELDS = (
    "collateral_yield_pct",
    "management_fee_pct",
    "performance_fee_pct",
    "performance_hurdle_pct",
    "target_return_on_capital",
    "brokerage_pct",
    "fronting_and_tax_pct",
    "operating_expense_pct",
    "margin_pct",
)

_BOUND = frozenset({"BOUND", "BOUND_FOR_OPS"})

_RUN_SUMMARY = {
    "DEAL_BIND": "Layers bound",
    "CAT_RECIPE_BIND_LOCK": "Model recipe locked at bind",
    "SUBMISSION_INTAKE_CONFIRM": "Submission confirmed",
    "SIM_SET_INGEST_YELT": "Loss data uploaded (YELT)",
    "SIM_SET_INGEST_ELT": "Loss data uploaded (ELT)",
    "DEAL_CREATE": "Deal created",
    "DEAL_EDIT": "Deal edited",
    "AMEND": "Bound deal amended",
    "STATUS_CHANGE": "Status changed",
    "UNBIND": "Deal unbound",
    "RENEWAL": "Deal renewed",
    "DELETE": "Deal deleted",
    "LAYER_EDIT": "Layers edited",
    "GRAPH_EDIT": "Structure edited",
    "UPLIFT_EDIT": "Uplift rules edited",
    "RATE_CHANGE": "Rate-change choice saved",
    "SETTINGS_CHANGE": "Settings saved",
    "EXPOSURE_TREND": "Exposure trend saved",
    "EXPOSURE_LINKS": "Exposure links saved",
    "PORTFOLIO_ROLLUP": "Portfolio rollup",
    "PORTFOLIO_COMPARE": "Portfolio comparison",
    "PORTFOLIO_HEDGE_COMPARISON": "Hedge comparison",
    "BURN_COST": "Burn cost",
    "SHAPE_TIV": "Shape TIV",
    "GROSS_NET_RETRO_ALLOCATION": "Retro allocation",
    "DAG_EVAL": "Structure evaluation",
    "EXPOSURE_LINEAGE": "Exposure lineage read",
    "EDM_GEO_ROLLUP": "Exposure rollup",
}


class AuditEventOut(CamelModel):
    event_id: str
    group: AuditGroup
    event_type: str
    programme_id: str | None = None
    layer_id: str | None = None
    created_at: str
    actor_name: str | None = None
    actor_label: str
    name_unverified: bool = False
    name_note: str
    summary: str
    before: dict[str, Any] | list[Any] | None = None
    after: dict[str, Any] | list[Any] | None = None
    source: str


class AuditPage(CamelModel):
    items: list[AuditEventOut]
    total: int
    limit: int
    offset: int
    group: AuditGroup


class AuditQuery(CamelModel):
    group: AuditGroup = "business"
    programme_id: str | None = None
    layer_id: str | None = None
    event_type: str | None = None
    name: str | None = None
    date_from: str | None = None
    date_to: str | None = None
    sort: str = "createdAt"
    direction: Literal["asc", "desc"] = "desc"
    limit: int = Field(default=50, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


def _iso(moment: datetime | None) -> str:
    if moment is None:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_day(value: str | None, *, end: bool) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        if len(text) == 10:
            day = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            return day + timedelta(days=1) if end else day
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError as exc:
        raise ValueError("Dates must be YYYY-MM-DD") from exc


def _loads(raw: str | None) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def actor_display(actor_name: str | None, actor: str | None, parameters: Any) -> tuple[str | None, str, bool, str]:
    """Return the stored name, the label to show, whether it is unverified, and the note.

    A blank name and the old fixed actor text are 'not recorded'. A typed name is unverified
    because there is no login.
    """
    name = (actor_name or "").strip()
    if not name and isinstance(parameters, dict):
        for key in ("actor_name", "actorName", "entered_name", "enteredName"):
            raw = parameters.get(key)
            if isinstance(raw, str) and raw.strip():
                name = raw.strip()
                break
    if _placeholder_actor(name):
        name = ""
    if name:
        return name, name, True, "Name entered, unverified. There is no login."
    if actor and not _placeholder_actor(actor):
        return actor.strip(), actor.strip(), True, "Name entered, unverified. There is no login."
    return None, "not recorded", False, "No name was entered."


def _summary(run_type: str, stored: str | None) -> str:
    text = (stored or "").strip()
    if text:
        return text
    return _RUN_SUMMARY.get(run_type, run_type.replace("_", " ").title())


def _diff(before: dict[str, Any], after: dict[str, Any], keys: tuple[str, ...]) -> tuple[dict[str, Any], dict[str, Any]]:
    old: dict[str, Any] = {}
    new: dict[str, Any] = {}
    for key in keys:
        if before.get(key) != after.get(key):
            old[key] = before.get(key)
            new[key] = after.get(key)
    return old, new


def _record(
    db: Session,
    *,
    run_type: str,
    programme_id: str | None,
    summary: str,
    before: Any = None,
    after: Any = None,
    actor_name: str | None = None,
    layer_id: str | None = None,
    layer_ids: list[str] | None = None,
    parameters: dict[str, Any] | None = None,
) -> str | None:
    from app.models.domain import BreadcrumbStep

    registry = LineageRegistry(persist=True)
    steps = []
    if programme_id:
        steps.append(BreadcrumbStep(entity_type="PROGRAMME", entity_id=programme_id, label=summary))
    manifest = registry.record_manifest(
        session=db,
        run_type=run_type,
        input_hashes={"programme": programme_id or ""},
        parameters=parameters or {"programme_id": programme_id, "summary": summary},
        output_payload={"summary": summary, "programme_id": programme_id},
        breadcrumb=steps,
        actor_name=actor_name,
        programme_id=programme_id,
        layer_id=layer_id,
        layer_ids=layer_ids,
        summary=summary,
        before=before,
        after=after,
    )
    return manifest.manifest_id


def commercial_snapshot(rec: Any) -> dict[str, Any]:
    return {key: getattr(rec, key, None) for key in _COMMERCIAL} | {"status": getattr(rec, "status", None)}


def _profile(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def note_contract_created(db: Session, rec: Any, *, persist: bool) -> None:
    if not persist:
        return
    _record(
        db,
        run_type="DEAL_CREATE",
        programme_id=rec.programme_id,
        summary=f"Deal created: {rec.cedent_name} — {rec.programme_name}",
        after=commercial_snapshot(rec),
    )


def note_contract_deleted(db: Session, rec: Any) -> None:
    _record(
        db,
        run_type="DELETE",
        programme_id=rec.programme_id,
        summary=f"Deal deleted: {rec.cedent_name} — {rec.programme_name}",
        before=commercial_snapshot(rec),
        after={"deleted": True},
    )


def note_contract_updated(
    db: Session,
    rec: Any,
    before_row: dict[str, Any],
    before_profile: dict[str, Any],
    layer_changes: list[dict[str, Any]] | None = None,
) -> None:
    after_row = commercial_snapshot(rec)
    after_profile = _profile(rec.profile_json)
    programme_id = rec.programme_id
    status_before = str(before_row.get("status") or "")
    status_after = str(after_row.get("status") or "")
    if status_before != status_after:
        kind = "UNBIND" if status_before in _BOUND and status_after not in _BOUND else "STATUS_CHANGE"
        before_payload: dict[str, Any] = {"status": status_before}
        after_payload: dict[str, Any] = {"status": status_after}
        # The layers that follow the deal are part of this same status event.
        if layer_changes:
            before_payload["layers"] = {row["node_id"]: row.get("before") for row in layer_changes}
            after_payload["layers"] = {row["node_id"]: row.get("after") for row in layer_changes}
        _record(
            db,
            run_type=kind,
            programme_id=programme_id,
            summary="Deal unbound" if kind == "UNBIND" else f"Status {status_before} → {status_after}",
            before=before_payload,
            after=after_payload,
        )
    rate_before, rate_after = _diff(before_profile, after_profile, _RATE_KEYS)
    if rate_before or rate_after:
        entered = str(after_profile.get("rate_change_entered_name") or "").strip()
        _record(
            db,
            run_type="RATE_CHANGE",
            programme_id=programme_id,
            summary="Rate-change choice saved",
            before=rate_before,
            after=rate_after,
            actor_name=entered or None,
            parameters={"programme_id": programme_id, "actor_name": entered},
        )
    skipped_profile = set(_RATE_KEYS) | {"workflow_stage", "workflowStage"}
    profile_keys = tuple(key for key in sorted(set(before_profile) | set(after_profile)) if key not in skipped_profile)
    prof_before, prof_after = _diff(before_profile, after_profile, profile_keys)
    field_before, field_after = _diff(before_row, after_row, _COMMERCIAL)
    if prof_before:
        field_before = {**field_before, "profile": prof_before}
        field_after = {**field_after, "profile": prof_after}
    if field_before:
        bound = status_before in _BOUND or status_after in _BOUND
        _record(
            db,
            run_type="AMEND" if bound else "DEAL_EDIT",
            programme_id=programme_id,
            summary="Bound deal amended" if bound else "Deal edited",
            before=field_before,
            after=field_after,
        )
    stage_before = str(before_profile.get("workflow_stage") or before_profile.get("workflowStage") or "")
    stage_after = str(after_profile.get("workflow_stage") or after_profile.get("workflowStage") or "")
    if stage_before != stage_after and status_before == status_after:
        _record(
            db,
            run_type="STATUS_CHANGE",
            programme_id=programme_id,
            summary=f"Workflow {stage_before or 'unset'} → {stage_after or 'unset'}",
            before={"workflow_stage": stage_before},
            after={"workflow_stage": stage_after},
        )


def note_workflow(db: Session, programme_id: str, before: str, after: str) -> None:
    if before == after:
        return
    _record(
        db,
        run_type="STATUS_CHANGE",
        programme_id=programme_id,
        summary=f"Workflow {before or 'unset'} → {after or 'unset'}",
        before={"workflow_stage": before},
        after={"workflow_stage": after},
    )


def note_renewal(db: Session, new_rec: Any, prior_id: str) -> None:
    _record(
        db,
        run_type="RENEWAL",
        programme_id=new_rec.programme_id,
        summary=f"Renewed from {prior_id}",
        before={"programme_id": prior_id},
        after={
            "programme_id": new_rec.programme_id,
            "treaty_year": new_rec.treaty_year,
            "renewal_period": new_rec.renewal_period,
            "status": new_rec.status,
        },
    )


def _layer_map(graph: Any) -> dict[str, dict[str, Any]]:
    from app.services.contracts import _LAYER_TYPES

    out: dict[str, dict[str, Any]] = {}
    for node in graph.nodes:
        if node.node_type not in _LAYER_TYPES:
            continue
        out[node.node_id] = {
            "label": node.label,
            "node_type": node.node_type.value if hasattr(node.node_type, "value") else str(node.node_type),
            "params": dict(node.params or {}),
        }
    return out


def note_layers(db: Session, programme_id: str, before_graph: Any, after_graph: Any) -> None:
    before = _layer_map(before_graph)
    after = _layer_map(after_graph)
    if before == after:
        return
    changed = sorted(set(before) | set(after))
    old = {key: before.get(key) for key in changed if before.get(key) != after.get(key)}
    new = {key: after.get(key) for key in changed if before.get(key) != after.get(key)}
    layer_ids = [key for key in changed if before.get(key) != after.get(key)]
    _record(
        db,
        run_type="LAYER_EDIT",
        programme_id=programme_id,
        summary="Layers edited",
        before=old,
        after=new,
        layer_id=layer_ids[0] if len(layer_ids) == 1 else None,
        layer_ids=layer_ids,
    )


def note_graph(db: Session, programme_id: str, before_graph: Any, after_graph: Any) -> None:
    def _brief(graph: Any) -> dict[str, Any]:
        return {
            "version": graph.version,
            "node_ids": [node.node_id for node in graph.nodes],
            "edge_count": len(graph.edges),
        }

    before = _brief(before_graph)
    after = _brief(after_graph)
    if before == after and before_graph.content_hash == after_graph.content_hash:
        return
    _record(
        db,
        run_type="GRAPH_EDIT",
        programme_id=programme_id,
        summary="Structure edited",
        before=before,
        after=after,
    )


def note_uplifts(db: Session, programme_id: str, before_rules: list[dict[str, Any]], after_rules: list[dict[str, Any]]) -> None:
    if before_rules == after_rules:
        return
    _record(
        db,
        run_type="UPLIFT_EDIT",
        programme_id=programme_id,
        summary="Uplift rules edited",
        before={"rules": before_rules},
        after={"rules": after_rules},
    )


def note_bind(
    db: Session,
    full: Any,
    chosen: list[Any],
    actor_name: str,
    *,
    missing_loss: list[str],
    previous_status: str,
) -> str | None:
    layer_ids = [node.node_id for node in chosen]
    from app.services.layer_loss_data import no_loss_data_note

    manifest_id = _record(
        db,
        run_type="DEAL_BIND",
        programme_id=full.programme_id,
        summary="Layers bound",
        actor_name=actor_name,
        layer_id=layer_ids[0] if len(layer_ids) == 1 else None,
        layer_ids=layer_ids,
        before={"status": previous_status, "layer_ids": []},
        after={"status": "BOUND", "version": full.version, "layer_ids": layer_ids},
        parameters={
            "programme_id": full.programme_id,
            "signed_line": full.signed_line,
            "rol": full.rol,
            "layer_ids": layer_ids,
            "actor_name": actor_name,
            "actor_verified": False,
            "actor_source": "entered",
            "layers_without_loss_data": missing_loss,
            "no_loss_data_note": no_loss_data_note(missing_loss),
        },
    )
    if manifest_id:
        from datetime import datetime, timezone

        from app.db.models import LineageLinkRecord
        from app.models.enums import LinkType

        db.add(
            LineageLinkRecord(
                source_id=full.programme_id,
                target_id=manifest_id,
                link_type=LinkType.BOUND_AS.value,
                created_at=datetime.now(timezone.utc),
            )
        )
    return manifest_id


def record_settings_change(
    db: Session,
    *,
    summary: str,
    before: Any,
    after: Any,
    programme_id: str | None = None,
    actor_name: str | None = None,
    run_type: str = "SETTINGS_CHANGE",
) -> None:
    _record(
        db,
        run_type=run_type,
        programme_id=programme_id,
        summary=summary,
        before=redact_secrets(before),
        after=redact_secrets(after),
        actor_name=actor_name,
    )


def _fund_rates(row: FundAssumptionChangeRecord | None) -> dict[str, Any]:
    if row is None:
        return {name: 0.0 for name in _FUND_FIELDS[:4]}
    return {name: getattr(row, name) for name in _FUND_FIELDS}


def _lineage_filters(query: AuditQuery):
    filters = []
    if query.group == "business":
        filters.append(
            or_(
                LineageManifestRecord.category == "business",
                and_(
                    LineageManifestRecord.category.is_(None),
                    LineageManifestRecord.run_type.in_(tuple(BUSINESS_RUN_TYPES)),
                ),
            )
        )
    else:
        filters.append(
            or_(
                LineageManifestRecord.category == "routine",
                and_(
                    or_(LineageManifestRecord.category.is_(None), LineageManifestRecord.category != "business"),
                    LineageManifestRecord.run_type.notin_(tuple(BUSINESS_RUN_TYPES)),
                ),
            )
        )
    if query.programme_id:
        filters.append(LineageManifestRecord.programme_id == query.programme_id.strip())
    if query.layer_id:
        layer = query.layer_id.strip()
        filters.append(
            or_(
                LineageManifestRecord.layer_id == layer,
                LineageManifestRecord.layers_json.contains(f'"{layer}"'),
            )
        )
    if query.event_type:
        filters.append(LineageManifestRecord.run_type == query.event_type.strip())
    if query.name:
        needle = query.name.strip().lower()
        filters.append(func.lower(LineageManifestRecord.actor_name).contains(needle))
    start = _parse_day(query.date_from, end=False)
    end = _parse_day(query.date_to, end=True)
    if start is not None:
        filters.append(LineageManifestRecord.created_at >= start)
    if end is not None:
        filters.append(LineageManifestRecord.created_at < end)
    return filters


def _include_fund(query: AuditQuery) -> bool:
    if query.group != "business":
        return False
    if (query.programme_id or "").strip() or (query.layer_id or "").strip():
        return False
    event = (query.event_type or "").strip()
    return not event or event == "SETTINGS_CHANGE"


def _fund_filters(query: AuditQuery):
    filters = []
    if query.name:
        filters.append(func.lower(FundAssumptionChangeRecord.entered_name).contains(query.name.strip().lower()))
    start = _parse_day(query.date_from, end=False)
    end = _parse_day(query.date_to, end=True)
    if start is not None:
        filters.append(FundAssumptionChangeRecord.changed_at >= start)
    if end is not None:
        filters.append(FundAssumptionChangeRecord.changed_at < end)
    return filters


def search_audit(query: AuditQuery | None = None, **kwargs: Any) -> AuditPage:
    spec = query or AuditQuery(**kwargs)
    sort_key = _SORTS.get(spec.sort, "created_at")
    descending = spec.direction != "asc"
    with get_session() as db:
        lineage = select(
            LineageManifestRecord.manifest_id.label("event_id"),
            literal("lineage").label("source"),
            LineageManifestRecord.created_at.label("created_at"),
            LineageManifestRecord.run_type.label("event_type"),
            LineageManifestRecord.programme_id.label("programme_id"),
            LineageManifestRecord.layer_id.label("layer_id"),
            LineageManifestRecord.actor_name.label("actor_name"),
            LineageManifestRecord.summary.label("summary"),
        ).where(*_lineage_filters(spec))
        parts = [lineage]
        if _include_fund(spec):
            fund_stmt = select(
                FundAssumptionChangeRecord.change_id.label("event_id"),
                literal("fund_assumptions").label("source"),
                FundAssumptionChangeRecord.changed_at.label("created_at"),
                literal("SETTINGS_CHANGE").label("event_type"),
                literal(None, type_=String()).label("programme_id"),
                literal(None, type_=String()).label("layer_id"),
                FundAssumptionChangeRecord.entered_name.label("actor_name"),
                literal("Pricing settings saved").label("summary"),
            )
            fund_where = _fund_filters(spec)
            if fund_where:
                fund_stmt = fund_stmt.where(*fund_where)
            parts.append(fund_stmt)
        combined = union_all(*parts).subquery()
        total = db.query(func.count()).select_from(combined).scalar() or 0
        order = getattr(combined.c, sort_key)
        ordered = order.desc() if descending else order.asc()
        page_rows = db.query(combined).order_by(ordered, combined.c.event_id.desc()).offset(spec.offset).limit(spec.limit).all()
        lineage_ids = [row.event_id for row in page_rows if row.source == "lineage"]
        fund_ids = [row.event_id for row in page_rows if row.source == "fund_assumptions"]
        manifests = {}
        if lineage_ids:
            manifests = {
                row.manifest_id: row
                for row in db.query(LineageManifestRecord).filter(LineageManifestRecord.manifest_id.in_(lineage_ids)).all()
            }
        funds = {}
        if fund_ids:
            funds = {
                row.change_id: row
                for row in db.query(FundAssumptionChangeRecord).filter(FundAssumptionChangeRecord.change_id.in_(fund_ids)).all()
            }
        items: list[AuditEventOut] = []
        for row in page_rows:
            if row.source == "lineage":
                rec = manifests.get(row.event_id)
                if rec is None:
                    continue
                parameters = _loads(rec.parameters_json)
                name, label, unverified, note = actor_display(rec.actor_name, rec.actor, parameters)
                group: AuditGroup = "business" if (rec.category == "business" or is_business_run_type(rec.run_type)) else "routine"
                items.append(
                    AuditEventOut(
                        event_id=rec.manifest_id,
                        group=group,
                        event_type=rec.run_type,
                        programme_id=rec.programme_id,
                        layer_id=rec.layer_id,
                        created_at=_iso(rec.created_at),
                        actor_name=name,
                        actor_label=label,
                        name_unverified=unverified,
                        name_note=note,
                        summary=_summary(rec.run_type, rec.summary),
                        before=_loads(rec.before_json),
                        after=_loads(rec.after_json),
                        source="lineage",
                    )
                )
                continue
            fund = funds.get(row.event_id)
            if fund is None:
                continue
            previous = (
                db.query(FundAssumptionChangeRecord)
                .filter(FundAssumptionChangeRecord.changed_at < fund.changed_at)
                .order_by(FundAssumptionChangeRecord.changed_at.desc(), FundAssumptionChangeRecord.change_id.desc())
                .limit(1)
                .one_or_none()
            )
            name, label, unverified, note = actor_display(fund.entered_name, None, None)
            items.append(
                AuditEventOut(
                    event_id=fund.change_id,
                    group="business",
                    event_type="SETTINGS_CHANGE",
                    created_at=_iso(fund.changed_at),
                    actor_name=name,
                    actor_label=label,
                    name_unverified=unverified,
                    name_note=note,
                    summary="Pricing settings saved",
                    before=_fund_rates(previous),
                    after=_fund_rates(fund),
                    source="fund_assumptions",
                )
            )
    return AuditPage(items=items, total=int(total), limit=spec.limit, offset=spec.offset, group=spec.group)


def backfill_lineage_indexes(bind) -> None:
    """Fill the new search columns from existing rows. Does not change the stored event.

    ``bind`` is an Engine or a Connection already inside a migration transaction.
    """
    from sqlalchemy import text
    from sqlalchemy.engine import Connection

    quoted = ", ".join(f"'{name}'" for name in sorted(BUSINESS_RUN_TYPES))

    def _apply(conn) -> None:
        conn.execute(
            text(
                f"UPDATE lineage_manifests SET category = 'business' "
                f"WHERE category IS NULL AND run_type IN ({quoted})"
            )
        )
        conn.execute(text("UPDATE lineage_manifests SET category = 'routine' WHERE category IS NULL"))
        while True:
            rows = conn.execute(
                text(
                    "SELECT manifest_id, parameters_json FROM lineage_manifests "
                    "WHERE category = 'business' AND programme_id IS NULL LIMIT 200"
                )
            ).fetchall()
            if not rows:
                return
            for manifest_id, raw in rows:
                programme_id = ""
                actor_name = None
                layer_id = None
                layers_json = None
                try:
                    payload = json.loads(raw or "{}")
                except json.JSONDecodeError:
                    payload = {}
                if isinstance(payload, dict):
                    programme_id = str(payload.get("programme_id") or payload.get("programmeId") or "").strip()
                    entered = str(
                        payload.get("actor_name") or payload.get("actorName") or payload.get("entered_name") or ""
                    ).strip()
                    if entered and not _placeholder_actor(entered):
                        actor_name = entered[:120]
                    layers = payload.get("layer_ids") or payload.get("layerIds")
                    if isinstance(layers, list):
                        clean = [str(item) for item in layers if str(item).strip()]
                        if clean:
                            layers_json = json.dumps(clean)
                            if len(clean) == 1:
                                layer_id = clean[0]
                conn.execute(
                    text(
                        "UPDATE lineage_manifests SET programme_id = :programme_id, actor_name = :actor_name, "
                        "layer_id = :layer_id, layers_json = :layers_json WHERE manifest_id = :manifest_id"
                    ),
                    {
                        "programme_id": programme_id,
                        "actor_name": actor_name,
                        "layer_id": layer_id,
                        "layers_json": layers_json,
                        "manifest_id": manifest_id,
                    },
                )
            if len(rows) < 200:
                return

    if isinstance(bind, Connection):
        _apply(bind)
        return
    with bind.begin() as conn:
        _apply(conn)
