"""Free-form Ask Kraken questions about any programme.

Uses the configured provider when one is set. Otherwise answers from stored
programme terms: identity, bound terms, line size, and share of the current
bound portfolio. Does not read location rows or run the loss model.
"""

from __future__ import annotations

import re
from typing import Any

from app.models.domain import BreadcrumbStep
from app.models.enums import ContractDirection, ProgrammeStatus
from app.models.phase1 import ContractFull
from app.services import llm_router
from app.services.contracts import ContractStore
from app.services.kraken_ask import (
    AiSourceRef,
    AskKrakenRequest,
    AskKrakenResponse,
    PriorBoundComparison,
    _money_text,
    _now,
    _qty,
    log_draft_error,
)

DATA_ONLY_UNCONFIGURED = (
    "Data-only answer. No provider is configured, so these figures come from stored platform records."
)
DATA_ONLY_FAILED = (
    "Data-only answer. No provider response was available, so these figures come from stored platform records."
)
_BOUND = {ProgrammeStatus.BOUND, ProgrammeStatus.BOUND_FOR_OPS}
_THIS_DEAL = re.compile(r"\b(?:this|current|open)\s+(?:deal|programme|program)\b", re.I)
_LAST_YEAR = re.compile(r"\b(?:last|prior|previous)\s+year\b", re.I)
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9&']{2,}")
_NOISE = frozenset(
    {
        "what",
        "whats",
        "what's",
        "is",
        "are",
        "our",
        "the",
        "and",
        "for",
        "from",
        "with",
        "into",
        "that",
        "this",
        "deal",
        "programme",
        "program",
        "line",
        "size",
        "signed",
        "written",
        "contribution",
        "portfolio",
        "current",
        "last",
        "year",
        "prior",
        "previous",
        "bound",
        "terms",
        "term",
        "premium",
        "limit",
        "share",
        "please",
        "tell",
        "about",
        "how",
        "much",
        "does",
        "have",
        "any",
        "question",
        "platform",
    }
)
_MAX_LISTED = 6


def _ccy(value: str | None) -> str:
    return (value or "").strip().upper()


def _section_for_question(question: str) -> str:
    text = question.lower()
    if any(word in text for word in ("line", "share", "contribution")):
        return "LINE_SIZING"
    if any(word in text for word in ("premium", "rate", "rol", "price")):
        return "STRUCTURE_PRICING"
    if any(word in text for word in ("claim", "loss")):
        return "LOSS_EXPERIENCE"
    if any(word in text for word in ("tiv", "exposure")):
        return "EXPOSURE_TIV"
    if any(word in text for word in ("term", "hour", "broker")):
        return "KEY_TERMS"
    return "EXECUTIVE_SUMMARY"


def _question_tokens(question: str) -> list[str]:
    tokens: list[str] = []
    for token in _TOKEN.findall(question):
        key = token.lower()
        if key in _NOISE or key in tokens:
            continue
        tokens.append(key)
    return tokens


def _name_blob(programme: ContractFull) -> str:
    return f"{programme.cedent_name} {programme.programme_name}".lower()


def _match_names(programmes: list[ContractFull], tokens: list[str]) -> list[ContractFull]:
    if not tokens:
        return []
    all_tokens = [item for item in programmes if all(token in _name_blob(item) for token in tokens)]
    if all_tokens:
        return all_tokens
    longest = max(tokens, key=len)
    return [item for item in programmes if longest in _name_blob(item)]


def _in_portfolio(programme: ContractFull) -> bool:
    return programme.status in _BOUND and programme.direction == ContractDirection.ASSUMED and not programme.is_hedge


def _line_size(programme: ContractFull) -> tuple[float | None, str]:
    limit = float(programme.limit or 0.0)
    signed = float(programme.signed_line or 0.0)
    written = float(programme.written_line or 0.0)
    if limit <= 0:
        return None, "Limit is not stored, so line size was not calculated."
    if signed > 0:
        return round(limit * signed, 4), "signed line size (limit × signed line)"
    if written > 0:
        return round(limit * written, 4), "written line size (limit × written line). Signed line is 0."
    return None, "Signed and written lines are 0, so line size was not calculated."


def _our_premium(programme: ContractFull) -> tuple[float | None, str]:
    deposit = float(programme.deposit_premium or 0.0)
    signed = float(programme.signed_line or 0.0)
    written = float(programme.written_line or 0.0)
    if signed > 0:
        return round(deposit * signed, 4), "deposit × signed line"
    if written > 0:
        return round(deposit * written, 4), "deposit × written line. Signed line is 0."
    return None, "Signed and written lines are 0, so our premium was not calculated."


def _share(subject: float | None, total: float) -> float | None:
    if subject is None or total <= 0:
        return None
    return round(subject / total * 100.0, 4)


def _label(programme: ContractFull) -> str:
    return f"{programme.cedent_name} — {programme.programme_name}"


def _sort_programmes(rows: list[ContractFull]) -> list[ContractFull]:
    return sorted(rows, key=lambda item: (-int(item.treaty_year or 0), _label(item).lower()))


def _resolve(
    store: ContractStore,
    question: str,
    context_id: str | None,
) -> tuple[list[ContractFull], str | None, bool, str | None]:
    """Return (programmes, missing-year note, used the open programme, unresolved note)."""
    programmes = store.list_contracts()
    tokens = _question_tokens(question)
    wants_this = _THIS_DEAL.search(question) is not None
    wants_last = _LAST_YEAR.search(question) is not None
    asked_year = _now().year - 1 if wants_last else None
    context = store.get_contract(context_id.strip()) if context_id and context_id.strip() else None

    named = _match_names(programmes, tokens)
    used_open = False
    unresolved: str | None = None
    if named:
        chosen = named
    elif wants_this or not tokens:
        if context is not None:
            chosen = [context]
            used_open = True
        elif wants_this and context_id:
            chosen = []
            unresolved = "The open programme was not found on the platform. No line size or portfolio contribution was calculated."
        else:
            chosen = []
            unresolved = (
                "Name a programme, or open one on the platform and ask about this deal. "
                "No line size or portfolio contribution was calculated."
            )
    else:
        chosen = []
        unresolved = (
            f"No programme matching {' '.join(tokens)} is stored. "
            "No line size or portfolio contribution was calculated."
        )

    year_note: str | None = None
    if asked_year is not None and chosen:
        in_year = [item for item in chosen if int(item.treaty_year or 0) == asked_year]
        if in_year:
            chosen = in_year
        else:
            year_note = f"No matching programme is stored for {asked_year}."

    return _sort_programmes(chosen), year_note, used_open, unresolved


def _portfolio_numbers(
    programme: ContractFull,
    contracts: list[ContractFull],
) -> dict[str, Any]:
    currency = _ccy(programme.currency)
    book = [item for item in contracts if _in_portfolio(item) and _ccy(item.currency) == currency]
    other = sum(1 for item in contracts if _in_portfolio(item) and _ccy(item.currency) != currency)
    line_rows: list[tuple[str, float]] = []
    premium_rows: list[tuple[str, float]] = []
    for item in book:
        size, _basis = _line_size(item)
        if size is not None:
            line_rows.append((item.programme_id, size))
        premium, _premium_basis = _our_premium(item)
        if premium is not None:
            premium_rows.append((item.programme_id, premium))
    line_total = sum(size for _pid, size in line_rows)
    premium_total = sum(amount for _pid, amount in premium_rows)
    subject_line = next((size for pid, size in line_rows if pid == programme.programme_id), None)
    subject_premium = next((amount for pid, amount in premium_rows if pid == programme.programme_id), None)
    return {
        "inPortfolio": _in_portfolio(programme),
        "lineSharePct": _share(subject_line, line_total),
        "premiumSharePct": _share(subject_premium, premium_total),
        "lineCount": len(line_rows),
        "otherCurrencies": other,
        "currency": currency,
    }


def _fact(programme: ContractFull, contracts: list[ContractFull]) -> dict[str, Any]:
    currency = _ccy(programme.currency)
    line, line_basis = _line_size(programme)
    premium, premium_basis = _our_premium(programme)
    portfolio = _portfolio_numbers(programme, contracts)
    rol = round(float(programme.rol or 0.0) * 100.0, 4)
    return {
        "programmeId": programme.programme_id,
        "cedentName": programme.cedent_name,
        "programmeName": programme.programme_name,
        "treatyYear": programme.treaty_year,
        "renewalPeriod": programme.renewal_period,
        "status": programme.status.value,
        "currency": currency,
        "limitM": float(programme.limit),
        "attachmentM": float(programme.attachment),
        "depositPremiumM": float(programme.deposit_premium),
        "rolPct": rol,
        "signedLinePct": round(float(programme.signed_line or 0.0) * 100.0, 4),
        "writtenLinePct": round(float(programme.written_line or 0.0) * 100.0, 4),
        "lineSizeM": line,
        "lineSizeBasis": line_basis,
        "ourPremiumM": premium,
        "ourPremiumBasis": premium_basis,
        "portfolio": portfolio,
    }


def _lines_for(
    fact: dict[str, Any],
) -> list[str]:
    currency = str(fact["currency"] or "")
    portfolio = fact["portfolio"]
    lines = [
        (
            f"{fact['cedentName']} — {fact['programmeName']} ({fact['programmeId']}). "
            f"Treaty year {fact['treatyYear']}. Renewal {fact['renewalPeriod']}. Status {fact['status']}."
        ),
        (
            "Bound terms. "
            f"Limit {_money_text(fact['limitM'], currency)}. "
            f"Attachment {_money_text(fact['attachmentM'], currency)}. "
            f"Deposit premium {_money_text(fact['depositPremiumM'], currency)}. "
            f"Rate on line {_qty(fact['rolPct'])}%. "
            "Source contract.limit, contract.attachment, contract.deposit_premium, contract.rol."
        ),
    ]
    signed = f"Signed line {_qty(fact['signedLinePct'])}%. Written line {_qty(fact['writtenLinePct'])}%."
    if fact["lineSizeM"] is None:
        lines.append(f"Line. {signed} {fact['lineSizeBasis']} Source contract.signed_line, contract.written_line, contract.limit.")
    else:
        lines.append(
            f"Line. {signed} Line size {_money_text(fact['lineSizeM'], currency)} ({fact['lineSizeBasis']}). "
            "Source contract.signed_line, contract.written_line, contract.limit."
        )
    if not portfolio["inPortfolio"]:
        lines.append(
            "Portfolio contribution. "
            f"Status is {fact['status']}, so this programme is not in the current bound portfolio. "
            "The current portfolio is assumed programmes that are bound or bound for operations. "
            "No contribution share was calculated."
        )
    else:
        line_share = portfolio["lineSharePct"]
        premium_share = portfolio["premiumSharePct"]
        line_text = f"{_qty(line_share)}%" if line_share is not None else "not available"
        premium_text = f"{_qty(premium_share)}%" if premium_share is not None else "not available"
        lines.append(
            "Portfolio contribution. "
            f"Line size is {line_text} of the current bound portfolio in {currency or 'the stored currency'} "
            f"({portfolio['lineCount']} programmes with a stored line size). "
            f"Our deposit premium is {_money_text(fact['ourPremiumM'], currency)} ({fact['ourPremiumBasis']}), "
            f"{premium_text} of bound deposit premium in {currency or 'that currency'}. "
            "Currencies were not converted. "
            "Source contract.limit, contract.signed_line, contract.deposit_premium."
        )
        if portfolio["otherCurrencies"]:
            lines.append(
                f"{portfolio['otherCurrencies']} bound programmes in other currencies were left out of the share."
            )
    return lines


def _source_detail(facts: list[dict[str, Any]], source_id: str) -> str:
    parts: list[str] = []
    for fact in facts:
        currency = str(fact["currency"] or "")
        name = f"{fact['cedentName']} — {fact['programmeName']}"
        if source_id == "contract.limit":
            value = _money_text(fact["limitM"], currency)
        elif source_id == "contract.attachment":
            value = _money_text(fact["attachmentM"], currency)
        elif source_id == "contract.deposit_premium":
            value = _money_text(fact["depositPremiumM"], currency)
        elif source_id == "contract.rol":
            value = f"{_qty(fact['rolPct'])}%"
        elif source_id == "contract.signed_line":
            value = f"{_qty(fact['signedLinePct'])}%"
        elif source_id == "contract.written_line":
            value = f"{_qty(fact['writtenLinePct'])}%"
        else:
            value = f"{fact['status']}, treaty year {fact['treatyYear']}"
        parts.append(f"{name}: {value}")
    return f"{' '.join(parts)} Source {source_id}."


def _sources(facts: list[dict[str, Any]]) -> list[AiSourceRef]:
    if not facts:
        return []
    rows = (
        ("contract.limit", "Limit"),
        ("contract.attachment", "Attachment"),
        ("contract.deposit_premium", "Deposit premium"),
        ("contract.rol", "Rate on line"),
        ("contract.signed_line", "Signed line"),
        ("contract.written_line", "Written line"),
        ("contract.status", "Status"),
    )
    return [AiSourceRef(id=source_id, label=label, detail=_source_detail(facts, source_id)) for source_id, label in rows]


def _data_only_body(
    *,
    opening: str,
    facts: list[dict[str, Any]],
    year_note: str | None,
    used_open: bool,
    unresolved: str | None,
    question: str,
) -> str:
    lines = [opening, "Location rows were not read."]
    if unresolved:
        lines.append(unresolved)
        return "\n".join(lines)
    if year_note:
        lines.append(year_note)
    if used_open and facts:
        lines.append(f"The question did not name another programme, so this uses the open programme {_label_from_fact(facts[0])}.")
    listed = facts[:_MAX_LISTED]
    omitted = len(facts) - len(listed)
    for fact in listed:
        lines.extend(_lines_for(fact))
    if omitted:
        lines.append(f"{omitted} further matching programmes are stored and are not listed here.")
    if "tiv" in question.lower() or "exposure" in question.lower():
        lines.append(
            "Total insured value is not in this answer. This lookup uses the programme, bound terms, line, and portfolio contribution."
        )
    return "\n".join(lines)


def _label_from_fact(fact: dict[str, Any]) -> str:
    return f"{fact['cedentName']} — {fact['programmeName']}"


def _headline(facts: list[dict[str, Any]], year_note: str | None, unresolved: str | None) -> str:
    if unresolved or not facts:
        return "No programme matched"
    if year_note:
        return f"Stored programmes for {_label_from_fact(facts[0])}"
    if len(facts) == 1:
        return f"{_label_from_fact(facts[0])} line and portfolio contribution"
    return f"{len(facts)} programmes matched"


def ask_platform_question(
    store: ContractStore,
    req: AskKrakenRequest,
    lineage: Any,
    question: str,
) -> AskKrakenResponse:
    chosen, year_note, used_open, unresolved = _resolve(store, question, req.context_programme_id)
    contracts = store.list_contracts()
    facts = [_fact(programme, contracts) for programme in chosen]
    sources = _sources(facts)
    section = _section_for_question(question)
    scope = "programme"
    payload = {
        "question": question,
        "askedAbout": "open programme" if used_open else "named programme",
        "missingYearNote": year_note,
        "unresolved": unresolved,
        "facts": facts,
        "units": {
            "money": "limitM, attachmentM, depositPremiumM, lineSizeM, and ourPremiumM are millions of currency. Write USD 50m.",
            "rates": "rolPct, signedLinePct, writtenLinePct, and portfolio shares are percentage points.",
        },
    }
    system_prompt = (
        "You answer one question about a reinsurance programme on this platform. "
        "Use only the figures in the facts. Do not invent a missing number or convert currencies. "
        "Money figures are millions of the stated currency. Write USD 50m, never 50 USD. "
        "If the asked year is not stored, say which treaty year is stored. "
        "If portfolio contribution is absent, say it was not calculated. "
        "Do not discuss location-level exposure. "
        "Return JSON with keys headline and answer."
    )
    active, _model, _key, _url = llm_router.resolve_active_provider()
    parsed: dict[str, Any] | None = None
    provider = "DATA_SYNTHESIS"
    model = "actuarial-deterministic-v1"
    if active != "DATA_SYNTHESIS":
        try:
            parsed, provider, model = llm_router.complete_json_agnostic(
                system_prompt=system_prompt,
                user_payload=payload,
                timeout_s=60.0,
            )
        except Exception:
            parsed = None
            provider = "DATA_SYNTHESIS"
    answer = ""
    headline = ""
    if isinstance(parsed, dict) and provider != "DATA_SYNTHESIS":
        answer = str(parsed.get("answer") or "").strip()
        headline = str(parsed.get("headline") or "").strip()
    sourced_fallback = not bool(answer)
    if sourced_fallback:
        opening = DATA_ONLY_UNCONFIGURED if active == "DATA_SYNTHESIS" else DATA_ONLY_FAILED
        headline = _headline(facts, year_note, unresolved)
        answer = _data_only_body(
            opening=opening,
            facts=facts,
            year_note=year_note,
            used_open=used_open,
            unresolved=unresolved,
            question=question,
        )
        provider = "DATA_SYNTHESIS"
        model = "actuarial-deterministic-v1"
    else:
        headline = headline or _headline(facts, year_note, unresolved)

    primary = facts[0]["programmeId"] if facts else "unresolved"
    comparison = PriorBoundComparison(
        current_programme_id=primary,
        comparable=False,
        unavailable_reason=(
            "Answered from stored programme terms, line, and portfolio contribution. Location rows were not read."
        ),
    )
    manifest_id = None
    try:
        manifest = lineage.record_manifest(
            run_type="ASK_KRAKEN",
            input_hashes={"programme_id": primary, "section": section},
            parameters={"section": section, "provider": provider, "sourced_fallback": sourced_fallback, "free_question": True},
            output_payload={"section": section, "sourcedFallback": sourced_fallback},
            breadcrumb=[BreadcrumbStep(entity_type="AI_AGENT", entity_id=primary, label="Ask Kraken")],
        )
        manifest_id = manifest.manifest_id
    except Exception as exc:
        log_draft_error(primary, section, exc)
        manifest_id = None
    return AskKrakenResponse(
        programme_id=primary,
        section=section,
        scope=scope,
        question=question,
        headline=headline,
        answer=answer,
        sourced_fallback=sourced_fallback,
        instruction=None,
        provider_used=provider,
        model_used=model,
        sources=sources,
        comparison=comparison,
        manifest_id=manifest_id,
        generated_at=_now().isoformat(),
        wrote_note=False,
    )
