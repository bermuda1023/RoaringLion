"""Universal Linkage Graph & Breadcrumb Audit Manifest Ledger (SQLAlchemy-persisted + staleness detection)."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from app.db.database import get_session
from app.db.models import LineageLinkRecord, LineageManifestRecord
from app.models.domain import BreadcrumbStep, LineageLink, RunManifest
from app.models.enums import LinkType
from app.models.phase1 import StaleManifestInfo


def canonical_hash(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


# Business events an auditor asks about. Routine calculations stay out of this set.
# Existing rows are classified from run_type. New rows also store category.
BUSINESS_RUN_TYPES = frozenset(
    {
        "DEAL_BIND",
        "CAT_RECIPE_BIND_LOCK",
        "SUBMISSION_INTAKE_CONFIRM",
        "SIM_SET_INGEST_YELT",
        "SIM_SET_INGEST_ELT",
        "DEAL_CREATE",
        "DEAL_EDIT",
        "AMEND",
        "STATUS_CHANGE",
        "UNBIND",
        "RENEWAL",
        "DELETE",
        "LAYER_EDIT",
        "GRAPH_EDIT",
        "UPLIFT_EDIT",
        "RATE_CHANGE",
        "SETTINGS_CHANGE",
        "EXPOSURE_TREND",
        "EXPOSURE_LINKS",
        "EDM_LOCATION_INGEST",
        "CLAIM_EDIT",
        "OPTIMIZER_SAVE",
    }
)

_PLACEHOLDER_ACTORS = frozenset({"", "underwriter", "system", "lead underwriter"})
_AUDIT_JSON_CAP = 8000


def is_business_run_type(run_type: str | None) -> bool:
    return (run_type or "") in BUSINESS_RUN_TYPES


def _placeholder_actor(value: str | None) -> bool:
    return (value or "").strip().casefold() in _PLACEHOLDER_ACTORS


def _param_text(parameters: dict[str, Any], *keys: str) -> str | None:
    if not isinstance(parameters, dict):
        return None
    for key in keys:
        value = parameters.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:80]
    return None


_TYPED_NAME_KEYS = ("actor_name", "actorName", "entered_name", "enteredName")
# Written by record_manifest only. A caller can never set them.
_ACTOR_STAMP_KEYS = ("actor_verified", "actor_source", "typed_name_unverified")


def _stamp_verified_actor(parameters: dict[str, Any], name: str, typed: str) -> dict[str, Any]:
    """Mark the record as made by a signed-in identity. A typed name is kept apart, as unverified."""
    from app.services.actor_identity import ActorNameError, validate_actor_name, verified_actor_source

    out = dict(parameters)
    for key in _TYPED_NAME_KEYS:
        if key not in out:
            continue
        raw = out[key]
        if not typed and isinstance(raw, str) and raw.strip() and not _placeholder_actor(raw):
            typed = raw.strip()
        out[key] = name
    out["actor_verified"] = True
    out["actor_source"] = verified_actor_source(name)
    out.pop("typed_name_unverified", None)
    if typed and typed.casefold() != name.casefold():
        try:
            clean = validate_actor_name(typed)
        except ActorNameError:
            clean = None
        if clean:
            out["typed_name_unverified"] = clean
    return out


def _drop_verified_claim(parameters: Any) -> Any:
    """No signed-in identity made this record, so it cannot say one did."""
    if not isinstance(parameters, dict):
        return parameters
    if parameters.get("actor_verified") in (None, False) and parameters.get("actor_source") not in ("sso", "api_key"):
        return parameters
    out = dict(parameters)
    out["actor_verified"] = False
    if out.get("actor_source") in ("sso", "api_key"):
        out["actor_source"] = "entered"
    return out


def _capped_json(payload: Any) -> str | None:
    if payload is None:
        return None
    raw = json.dumps(payload, default=str)
    if len(raw) <= _AUDIT_JSON_CAP:
        return raw
    keys = list(payload.keys()) if isinstance(payload, dict) else []
    return json.dumps({"note": "Change is larger than the audit excerpt", "keys": keys[:40]})


class LineageRegistry:
    """Persistent append-only breadcrumb manifest & bidirectional linkage graph."""

    def __init__(self, persist: bool = True) -> None:
        self.persist = persist
        self._mem_manifests: dict[str, RunManifest] = {}
        self._mem_links: list[LineageLink] = []

    def add_link(self, source_id: str, target_id: str, link_type: LinkType) -> LineageLink:
        now = datetime.now(timezone.utc)
        link = LineageLink(
            source_id=source_id,
            target_id=target_id,
            link_type=link_type,
            created_at=now,
        )
        self._mem_links.append(link)
        if self.persist:
            with get_session() as db:
                db.add(
                    LineageLinkRecord(
                        source_id=source_id,
                        target_id=target_id,
                        link_type=link_type.value,
                        created_at=now,
                    )
                )
                db.commit()
        return link

    def record_manifest(
        self,
        *,
        run_type: str,
        input_hashes: dict[str, str],
        parameters: dict[str, Any],
        output_payload: Any,
        breadcrumb: list[BreadcrumbStep],
        actor: str = "",
        session: Any = None,
        category: str | None = None,
        programme_id: str | None = None,
        layer_id: str | None = None,
        layer_ids: list[str] | None = None,
        actor_name: str | None = None,
        summary: str | None = None,
        before: Any = None,
        after: Any = None,
        extra_links: list[tuple[str, LinkType]] | None = None,
    ) -> RunManifest:
        from app.services.secret_redaction import redact_secrets

        parameters = redact_secrets(parameters if isinstance(parameters, dict) else {})
        before = redact_secrets(before) if before is not None else None
        after = redact_secrets(after) if after is not None else None
        stored_actor = "" if _placeholder_actor(actor) else (actor or "").strip()[:80]
        entered = (actor_name or "").strip()
        if not entered:
            for key in _TYPED_NAME_KEYS:
                raw_name = parameters.get(key) if isinstance(parameters, dict) else None
                if isinstance(raw_name, str) and raw_name.strip() and not _placeholder_actor(raw_name):
                    entered = raw_name.strip()
                    break
        if _placeholder_actor(entered):
            entered = ""
        resolved_category = category or ("business" if is_business_run_type(run_type) else "routine")
        from app.services.actor_identity import current_identity, validate_actor_name, verified_actor_name

        ident = current_identity()
        # A signed-in identity (SSO or API key) is the actor on every record, calculation runs included.
        # A name typed in a form or sent in a body never replaces it.
        signed_in = verified_actor_name(ident)
        typed = ""
        if signed_in:
            typed = entered
            entered = signed_in
            stored_actor = signed_in[:80]
        stored_address = None
        stored_job = None
        if resolved_category == "business" and ident is not None and ident.system_job:
            stored_job = ident.system_job
            entered = ""
        elif resolved_category == "business" and ident is not None:
            stored_address = ident.address
            if not entered and ident.name:
                entered = ident.name
        if signed_in:
            # The sign-in proxy or the key list already vouched for this name.
            # The typed-name rule would refuse an email address or 'api:<id>'.
            parameters = _stamp_verified_actor(parameters, signed_in, typed)
        else:
            parameters = _drop_verified_claim(parameters)
            if entered:
                entered = validate_actor_name(entered) or ""
        if entered and not stored_actor:
            stored_actor = entered[:80]
        persist_row = True
        if resolved_category != "business":
            from app.services.calc_cache import current_reason, routine_records_suppressed

            reason = current_reason()
            if reason:
                parameters = {**parameters, "started_by": reason}
                if not (summary or "").strip():
                    summary = reason
            if routine_records_suppressed():
                # Keep the manifest so a comparison breadcrumb can still open it.
                # It is not a routine audit row: the page records the comparison once.
                resolved_category = "lineage"
        manifest_id = f"man-{run_type.lower()}-{uuid.uuid4().hex[:10]}"
        out_hash = canonical_hash(output_payload)
        now = datetime.now(timezone.utc)
        manifest = RunManifest(
            manifest_id=manifest_id,
            run_type=run_type,
            created_at=now,
            actor=stored_actor or "not recorded",
            input_hashes=input_hashes,
            parameters=parameters,
            output_hash=out_hash,
            breadcrumb=breadcrumb,
        )
        if not persist_row:
            return manifest
        self._mem_manifests[manifest_id] = manifest
        resolved_programme = (programme_id or "").strip() or _param_text(parameters, "programme_id", "programmeId")
        resolved_layer = (layer_id or "").strip() or _param_text(parameters, "layer_id", "layerId")
        layers = [str(item) for item in (layer_ids or []) if str(item).strip()]
        if not layers:
            raw_layers = parameters.get("layer_ids") if isinstance(parameters, dict) else None
            if isinstance(raw_layers, list):
                layers = [str(item) for item in raw_layers if str(item).strip()]
        if len(layers) == 1 and not resolved_layer:
            resolved_layer = layers[0]
        record = LineageManifestRecord(
            manifest_id=manifest_id,
            run_type=run_type,
            created_at=now,
            actor=stored_actor or "",
            engine_version=manifest.engine_version,
            input_hashes_json=json.dumps(input_hashes),
            parameters_json=json.dumps(parameters, default=str),
            output_hash=out_hash,
            breadcrumb_json=json.dumps([b.model_dump() for b in breadcrumb]),
            category=resolved_category,
            programme_id=resolved_programme or None,
            layer_id=resolved_layer or None,
            layers_json=json.dumps(layers) if layers else None,
            actor_name=entered[:120] or None,
            actor_address=stored_address,
            system_job=stored_job,
            summary=(summary or "")[:500] or None,
            before_json=_capped_json(before),
            after_json=_capped_json(after),
        )

        def _add(db: Any, *, commit: bool) -> None:
            db.add(record)
            for step in breadcrumb:
                db.add(
                    LineageLinkRecord(
                        source_id=manifest_id,
                        target_id=step.entity_id,
                        link_type=LinkType.DERIVED_FROM.value,
                        created_at=now,
                    )
                )
            for target_id, link_type in extra_links or []:
                db.add(
                    LineageLinkRecord(
                        source_id=manifest_id,
                        target_id=target_id,
                        link_type=link_type.value,
                        created_at=now,
                    )
                )
            if commit:
                db.commit()

        if session is not None:
            _add(session, commit=False)
        elif self.persist:
            with get_session() as db:
                _add(db, commit=True)
        else:
            for step in breadcrumb:
                self._mem_links.append(
                    LineageLink(
                        source_id=manifest_id,
                        target_id=step.entity_id,
                        link_type=LinkType.DERIVED_FROM,
                        created_at=now,
                    )
                )
        return manifest

    def find_equivalent(
        self,
        *,
        run_type: str,
        input_hashes: dict[str, str],
        parameters: dict[str, Any],
        output_payload: Any,
    ) -> RunManifest | None:
        """Return an existing manifest with the same inputs. Does not insert."""
        if not self.persist:
            return None
        out_hash = canonical_hash(output_payload)
        with get_session() as db:
            rec = (
                db.query(LineageManifestRecord)
                .filter(
                    LineageManifestRecord.run_type == run_type,
                    LineageManifestRecord.output_hash == out_hash,
                )
                .order_by(LineageManifestRecord.created_at.desc())
                .limit(1)
                .one_or_none()
            )
            if rec is None:
                return None
            try:
                same_inputs = json.loads(rec.input_hashes_json) == input_hashes
                stored_params = json.loads(rec.parameters_json)
            except json.JSONDecodeError:
                return None
            if isinstance(stored_params, dict):
                # Who ran it is not part of what was run.
                stored_params = {k: v for k, v in stored_params.items() if k not in _ACTOR_STAMP_KEYS}
            same_params = stored_params == parameters
            if same_inputs and same_params:
                return self._to_manifest(rec)
        return None

    def save_manifest(self, manifest: RunManifest) -> RunManifest:
        """Persist a pre-built RunManifest (e.g., returned by a remote worker)."""
        from app.services.actor_identity import verified_actor_name

        # The worker has no sign-in of its own. The run belongs to the signed-in caller who started it.
        signed_in = verified_actor_name()
        if signed_in:
            stored_parameters = _stamp_verified_actor(manifest.parameters, signed_in, "")
            manifest = manifest.model_copy(update={"actor": signed_in[:80], "parameters": stored_parameters})
        else:
            stored_parameters = _drop_verified_claim(manifest.parameters)
            if stored_parameters != manifest.parameters:
                manifest = manifest.model_copy(update={"parameters": stored_parameters})
        # The copy kept in memory is the same record as the stored row, so it reads the same after a restart.
        self._mem_manifests[manifest.manifest_id] = manifest
        if self.persist:
            with get_session() as db:
                existing = db.get(LineageManifestRecord, manifest.manifest_id)
                if existing is not None and (
                    existing.category == "business" or is_business_run_type(existing.run_type)
                ):
                    raise ValueError("Business audit records cannot be edited")
                db.merge(
                    LineageManifestRecord(
                        manifest_id=manifest.manifest_id,
                        run_type=manifest.run_type,
                        created_at=manifest.created_at,
                        actor=manifest.actor,
                        actor_name=signed_in[:120] if signed_in else None,
                        engine_version=manifest.engine_version,
                        input_hashes_json=json.dumps(manifest.input_hashes),
                        parameters_json=json.dumps(stored_parameters, default=str),
                        output_hash=manifest.output_hash,
                        breadcrumb_json=json.dumps([b.model_dump() for b in manifest.breadcrumb]),
                    )
                )
                for step in manifest.breadcrumb:
                    db.add(
                        LineageLinkRecord(
                            source_id=manifest.manifest_id,
                            target_id=step.entity_id,
                            link_type=LinkType.DERIVED_FROM.value,
                            created_at=manifest.created_at,
                        )
                    )
                db.commit()
        else:
            for step in manifest.breadcrumb:
                self._mem_links.append(
                    LineageLink(
                        source_id=manifest.manifest_id,
                        target_id=step.entity_id,
                        link_type=LinkType.DERIVED_FROM,
                        created_at=manifest.created_at,
                    )
                )
        return manifest

    def _to_manifest(self, rec: LineageManifestRecord) -> RunManifest:
        return RunManifest(
            manifest_id=rec.manifest_id,
            run_type=rec.run_type,
            created_at=rec.created_at,
            actor=rec.actor,
            engine_version=rec.engine_version,
            input_hashes=json.loads(rec.input_hashes_json),
            parameters=json.loads(rec.parameters_json),
            output_hash=rec.output_hash,
            breadcrumb=[BreadcrumbStep(**b) for b in json.loads(rec.breadcrumb_json)],
        )

    def get_manifest(self, manifest_id: str) -> RunManifest | None:
        if manifest_id in self._mem_manifests:
            return self._mem_manifests[manifest_id]
        if self.persist:
            with get_session() as db:
                rec = db.get(LineageManifestRecord, manifest_id)
                if rec:
                    return self._to_manifest(rec)
        return None

    def list_manifests(self, limit: int = 100) -> list[RunManifest]:
        if self.persist:
            with get_session() as db:
                recs = (
                    db.query(LineageManifestRecord)
                    .order_by(LineageManifestRecord.created_at.desc())
                    .limit(limit)
                    .all()
                )
                return [self._to_manifest(r) for r in recs]
        return sorted(self._mem_manifests.values(), key=lambda m: m.created_at, reverse=True)[:limit]

    def get_links_for(self, entity_id: str) -> list[LineageLink]:
        if self.persist:
            with get_session() as db:
                recs = (
                    db.query(LineageLinkRecord)
                    .filter((LineageLinkRecord.source_id == entity_id) | (LineageLinkRecord.target_id == entity_id))
                    .all()
                )
                return [
                    LineageLink(
                        source_id=r.source_id,
                        target_id=r.target_id,
                        link_type=LinkType(r.link_type),
                        created_at=r.created_at,
                    )
                    for r in recs
                ]
        return [l for l in self._mem_links if l.source_id == entity_id or l.target_id == entity_id]

    def check_staleness(self, current_entity_hashes: dict[str, str]) -> list[StaleManifestInfo]:
        """Walk recorded manifests and flag any whose breadcrumb/input hash no longer matches current state."""
        from app.services.fund_assumptions import technical_pricing_context, technical_result_is_out_of_date

        technical_now = technical_pricing_context()
        results: list[StaleManifestInfo] = []
        for m in self.list_manifests(limit=200):
            reasons: list[str] = []
            for step in m.breadcrumb:
                cur_h = current_entity_hashes.get(step.entity_id)
                if cur_h and step.content_hash and cur_h != step.content_hash:
                    reasons.append(f"{step.entity_type}:{step.entity_id} changed ({step.content_hash[:8]} -> {cur_h[:8]})")
            if m.run_type == "DAG_EVAL" and technical_result_is_out_of_date(
                (m.parameters or {}).get("technicalAssumptions"), technical_now
            ):
                reasons.append("Technical pricing assumptions changed")
            results.append(
                StaleManifestInfo(
                    manifest_id=m.manifest_id,
                    run_type=m.run_type,
                    is_stale=len(reasons) > 0,
                    stale_reasons=reasons,
                )
            )
        return results
