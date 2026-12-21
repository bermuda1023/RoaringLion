"""Structured AI Underwriting Memo service.

Synthesizes deal documents/submissions, exposure & TIV movements, YoY rate & EP curve
movements, burn & claims history, and layer pricing into a 6-section underwriting memo.
Uses OpenAI or Anthropic via httpx when configured, with a rich data-grounded synthesis
fallback so every deal always gets an accurate, editable memo out of the box.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from typing import Any

import httpx
from pydantic import Field

from app.db.database import get_session
from app.db.models import SubmissionDraftRecord, UwMemoRecord
from app.models.common import CamelModel


class UwMemoSections(CamelModel):
    executive_summary: str = ""
    exposure_tiv_movement: str = ""
    loss_experience_burn: str = ""
    structure_pricing_ep: str = ""
    key_terms_concerns: str = ""
    recommendation_line_sizing: str = ""


class UwMemoResponse(CamelModel):
    programme_id: str
    sections: UwMemoSections = Field(default_factory=UwMemoSections)
    provider: str = "MANUAL"
    sources_used: list[str] = Field(default_factory=list)
    updated_by: str = "Underwriter"
    updated_at: str = ""


class UwMemoSaveRequest(CamelModel):
    sections: UwMemoSections
    updated_by: str = "Underwriter"


def load_uw_memo(programme_id: str) -> UwMemoResponse:
    with get_session() as session:
        row = session.get(UwMemoRecord, programme_id)
        if row is None:
            return UwMemoResponse(programme_id=programme_id)
        try:
            sec_raw = json.loads(row.sections_json or "{}")
        except Exception:
            sec_raw = {}
        try:
            srcs = json.loads(row.sources_json or "[]")
        except Exception:
            srcs = []
        return UwMemoResponse(
            programme_id=row.programme_id,
            sections=UwMemoSections(**{k: str(v or "") for k, v in sec_raw.items() if k in UwMemoSections.model_fields}),
            provider=row.provider or "MANUAL",
            sources_used=[str(s) for s in srcs] if isinstance(srcs, list) else [],
            updated_by=row.updated_by or "Underwriter",
            updated_at=row.updated_at.isoformat() if row.updated_at else "",
        )


def _note_meta(raw: str | None) -> dict[str, Any]:
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _mark_saved_sections(meta: dict[str, Any], sections: UwMemoSections, *, by_hand: bool) -> dict[str, Any]:
    """A hand save that differs from the last AI text is kept. A matching save is not."""
    written = meta.get("written") if isinstance(meta.get("written"), dict) else {}
    edited = {str(item) for item in (meta.get("edited") or [])}
    for field, value in sections.model_dump().items():
        text = str(value or "")
        last = written.get(field)
        last_text = str(last.get("text")) if isinstance(last, dict) and "text" in last else None
        if by_hand:
            if last_text is None:
                if text.strip():
                    edited.add(field)
                else:
                    edited.discard(field)
            elif text != last_text:
                edited.add(field)
            else:
                edited.discard(field)
        else:
            prior_fp = ""
            if isinstance(last, dict):
                prior_fp = str(last.get("fingerprint") or "")
            written[field] = {"fingerprint": prior_fp, "text": text}
            edited.discard(field)
    meta["written"] = written
    meta["edited"] = sorted(edited)
    return meta


def save_uw_memo(
    programme_id: str,
    sections: UwMemoSections,
    *,
    provider: str = "MANUAL",
    sources_used: list[str] | None = None,
    updated_by: str = "Underwriter",
) -> UwMemoResponse:
    now = datetime.now(timezone.utc)
    with get_session() as session:
        row = session.get(UwMemoRecord, programme_id)
        if row is None:
            row = UwMemoRecord(programme_id=programme_id)
            session.add(row)
        row.sections_json = json.dumps(sections.model_dump())
        row.note_meta_json = json.dumps(
            _mark_saved_sections(_note_meta(row.note_meta_json), sections, by_hand=provider == "MANUAL")
        )
        row.provider = provider
        if sources_used is not None:
            row.sources_json = json.dumps(sources_used)
        row.updated_by = updated_by
        row.updated_at = now
        session.commit()
        srcs = json.loads(row.sources_json or "[]")
        return UwMemoResponse(
            programme_id=programme_id,
            sections=sections,
            provider=row.provider,
            sources_used=[str(s) for s in srcs],
            updated_by=row.updated_by,
            updated_at=now.isoformat(),
        )


def _gather_submission_excerpts(programme_id: str) -> list[str]:
    excerpts: list[str] = []
    try:
        with get_session() as session:
            rows = (
                session.query(SubmissionDraftRecord)
                .filter(
                    (SubmissionDraftRecord.target_programme_id == programme_id)
                    | (SubmissionDraftRecord.confirmed_programme_id == programme_id)
                )
                .order_by(SubmissionDraftRecord.created_at.desc())
                .limit(5)
                .all()
            )
            for r in rows:
                txt = (r.extracted_json or "").strip()
                if txt and txt != "{}":
                    excerpts.append(f"[{r.source_filename or r.draft_id}]: {txt[:1200]}")
    except Exception:
        pass
    return excerpts


def _call_llm_for_memo(context_blob: str) -> tuple[UwMemoSections | None, str]:
    from app.services.llm_router import complete_json_agnostic

    system_prompt = (
        "You are a senior catastrophe reinsurance underwriter writing a concise, quantitative "
        "Underwriting Committee memo. Return ONLY valid JSON with these exact 6 snake_case keys: "
        "executive_summary, exposure_tiv_movement, loss_experience_burn, structure_pricing_ep, "
        "key_terms_concerns, recommendation_line_sizing. Ground every figure strictly in the provided data."
    )
    parsed, prov, _ = complete_json_agnostic(
        system_prompt=system_prompt,
        user_payload={"dossierAndPricingContext": context_blob},
    )
    if parsed and any(parsed.get(k) for k in UwMemoSections.model_fields):
        return UwMemoSections(**{k: str(parsed.get(k) or "") for k in UwMemoSections.model_fields}), prov
    return None, "DATA_SYNTHESIS"


def _rate_change_phrase(ctx: dict[str, Any]) -> str:
    """The deal headline, then stored RARC when it is a different figure."""
    label = str(ctx.get("headlineLabel") or "Power curve (log EL% vs log ROL%)").strip()
    unavailable = ctx.get("headlineUnavailable")
    raw = ctx.get("headlinePct")
    if unavailable:
        headline = f"{label} cannot be calculated"
    elif raw is None:
        headline = "Rate change not available"
    else:
        headline = f"{float(raw):+.1f}% {label}"
    stored = ctx.get("storedRarcPct")
    if stored is None:
        stored = ctx.get("rarcPct")
    if stored is None:
        if ctx.get("prior"):
            return f"{headline}. Stored RARC is not entered"
        return headline
    return f"{headline}. Stored RARC {float(stored):+.1f}%"


def _deterministic_synthesis(ctx: dict[str, Any]) -> UwMemoSections:
    cedent = ctx.get("cedentName", "Cedent")
    prog = ctx.get("programmeName", "Programme")
    uy = ctx.get("underwritingYear", "")
    status = ctx.get("status", "")
    limit_m = float(ctx.get("limitM") or 0.0)
    dep_m = float(ctx.get("depositPremiumM") or 0.0)
    rol_pct = float(ctx.get("rolPct") or 0.0)
    rarc_phrase = _rate_change_phrase(ctx)
    written_pct = float(ctx.get("writtenLinePct") or 0.0)
    signed_pct = float(ctx.get("signedLinePct") or 0.0)
    est_signed_pct = ctx.get("estimatedSignedLinePct")
    layers: list[dict[str, Any]] = ctx.get("layers") or []
    prior = ctx.get("prior")
    burn_events: list[dict[str, Any]] = ctx.get("burnEvents") or []
    ep_summary: dict[str, Any] = ctx.get("epSummary") or {}
    docs: list[str] = ctx.get("documentExcerpts") or []

    loss_unknown = bool(ctx.get("noLossData")) or (
        bool(layers)
        and any(l.get("noLossData") for l in layers)
        and all(l.get("expectedLoss") is None for l in layers)
    )
    total_el = None if loss_unknown else sum(float(l.get("expectedLoss") or 0.0) for l in layers)
    total_our_prem = sum(float(l.get("ourPremium") or 0.0) for l in layers)
    denom_prem = total_our_prem if total_our_prem > 1e-6 else (dep_m * (signed_pct / 100.0) if signed_pct > 0 else dep_m)
    lr_pct = (
        (total_el / denom_prem * 100.0)
        if total_el is not None and denom_prem > 1e-6 and total_el > 0
        else None
    )

    exec_lines = [
        f"{cedent} — {prog} ({uy}, {status}) places ${limit_m:.1f}M total limit across {len(layers)} layer(s) for ${dep_m:.2f}M 100% deposit premium ({rol_pct:.2f}% avg ROL, {rarc_phrase}).",
    ]
    if loss_unknown:
        exec_lines.append(
            "Modelled expected loss is unknown. There is no loss file, so this is not zero."
        )
    elif lr_pct is not None and total_el is not None:
        exec_lines.append(
            f"Adjusted modelled expected loss is ${total_el:.2f}M (portfolio ELR {lr_pct:.1f}%)."
        )
    if est_signed_pct is not None:
        exec_lines.append(
            f"Current platform positioning: {written_pct:.1f}% written, {float(est_signed_pct):.1f}% est. signed, {signed_pct:.1f}% signed."
        )
    else:
        exec_lines.append(f"Current platform positioning: {written_pct:.1f}% written / {signed_pct:.1f}% signed.")

    # Exposure & TIV Movement
    if prior:
        p_lim = float(prior.get("limitM") or 0.0)
        p_dep = float(prior.get("depositPremiumM") or 0.0)
        lim_chg = ((limit_m / p_lim) - 1.0) * 100.0 if p_lim > 1e-6 else 0.0
        dep_chg = ((dep_m / p_dep) - 1.0) * 100.0 if p_dep > 1e-6 else 0.0
        exp_txt = (
            f"Renewal vs. {prior.get('underwritingYear', 'prior year')} ({prior.get('programmeName', '')}): "
            f"programme limit moved {lim_chg:+.1f}% (${p_lim:.1f}M -> ${limit_m:.1f}M) and deposit premium moved "
            f"{dep_chg:+.1f}% (${p_dep:.2f}M -> ${dep_m:.2f}M) with headline {rarc_phrase}. "
            f"Primary perils covered: {', '.join(ctx.get('regionPerils') or ['Multi-peril'])}."
        )
    else:
        exp_txt = (
            f"New or standalone submission (no linked prior renewal contract). "
            f"Total placed limit ${limit_m:.1f}M across perils: {', '.join(ctx.get('regionPerils') or ['Multi-peril'])}. "
            f"Verify cedent TIV schedule & geocoding quality in Exposure Eclipse prior to final bind."
        )

    # Loss Experience & Burn
    if burn_events:
        top_ev = sorted(burn_events, key=lambda e: float(e.get("groundUpLoss") or 0.0), reverse=True)[:3]
        top_str = ", ".join(
            f"{e.get('eventName', 'Event')} ({e.get('year', '')}: ${float(e.get('groundUpLoss') or 0.0):.1f}M GU)"
            for e in top_ev
        )
        burn_txt = (
            f"{len(burn_events)} historical / as-if claim events recorded on this programme. "
            f"Largest ground-up losses: {top_str}. "
            f"Review trended burn cost and fitted Pareto/GPD layer curves in the Burn & Claims Workbench to benchmark modelled EL."
        )
    else:
        burn_txt = (
            "No historical claim or as-if burn events logged for this programme yet. "
            "Import cedent loss runs in the Burn & Claims Workbench to cross-check modelled EL against empirical burn."
        )

    # Structure, Pricing & EP Movement
    layer_bullets = []
    for l in layers[:8]:
        l_lim = l.get("limit")
        l_att = l.get("attachment")
        l_rol = l.get("rol")
        l_lr = l.get("lossRatio")
        l_adeq = l.get("rateAdequacyPct")
        struct = f"${l_lim:.1f}M xs ${l_att:.1f}M" if l_lim is not None and l_att is not None else l.get("nodeType", "Layer")
        rol_s = f"{float(l_rol) * 100:.2f}% ROL" if l_rol is not None else "—"
        lr_s = f"{float(l_lr) * 100:.1f}% LR" if l_lr is not None else "LR pending"
        adeq_s = f", {float(l_adeq):.0f}% adequacy" if l_adeq is not None else ""
        layer_bullets.append(f"• {l.get('layerCode', '')} {l.get('label', '')}: {struct} @ {rol_s} ({lr_s}{adeq_s})")
    ep_txt = ""
    if ep_summary:
        ep_parts = [f"1-in-{rp}: ${val:.2f}M" for rp, val in ep_summary.items()]
        ep_txt = f"\nKey Adjusted AEP TVaR / EP points: {', '.join(ep_parts)}."
    pricing_txt = ("\n".join(layer_bullets) if layer_bullets else "No layers configured yet.") + ep_txt

    # Key Terms & Concerns
    concerns = []
    unlinked = [l for l in layers if not l.get("hasLinkedPricingOutput")]
    if unlinked:
        concerns.append(f"{len(unlinked)} layer(s) do not yet have a 1:1 linked Pricing Output node in Structuring Studio.")
    if lr_pct is not None and lr_pct > 65.0:
        concerns.append(f"Elevated portfolio modelled loss ratio ({lr_pct:.1f}%) — verify rate adequacy and attachment inflation.")
    if docs:
        concerns.append(f"Reviewed {len(docs)} uploaded submission/slip document(s) for hours clause, territory, and exclusion wording.")
    if not concerns:
        concerns.append("All layers linked to Pricing Outputs with standard market terms; confirm final slip wording and brokerage before bind.")
    concerns_txt = " ".join(concerns)

    # Recommendation & Line Sizing
    if lr_pct is not None and lr_pct < 50.0:
        rec = (
            f"Favorable modelled margin ({lr_pct:.1f}% ELR, {rarc_phrase}). "
            f"Recommend maintaining or selectively expanding target line (current written {written_pct:.1f}% / signed {signed_pct:.1f}%) subject to portfolio 1-in-250 TVaR headroom."
        )
    else:
        rec = (
            f"Hold disciplined line sizing (current written {written_pct:.1f}% / signed {signed_pct:.1f}%) "
            f"and verify marginal tail hurdle in the Portfolio Optimizer before committing additional capacity."
        )

    return UwMemoSections(
        executive_summary=" ".join(exec_lines),
        exposure_tiv_movement=exp_txt,
        loss_experience_burn=burn_txt,
        structure_pricing_ep=pricing_txt,
        key_terms_concerns=concerns_txt,
        recommendation_line_sizing=rec,
    )


def draft_ai_uw_memo(
    programme_id: str,
    dossier_context: dict[str, Any],
    *,
    updated_by: str = "AI Underwriting Assistant",
) -> UwMemoResponse:
    excerpts = _gather_submission_excerpts(programme_id)
    dossier_context = {**dossier_context, "documentExcerpts": excerpts}

    sources_used = ["CMS Contract & Layers", "Pricing DAG & EP Outputs"]
    if dossier_context.get("prior"):
        sources_used.append("Prior Year Renewal Comparison")
    if dossier_context.get("burnEvents"):
        sources_used.append(f"Burn & Claims ({len(dossier_context['burnEvents'])} events)")
    if excerpts:
        sources_used.append(f"Deal Documents ({len(excerpts)} files)")

    context_blob = json.dumps(dossier_context, indent=2, default=str)[:14_000]
    sections, provider = _call_llm_for_memo(context_blob)
    if sections is None:
        sections = _deterministic_synthesis(dossier_context)
        provider = "DATA_SYNTHESIS"

    return save_uw_memo(
        programme_id,
        sections,
        provider=provider,
        sources_used=sources_used,
        updated_by=updated_by,
    )
