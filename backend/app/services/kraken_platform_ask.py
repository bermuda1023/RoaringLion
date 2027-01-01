"""Free-form Ask Kraken questions about any programme.

A selected Grok model answers in its own words. Its prompt is the current book:
each programme's status, limit, signed line, rate, and any calculation results
already stored. When the figure is not stored, the model may request one
calculation the platform already runs (portfolio rollup, programme layer
calculation, or deal analytics). The result goes back to the model to explain.
That path does not load the location table, does not add a tool menu, and does
not invent a missing figure.

When no provider key is configured, the answer stays data-only from stored
programme terms. A configured provider that does not respond is not replaced
by that essay.
"""

from __future__ import annotations

import re
from typing import Any

from app.models.domain import BreadcrumbStep
from app.models.enums import ContractDirection, NodeType, ProgrammeStatus
from app.models.phase1 import ContractFull
from app.services import llm_router
from app.services.contracts import ContractStore
from app.services.kraken_ask_context import (
    build_platform_records,
    named_programme_ids,
    render_platform_answer,
)
from app.services.kraken_calcs import calculation_request, run_platform_calculation
from app.services.our_share import _SIGNED_STATUSES, ShareAmount, programme_our_amount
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


def _zero_line(programme: ContractFull, ours: ShareAmount) -> str:
    """Which lines are 0 when we hold nothing: only the ones the line rule looked at."""
    if programme.status.value in _SIGNED_STATUSES:
        return f"{ours.basis_label} is 0"
    if ours.basis == "ESTIMATED_SIGNED":
        return "Signed and estimated lines are 0"
    return "Signed, estimated and written lines are 0"


def _line_words(programme: ContractFull, ours: ShareAmount) -> tuple[str, str, str]:
    """The line every page uses for this deal: its name, how it is applied, and a note when none is signed."""
    name = ours.basis_label.lower()
    signed = ours.basis == "SIGNED" or float(programme.signed_line or 0.0) > 0
    return name, name if ours.uniform_share else f"{name} of each layer", "" if signed else ". Signed line is 0."


def _line_size(programme: ContractFull) -> tuple[float | None, str]:
    """Our limit, layer by layer, and how it was worked out."""
    ours = programme_our_amount(programme)
    if (ours.limit_100 or 0.0) <= 0:
        return None, "Limit is not stored, so line size was not calculated."
    if ours.uniform_share and not ours.share:
        return None, f"{_zero_line(programme, ours)}, so line size was not calculated."
    name, line, note = _line_words(programme, ours)
    return round(ours.our_limit or 0.0, 4), f"{name} size (limit × {line}){note}"


def _our_premium(programme: ContractFull) -> tuple[float | None, str]:
    """Our deposit premium, layer by layer, and how it was worked out."""
    ours = programme_our_amount(programme)
    if ours.uniform_share and not ours.share:
        return None, f"{_zero_line(programme, ours)}, so our premium was not calculated."
    _name, line, note = _line_words(programme, ours)
    return round(ours.our_premium or 0.0, 4), f"deposit × {line}{note}"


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
    if not named:
        # A topic word must not hide the programme name. "deductible" is longer
        # than "family", so the longest-token match misses American Family.
        named_ids = named_programme_ids(programmes, question)
        named = [item for item in programmes if item.programme_id in named_ids]
    used_open = False
    unresolved: str | None = None
    if named:
        chosen = named
    elif context is not None:
        # The programme on screen is the subject when the question does not name another one.
        chosen = [context]
        used_open = True
    elif context_id and context_id.strip():
        chosen = []
        unresolved = "The open programme was not found on the platform. No line size or portfolio contribution was calculated."
    elif not tokens or wants_this:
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
    estimated = programme.estimated_signed_line
    in_use = programme_our_amount(programme)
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
        "estimatedSignedLinePct": None if estimated is None else round(float(estimated) * 100.0, 4),
        "writtenLinePct": round(float(programme.written_line or 0.0) * 100.0, 4),
        # Empty when the layers have different lines.
        "lineInUsePct": None if in_use.share is None else round(in_use.share * 100.0, 4),
        "lineInUseBasis": in_use.basis_label,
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
    record_lines: list[str] | None = None,
) -> str:
    lines = [opening, "Location rows were not read."]
    extra = [line for line in (record_lines or []) if line.strip()]
    if unresolved:
        lines.append(unresolved)
        if extra:
            lines.append("Saved platform records that match the question:")
            lines.extend(extra)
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
            "Total insured value is not in this answer unless an exposure aggregate is quoted below. "
            "Location rows were not read."
        )
    lines.extend(extra)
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


_STRUCTURE_NODES = {
    NodeType.OCC_XL,
    NodeType.AGG_XL,
    NodeType.QUOTA_SHARE,
    NodeType.AGG_QUOTA_SHARE,
    NodeType.SURPLUS_SHARE,
    NodeType.ILW_OPTION,
    NodeType.CASCADING_TOWER,
}
_CALC_NODES = {NodeType.PRICING_OUTPUT, NodeType.EP_OUTPUT}
_LAYER_TERM_KEYS = (
    "limit",
    "attachment",
    "occLimit",
    "occAttachment",
    "aggLimit",
    "aggAttachment",
    "signedLine",
    "estimatedSignedLine",
    "writtenLine",
    "placedShare",
    "rol",
    "depositPremium",
    "rarcPct",
)
_STORED_CALC_KEYS = (
    "expectedLoss",
    "el",
    "technicalPrice",
    "lossRatio",
    "expectedProfit",
    "expectedRip",
    "tvar250",
    "aep",
    "oep",
    "rateAdequacyPct",
    "marginPct",
)
_GROK_SYSTEM = (
    "You are Ask Kraken. Answer the question in your own words. "
    "The book is the current context: each programme's status, limit, signed line, and rate, "
    "plus any calculation results already stored. "
    "limitM and attachmentM are millions of the stated currency. "
    "signedLine, estimatedSignedLine and writtenLine are shares from 0 to 1. lineInUse is our share of the deal "
    "and lineInUseBasis names the line it comes from; it is null when the layers have different lines. rateOnLine is the stored rate fraction. "
    "storedCalcs and storedCalcResults are results already saved. "
    "Use only figures that appear in this context. If a figure is not in this context, do not invent it. "
    "When the figure is not stored, request one calculation the platform already runs. "
    "Reply with only this JSON object and no other text: "
    '{"calculation":"portfolio_rollup"|"programme_dag"|"deal_analytics",'
    '"programmeId":"<id from the book, or null>",'
    '"view":"ADJUSTED"|"UNADJUSTED",'
    '"totalCapital":null}. '
    "portfolio_rollup rolls up the bound book. "
    "programme_dag is the programme layer calculation, including exceedance points on the evaluated nodes. "
    "deal_analytics is the programme exceedance curve and marginal impact. "
    "When a calculationResult is present, explain that result in your own words. "
    "Use only figures in the result. If it lists missing inputs, say what is missing. "
    "Do not discuss location-level exposure. Do not call tools. Do not describe a tool trace. "
    "underwritingNotes, attachedFiles, claims, asIfEvents, yearlyExposure, exposureAggregates, "
    "catSummaries, and programmeDetails are stored platform records. "
    "When those records already contain the answer, answer in your own words and cite the source. "
    "Do not request a calculation for a figure those records already contain. "
    "Citations look like Underwriting Notes — Executive Summary, Company Update.pdf · p. 6, "
    "Claims Ledger, Historical Burn / As-If, Yearly Exposure & Trending Factors, or Cat Modeling. "
    "An empty section or a missing file means it is not stored. Do not invent a figure, a name, or an event. "
    "This application is the platform. "
    "Ignored files are names only; do not invent their contents."
)
_PROVIDER_SILENT = (
    "The provider did not respond, so there is no answer. No figure was invented."
)


def _scalar_params(params: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    picked: dict[str, Any] = {}
    for key in keys:
        if key not in params or params[key] is None:
            continue
        value = params[key]
        if isinstance(value, str):
            if len(value) > 80:
                continue
            picked[key] = value
        elif isinstance(value, bool) or isinstance(value, (int, float)):
            picked[key] = value
    return picked


def _profile_calcs(programme: ContractFull) -> list[dict[str, Any]]:
    profile = programme.profile
    stored: dict[str, Any] = {}
    for key, value in (
        ("rarcExposurePct", profile.rarc_exposure_pct),
        ("rarcLayerPct", profile.rarc_layer_pct),
        ("rarcPricePct", profile.rarc_price_pct),
        ("rarcTotalPct", profile.rarc_total_pct),
        ("priorYearLimitM", profile.prior_year_limit_m),
        ("priorYearPremiumM", profile.prior_year_premium_m),
        ("priorYearRolPct", profile.prior_year_rol_pct),
        ("priorYearSignedLine", profile.prior_year_signed_line),
    ):
        if value is None or value == 0:
            continue
        stored[key] = value
    if not stored:
        return []
    return [{"source": "profile", **stored}]


def _book_row(programme: ContractFull) -> dict[str, Any]:
    """Stored programme terms and saved calc scalars. Location nodes are left out."""
    in_use = programme_our_amount(programme)
    row: dict[str, Any] = {
        "programmeId": programme.programme_id,
        "cedentName": programme.cedent_name,
        "programmeName": programme.programme_name,
        "treatyYear": programme.treaty_year,
        "status": programme.status.value,
        "direction": programme.direction.value,
        "currency": _ccy(programme.currency),
        "limitM": float(programme.limit),
        "attachmentM": float(programme.attachment),
        "signedLine": float(programme.signed_line or 0.0),
        "estimatedSignedLine": programme.estimated_signed_line,
        "writtenLine": float(programme.written_line or 0.0),
        "lineInUse": in_use.share,
        "lineInUseBasis": in_use.basis_label,
        "rateOnLine": float(programme.rol or 0.0),
    }
    layers: list[dict[str, Any]] = []
    calcs = _profile_calcs(programme)
    for node in programme.graph.nodes:
        if node.node_type in _STRUCTURE_NODES:
            terms = _scalar_params(node.params or {}, _LAYER_TERM_KEYS)
            if terms:
                layers.append({"label": node.label, "nodeType": node.node_type.value, **terms})
        elif node.node_type in _CALC_NODES:
            calc = _scalar_params(node.params or {}, _STORED_CALC_KEYS)
            if calc:
                calcs.append({"label": node.label, "nodeType": node.node_type.value, **calc})
    if layers:
        row["layers"] = layers
    if calcs:
        row["storedCalcs"] = calcs
    return row


def _record_ask(lineage: Any, programme_id: str, section: str, provider: str, sourced_fallback: bool) -> str | None:
    try:
        manifest = lineage.record_manifest(
            run_type="ASK_KRAKEN",
            input_hashes={"programme_id": programme_id, "section": section},
            parameters={
                "section": section,
                "provider": provider,
                "sourced_fallback": sourced_fallback,
                "free_question": True,
            },
            output_payload={"section": section, "sourcedFallback": sourced_fallback},
            breadcrumb=[BreadcrumbStep(entity_type="AI_AGENT", entity_id=programme_id, label="Ask Kraken")],
        )
        return manifest.manifest_id
    except Exception as exc:
        log_draft_error(programme_id, section, exc)
        return None


def _call_grok(payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str, str]:
    try:
        parsed, provider, used_model = llm_router.complete_json_agnostic(
            system_prompt=_GROK_SYSTEM,
            user_payload=payload,
        )
    except Exception:
        return None, "GROK", ""
    return parsed if isinstance(parsed, dict) else None, provider, used_model


def _unexplained(result: dict[str, Any]) -> str:
    missing = [str(item).strip() for item in (result.get("missing") or []) if str(item).strip()]
    if missing:
        return " ".join(missing) + " No figure was invented."
    return (
        "The provider did not explain the calculation. "
        "No figure was invented beyond the platform result already computed."
    )


def _record_sources(records: dict[str, Any]) -> list[AiSourceRef]:
    sources: list[AiSourceRef] = []
    for item in records.get("sources") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        sources.append(
            AiSourceRef(
                id=str(item.get("id") or ""),
                label=str(item.get("label") or ""),
                detail=str(item.get("detail") or ""),
            )
        )
    return sources


def _ask_grok(
    store: ContractStore,
    req: AskKrakenRequest,
    lineage: Any,
    question: str,
    model: str,
    *,
    book: list[dict[str, Any]],
    records: dict[str, Any],
) -> AskKrakenResponse:
    """Send the stored book and platform records. Run one calculation when the model asks."""
    payload: dict[str, Any] = {
        "question": question,
        "screen": req.screen or "",
        "openProgrammeId": req.context_programme_id,
        "book": book,
        "storedCalcResults": records.get("optimizerResults") or [],
        "platformRecords": records,
    }
    parsed, provider, used_model = _call_grok(payload)
    request = calculation_request(parsed)
    ran_calculation = False
    if request is not None:
        ran_calculation = True
        result = run_platform_calculation(store, request, open_programme_id=req.context_programme_id)
        follow_up = {**payload, "calculationResult": result}
        parsed, provider, used_model = _call_grok(follow_up)
        follow_answer = str(parsed.get("answer") or "").strip() if isinstance(parsed, dict) else ""
        if calculation_request(parsed) is not None or not follow_answer:
            parsed = {"headline": "", "answer": _unexplained(result)}
    answer = str(parsed.get("answer") or "").strip() if isinstance(parsed, dict) else ""
    headline = str(parsed.get("headline") or "").strip() if isinstance(parsed, dict) else ""
    if not answer:
        answer = _PROVIDER_SILENT
        provider = "GROK"
        used_model = model
    if not headline:
        headline = "Ask Kraken"
    if provider == "DATA_SYNTHESIS" or not used_model:
        provider = "GROK"
        used_model = model
    programme_id = req.context_programme_id or (book[0]["programmeId"] if book else "unresolved")
    section = "EXECUTIVE_SUMMARY"
    reason = (
        "The answer is the model's own words from the stored book and a platform calculation. Location rows were not read."
        if ran_calculation
        else "The answer is the model's own words from the stored book. Location rows were not read."
    )
    return AskKrakenResponse(
        programme_id=programme_id,
        section=section,
        scope="book",
        question=question,
        headline=headline,
        answer=answer,
        sourced_fallback=False,
        instruction=None,
        provider_used=provider,
        model_used=used_model,
        sources=_record_sources(records),
        comparison=PriorBoundComparison(
            current_programme_id=programme_id,
            comparable=False,
            unavailable_reason=reason,
        ),
        manifest_id=_record_ask(lineage, programme_id, section, "GROK", False),
        generated_at=_now().isoformat(),
        wrote_note=False,
    )


def _prepare_question(
    store: ContractStore,
    req: AskKrakenRequest,
    question: str,
) -> tuple[list[ContractFull], list[dict[str, Any]], dict[str, Any], list[ContractFull], str | None, bool, str | None]:
    """Load programmes and records. Sessions opened here are closed before return."""
    programmes = _sort_programmes(store.list_contracts())
    chosen, year_note, used_open, unresolved = _resolve(store, question, req.context_programme_id)
    focus = {programme.programme_id for programme in chosen}
    open_id = (req.context_programme_id or "").strip()
    if open_id:
        focus.add(open_id)
    book = [_book_row(programme) for programme in programmes]
    records = build_platform_records(
        programmes,
        book_rows=book,
        question=question,
        focus_ids=focus,
        screen=(req.screen or "").strip(),
    )
    return programmes, book, records, chosen, year_note, used_open, unresolved


def ask_platform_question(
    store: ContractStore,
    req: AskKrakenRequest,
    lineage: Any,
    question: str,
) -> AskKrakenResponse:
    active, resolved_model, _key, _url = llm_router.resolve_active_provider()
    _programmes, book, records, chosen, year_note, used_open, unresolved = _prepare_question(store, req, question)
    if active == "GROK":
        return _ask_grok(store, req, lineage, question, resolved_model, book=book, records=records)
    contracts = _programmes
    facts = [_fact(programme, contracts) for programme in chosen]
    sources = _sources(facts) + _record_sources(records)
    section = _section_for_question(question)
    scope = "programme"
    payload = {
        "question": question,
        "screen": req.screen or "",
        "askedAbout": "open programme" if used_open else "named programme",
        "missingYearNote": year_note,
        "unresolved": unresolved,
        "openProgrammeId": req.context_programme_id,
        "facts": facts,
        "platformRecords": records,
        "units": {
            "money": "limitM, attachmentM, depositPremiumM, lineSizeM, and ourPremiumM are millions of currency. Write USD 50m.",
            "rates": "rolPct, signedLinePct, estimatedSignedLinePct, writtenLinePct, lineInUsePct, and portfolio shares are percentage points.",
        },
    }
    system_prompt = (
        "You answer one question about a reinsurance programme on this platform. "
        "Use only the figures in the facts and platformRecords. Do not invent a missing number or convert currencies. "
        "Money figures are millions of the stated currency. Write USD 50m, never 50 USD. "
        "If the asked year is not stored, say which treaty year is stored. "
        "If portfolio contribution is absent, say it was not calculated. "
        "Cite the source, for example Underwriting Notes — Executive Summary, "
        "Company Update.pdf · p. 6, Claims Ledger, Historical Burn / As-If, "
        "Yearly Exposure & Trending Factors, or Cat Modeling. "
        "An empty section means it is not stored. Do not invent a figure, a name, or an event. "
        "Do not discuss location-level exposure. County and state figures appear only in exposureAggregates. "
        "Ignored files are names only. "
        "Return JSON with keys headline and answer."
    )
    parsed: dict[str, Any] | None = None
    provider = active
    model = resolved_model
    if active != "DATA_SYNTHESIS":
        try:
            parsed, provider, model = llm_router.complete_json_agnostic(
                system_prompt=system_prompt,
                user_payload=payload,
            )
        except Exception:
            parsed = None
            provider = active
            model = resolved_model
    answer = ""
    headline = ""
    if isinstance(parsed, dict):
        answer = str(parsed.get("answer") or "").strip()
        headline = str(parsed.get("headline") or "").strip()
    if active == "DATA_SYNTHESIS":
        sourced_fallback = True
        headline = _headline(facts, year_note, unresolved)
        answer = _data_only_body(
            opening=DATA_ONLY_UNCONFIGURED,
            facts=facts,
            year_note=year_note,
            used_open=used_open,
            unresolved=unresolved,
            question=question,
            record_lines=render_platform_answer(records, question=question),
        )
        provider = "DATA_SYNTHESIS"
        model = "actuarial-deterministic-v1"
    elif not answer:
        sourced_fallback = False
        headline = "Provider did not respond"
        answer = _PROVIDER_SILENT
        provider = active
        model = resolved_model
    else:
        sourced_fallback = False
        headline = headline or _headline(facts, year_note, unresolved)

    primary = facts[0]["programmeId"] if facts else "unresolved"
    comparison = PriorBoundComparison(
        current_programme_id=primary,
        comparable=False,
        unavailable_reason=(
            "Answered from stored programme terms, line, and portfolio contribution. Location rows were not read."
        ),
    )
    manifest_id = _record_ask(lineage, primary, section, provider, sourced_fallback)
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
