"""Dispatch portfolio roll-ups and programme layer calculations locally or on Modal.

Page reads stay in this process. Programme evaluation, deal analytics, portfolio
roll-ups, and the other calls below finish faster next to the YELT that is
already loaded than they do as a Modal job per request. Optimizer tokens do not
move them. Set ``MODAL_PAGE_CALC=1`` only when the book is large enough that
the API host should hand those same calls to the Modal worker.

Same rules as the optimizer dispatch when that offload is on:
- No top-level ``modal`` import. A missing ``modal`` package stays in-process.
- Modal is selected only when both ``MODAL_TOKEN_ID`` and ``MODAL_TOKEN_SECRET`` are set.
- Token values are never logged, returned, or placed in a payload.
- The worker calls the existing engine functions. Pricing, loss, brokerage, RARC,
  solver, and simulation math are unchanged.

The worker does not have the API database. Each payload carries the sim-set loss
files so a zone/peril filter keeps the same pairs, and the same expected loss,
as the in-process path. An empty worker catalog would drop every filtered loss.

Exposure stays aggregated. Nothing here loads or maps a location table.
"""

from __future__ import annotations

import io
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import asdict
from typing import Any

import numpy as np

from app.engine.allocation import (
    RetroAllocationRequest,
    RetroAllocationResponse,
    compute_gross_net_retro_allocation,
)
from app.engine.deal_analytics import build_deal_analytics, tail_basis_view
from app.engine.pricing_link import PricingLink, extract_rollup_layers, link_catalog_for_programmes
from app.engine.pricing_periods_fx import compare_model_versions
from app.engine.sim_generator import YeltTable
from app.engine.snapshot_table import with_event_table
from app.engine.slice_runner import (
    book_filter_error,
    evaluate_portfolio_comparison,
    evaluate_portfolio_hedge_comparison,
    evaluate_portfolio_rollup,
    evaluate_programme_dag,
)
from app.models.deal_analytics import DealAnalyticsResponse, TailBasisView
from app.services.currency import CurrencyError
from app.services.loss_files import RegionFilterError
from app.models.domain import (
    DagEvalResponse,
    PortfolioCompareResponse,
    PortfolioHedgeComparisonResponse,
    PortfolioRollupResponse,
    ProgrammeDeal,
    RunManifest,
)
from app.models.enums import NodeType, ViewOfRisk
from app.services.fund_assumptions import rollup_rate_kwargs
from app.services.calc_cache import no_result_reuse
from app.services.http_worker import WorkerPayloadError
from app.services.lineage import LineageRegistry
from app.engine.experience_blend import (
    bind_experience_fits,
    deserialize_experience_fits,
    reset_experience_fits,
    serialize_all_experience_fits,
)
from app.services.loss_files import bind_sim_loss_files, load_sim_loss_files, reset_sim_loss_files
from app.services.region_taxonomy import (
    bind_region_taxonomy,
    load_region_taxonomy,
    reset_region_taxonomy_binding,
)
from app.services.optimizer_dispatch import (
    decode_yelt,
    encode_yelt,
    is_modal_configured,
    modal_target_config,
)
from app.services.portfolio_snapshot import (
    PortfolioUnlResolver,
    make_snapshot_resolver,
    referenced_plan_ids,
)

_log = logging.getLogger(__name__)


def _page_fund_rates(
    collateral_yield_pct: float | None,
    management_fee_pct: float | None,
    performance_fee_pct: float | None,
    performance_hurdle_pct: float | None,
) -> dict[str, float]:
    """Saved fund rates. An explicit number overrides one rate for this call only."""
    saved = rollup_rate_kwargs()
    return {
        "collateral_yield_pct": saved["collateral_yield_pct"] if collateral_yield_pct is None else collateral_yield_pct,
        "management_fee_pct": saved["management_fee_pct"] if management_fee_pct is None else management_fee_pct,
        "performance_fee_pct": saved["performance_fee_pct"] if performance_fee_pct is None else performance_fee_pct,
        "performance_hurdle_pct": saved["performance_hurdle_pct"] if performance_hurdle_pct is None else performance_hurdle_pct,
    }

CALC_FUNCTION_NAME = "run_calc_job"
# Off by default. Optimizer tokens alone do not send page reads to Modal.
MODAL_PAGE_CALC_ENV = "MODAL_PAGE_CALC"
_PAGE_CALC_ON = frozenset({"1", "true", "yes", "on"})

UnlLoader = Callable[[], tuple[list[ProgrammeDeal], dict[str, ProgrammeDeal]]]


class _ModalPackageMissing(Exception):
    """Raised when tokens are set but the modal package cannot be imported."""


def _load_modal():
    try:
        import modal
    except ImportError as exc:
        raise _ModalPackageMissing from exc
    return modal


def page_calc_uses_modal(env: Mapping[str, str] | None = None) -> bool:
    """True only when page reads are explicitly offloaded and both tokens are set.

    Does not read or return token values.
    """
    source = os.environ if env is None else env
    flag = (source.get(MODAL_PAGE_CALC_ENV) or "").strip().lower()
    if flag not in _PAGE_CALC_ON:
        return False
    return is_modal_configured(env)


def _invoke_modal_calc(payload: dict[str, Any], *, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Look up the deployed calc function. Does not log the payload or any token."""
    modal = _load_modal()
    app_name, environment_name = modal_target_config(env)
    lookup_kwargs: dict[str, Any] = {}
    if environment_name is not None:
        lookup_kwargs["environment_name"] = environment_name
    fn = modal.Function.from_name(app_name, CALC_FUNCTION_NAME, **lookup_kwargs)
    return fn.remote(payload)


def _dispatch(
    operation: str,
    *,
    env: Mapping[str, str] | None,
    run_local: Callable[[], Any],
    build_payload: Callable[[], dict[str, Any]],
    hydrate: Callable[[dict[str, Any]], Any],
) -> Any:
    from app.services.http_worker import (
        WORKER_SHARED_STORAGE_ENV,
        bind_dispatch_env,
        invoke_http_worker,
        page_calc_uses_http_worker,
        reset_dispatch_env,
    )

    use_http = page_calc_uses_http_worker(env)
    use_modal = not use_http and page_calc_uses_modal(env)
    if not use_http and not use_modal:
        return run_local()
    # Modal containers never mount the API host's local Parquet directory: force inline Parquet on Modal.
    eff_env = (
        {**dict(os.environ if env is None else env), WORKER_SHARED_STORAGE_ENV: "0"}
        if use_modal
        else env
    )
    env_token = bind_dispatch_env(eff_env)
    try:
        payload = build_payload()
        # Captured on the API, where the sim-set rows, experience-mix fits, and region taxonomy live.
        # The remote worker binds all three instead of reading its own empty database.
        payload["sim_loss_files"] = load_sim_loss_files()
        payload["experience_fits"] = serialize_all_experience_fits()
        payload["region_taxonomy"] = load_region_taxonomy().model_dump(mode="json")
        if use_http:
            envelope = invoke_http_worker("/internal/v1/calc", payload, env=env)
        else:
            envelope = _invoke_modal_calc(payload, env=env)
    except _ModalPackageMissing:
        _log.warning("modal is not installed; %s is running in this process", operation)
        return run_local()
    finally:
        reset_dispatch_env(env_token)
    return hydrate(envelope)


def _dump_deals(deals: list[ProgrammeDeal]) -> list[dict[str, Any]]:
    return [deal.model_dump(mode="json") for deal in deals]


def _dump_deal_map(deals: Mapping[str, ProgrammeDeal] | None) -> dict[str, Any] | None:
    if deals is None:
        return None
    return {key: deal.model_dump(mode="json") for key, deal in deals.items()}


def _load_deals(raw: list[dict[str, Any]]) -> list[ProgrammeDeal]:
    return [ProgrammeDeal.model_validate(item) for item in raw]


def _load_deal_map(raw: dict[str, Any] | None) -> dict[str, ProgrammeDeal] | None:
    if raw is None:
        return None
    return {key: ProgrammeDeal.model_validate(item) for key, item in raw.items()}


def _dump_links(links: dict[str, PricingLink] | None) -> dict[str, Any] | None:
    if links is None:
        return None
    return {key: asdict(link) for key, link in links.items()}


def _load_links(raw: dict[str, Any] | None) -> dict[str, PricingLink] | None:
    if raw is None:
        return None
    return {key: PricingLink(**item) for key, item in raw.items()}


def _dump_views(views: list[ViewOfRisk] | None) -> list[str] | None:
    if views is None:
        return None
    return [view.value for view in views]


def _load_views(raw: list[str] | None) -> list[ViewOfRisk] | None:
    if raw is None:
        return None
    return [ViewOfRisk(item) for item in raw]


def _encode_array(values: np.ndarray) -> dict[str, Any]:
    buf = io.BytesIO()
    np.savez_compressed(buf, v=np.ascontiguousarray(values))
    return {"dtype": str(values.dtype), "npz": buf.getvalue()}


def _decode_array(spec: dict[str, Any]) -> np.ndarray:
    with np.load(io.BytesIO(spec["npz"])) as packed:
        values = packed["v"]
        return np.ascontiguousarray(values, dtype=np.dtype(spec["dtype"]))


def _encode_view_map(
    maps: dict[str, dict[str, np.ndarray]],
    *,
    only_nodes: set[str] | None,
) -> dict[str, dict[str, Any]]:
    encoded: dict[str, dict[str, Any]] = {}
    for view, nodes in maps.items():
        kept: dict[str, Any] = {}
        for node_id, values in nodes.items():
            if only_nodes is not None and node_id not in only_nodes:
                continue
            if isinstance(values, np.ndarray):
                kept[node_id] = _encode_array(values)
        if kept:
            encoded[view] = kept
    return encoded


def _decode_view_map(raw: dict[str, Any] | None) -> dict[str, dict[str, np.ndarray]]:
    if not raw:
        return {}
    return {
        view: {node_id: _decode_array(spec) for node_id, spec in nodes.items()}
        for view, nodes in raw.items()
    }


def _empty_vectors() -> dict[str, dict[str, np.ndarray]]:
    return {"annual": {}, "rip": {}, "events": {}}


def _present_vectors(
    vecs: dict[str, Any],
    *,
    return_vectors: bool,
    event_node_ids: list[str] | None,
) -> dict[str, Any]:
    """Keep the arrays the caller asked for. The evaluation itself is unchanged."""
    if not return_vectors:
        return _empty_vectors()
    if not event_node_ids:
        return vecs
    only = set(event_node_ids)
    events = {
        view: with_event_table(
            {node_id: values for node_id, values in nodes.items() if node_id in only},
            getattr(nodes, "table", None),
        )
        for view, nodes in vecs.get("events", {}).items()
    }
    return {"annual": {}, "rip": {}, "events": events}


def _encode_vectors(vecs: dict[str, Any]) -> dict[str, Any]:
    encoded: dict[str, Any] = {
        "annual": _encode_view_map(vecs.get("annual", {}), only_nodes=None),
        "rip": _encode_view_map(vecs.get("rip", {}), only_nodes=None),
        "events": _encode_view_map(vecs.get("events", {}), only_nodes=None),
    }
    table = next((t for t in (getattr(m, "table", None) for m in vecs.get("events", {}).values()) if t is not None), None)
    if table is not None:
        # The event losses sit on the book snapshot's rows, so the rows travel with them.
        encoded["event_table"] = encode_yelt(table, is_industry=False)
    if "occurrence" in vecs:
        encoded["occurrence"] = _encode_view_map(vecs["occurrence"], only_nodes=None)
    return encoded


def _decode_vectors(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not raw:
        return _empty_vectors()
    vecs: dict[str, Any] = {
        "annual": _decode_view_map(raw.get("annual")),
        "rip": _decode_view_map(raw.get("rip")),
        "events": _decode_view_map(raw.get("events")),
    }
    if raw.get("event_table"):
        table = decode_yelt(raw["event_table"])
        vecs["events"] = {view: with_event_table(nodes, table) for view, nodes in vecs["events"].items()}
    if raw.get("occurrence"):
        vecs["occurrence"] = _decode_view_map(raw.get("occurrence"))
    return vecs


def _reads_snapshot(deals: list[Any] | None) -> bool:
    return deals is None or any(
        node.node_type == NodeType.PORTFOLIO_ROLLUP for deal in deals for node in deal.graph.nodes
    )


def _unl_fields(
    loader: UnlLoader | None,
    yelt: YeltTable,
    unl_yelt: YeltTable | None,
    exclude_programme_id: str | None,
    scope_deals: list[Any] | None = None,
    resolver: PortfolioUnlResolver | None = None,
) -> dict[str, Any]:
    if loader is None:
        return {}
    deals, catalog = loader()
    known = {deal.programme_id for deal in deals}
    extra = {key: deal for key, deal in catalog.items() if key not in known}
    snapshot = unl_yelt if unl_yelt is not None else yelt
    fields: dict[str, Any] = {
        "unl_deals": _dump_deals(deals),
        "unl_extra": _dump_deal_map(extra) or {},
        "unl_yelt": encode_yelt(snapshot, is_industry=False),
        "exclude_programme_id": exclude_programme_id,
    }
    plan_ids = referenced_plan_ids(scope_deals)
    # The worker rebuilds the snapshot, so it needs the book view of every programme that is
    # on its own table. Without it those programmes would count as no loss.
    load_tables = getattr(resolver, "load_yelt_by_sim_id", None)
    if load_tables is not None and (plan_ids or _reads_snapshot(scope_deals)):
        fields["unl_yelt_by_sim_id"] = {
            key: encode_yelt(table, is_industry=False) for key, table in (load_tables(deals) or {}).items()
        }
    if plan_ids:
        from app.services.portfolio_snapshot import serialize_planned_books

        fields["planned_books"] = serialize_planned_books(plan_ids, base_sim_id=snapshot.sim_set_id)
        if load_tables is not None:
            planned = [ProgrammeDeal.model_validate(raw) for book in fields["planned_books"].values() for raw in book]
            for key, table in (load_tables(planned) or {}).items():
                fields["unl_yelt_by_sim_id"].setdefault(key, encode_yelt(table, is_industry=False))
    return fields


def _resolver_from_payload(
    payload: dict[str, Any],
    fallback_yelt: YeltTable,
) -> PortfolioUnlResolver | None:
    if "unl_deals" not in payload:
        return None
    deals = _load_deals(payload["unl_deals"])
    extras = [ProgrammeDeal.model_validate(raw) for raw in (payload.get("unl_extra") or {}).values()]
    yelt = decode_yelt(payload["unl_yelt"]) if payload.get("unl_yelt") is not None else fallback_yelt
    industry = _load_yelt(payload.get("industry_yelt"))
    planned_raw = payload.get("planned_books") or {}
    tables = {key: decode_yelt(raw) for key, raw in (payload.get("unl_yelt_by_sim_id") or {}).items()}

    def _plan_loader(plan_id: str):
        blob = planned_raw.get(plan_id)
        if not blob:
            return [], "missing"
        return [ProgrammeDeal.model_validate(item) for item in blob], "ok"

    return make_snapshot_resolver(
        load_current=lambda: deals,
        load_yelt=lambda: yelt,
        load_industry_yelt=lambda: industry,
        plan_loader=_plan_loader,
        extra_deals=lambda: extras,
        load_yelt_by_sim_id=(lambda _deals: tables) if tables else None,
    )


def _capture(run: Callable[[LineageRegistry], Any]) -> tuple[Any, list[dict[str, Any]]]:
    """Run against a non-persistent registry and return every manifest it recorded."""
    lineage = LineageRegistry(persist=False)
    result = run(lineage)
    manifests = [manifest.model_dump(mode="json") for manifest in lineage._mem_manifests.values()]
    return result, manifests


def _restore_manifests(lineage: LineageRegistry | None, envelope: Mapping[str, Any]) -> None:
    if lineage is None:
        return
    for raw in envelope.get("manifests") or []:
        lineage.save_manifest(RunManifest.model_validate(raw))


def _yelt_field(yelt: YeltTable | None, *, is_industry: bool) -> dict[str, Any] | None:
    if yelt is None:
        return None
    return encode_yelt(yelt, is_industry=is_industry)


def _load_yelt(raw: dict[str, Any] | None) -> YeltTable | None:
    if raw is None:
        return None
    return decode_yelt(raw)


def bound_gross_loss_vector(
    *,
    bound: list[ProgrammeDeal],
    yelt: YeltTable,
    view: ViewOfRisk,
    all_deals: dict[str, ProgrammeDeal],
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    industry_yelt: YeltTable | None = None,
) -> np.ndarray:
    """Sum bound assumed-layer losses by trial. Each deal runs on the book view of its own table."""
    from app.engine.slice_runner import _resolve_prog_yelt

    ann_by_prog: dict[str, dict[str, np.ndarray]] = {}
    rip_by_prog: dict[str, dict[str, np.ndarray]] = {}
    for prog in bound:
        prog_yelt = _resolve_prog_yelt(prog, yelt, yelt_by_sim_id, industry_yelt)
        if int(prog_yelt.num_trials) != int(yelt.num_trials):
            raise ValueError(
                f"{prog.programme_name} runs on a loss table of {int(prog_yelt.num_trials):,} years and the book "
                f"has {int(yelt.num_trials):,}. Their losses cannot be added year by year."
            )
        try:
            _, vecs = evaluate_programme_dag(
                prog,
                prog_yelt,
                LineageRegistry(persist=False),
                views=[view],
                industry_yelt=industry_yelt,
                compute_metrics=False,
                need_events=False,
            )
        except (RegionFilterError, CurrencyError) as exc:
            raise book_filter_error(
                ((p, _resolve_prog_yelt(p, yelt, yelt_by_sim_id, industry_yelt)) for p in bound), exc
            ) from exc
        ann_by_prog[prog.programme_id] = vecs["annual"][view.value]
        rip_by_prog[prog.programme_id] = vecs["rip"][view.value]
    total = np.zeros(yelt.num_trials, dtype=np.float64)
    # A book in one currency stays in it. A mixed book is summed in the reporting currency
    # at the plan rate, so no programme is added one-for-one in the wrong currency.
    from app.services.currency import book_currency, book_fx_rates, convert_rollup_entries, shown_currency

    target = book_currency((p.currency for p in bound), fallback=shown_currency(yelt.currency))
    book_fx_rates(bound, target)
    entries = extract_rollup_layers(
        bound,
        ann_by_prog,
        rip_by_prog,
        all_programmes=link_catalog_for_programmes(bound, all_deals),
        kernel_maps=True,
    )
    ccy_by_pid = {pid: p.currency for pid, p in (all_deals or {}).items()}
    ccy_by_pid.update({p.programme_id: p.currency for p in bound})
    convert_rollup_entries(entries, ccy_by_pid, target)
    for entry in entries:
        total += entry.loss_vec
    return total


def execute_calc_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Run one serialized calculation. This is the Modal / HTTP worker body."""
    catalog = payload.get("sim_loss_files")
    token = bind_sim_loss_files(catalog) if isinstance(catalog, dict) else None
    raw_fits = payload.get("experience_fits")
    fit_token = bind_experience_fits(deserialize_experience_fits(raw_fits)) if isinstance(raw_fits, dict) else None
    raw_tax = payload.get("region_taxonomy")
    tax_token = bind_region_taxonomy(raw_tax) if isinstance(raw_tax, dict) else None
    try:
        # A save clears the result cache of the API process only. Here a stored result could
        # have been built with another region map, loss-file list or fit than this job carries.
        with no_result_reuse():
            return _run_calc_payload(payload)
    finally:
        if tax_token is not None:
            reset_region_taxonomy_binding(tax_token)
        if fit_token is not None:
            reset_experience_fits(fit_token)
        if token is not None:
            reset_sim_loss_files(token)


def _run_calc_payload(payload: dict[str, Any]) -> dict[str, Any]:
    operation = payload["operation"]

    if operation == "programme_dag":
        from app.services.fund_assumptions import (
            bind_technical_pricing_context,
            reset_technical_pricing_context,
            technical_context_from_payload,
        )

        technical_token = bind_technical_pricing_context(technical_context_from_payload(payload))
        yelt = decode_yelt(payload["yelt"])
        industry = _load_yelt(payload.get("industry_yelt"))
        programme = ProgrammeDeal.model_validate(payload["programme"])

        def _run(lineage: LineageRegistry):
            return evaluate_programme_dag(
                programme,
                yelt,
                lineage,
                views=_load_views(payload.get("views")),
                industry_yelt=industry,
                pricing_links=_load_links(payload.get("pricing_links")),
                portfolio_unl_resolver=_resolver_from_payload(payload, yelt),
                compute_metrics=bool(payload.get("compute_metrics", True)),
                need_events=bool(payload.get("need_events", True)),
                need_rollup_events=bool(payload.get("need_rollup_events", False)),
                need_occurrence=bool(payload.get("need_occurrence", False)),
            )

        try:
            (resp, vecs), manifests = _capture(_run)
        finally:
            reset_technical_pricing_context(technical_token)
        presented = _present_vectors(
            vecs,
            return_vectors=bool(payload.get("return_vectors", False)),
            event_node_ids=payload.get("event_node_ids"),
        )
        vectors = _encode_vectors(presented) if payload.get("return_vectors") else None
        return {
            "operation": operation,
            "result": resp.model_dump(mode="json"),
            "vectors": vectors,
            "manifests": manifests,
        }

    if operation == "portfolio_rollup":
        yelt = decode_yelt(payload["yelt"])
        raw_map = payload.get("yelt_by_sim_id") or {}
        yelt_by_sim_id = {k: decode_yelt(v) for k, v in raw_map.items()} if raw_map else None

        def _run(lineage: LineageRegistry):
            return evaluate_portfolio_rollup(
                portfolio_id=payload["portfolio_id"],
                portfolio_name=payload["portfolio_name"],
                programmes=_load_deals(payload["programmes"]),
                yelt=yelt,
                view=ViewOfRisk(payload["view"]),
                total_capital=float(payload["total_capital"]),
                lineage=lineage,
                all_programmes=_load_deal_map(payload.get("all_programmes")),
                industry_yelt=_load_yelt(payload.get("industry_yelt")),
                portfolio_unl_resolver=_resolver_from_payload(payload, yelt),
                include_hedges=bool(payload.get("include_hedges", True)),
                yelt_by_sim_id=yelt_by_sim_id,
                target_currency=payload.get("target_currency"),
                collateral_yield_pct=float(payload.get("collateral_yield_pct", 0.0) or 0.0),
                management_fee_pct=float(payload.get("management_fee_pct", 0.0) or 0.0),
                performance_fee_pct=float(payload.get("performance_fee_pct", 0.0) or 0.0),
                performance_hurdle_pct=float(payload.get("performance_hurdle_pct", 0.0) or 0.0),
            )

        result, manifests = _capture(_run)
        return {"operation": operation, "result": result.model_dump(mode="json"), "manifests": manifests}

    if operation == "portfolio_hedge_comparison":
        yelt = decode_yelt(payload["yelt"])
        programmes = _load_deals(payload["programmes"])
        all_programmes = _load_deal_map(payload.get("all_programmes"))
        industry = _load_yelt(payload.get("industry_yelt"))
        resolver = _resolver_from_payload(payload, yelt)

        raw_map = payload.get("yelt_by_sim_id") or {}
        yelt_by_sim_id = {k: decode_yelt(v) for k, v in raw_map.items()} if raw_map else None

        def _run(lineage: LineageRegistry):
            return evaluate_portfolio_hedge_comparison(
                portfolio_id=payload["portfolio_id"],
                portfolio_name=payload["portfolio_name"],
                programmes=programmes,
                yelt=yelt,
                view=ViewOfRisk(payload["view"]),
                total_capital=float(payload["total_capital"]),
                lineage=lineage,
                all_programmes=all_programmes,
                industry_yelt=industry,
                portfolio_unl_resolver=resolver,
                yelt_by_sim_id=yelt_by_sim_id,
                collateral_yield_pct=float(payload.get("collateral_yield_pct", 0.0) or 0.0),
                management_fee_pct=float(payload.get("management_fee_pct", 0.0) or 0.0),
                performance_fee_pct=float(payload.get("performance_fee_pct", 0.0) or 0.0),
                performance_hurdle_pct=float(payload.get("performance_hurdle_pct", 0.0) or 0.0),
            )

        result, manifests = _capture(_run)
        return {"operation": operation, "result": result.model_dump(mode="json"), "manifests": manifests}

    if operation == "portfolio_comparison":
        yelt = decode_yelt(payload["yelt"])
        resolver = _resolver_from_payload(payload, yelt)
        shared = dict(
            yelt=yelt,
            all_programmes=_load_deal_map(payload.get("all_programmes")),
            industry_yelt=_load_yelt(payload.get("industry_yelt")),
            portfolio_unl_resolver=resolver,
        )

        raw_map = payload.get("yelt_by_sim_id") or {}
        yelt_by_sim_id = {k: decode_yelt(v) for k, v in raw_map.items()} if raw_map else None

        def _run(lineage: LineageRegistry):
            return evaluate_portfolio_comparison(
                label_a=payload["label_a"],
                programmes_a=_load_deals(payload["programmes_a"]),
                view_a=ViewOfRisk(payload["view_a"]),
                total_capital_a=float(payload["total_capital_a"]),
                include_hedges_a=bool(payload["include_hedges_a"]),
                label_b=payload["label_b"],
                programmes_b=_load_deals(payload["programmes_b"]),
                view_b=ViewOfRisk(payload["view_b"]),
                total_capital_b=float(payload["total_capital_b"]),
                include_hedges_b=bool(payload["include_hedges_b"]),
                target_currency=payload.get("target_currency"),
                lineage=lineage,
                yelt_by_sim_id=yelt_by_sim_id,
                collateral_yield_pct=float(payload.get("collateral_yield_pct", 0.0) or 0.0),
                management_fee_pct=float(payload.get("management_fee_pct", 0.0) or 0.0),
                performance_fee_pct=float(payload.get("performance_fee_pct", 0.0) or 0.0),
                performance_hurdle_pct=float(payload.get("performance_hurdle_pct", 0.0) or 0.0),
                **shared,
            )

        result, manifests = _capture(_run)
        return {"operation": operation, "result": result.model_dump(mode="json"), "manifests": manifests}

    if operation == "allocation":
        yelt = decode_yelt(payload["yelt"])
        raw_yelts = payload.get("yelt_by_sim_id") or {}
        yelt_by_sim_id = {k: decode_yelt(v) for k, v in raw_yelts.items()} if raw_yelts else None

        def _run(lineage: LineageRegistry):
            return compute_gross_net_retro_allocation(
                req=RetroAllocationRequest.model_validate(payload["req"]),
                programmes=_load_deals(payload["programmes"]),
                yelt=yelt,
                ind_yelt=decode_yelt(payload["ind_yelt"]),
                lineage=lineage,
                all_programmes=_load_deal_map(payload.get("all_programmes")),
                yelt_by_sim_id=yelt_by_sim_id,
            )

        result, manifests = _capture(_run)
        return {"operation": operation, "result": result.model_dump(mode="json"), "manifests": manifests}

    if operation == "model_compare":
        result = compare_model_versions(
            ProgrammeDeal.model_validate(payload["programme"]),
            decode_yelt(payload["old_yelt"]),
            decode_yelt(payload["new_yelt"]),
            view=ViewOfRisk(payload["view"]),
        )
        return {"operation": operation, "result": result, "manifests": []}

    if operation == "deal_analytics":
        yelt = decode_yelt(payload["yelt"])
        raw_map = payload.get("yelt_by_sim_id") or {}
        yelt_by_sim_id = {k: decode_yelt(v) for k, v in raw_map.items()} if raw_map else None
        raw_book = payload.get("book_yelt_by_sim_id") or {}
        book_yelt_by_sim_id = {k: decode_yelt(v) for k, v in raw_book.items()} if raw_book else None
        result = build_deal_analytics(
            subject=ProgrammeDeal.model_validate(payload["subject"]),
            book=_load_deals(payload["book"]),
            yelt=yelt,
            industry_yelt=_load_yelt(payload.get("industry_yelt")),
            all_programmes=_load_deal_map(payload.get("all_programmes")) or {},
            portfolio_unl_resolver=_resolver_from_payload(payload, yelt),
            yelt_by_sim_id=yelt_by_sim_id,
            book_yelt_by_sim_id=book_yelt_by_sim_id,
        )
        return {"operation": operation, "result": result.model_dump(mode="json"), "manifests": []}

    if operation == "tail_basis":
        yelt = decode_yelt(payload["yelt"])
        raw_map = payload.get("yelt_by_sim_id") or {}
        yelt_by_sim_id = {k: decode_yelt(v) for k, v in raw_map.items()} if raw_map else None
        shares = {
            (item["programme_id"], item["layer_id"]): float(item["share"])
            for item in payload["shares"]
        }
        result = tail_basis_view(
            programmes=_load_deal_map(payload["programmes"]) or {},
            yelt=yelt,
            industry_yelt=_load_yelt(payload.get("industry_yelt")),
            portfolio_unl_resolver=_resolver_from_payload(payload, yelt),
            shares=shares,
            include_in_force_hedges=bool(payload["include_in_force_hedges"]),
            view=ViewOfRisk(payload["view"]),
            yelt_by_sim_id=yelt_by_sim_id,
        )
        return {"operation": operation, "result": result.model_dump(mode="json"), "manifests": []}

    if operation == "bound_gross_loss":
        yelt = decode_yelt(payload["yelt"])
        total = bound_gross_loss_vector(
            bound=_load_deals(payload["bound"]),
            yelt=yelt,
            view=ViewOfRisk(payload["view"]),
            all_deals=_load_deal_map(payload["all_deals"]) or {},
            yelt_by_sim_id={k: decode_yelt(v) for k, v in (payload.get("yelt_by_sim_id") or {}).items()} or None,
            industry_yelt=_load_yelt(payload.get("industry_yelt")),
        )
        return {"operation": operation, "result": _encode_array(total), "manifests": []}

    raise WorkerPayloadError(f"Unknown calc operation: {operation!r}")


def dispatch_programme_dag(
    programme: ProgrammeDeal,
    yelt: YeltTable,
    lineage: LineageRegistry,
    views: list[ViewOfRisk] | None = None,
    industry_yelt: YeltTable | None = None,
    pricing_links: dict[str, PricingLink] | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    *,
    compute_metrics: bool = True,
    need_events: bool = True,
    need_rollup_events: bool = False,
    need_occurrence: bool = False,
    unl_snapshot_loader: UnlLoader | None = None,
    unl_yelt: YeltTable | None = None,
    exclude_programme_id: str | None = None,
    return_vectors: bool = False,
    event_node_ids: list[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[DagEvalResponse, dict[str, Any]]:
    """Evaluate one programme DAG on Modal when configured, otherwise in this process."""
    from app.services.fund_assumptions import (
        bind_technical_pricing_context,
        reset_technical_pricing_context,
        technical_pricing_context,
    )

    technical = technical_pricing_context()
    technical_token = bind_technical_pricing_context(technical)

    def run_local() -> tuple[DagEvalResponse, dict[str, Any]]:
        resp, vecs = evaluate_programme_dag(
            programme,
            yelt,
            lineage,
            views=views,
            industry_yelt=industry_yelt,
            pricing_links=pricing_links,
            portfolio_unl_resolver=portfolio_unl_resolver,
            compute_metrics=compute_metrics,
            need_events=need_events,
            need_rollup_events=need_rollup_events,
            need_occurrence=need_occurrence,
        )
        return resp, _present_vectors(vecs, return_vectors=return_vectors, event_node_ids=event_node_ids)

    def build_payload() -> dict[str, Any]:
        return {
            "operation": "programme_dag",
            "programme": programme.model_dump(mode="json"),
            "yelt": encode_yelt(yelt, is_industry=False),
            "industry_yelt": _yelt_field(industry_yelt, is_industry=True),
            "views": _dump_views(views),
            "pricing_links": _dump_links(pricing_links),
            "compute_metrics": compute_metrics,
            "need_events": need_events,
            "need_rollup_events": need_rollup_events,
            "need_occurrence": need_occurrence,
            "return_vectors": return_vectors,
            "event_node_ids": event_node_ids,
            "technicalPricingAssumptions": technical.record(),
            **_unl_fields(unl_snapshot_loader, yelt, unl_yelt, exclude_programme_id, [programme], portfolio_unl_resolver),
        }

    def hydrate(envelope: dict[str, Any]) -> tuple[DagEvalResponse, dict[str, Any]]:
        _restore_manifests(lineage, envelope)
        resp = DagEvalResponse.model_validate(envelope["result"])
        vecs = _decode_vectors(envelope.get("vectors"))
        return resp, vecs

    try:
        return _dispatch(
            "programme_dag",
            env=env,
            run_local=run_local,
            build_payload=build_payload,
            hydrate=hydrate,
        )
    finally:
        reset_technical_pricing_context(technical_token)


def dispatch_portfolio_rollup(
    *,
    portfolio_id: str,
    portfolio_name: str,
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    view: ViewOfRisk,
    total_capital: float,
    lineage: LineageRegistry,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    industry_yelt: YeltTable | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    include_hedges: bool = True,
    unl_snapshot_loader: UnlLoader | None = None,
    unl_yelt: YeltTable | None = None,
    exclude_programme_id: str | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    env: Mapping[str, str] | None = None,
    collateral_yield_pct: float | None = None,
    management_fee_pct: float | None = None,
    performance_fee_pct: float | None = None,
    performance_hurdle_pct: float | None = None,
    target_currency: str | None = None,
) -> PortfolioRollupResponse:
    rates = _page_fund_rates(collateral_yield_pct, management_fee_pct, performance_fee_pct, performance_hurdle_pct)

    def run_local() -> PortfolioRollupResponse:
        return evaluate_portfolio_rollup(
            portfolio_id=portfolio_id,
            portfolio_name=portfolio_name,
            programmes=programmes,
            yelt=yelt,
            view=view,
            total_capital=total_capital,
            lineage=lineage,
            all_programmes=all_programmes,
            industry_yelt=industry_yelt,
            portfolio_unl_resolver=portfolio_unl_resolver,
            include_hedges=include_hedges,
            yelt_by_sim_id=yelt_by_sim_id,
            target_currency=target_currency,
            **rates,
        )

    def build_payload() -> dict[str, Any]:
        return {
            "operation": "portfolio_rollup",
            "portfolio_id": portfolio_id,
            "portfolio_name": portfolio_name,
            "programmes": _dump_deals(programmes),
            "yelt": encode_yelt(yelt, is_industry=False),
            "yelt_by_sim_id": {k: encode_yelt(v, is_industry=False) for k, v in (yelt_by_sim_id or {}).items()},
            "view": view.value,
            "total_capital": total_capital,
            "all_programmes": _dump_deal_map(all_programmes),
            "industry_yelt": _yelt_field(industry_yelt, is_industry=True),
            "include_hedges": include_hedges,
            "target_currency": target_currency,
            **rates,
            **_unl_fields(unl_snapshot_loader, yelt, unl_yelt, exclude_programme_id, programmes, portfolio_unl_resolver),
        }

    def hydrate(envelope: dict[str, Any]) -> PortfolioRollupResponse:
        _restore_manifests(lineage, envelope)
        return PortfolioRollupResponse.model_validate(envelope["result"])

    return _dispatch("portfolio_rollup", env=env, run_local=run_local, build_payload=build_payload, hydrate=hydrate)


def dispatch_portfolio_hedge_comparison(
    *,
    portfolio_id: str,
    portfolio_name: str,
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    view: ViewOfRisk,
    total_capital: float,
    lineage: LineageRegistry,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    industry_yelt: YeltTable | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    unl_snapshot_loader: UnlLoader | None = None,
    unl_yelt: YeltTable | None = None,
    exclude_programme_id: str | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    env: Mapping[str, str] | None = None,
    collateral_yield_pct: float | None = None,
    management_fee_pct: float | None = None,
    performance_fee_pct: float | None = None,
    performance_hurdle_pct: float | None = None,
) -> PortfolioHedgeComparisonResponse:
    rates = _page_fund_rates(collateral_yield_pct, management_fee_pct, performance_fee_pct, performance_hurdle_pct)

    def run_local() -> PortfolioHedgeComparisonResponse:
        return evaluate_portfolio_hedge_comparison(
            portfolio_id=portfolio_id,
            portfolio_name=portfolio_name,
            programmes=programmes,
            yelt=yelt,
            view=view,
            total_capital=total_capital,
            lineage=lineage,
            all_programmes=all_programmes,
            industry_yelt=industry_yelt,
            portfolio_unl_resolver=portfolio_unl_resolver,
            yelt_by_sim_id=yelt_by_sim_id,
            **rates,
        )

    def build_payload() -> dict[str, Any]:
        return {
            "operation": "portfolio_hedge_comparison",
            "portfolio_id": portfolio_id,
            "portfolio_name": portfolio_name,
            "programmes": _dump_deals(programmes),
            "yelt": encode_yelt(yelt, is_industry=False),
            "yelt_by_sim_id": {k: encode_yelt(v, is_industry=False) for k, v in (yelt_by_sim_id or {}).items()},
            "view": view.value,
            "total_capital": total_capital,
            "all_programmes": _dump_deal_map(all_programmes),
            "industry_yelt": _yelt_field(industry_yelt, is_industry=True),
            **rates,
            **_unl_fields(unl_snapshot_loader, yelt, unl_yelt, exclude_programme_id, programmes, portfolio_unl_resolver),
        }

    def hydrate(envelope: dict[str, Any]) -> PortfolioHedgeComparisonResponse:
        _restore_manifests(lineage, envelope)
        return PortfolioHedgeComparisonResponse.model_validate(envelope["result"])

    return _dispatch(
        "portfolio_hedge_comparison",
        env=env,
        run_local=run_local,
        build_payload=build_payload,
        hydrate=hydrate,
    )


def dispatch_portfolio_comparison(
    *,
    label_a: str,
    programmes_a: list[ProgrammeDeal],
    view_a: ViewOfRisk,
    total_capital_a: float,
    include_hedges_a: bool,
    label_b: str,
    programmes_b: list[ProgrammeDeal],
    view_b: ViewOfRisk,
    total_capital_b: float,
    include_hedges_b: bool,
    yelt: YeltTable,
    lineage: LineageRegistry,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    industry_yelt: YeltTable | None = None,
    portfolio_unl_resolver: PortfolioUnlResolver | None = None,
    unl_snapshot_loader: UnlLoader | None = None,
    unl_yelt: YeltTable | None = None,
    exclude_programme_id: str | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    env: Mapping[str, str] | None = None,
    collateral_yield_pct: float | None = None,
    management_fee_pct: float | None = None,
    performance_fee_pct: float | None = None,
    performance_hurdle_pct: float | None = None,
    target_currency: str | None = None,
) -> PortfolioCompareResponse:
    rates = _page_fund_rates(collateral_yield_pct, management_fee_pct, performance_fee_pct, performance_hurdle_pct)

    def run_local() -> PortfolioCompareResponse:
        return evaluate_portfolio_comparison(
            label_a=label_a,
            programmes_a=programmes_a,
            view_a=view_a,
            total_capital_a=total_capital_a,
            include_hedges_a=include_hedges_a,
            label_b=label_b,
            programmes_b=programmes_b,
            view_b=view_b,
            total_capital_b=total_capital_b,
            include_hedges_b=include_hedges_b,
            yelt=yelt,
            lineage=lineage,
            all_programmes=all_programmes,
            industry_yelt=industry_yelt,
            portfolio_unl_resolver=portfolio_unl_resolver,
            yelt_by_sim_id=yelt_by_sim_id,
            target_currency=target_currency,
            **rates,
        )

    def build_payload() -> dict[str, Any]:
        return {
            "operation": "portfolio_comparison",
            "label_a": label_a,
            "programmes_a": _dump_deals(programmes_a),
            "view_a": view_a.value,
            "total_capital_a": total_capital_a,
            "include_hedges_a": include_hedges_a,
            "label_b": label_b,
            "programmes_b": _dump_deals(programmes_b),
            "view_b": view_b.value,
            "total_capital_b": total_capital_b,
            "include_hedges_b": include_hedges_b,
            "target_currency": target_currency,
            "yelt": encode_yelt(yelt, is_industry=False),
            "yelt_by_sim_id": {k: encode_yelt(v, is_industry=False) for k, v in (yelt_by_sim_id or {}).items()},
            "all_programmes": _dump_deal_map(all_programmes),
            "industry_yelt": _yelt_field(industry_yelt, is_industry=True),
            **rates,
            **_unl_fields(
                unl_snapshot_loader,
                yelt,
                unl_yelt,
                exclude_programme_id,
                list(programmes_a) + list(programmes_b),
                portfolio_unl_resolver,
            ),
        }

    def hydrate(envelope: dict[str, Any]) -> PortfolioCompareResponse:
        _restore_manifests(lineage, envelope)
        return PortfolioCompareResponse.model_validate(envelope["result"])

    return _dispatch(
        "portfolio_comparison",
        env=env,
        run_local=run_local,
        build_payload=build_payload,
        hydrate=hydrate,
    )


def dispatch_gross_net_allocation(
    *,
    req: RetroAllocationRequest,
    programmes: list[ProgrammeDeal],
    yelt: YeltTable,
    ind_yelt: YeltTable,
    lineage: LineageRegistry,
    all_programmes: dict[str, ProgrammeDeal] | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    env: Mapping[str, str] | None = None,
) -> RetroAllocationResponse:
    def run_local() -> RetroAllocationResponse:
        return compute_gross_net_retro_allocation(
            req=req,
            programmes=programmes,
            yelt=yelt,
            ind_yelt=ind_yelt,
            lineage=lineage,
            all_programmes=all_programmes,
            yelt_by_sim_id=yelt_by_sim_id,
        )

    def build_payload() -> dict[str, Any]:
        return {
            "operation": "allocation",
            "req": req.model_dump(mode="json"),
            "programmes": _dump_deals(programmes),
            "yelt": encode_yelt(yelt, is_industry=False),
            "ind_yelt": encode_yelt(ind_yelt, is_industry=True),
            "all_programmes": _dump_deal_map(all_programmes),
            "yelt_by_sim_id": {k: encode_yelt(v, is_industry=False) for k, v in (yelt_by_sim_id or {}).items()},
        }

    def hydrate(envelope: dict[str, Any]) -> RetroAllocationResponse:
        _restore_manifests(lineage, envelope)
        return RetroAllocationResponse.model_validate(envelope["result"])

    return _dispatch("allocation", env=env, run_local=run_local, build_payload=build_payload, hydrate=hydrate)


def dispatch_model_change(
    programme: ProgrammeDeal,
    old_yelt: YeltTable,
    new_yelt: YeltTable,
    view: ViewOfRisk = ViewOfRisk.ADJUSTED,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    def run_local() -> dict[str, Any]:
        return compare_model_versions(programme, old_yelt, new_yelt, view=view)

    def build_payload() -> dict[str, Any]:
        return {
            "operation": "model_compare",
            "programme": programme.model_dump(mode="json"),
            "old_yelt": encode_yelt(old_yelt, is_industry=False),
            "new_yelt": encode_yelt(new_yelt, is_industry=False),
            "view": view.value,
        }

    def hydrate(envelope: dict[str, Any]) -> dict[str, Any]:
        return envelope["result"]

    return _dispatch("model_compare", env=env, run_local=run_local, build_payload=build_payload, hydrate=hydrate)


def dispatch_deal_analytics(
    *,
    subject: ProgrammeDeal,
    book: list[ProgrammeDeal],
    yelt: YeltTable,
    industry_yelt: YeltTable | None,
    all_programmes: dict[str, ProgrammeDeal],
    portfolio_unl_resolver: Callable | None,
    unl_snapshot_loader: UnlLoader | None = None,
    unl_yelt: YeltTable | None = None,
    exclude_programme_id: str | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    book_yelt_by_sim_id: dict[str, YeltTable] | None = None,
    env: Mapping[str, str] | None = None,
) -> DealAnalyticsResponse:
    def run_local() -> DealAnalyticsResponse:
        return build_deal_analytics(
            subject=subject,
            book=book,
            yelt=yelt,
            industry_yelt=industry_yelt,
            all_programmes=all_programmes,
            portfolio_unl_resolver=portfolio_unl_resolver,
            yelt_by_sim_id=yelt_by_sim_id,
            book_yelt_by_sim_id=book_yelt_by_sim_id,
        )

    def build_payload() -> dict[str, Any]:
        return {
            "operation": "deal_analytics",
            "subject": subject.model_dump(mode="json"),
            "book": _dump_deals(book),
            "yelt": encode_yelt(yelt, is_industry=False),
            "yelt_by_sim_id": {k: encode_yelt(v, is_industry=False) for k, v in (yelt_by_sim_id or {}).items()},
            "book_yelt_by_sim_id": {k: encode_yelt(v, is_industry=False) for k, v in (book_yelt_by_sim_id or {}).items()},
            "industry_yelt": _yelt_field(industry_yelt, is_industry=True),
            "all_programmes": _dump_deal_map(all_programmes),
            **_unl_fields(unl_snapshot_loader, yelt, unl_yelt, exclude_programme_id, [subject, *book], portfolio_unl_resolver),
        }

    def hydrate(envelope: dict[str, Any]) -> DealAnalyticsResponse:
        return DealAnalyticsResponse.model_validate(envelope["result"])

    from app.services.deal_analytics_cache import get_or_compute_deal_analytics

    return get_or_compute_deal_analytics(
        subject=subject,
        book=book,
        yelt=yelt,
        industry_yelt=industry_yelt,
        yelt_by_sim_id=yelt_by_sim_id,
        book_yelt_by_sim_id=book_yelt_by_sim_id,
        compute_fn=lambda: _dispatch(
            "deal_analytics",
            env=env,
            run_local=run_local,
            build_payload=build_payload,
            hydrate=hydrate,
        ),
    )


def dispatch_tail_basis(
    *,
    programmes: dict[str, ProgrammeDeal],
    yelt: YeltTable,
    industry_yelt: YeltTable | None,
    portfolio_unl_resolver: Callable | None,
    shares: dict[tuple[str, str], float],
    include_in_force_hedges: bool,
    view: ViewOfRisk,
    unl_snapshot_loader: UnlLoader | None = None,
    unl_yelt: YeltTable | None = None,
    exclude_programme_id: str | None = None,
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    env: Mapping[str, str] | None = None,
) -> TailBasisView:
    def run_local() -> TailBasisView:
        return tail_basis_view(
            programmes=programmes,
            yelt=yelt,
            industry_yelt=industry_yelt,
            portfolio_unl_resolver=portfolio_unl_resolver,
            shares=shares,
            include_in_force_hedges=include_in_force_hedges,
            view=view,
            yelt_by_sim_id=yelt_by_sim_id,
        )

    def build_payload() -> dict[str, Any]:
        return {
            "operation": "tail_basis",
            "programmes": _dump_deal_map(programmes),
            "yelt": encode_yelt(yelt, is_industry=False),
            "yelt_by_sim_id": {k: encode_yelt(v, is_industry=False) for k, v in (yelt_by_sim_id or {}).items()},
            "industry_yelt": _yelt_field(industry_yelt, is_industry=True),
            "shares": [
                {"programme_id": programme_id, "layer_id": layer_id, "share": share}
                for (programme_id, layer_id), share in shares.items()
            ],
            "include_in_force_hedges": include_in_force_hedges,
            "view": view.value,
            **_unl_fields(
                unl_snapshot_loader,
                yelt,
                unl_yelt,
                exclude_programme_id,
                list(programmes.values()),
                portfolio_unl_resolver,
            ),
        }

    def hydrate(envelope: dict[str, Any]) -> TailBasisView:
        return TailBasisView.model_validate(envelope["result"])

    return _dispatch("tail_basis", env=env, run_local=run_local, build_payload=build_payload, hydrate=hydrate)


def dispatch_bound_gross_loss(
    *,
    bound: list[ProgrammeDeal],
    yelt: YeltTable,
    view: ViewOfRisk,
    all_deals: dict[str, ProgrammeDeal],
    yelt_by_sim_id: dict[str, YeltTable] | None = None,
    industry_yelt: YeltTable | None = None,
    env: Mapping[str, str] | None = None,
) -> np.ndarray:
    def run_local() -> np.ndarray:
        return bound_gross_loss_vector(
            bound=bound,
            yelt=yelt,
            view=view,
            all_deals=all_deals,
            yelt_by_sim_id=yelt_by_sim_id,
            industry_yelt=industry_yelt,
        )

    def build_payload() -> dict[str, Any]:
        return {
            "operation": "bound_gross_loss",
            "bound": _dump_deals(bound),
            "yelt": encode_yelt(yelt, is_industry=False),
            "view": view.value,
            "all_deals": _dump_deal_map(all_deals),
            "yelt_by_sim_id": {k: encode_yelt(v, is_industry=False) for k, v in (yelt_by_sim_id or {}).items()},
            "industry_yelt": _yelt_field(industry_yelt, is_industry=True),
        }

    def hydrate(envelope: dict[str, Any]) -> np.ndarray:
        return _decode_array(envelope["result"])

    return _dispatch("bound_gross_loss", env=env, run_local=run_local, build_payload=build_payload, hydrate=hydrate)
