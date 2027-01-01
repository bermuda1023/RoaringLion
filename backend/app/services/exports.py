"""Phase 6/9: Excel-ready CSV and printable PDF Tear-Sheet exports with full Breadcrumb Manifest provenance."""

from __future__ import annotations

import html
import io

from contextvars import ContextVar
from typing import Any

from app.models.deal_analytics import DealAnalyticsResponse
from app.models.domain import DagEvalResponse, PortfolioRollupResponse, ProgrammeDeal
from app.services.spreadsheet_safety import SafeCsvWriter
from app.services.currency import money_prefix, normalise_currency

# Text printed in front of every amount on the sheet being built. It follows the
# programme's or the book's currency, so a GBP deal is not printed with a dollar sign.
_MONEY_PREFIX: ContextVar[str] = ContextVar("export_money_prefix", default="$")


def _cur() -> str:
    return _MONEY_PREFIX.get()


def _unit_label(currency: str | None) -> str:
    """Column unit for amounts in millions: `$M` for USD, else e.g. `GBP M`."""
    code = normalise_currency(currency) or "USD"
    return "$M" if code == "USD" else f"{code} M"


def _build_up_amount(rollup: PortfolioRollupResponse, key: str) -> float:
    """One line of the rollup's own profit build-up ($M, signed as it enters profit). 0 when absent."""
    build_up = getattr(rollup, "profit_build_up", None)
    if build_up is None:
        return 0.0
    for line in build_up.lines:
        if line.key == key:
            return float(line.amount_m)
    return 0.0


def _row_brokerage(row: Any) -> float | None:
    """Brokerage on one layer row ($M). None on a row saved before the figure was carried."""
    value = getattr(row, "brokerage", None)
    return None if value is None else float(value)


def _row_profit(row: Any) -> float | str:
    """Expected profit on one layer row ($M). Empty on a row saved without it."""
    value = getattr(row, "expected_profit", None)
    return "" if value is None else float(value)


def build_portfolio_csv(rollup: PortfolioRollupResponse) -> str:
    """Serialize a PortfolioRollupResponse to an Excel-compatible CSV with manifest provenance."""
    buf = io.StringIO()
    # Names typed by users must not run as formulas when the CSV is opened in Excel.
    w = SafeCsvWriter(buf)
    unit = _unit_label(rollup.currency)

    w.writerow(["RoaringLion Portfolio Rollup Export"])
    w.writerow(["Portfolio", rollup.portfolio_name])
    w.writerow(["View", rollup.view.value])
    w.writerow(["Currency", rollup.currency])
    # Say which rate table and which rates turned each programme into the book currency.
    hashes = getattr(rollup.manifest, "input_hashes", None) or {}
    fx_rows = sorted((k, v) for k, v in hashes.items() if k.startswith("fx_"))
    for key, value in fx_rows:
        w.writerow(["FX" if key == "fx_profile" else f"FX {key.split(':', 1)[-1]}", value])
    # Conversions inside one programme (its loss table, or a rate typed on an FX node).
    for key, value in sorted(hashes.items()):
        programme, sep, what = key.partition(":")
        if sep and programme != "fx_conversion" and what.startswith("fx_") and what != "fx_profile":
            w.writerow([f"FX {programme} {what}", value])
    for line in getattr(rollup, "warnings", None) or []:
        w.writerow(["Check", line])
    w.writerow(["Trials", rollup.num_trials])
    w.writerow(["Manifest ID", rollup.manifest.manifest_id])
    w.writerow(["Output Hash", rollup.manifest.output_hash])
    w.writerow(["Engine Version", rollup.manifest.engine_version])
    w.writerow([])

    w.writerow(["Metric", "Value"])
    w.writerow([f"Fund Capital ({unit})", rollup.total_capital])
    w.writerow([f"Deployed Capital ({unit})", rollup.deployed_collateral])
    w.writerow(["Capital Utilization (%)", rollup.capital_utilization_pct])
    w.writerow([f"Capital Headroom ({unit})", rollup.capital_headroom_m])
    w.writerow(["Include Hedges", rollup.include_hedges])
    w.writerow([f"Gross Premium ({unit})", rollup.gross_premium])
    w.writerow([f"Hedge Premium ({unit})", rollup.hedge_premium])
    w.writerow([f"Net Premium ({unit})", rollup.net_premium])
    # Net Premium here is gross premium less hedge premium, before brokerage.
    total_brokerage = getattr(rollup, "brokerage", None)
    if total_brokerage is not None:
        w.writerow([f"Brokerage ({unit})", total_brokerage])
    w.writerow([f"Expected RIP ({unit})", rollup.expected_rip])
    w.writerow([f"Expected Loss ({unit})", "unknown" if rollup.loss_data_incomplete and rollup.expected_loss == 0 else rollup.expected_loss])
    if rollup.loss_data_incomplete:
        w.writerow([
            "Expected Loss note",
            "A deal in this book has no loss file. Its expected loss is unknown, not zero.",
        ])
    w.writerow([f"Expected Hedge Recovery ({unit})", rollup.expected_hedge_recovery])
    # Fund yield and management fee are part of Expected Profit once fund rates are saved.
    # They are printed only when they are not zero, so the rows above still add up.
    collateral_yield = _build_up_amount(rollup, "collateralYield")
    management_fee = _build_up_amount(rollup, "managementFee")
    if collateral_yield:
        w.writerow([f"Gross Collateral Yield ({unit})", collateral_yield])
    if management_fee:
        w.writerow([f"Management Fee ({unit})", -management_fee])
    w.writerow([f"Expected Profit ({unit})", rollup.expected_profit])
    w.writerow([
        "Expected Profit build-up",
        "Net Premium"
        + (" - Brokerage" if total_brokerage is not None else "")
        + " + Expected RIP - Expected Loss"
        + (" + Gross Collateral Yield" if collateral_yield else "")
        + (" - Management Fee" if management_fee else "")
        + ". Expected Loss is already net of Expected Hedge Recovery.",
    ])
    w.writerow(["Mean ROC (%)", rollup.mean_roc_pct])
    w.writerow(["No-Event ROC (%)", rollup.no_event_roc_pct])
    w.writerow(["Break-Even Prob (%)", rollup.break_even_prob_pct])
    w.writerow(["Return on 1-in-250 TVaR (%)", rollup.return_on_tvar_pct])
    w.writerow([f"1-in-250 VaR ({unit})", rollup.portfolio_var_250])
    w.writerow([f"1-in-250 TVaR ({unit})", rollup.portfolio_tvar_250])
    w.writerow(["Euler Co-TVaR Conservation Diff", rollup.cotvar_sum_check_diff])
    w.writerow([])

    if rollup.ep_curve:
        w.writerow([f"Exceedance Probability Curve (OEP / AEP / TVaR, {unit})"])
        w.writerow(["Return Period (yr)", "Exceedance Prob (%)", f"OEP ({unit})", f"OEP TVaR ({unit})", f"AEP ({unit})", f"AEP TVaR ({unit})"])
        for pt in rollup.ep_curve:
            w.writerow([int(pt.return_period), round(pt.probability * 100.0, 2), pt.oep, pt.oep_tvar, pt.aep, pt.aep_tvar])
        w.writerow([])

    w.writerow(["Risk Appetite Guidelines"])
    w.writerow(["Percentile", "Threshold ROC (%)", "Actual ROC (%)", "Status"])
    for g in rollup.guidelines:
        w.writerow([g.label, g.threshold_roc_pct, g.actual_roc_pct, "PASS" if g.passed else "BREACH"])
    w.writerow([])

    w.writerow(["Euler Co-TVaR Layer Allocation"])
    w.writerow([
        "Programme ID",
        "Cedent",
        "Layer",
        "Direction",
        f"Limit ({unit})",
        f"Premium ({unit})",
        "Signed Line",
        f"EL ({unit})",
        f"Expected RIP ({unit})",
        f"Standalone TVaR 250 ({unit})",
        f"Euler Co-TVaR 250 ({unit})",
        "Div Credit (%)",
        "Marginal ROC (%)",
        # New columns go last so the columns before them keep their place.
        f"Brokerage ({unit})",
        f"Expected Profit ({unit})",
    ])
    for r in rollup.layer_allocations:
        w.writerow([
            r.programme_id,
            r.cedent_name,
            r.layer_name,
            "Hedge" if r.is_hedge else "Long",
            r.limit,
            r.premium,
            r.signed_line,
            "unknown" if r.no_loss_data or r.el is None else r.el,
            r.expected_rip,
            r.standalone_tvar_250,
            r.euler_cotvar_250,
            r.diversification_credit_pct,
            r.marginal_roc_pct,
            # Premium - Brokerage + Expected RIP - EL = Expected Profit on every row
            # (a hedge row carries negative premium, RIP and EL, and no brokerage).
            "" if _row_brokerage(r) is None else _row_brokerage(r),
            "unknown" if r.no_loss_data else _row_profit(r),
        ])
    w.writerow([])
    w.writerow(["Breadcrumb Trail"])
    w.writerow(["Entity Type", "Entity ID", "Label", "Version", "Content Hash"])
    for b in rollup.manifest.breadcrumb:
        w.writerow([b.entity_type, b.entity_id, b.label, b.version or "", b.content_hash or ""])

    return buf.getvalue()


def build_portfolio_tearsheet_html(rollup: PortfolioRollupResponse) -> str:
    """Render the portfolio tear-sheet. Amounts are printed in the book's currency."""
    token = _MONEY_PREFIX.set(html.escape(money_prefix(rollup.currency)))
    try:
        return _portfolio_tearsheet_html(rollup)
    finally:
        _MONEY_PREFIX.reset(token)


def _portfolio_tearsheet_html(rollup: PortfolioRollupResponse) -> str:
    """Render a self-contained, print-to-PDF institutional portfolio tear-sheet."""
    esc = html.escape
    warning_html = "".join(f"<p class='meta'><b>Check:</b> {esc(line)}</p>" for line in getattr(rollup, "warnings", None) or [])
    ep_rows = "".join(
        f"<tr><td>1-in-{int(pt.return_period)}</td><td class='num'>{pt.probability * 100.0:.2f}%</td>"
        f"<td class='num'>{_cur()}{pt.oep:.2f}m</td><td class='num'>{_cur()}{pt.oep_tvar:.2f}m</td>"
        f"<td class='num'><b>{_cur()}{pt.aep:.2f}m</b></td><td class='num'><b>{_cur()}{pt.aep_tvar:.2f}m</b></td></tr>"
        for pt in rollup.ep_curve
    )
    def _alloc_el(amount: float | None, missing: bool) -> str:
        if missing or amount is None:
            return "unknown"
        return f"{_cur()}{amount:.2f}m"

    def _alloc_brok(row: Any) -> str:
        amount = _row_brokerage(row)
        return "n/a" if amount is None else f"{_cur()}{amount:.2f}m"

    def _alloc_roc(pct: float | None, note: str | None) -> str:
        # A return past six digits is stored as None with note "n/m".
        if pct is None:
            return note or "n/m"
        return f"{pct:.1f}%"

    alloc_rows = "".join(
        f"<tr><td>{esc(r.cedent_name)}</td><td>{esc(r.layer_name)}</td>"
        f"<td>{'Hedge' if r.is_hedge else 'Long'}</td>"
        f"<td class='num'>{_cur()}{r.limit:.1f}m</td><td class='num'>{_cur()}{r.premium:.2f}m</td>"
        f"<td class='num'>{_alloc_brok(r)}</td>"
        f"<td class='num'>{_alloc_el(r.el, r.no_loss_data)}</td>"
        f"<td class='num'>{_alloc_el(getattr(r, 'expected_profit', None), r.no_loss_data)}</td>"
        f"<td class='num'>{_cur()}{r.standalone_tvar_250:.2f}m</td>"
        f"<td class='num'><b>{_cur()}{r.euler_cotvar_250:.2f}m</b></td>"
        f"<td class='num'>{r.diversification_credit_pct:.1f}%</td>"
        f"<td class='num'>{_alloc_roc(r.marginal_roc_pct, r.marginal_roc_note)}</td></tr>"
        for r in rollup.layer_allocations
    )
    crumbs = " &rsaquo; ".join(
        f"<span><b>{esc(b.entity_type)}</b>: {esc(b.label)}{' ' + esc(b.version) if b.version else ''}</span>"
        for b in rollup.manifest.breadcrumb
    )
    # The lines a reader needs to re-add Expected Profit, brokerage included.
    collateral_yield = _build_up_amount(rollup, "collateralYield")
    management_fee = _build_up_amount(rollup, "managementFee")
    profit_lines: list[tuple[str, float]] = [
        ("Net premium (gross less hedge premium)", rollup.net_premium),
        ("Less: Brokerage", -float(getattr(rollup, "brokerage", 0.0) or 0.0)),
        ("Plus: Expected RIP", rollup.expected_rip),
        ("Less: Expected loss (net of hedge recovery)", -rollup.expected_loss),
    ]
    if collateral_yield:
        profit_lines.append(("Plus: Gross collateral yield", collateral_yield))
    if management_fee:
        profit_lines.append(("Less: Management fee", management_fee))

    def _signed_m(amount: float) -> str:
        return f"{'-' if amount < 0 else ''}{_cur()}{abs(amount):.4f}m"

    profit_rows = "".join(
        f"<tr><td>{esc(label)}</td><td class='num'>{_signed_m(amount)}</td></tr>" for label, amount in profit_lines
    ) + f"<tr><td><b>Expected profit</b></td><td class='num'><b>{_signed_m(rollup.expected_profit)}</b></td></tr>"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<title>RoaringLion Portfolio Tear-Sheet — {esc(rollup.portfolio_name)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; color: #0f172a; margin: 28px; font-size: 12px; }}
  .hdr {{ display: flex; justify-content: space-between; align-items: baseline; border-bottom: 2px solid #0f172a; padding-bottom: 8px; margin-bottom: 16px; }}
  .hdr h1 {{ margin: 0; font-size: 18px; letter-spacing: 0.02em; }}
  .meta {{ color: #475569; font-size: 11px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(6, 1fr); gap: 8px; margin-bottom: 16px; }}
  .kpi {{ border: 1px solid #cbd5e1; border-radius: 6px; padding: 8px 10px; background: #f8fafc; }}
  .kpi .lbl {{ font-size: 10px; text-transform: uppercase; color: #64748b; }}
  .kpi .val {{ font-size: 16px; font-weight: 700; margin-top: 2px; }}
  h2 {{ font-size: 13px; margin: 16px 0 6px; text-transform: uppercase; color: #334155; letter-spacing: 0.04em; }}
  table {{ width: 100%; border-collapse: collapse; margin-bottom: 12px; }}
  th, td {{ border-bottom: 1px solid #e2e8f0; padding: 5px 7px; text-align: left; }}
  th {{ background: #f1f5f9; font-size: 10px; text-transform: uppercase; color: #475569; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .pass {{ color: #15803d; font-weight: 700; }}
  .fail {{ color: #b91c1c; font-weight: 700; }}
  .crumb {{ margin-top: 14px; padding: 8px 10px; background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 5px; font-size: 10px; color: #334155; }}
  .no-print {{ margin-bottom: 12px; }}
  @media print {{ .no-print {{ display: none; }} body {{ margin: 12px; }} }}
</style></head><body>
<div class="no-print"><button onclick="window.print()">Print / Save as PDF</button></div>
<div class="hdr">
  <div><h1>ROARING LION — Portfolio Tear-Sheet</h1><div class="meta">{esc(rollup.portfolio_name)} · View: <b>{esc(rollup.view.value)}</b> · Currency: {esc(rollup.currency)} · {rollup.num_trials:,} trials</div></div>
  <div class="meta">Manifest: <code>{esc(rollup.manifest.manifest_id)}</code> · Hash: <code>#{esc(rollup.manifest.output_hash[:12])}</code></div>
</div>
{warning_html}
<div class="kpis">
  <div class="kpi"><div class="lbl">Mean ROC</div><div class="val">{rollup.mean_roc_pct:.2f}%</div></div>
  <div class="kpi"><div class="lbl">Return on 1-in-250 TVaR</div><div class="val">{rollup.return_on_tvar_pct:.2f}%</div></div>
  <div class="kpi"><div class="lbl">Net / Hedge Prem</div><div class="val">{_cur()}{rollup.net_premium:.2f}m / {_cur()}{rollup.hedge_premium:.2f}m</div></div>
  <div class="kpi"><div class="lbl">Expected Profit</div><div class="val">{_cur()}{rollup.expected_profit:.2f}m</div></div>
  <div class="kpi"><div class="lbl">1-in-250 TVaR</div><div class="val">{_cur()}{rollup.portfolio_tvar_250:.2f}m</div></div>
  <div class="kpi"><div class="lbl">Fund / Deployed Cap</div><div class="val">{_cur()}{rollup.total_capital:.0f}m / {_cur()}{rollup.deployed_collateral:.1f}m</div></div>
</div>
<h2>Expected Profit Build-Up</h2>
<table><thead><tr><th>Line</th><th class="num">Amount</th></tr></thead><tbody>{profit_rows}</tbody></table>
<h2>Computed Return Period Losses (OEP / AEP / TVaR)</h2>
<table><thead><tr><th>Return Period</th><th class="num">Exceedance Prob</th><th class="num">OEP</th><th class="num">OEP TVaR</th><th class="num">AEP</th><th class="num">AEP TVaR</th></tr></thead><tbody>{ep_rows}</tbody></table>
<h2>Euler Co-TVaR Marginal Capital Allocation (1-in-250 / 99.6th%)</h2>
<table><thead><tr><th>Cedent</th><th>Layer</th><th>Dir</th><th class="num">Limit</th><th class="num">Premium</th><th class="num">Brokerage</th><th class="num">EL</th><th class="num">Exp Profit</th><th class="num">Standalone TVaR</th><th class="num">Euler Co-TVaR</th><th class="num">Div Credit</th><th class="num">Marginal ROC</th></tr></thead><tbody>{alloc_rows}</tbody></table>
<div class="crumb"><b>Breadcrumb Provenance:</b> {crumbs}</div>
</body></html>"""


def _programme_nodes_missing_loss(programme: ProgrammeDeal) -> set[str]:
    """Layer and pricing nodes whose loss file is missing, so a priced 0 is not a modelled zero."""
    from app.models.enums import NodeType
    from app.services.layer_loss_data import layer_no_loss_data

    layer_types = {
        NodeType.OCC_XL,
        NodeType.AGG_XL,
        NodeType.QUOTA_SHARE,
        NodeType.AGG_QUOTA_SHARE,
        NodeType.SURPLUS_SHARE,
        NodeType.ILW_OPTION,
        NodeType.CASCADING_TOWER,
    }
    missing: set[str] = set()
    for node in programme.graph.nodes:
        if node.node_type not in layer_types:
            continue
        if layer_no_loss_data(
            programme.graph,
            node.node_id,
            sim_set_id=programme.sim_set_id or "",
            programme_id=programme.programme_id,
        ):
            missing.add(node.node_id)
    for node in programme.graph.nodes:
        if node.node_type != NodeType.PRICING_OUTPUT:
            continue
        layer_id = str(node.params.get("layerNodeId") or node.params.get("layerId") or "")
        if layer_id in missing:
            missing.add(node.node_id)
    return missing


def _money_or_unknown(amount: float, missing: bool, digits: int) -> str:
    if missing:
        return "unknown"
    return f"{_cur()}{amount:.{digits}f}m"


def programme_rate_change_line(
    *,
    has_prior: bool,
    headline_label: str | None,
    headline_pct: float | None,
    headline_unavailable: str | None,
    stored_rarc_pct: float | None,
) -> str:
    """The deal headline, with stored RARC named beside it."""
    label = headline_label or "Power curve (log EL% vs log ROL%)"
    if not has_prior:
        line = "Rate change not available. No prior year."
    elif headline_unavailable:
        line = headline_unavailable
    elif headline_pct is None:
        line = f"{label} cannot be calculated. No other method was substituted."
    else:
        line = f"{label} {headline_pct:+.2f}%."
    if stored_rarc_pct is not None:
        line = f"{line} Stored RARC {stored_rarc_pct:+.2f}%."
    elif has_prior:
        line = f"{line} Stored RARC is not entered."
    return line


def _fmt_opt_money(val: float | None, decimals: int = 2) -> str:
    if val is None:
        return "—"
    return f"{_cur()}{val:,.{decimals}f}m"


def _fmt_signed_money(val: float | None, decimals: int = 2) -> str:
    if val is None:
        return "—"
    sign = "+" if val > 0 else ("-" if val < 0 else "")
    return f"{sign}{_cur()}{abs(val):,.{decimals}f}m"


def _fmt_opt_pct(val: float | None, decimals: int = 1) -> str:
    if val is None:
        return "—"
    return f"{val:.{decimals}f}%"


def _fmt_signed_bps(val: float | None) -> str:
    if val is None:
        return "—"
    return f"{val:+.0f} bps"


def _ep_at_rp(points: list[Any], rp: float, field: str) -> float | None:
    for pt in points:
        if abs(float(getattr(pt, "return_period", 0.0)) - rp) < 1e-6:
            return float(getattr(pt, field, 0.0))
    return None


def _accretion_label(cover_count: int, accretive: bool | None) -> str:
    if cover_count == 0:
        return "No open retro"
    if accretive is None:
        return "No price"
    return "Accretive" if accretive else "Not accretive"


def _verdict_label(cover_count: int, accretive: bool | None) -> str:
    if cover_count == 0:
        return "No open retro"
    if accretive is None:
        return "No price on retro"
    return "Profit covers cost" if accretive else "Profit below cost"


def _render_model_yoy_ep_html(model_yoy_ep: Any | None) -> str:
    """Render Model Comparison Year-over-Year EP tables (High -> Low) for the Deal Tear-Sheet."""
    if model_yoy_ep is None or not getattr(model_yoy_ep, "vendors", None):
        return ""
    esc = html.escape
    has_prior = bool(model_yoy_ep.prior_programme_id)
    vendors = list(model_yoy_ep.vendors)
    rps_desc = sorted(list(model_yoy_ep.return_periods or []), reverse=True)
    show_cross = not has_prior and len(vendors) == 2

    def _fmt_loss(val: float | None) -> str:
        if val is None:
            return "—"
        d = 0 if abs(val) >= 1000 else (1 if abs(val) >= 100 else 2)
        return _fmt_opt_money(val, d)

    def _fmt_yoy_pct(cur: float | None, pri: float | None) -> str:
        if cur is None or pri is None:
            return "—"
        if abs(pri) <= 1e-6:
            return "0.0%" if abs(cur) <= 1e-6 else _fmt_signed_money(cur - pri, 2)
        return f"{((cur - pri) / abs(pri)) * 100.0:+.1f}%"

    def _slice_of(vc: Any, side: str, kind: str, key: str) -> Any | None:
        yr = vc.current if side == "current" else vc.prior
        if yr is None:
            return None
        if kind == "TOTAL":
            return yr.total
        lst = yr.by_peril if kind == "PERIL" else yr.by_region_peril
        return next((s for s in lst if s.key == key), None)

    def _pt_val(sl: Any | None, rp: float) -> float | None:
        if sl is None:
            return None
        pt = next((p for p in sl.ep_points if abs(p.return_period - rp) < 1e-4), None)
        return None if pt is None else float(pt.oep)

    def _table(heading: str, kind: str, key: str) -> str:
        if has_prior:
            hdr1 = "<tr><th rowspan='2'>Return Period</th>" + "".join(
                f"<th colspan='3' style='text-align:center;border-left:1px solid #cbd5e1;'>{esc(vc.vendor)}</th>"
                for vc in vendors
            ) + "</tr>"
            hdr2 = "<tr>" + "".join(
                f"<th class='num' style='border-left:1px solid #cbd5e1;'>{model_yoy_ep.treaty_year}</th>"
                f"<th class='num'>{model_yoy_ep.prior_treaty_year or 'Prior'}</th>"
                f"<th class='num'>YoY Δ</th>"
                for _ in vendors
            ) + "</tr>"
            thead = f"<thead>{hdr1}{hdr2}</thead>"
        else:
            cross_th = f"<th class='num'>{esc(vendors[1].vendor)} vs {esc(vendors[0].vendor)}</th>" if show_cross else ""
            thead = (
                "<thead><tr><th>Return Period</th>"
                + "".join(f"<th class='num'>{esc(vc.vendor)} ({model_yoy_ep.treaty_year})</th>" for vc in vendors)
                + cross_th
                + "</tr></thead>"
            )

        body_rows: list[str] = []
        # AAL row
        aal_cells: list[str] = []
        for vc in vendors:
            cs = _slice_of(vc, "current", kind, key)
            ps = _slice_of(vc, "prior", kind, key)
            cv = cs.aal if cs is not None else None
            pv = ps.aal if ps is not None else None
            if has_prior:
                aal_cells.append(
                    f"<td class='num' style='border-left:1px solid #e2e8f0;'><b>{_fmt_loss(cv)}</b></td>"
                    f"<td class='num'>{_fmt_loss(pv)}</td>"
                    f"<td class='num'><b>{_fmt_yoy_pct(cv, pv)}</b></td>"
                )
            else:
                aal_cells.append(f"<td class='num'><b>{_fmt_loss(cv)}</b></td>")
        if show_cross:
            c0 = _slice_of(vendors[0], "current", kind, key)
            c1 = _slice_of(vendors[1], "current", kind, key)
            aal_cells.append(f"<td class='num'><b>{_fmt_yoy_pct(c1.aal if c1 else None, c0.aal if c0 else None)}</b></td>")
        body_rows.append(f"<tr style='background:#f1f5f9;'><td><b>AAL</b></td>{''.join(aal_cells)}</tr>")

        for rp in rps_desc:
            rp_lbl = f"{int(rp):,} yr" if float(rp).is_integer() else f"{rp} yr"
            cells: list[str] = []
            for vc in vendors:
                cs = _slice_of(vc, "current", kind, key)
                ps = _slice_of(vc, "prior", kind, key)
                cv = _pt_val(cs, rp)
                pv = _pt_val(ps, rp)
                if has_prior:
                    cells.append(
                        f"<td class='num' style='border-left:1px solid #e2e8f0;'>{_fmt_loss(cv)}</td>"
                        f"<td class='num'>{_fmt_loss(pv)}</td>"
                        f"<td class='num'>{_fmt_yoy_pct(cv, pv)}</td>"
                    )
                else:
                    cells.append(f"<td class='num'>{_fmt_loss(cv)}</td>")
            if show_cross:
                v0 = _pt_val(_slice_of(vendors[0], "current", kind, key), rp)
                v1 = _pt_val(_slice_of(vendors[1], "current", kind, key), rp)
                cells.append(f"<td class='num'>{_fmt_yoy_pct(v1, v0)}</td>")
            body_rows.append(f"<tr><td><b>{rp_lbl}</b></td>{''.join(cells)}</tr>")

        return f"<h3>{esc(heading)}</h3><table>{thead}<tbody>{''.join(body_rows)}</tbody></table>"

    prior_desc = (
        f"{model_yoy_ep.treaty_year} vs {model_yoy_ep.prior_treaty_year or 'Prior'} ({model_yoy_ep.prior_programme_name or model_yoy_ep.prior_programme_id})"
        if has_prior
        else f"{model_yoy_ep.treaty_year} (No linked prior year)"
    )
    parts = [
        f"<h2>7. Model Comparison · Year-over-Year EP (Unadjusted OEP VaR · 100% Basis, {esc(model_yoy_ep.currency)} M)</h2>",
        f"<p class='meta'>Node: <b>{esc(model_yoy_ep.selected_node_label or 'Loss Source')}</b> · {esc(prior_desc)} · Return periods ordered high to low. Full OEP/AEP VaR &amp; TVaR (Unadjusted &amp; Adjusted) and Region-Peril breakdowns are included in the formula-driven Excel workbook.</p>",
        _table("All Perils", "TOTAL", "TOTAL"),
    ]
    for p in (model_yoy_ep.all_perils or [])[:8]:
        lbl = (model_yoy_ep.peril_labels or {}).get(p, p)
        parts.append(_table(f"{p} — {lbl}" if lbl != p else p, "PERIL", p))
    return "".join(parts)


def build_programme_tearsheet_html(programme: ProgrammeDeal, dag_eval: DagEvalResponse, **kwargs: Any) -> str:
    """Render the programme tear-sheet. Amounts are printed in the programme's currency."""
    token = _MONEY_PREFIX.set(html.escape(money_prefix(programme.currency)))
    try:
        return _programme_tearsheet_html(programme, dag_eval, **kwargs)
    finally:
        _MONEY_PREFIX.reset(token)


def _programme_tearsheet_html(
    programme: ProgrammeDeal,
    dag_eval: DagEvalResponse,
    *,
    rate_line: str | None = None,
    deal_analytics: DealAnalyticsResponse | None = None,
    model_yoy_ep: Any | None = None,
    excel_url: str | None = None,
) -> str:
    """Render an institutional underwriting committee deal tear-sheet mirroring Deal Analytics."""
    esc = html.escape
    missing_loss = _programme_nodes_missing_loss(programme)
    from app.services.layer_bind import layer_counts_in_bound_totals, layer_status as _layer_status
    from app.services.tearsheet_excel import (
        _LAYER_NODE_TYPES,
        _effective_layer_share,
        _foreign_pricing_feeders,
        _metrics_at_row_line,
    )

    graph_nodes_by_id = {n.node_id: n for n in programme.graph.nodes}
    foreign_feeders = _foreign_pricing_feeders(programme)
    unadj = {m.node_id: m for m in dag_eval.views.get("UNADJUSTED", [])}
    adj = dag_eval.views.get("ADJUSTED", [])
    rows = []
    for a in adj:
        u = unadj.get(a.node_id)
        missing = a.node_id in missing_loss
        is_layer = a.node_type in _LAYER_NODE_TYPES
        gnode = graph_nodes_by_id.get(a.node_id)
        a = _metrics_at_row_line(programme, gnode, a)
        u = _metrics_at_row_line(programme, gnode, u) if u else None
        params = (gnode.params if gnode is not None else {}) or {}
        foreign_cid = foreign_feeders.get(a.node_id)
        counts_in_prog = is_layer and not foreign_cid and layer_counts_in_bound_totals(programme.status, params)
        st_lbl = _layer_status(params, programme.status).value if is_layer else "—"
        if foreign_cid:
            st_lbl = f"{st_lbl} (linked {foreign_cid})"
        elif is_layer and not counts_in_prog:
            st_lbl = f"{st_lbl} (excl.)"
        share_str = (
            f"{_effective_layer_share(programme, gnode, counts_in_programme=counts_in_prog) * 100.0:.1f}%"
            if is_layer
            else "—"
        )
        u_el = u.el if u else 0.0
        delta = "—" if missing else (f"{((a.el - u_el) / u_el * 100.0):+.1f}%" if u_el > 1e-6 else f"{0.0:+.1f}%")
        tvar250 = next((pt.tvar for pt in a.ep_points if abs(pt.return_period - 250.0) < 1e-6), 0.0)
        elr_str = "unknown" if missing else (f"{a.elr * 100.0:.1f}%" if a.elr is not None else "—")
        pricing = a.pricing
        if pricing is not None and pricing.technical_price is not None:
            note = " (not a full technical price)" if pricing.technical_assumptions_unset else ""
            adeq = f"{pricing.rate_adequacy_pct:.1f}%" if pricing.rate_adequacy_pct is not None else "—"
            tech_cells = f"<td class='num'>{_cur()}{pricing.technical_price:.3f}m{esc(note)}</td><td class='num'>{adeq}</td>"
        else:
            tech_cells = "<td class='num'>—</td><td class='num'>—</td>"
        rows.append(
            f"<tr><td><b>{esc(a.node_label)}</b></td><td><span class='pill'>{esc(a.node_type.value)}</span></td>"
            f"<td><span class='pill'>{esc(st_lbl)}</span></td><td class='num'>{share_str}</td>"
            f"<td class='num'>{_money_or_unknown(u_el, missing, 3)}</td><td class='num'><b>{_money_or_unknown(a.el, missing, 3)}</b></td>"
            f"<td class='num'>{delta}</td><td class='num'>{_money_or_unknown(a.sd, missing, 3)}</td>"
            f"<td class='num'>{_money_or_unknown(a.expected_rip, missing, 3)}</td><td class='num'>{_money_or_unknown(tvar250, missing, 2)}</td>"
            f"<td class='num'>{elr_str}</td>{tech_cells}</tr>"
        )
    loss_note = (
        "<p class='meta'>A layer with no loss file shows expected loss as unknown. That is not a modelled zero. A loss file whose losses never reach the layer stays at zero.</p>"
        if missing_loss
        else ""
    )

    # ── Deal Analytics Sections (KPIs, RoC Profile, EP Curves, Marginal Impact, Region/Peril, Retro Drag) ──
    analytics_sections = ""
    analytics_notes: list[str] = []
    line_meta_str = ""
    if deal_analytics is not None:
        da = deal_analytics
        line_meta_str = (
            f" · Line Basis: <b>{esc(da.line_basis_label)}</b>"
            f" · Solver Tail: <b>{esc(da.solver_basis)}</b>"
        )
        adj_view = da.views.get("ADJUSTED") or next(iter(da.views.values()), None)
        unadj_view = da.views.get("UNADJUSTED")
        if adj_view is not None:
            no_loss = bool(da.no_loss_data)
            p_line = adj_view.programme_line
            p_full = adj_view.programme_full
            cur = adj_view.current
            pln = adj_view.planned
            m_net = cur.net_line
            m_pln = pln.net_line

            # 1. Executive KPI Strip (matching Deal Analytics)
            profit_val = "unknown" if no_loss else _fmt_opt_money(p_line.expected_profit, 2)
            el_val = "unknown" if no_loss else _fmt_opt_money(p_line.expected_loss, 2)
            full_profit_val = "unknown" if no_loss else _fmt_opt_money(p_full.expected_profit, 2)
            full_el_val = "unknown" if no_loss else _fmt_opt_money(p_full.expected_loss, 2)
            marg_color = "#15803d" if m_net.return_improves else "#0f172a"
            marg_note = "Expected return improves" if m_net.return_improves else "Expected return does not improve"
            retro_word = _accretion_label(len(cur.covers), cur.accretive_line)
            retro_added_el = "unknown" if no_loss else _fmt_opt_money(cur.added_el_line, 2)

            kpi_html = f"""
<h2>1. Executive Deal Summary (Adjusted · At Line vs 100%)</h2>
<div class="kpi-grid">
  <div class="kpi-card">
    <div class="kpi-lbl">Expected Profit (At Line)</div>
    <div class="kpi-val">{profit_val}</div>
    <div class="kpi-sub">EL {el_val} · Premium {_fmt_opt_money(p_line.premium, 2)} · Brok {_fmt_opt_money(getattr(p_line, "brokerage", 0.0), 2)} · Exp RIP {_fmt_opt_money(p_line.expected_rip, 2)}</div>
    <div class="kpi-sub">100% Basis: Profit {full_profit_val} · EL {full_el_val} · Prem {_fmt_opt_money(p_full.premium, 2)} · Brok {_fmt_opt_money(getattr(p_full, "brokerage", 0.0), 2)}</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-lbl">Portfolio Profit Δ (With − Without)</div>
    <div class="kpi-val" style="color:{marg_color}">{_fmt_signed_money(m_net.delta_profit, 2)}</div>
    <div class="kpi-sub">{esc(marg_note)} (Current Book · Net)</div>
    <div class="kpi-sub">With {_fmt_opt_money(m_net.with_profit, 2)} · Without {_fmt_opt_money(m_net.without_profit, 2)}</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-lbl">Outwards Retro vs Profit</div>
    <div class="kpi-val">{esc(retro_word)}</div>
    <div class="kpi-sub">Deal Profit {profit_val} · Retro Cost {_fmt_opt_money(cur.outwards_cost_line, 2)}</div>
    <div class="kpi-sub">Added Retro EL {retro_added_el} · Open Covers: {len(cur.covers)}</div>
  </div>
  <div class="kpi-card">
    <div class="kpi-lbl">Portfolio Net / Gross Premium (With Deal)</div>
    <div class="kpi-val">{_fmt_opt_money(m_net.net_premium_with, 2)}</div>
    <div class="kpi-sub">Gross {_fmt_opt_money(m_net.gross_premium_with, 2)} · Hedge Prem {_fmt_opt_money(m_net.hedge_premium, 2)}</div>
    <div class="kpi-sub">Planned Book Net Δ Profit: {_fmt_signed_money(m_pln.delta_profit, 2)}</div>
  </div>
</div>"""

            # 2. Portfolio Return on Capital (RoC) Profile (single Collateral row + High->Low tail RPs)
            roc = m_net.portfolio_roc
            roc_rows_html = []
            coll_s = next((s for s in roc.series if s.basis == "COLLATERAL" and s.points), None)
            if coll_s is not None:
                pt = coll_s.points[0]
                cap_flag = " <span class='pill pill-pos'>Cap. Reducing</span>" if pt.capital_reducing else ""
                roc_rows_html.append(
                    f"<tr style='background:#f1f5f9;'><td><b>Book</b></td><td><b>Deployed Collateral</b>{cap_flag}</td>"
                    f"<td class='num'>{_fmt_opt_money(pt.without_capital, 2)}</td>"
                    f"<td class='num'>{_fmt_opt_money(pt.with_capital, 2)}</td>"
                    f"<td class='num'>{_fmt_signed_money(pt.delta_capital, 2)}</td>"
                    f"<td class='num'>{_fmt_opt_pct(pt.without_roc_pct, 2)}</td>"
                    f"<td class='num'><b>{_fmt_opt_pct(pt.with_roc_pct, 2)}</b></td>"
                    f"<td class='num'>{_fmt_signed_bps(pt.delta_bps)}</td>"
                    f"<td class='num'>{_fmt_opt_pct(pt.marginal_roc_pct, 2)}</td></tr>"
                )
            for basis_code, basis_title in (("TVAR", "AEP TVaR"), ("VAR", "AEP VaR")):
                series = next((s for s in roc.series if s.tail == "AEP" and s.basis == basis_code), None)
                if series is None:
                    continue
                for pt in sorted(series.points, key=lambda p: p.return_period, reverse=True):
                    rp_int = int(round(pt.return_period))
                    cap_flag = " <span class='pill pill-pos'>Cap. Reducing</span>" if pt.capital_reducing else ""
                    roc_rows_html.append(
                        f"<tr><td><b>{rp_int:,} yr</b></td><td><b>{esc(basis_title)}</b>{cap_flag}</td>"
                        f"<td class='num'>{_fmt_opt_money(pt.without_capital, 2)}</td>"
                        f"<td class='num'>{_fmt_opt_money(pt.with_capital, 2)}</td>"
                        f"<td class='num'>{_fmt_signed_money(pt.delta_capital, 2)}</td>"
                        f"<td class='num'>{_fmt_opt_pct(pt.without_roc_pct, 2)}</td>"
                        f"<td class='num'><b>{_fmt_opt_pct(pt.with_roc_pct, 2)}</b></td>"
                        f"<td class='num'>{_fmt_signed_bps(pt.delta_bps)}</td>"
                        f"<td class='num'>{_fmt_opt_pct(pt.marginal_roc_pct, 2)}</td></tr>"
                    )
            coll_note = (
                f" · Deployed Collateral: Without {_fmt_opt_money(roc.without_collateral, 2)} → With {_fmt_opt_money(roc.with_collateral, 2)}"
                if roc.collateral_available
                else ""
            )
            roc_html = ""
            if roc_rows_html:
                roc_html = f"""
<h2>2. Portfolio Return on Capital (RoC) Impact — Current Book Net (Adjusted, High → Low)</h2>
<p class="meta">Expected Portfolio Profit: Without <b>{_fmt_opt_money(roc.without_expected_profit, 2)}</b> → With <b>{_fmt_opt_money(roc.with_expected_profit, 2)}</b> (Δ <b>{_fmt_signed_money(roc.delta_expected_profit, 2)}</b>){coll_note}</p>
<table><thead><tr>
  <th>Return Period</th><th>Capital Basis</th>
  <th class="num">Without Cap</th><th class="num">With Cap</th><th class="num">Δ Cap</th>
  <th class="num">Without RoC</th><th class="num">With RoC</th><th class="num">Δ RoC</th><th class="num">Marginal RoC</th>
</tr></thead><tbody>{"".join(roc_rows_html)}</tbody></table>"""

            # 3. Standalone Exceedance Curve (OEP / AEP — At Line & 100%, Adjusted vs Unadjusted)
            full_by_rp = {round(pt.return_period): pt for pt in p_full.ep_curve}
            unadj_line_by_rp = (
                {round(pt.return_period): pt for pt in unadj_view.programme_line.ep_curve}
                if unadj_view is not None
                else {}
            )
            standalone_ep_rows = []
            if not no_loss:
                for pt in sorted(p_line.ep_curve, key=lambda x: x.return_period, reverse=True):
                    rp_int = int(round(pt.return_period))
                    f_pt = full_by_rp.get(rp_int)
                    u_pt = unadj_line_by_rp.get(rp_int)
                    standalone_ep_rows.append(
                        f"<tr><td><b>{rp_int:,} yr</b></td><td class='num'>{pt.probability * 100.0:.2f}%</td>"
                        f"<td class='num'>{_fmt_opt_money(u_pt.aep if u_pt else None, 2)}</td>"
                        f"<td class='num'>{_fmt_opt_money(pt.oep, 2)}</td>"
                        f"<td class='num'>{_fmt_opt_money(pt.oep_tvar, 2)}</td>"
                        f"<td class='num'><b>{_fmt_opt_money(pt.aep, 2)}</b></td>"
                        f"<td class='num'><b>{_fmt_opt_money(pt.aep_tvar, 2)}</b></td>"
                        f"<td class='num'>{_fmt_opt_money(f_pt.aep if f_pt else None, 2)}</td>"
                        f"<td class='num'>{_fmt_opt_money(f_pt.aep_tvar if f_pt else None, 2)}</td></tr>"
                    )
            standalone_ep_html = ""
            if standalone_ep_rows:
                standalone_ep_html = f"""
<h2>3. Standalone Deal Exceedance Curve (OEP &amp; AEP, {esc(da.currency)} M)</h2>
<table><thead><tr>
  <th>Return Period</th><th class="num">Prob.</th>
  <th class="num">Unadj AEP (Line)</th>
  <th class="num">Adj OEP (Line)</th><th class="num">Adj OEP TVaR</th>
  <th class="num">Adj AEP (Line)</th><th class="num">Adj AEP TVaR</th>
  <th class="num">Adj AEP (100%)</th><th class="num">Adj AEP TVaR (100%)</th>
</tr></thead><tbody>{"".join(standalone_ep_rows)}</tbody></table>"""

            # 4. Marginal Portfolio EP Impact Table (With Deal vs Without Deal vs Δ)
            marg_ep_rows = []
            for dpt in sorted(m_net.ep_deltas, key=lambda x: x.return_period, reverse=True):
                rp_int = int(round(dpt.return_period))
                marg_ep_rows.append(
                    f"<tr><td><b>{rp_int:,} yr</b></td>"
                    f"<td class='num'>{_fmt_opt_money(dpt.aep_b, 2)}</td>"
                    f"<td class='num'>{_fmt_opt_money(dpt.aep_a, 2)}</td>"
                    f"<td class='num'><b>{_fmt_signed_money(dpt.delta_aep, 2)}</b></td>"
                    f"<td class='num'>{_fmt_opt_money(dpt.aep_tvar_b, 2)}</td>"
                    f"<td class='num'>{_fmt_opt_money(dpt.aep_tvar_a, 2)}</td>"
                    f"<td class='num'><b>{_fmt_signed_money(dpt.delta_aep_tvar, 2)}</b></td>"
                    f"<td class='num'>{_fmt_opt_money(dpt.oep_b, 2)}</td>"
                    f"<td class='num'>{_fmt_opt_money(dpt.oep_a, 2)}</td>"
                    f"<td class='num'>{_fmt_signed_money(dpt.delta_oep, 2)}</td></tr>"
                )
            marg_ep_html = ""
            if marg_ep_rows:
                marg_ep_html = f"""
<h2>4. Marginal Portfolio Tail Impact — Current Book Net (With Deal vs Without Deal)</h2>
<table><thead><tr>
  <th>Return Period</th>
  <th class="num">Without AEP</th><th class="num">With AEP</th><th class="num">Δ AEP</th>
  <th class="num">Without AEP TVaR</th><th class="num">With AEP TVaR</th><th class="num">Δ AEP TVaR</th>
  <th class="num">Without OEP</th><th class="num">With OEP</th><th class="num">Δ OEP</th>
</tr></thead><tbody>{"".join(marg_ep_rows)}</tbody></table>"""

            # 5. Peril & Region-Peril Split (Top contributors, Adjusted At Line)
            rp_slices = sorted(p_line.ep_by_region_peril, key=lambda s: s.aal, reverse=True)[:12]
            peril_slices = sorted(p_line.ep_by_peril, key=lambda s: s.aal, reverse=True)[:8]
            split_rows = []
            for sl in (rp_slices if rp_slices else peril_slices):
                aep100 = _ep_at_rp(sl.ep_points, 100.0, "aep")
                aep250 = _ep_at_rp(sl.ep_points, 250.0, "aep")
                tvar250 = _ep_at_rp(sl.ep_points, 250.0, "aep_tvar")
                share_pct = (sl.aal / p_line.expected_loss * 100.0) if p_line.expected_loss > 1e-9 else 0.0
                split_rows.append(
                    f"<tr><td><b>{esc(sl.label or sl.key)}</b></td>"
                    f"<td class='num'>{_fmt_opt_money(sl.aal, 3)}</td>"
                    f"<td class='num'>{share_pct:.1f}%</td>"
                    f"<td class='num'>{_fmt_opt_money(sl.sd, 3)}</td>"
                    f"<td class='num'>{_fmt_opt_money(aep100, 2)}</td>"
                    f"<td class='num'>{_fmt_opt_money(aep250, 2)}</td>"
                    f"<td class='num'>{_fmt_opt_money(tvar250, 2)}</td></tr>"
                )
            split_html = ""
            if split_rows:
                split_title = "Region-Peril" if rp_slices else "Peril"
                split_html = f"""
<h2>5. {split_title} Loss Contribution (Adjusted · At Line)</h2>
<table><thead><tr>
  <th>{split_title}</th><th class="num">AAL</th><th class="num">% of EL</th>
  <th class="num">SD</th><th class="num">1-in-100 AEP</th><th class="num">1-in-250 AEP</th><th class="num">1-in-250 TVaR</th>
</tr></thead><tbody>{"".join(split_rows)}</tbody></table>"""

            # 6. Upcoming Retro Purchase & Layer Drag
            retro_html = ""
            if cur.covers or cur.layers:
                cover_rows = "".join(
                    f"<tr><td><b>{esc(c.layer_name)}</b></td><td>{esc(c.programme_name)}</td>"
                    f"<td class='num'>{_fmt_opt_money(c.cost_line, 2)}</td>"
                    f"<td class='num'>{_fmt_opt_money(c.added_el_line, 2)}</td>"
                    f"<td class='num'>{'—' if c.cost_per_el is None else f'{_cur()}{c.cost_per_el:.2f} / {_cur()}1 EL'}</td></tr>"
                    for c in cur.covers
                )
                layer_drag_rows = "".join(
                    f"<tr><td><b>{esc(l.layer_name)}</b></td>"
                    f"<td class='num'>{_fmt_opt_money(l.profit_line, 2)}</td>"
                    f"<td class='num'>{_fmt_opt_money(l.added_el_line, 2)}</td>"
                    f"<td class='num'>{_fmt_opt_money(l.retro_cost_line, 2)}</td>"
                    f"<td>{esc(_verdict_label(len(cur.covers), l.accretive_line))}</td></tr>"
                    for l in cur.layers
                )
                retro_parts = ["<h2>6. Upcoming Retro Purchase &amp; Layer Accretion (At Line)</h2>"]
                if cover_rows:
                    retro_parts.append(
                        f"<table><thead><tr><th>Retro Layer</th><th>Programme</th><th class='num'>Cost</th><th class='num'>Extra Recovery</th><th class='num'>Rate</th></tr></thead><tbody>{cover_rows}</tbody></table>"
                    )
                if layer_drag_rows:
                    retro_parts.append(
                        f"<table><thead><tr><th>Deal Layer</th><th class='num'>Expected Profit</th><th class='num'>Extra Recovery</th><th class='num'>Retro Cost</th><th>Verdict</th></tr></thead><tbody>{layer_drag_rows}</tbody></table>"
                    )
                retro_html = "".join(retro_parts)

            # 7. Active Vendor Model Views & Notes
            mv_html = ""
            if getattr(programme, "model_views", None):
                mv_rows = "".join(
                    f"<tr><td><b>{esc(mv.vendor.value if hasattr(mv.vendor, 'value') else str(mv.vendor))}</b></td><td><code>{esc(mv.native_sim_set_id)}</code></td>"
                    f"<td><code>{esc(mv.book_sim_set_id)}</code></td><td>{esc(mv.source_format)}</td></tr>"
                    for mv in programme.model_views
                )
                mv_html = f"""
<h2>Model Views Attached</h2>
<table><thead><tr><th>Vendor</th><th>Native Table</th><th>Book View</th><th>Format</th></tr></thead><tbody>{mv_rows}</tbody></table>"""

            lim_html = ""
            analytics_notes = list(da.limitations)
            if da.limitations:
                lim_items = "".join(f"<li>{esc(line)}</li>" for line in da.limitations)
                lim_html = f"<ul class='meta'>{lim_items}</ul>"

            analytics_sections = f"{kpi_html}{roc_html}{standalone_ep_html}{marg_ep_html}{split_html}{retro_html}{mv_html}{lim_html}"

    model_yoy_html = _render_model_yoy_ep_html(model_yoy_ep)
    excel_btn_html = (
        f'<a class="excel-btn" href="{esc(excel_url)}" download>Download Excel (.xlsx)</a>'
        if excel_url
        else ""
    )

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<title>RoaringLion Deal Paper — {esc(programme.cedent_name)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; color: #0f172a; margin: 28px; font-size: 11.5px; line-height: 1.45; }}
  .hdr {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; border-bottom: 2px solid #0f172a; padding-bottom: 10px; margin-bottom: 14px; }}
  h1 {{ margin: 0 0 4px 0; font-size: 18px; letter-spacing: -0.01em; }}
  h2 {{ margin: 18px 0 6px 0; font-size: 13px; text-transform: uppercase; letter-spacing: 0.04em; color: #1e293b; border-bottom: 1px solid #cbd5e1; padding-bottom: 4px; page-break-after: avoid; }}
  h3 {{ margin: 12px 0 4px 0; font-size: 11.5px; color: #334155; page-break-after: avoid; }}
  .meta {{ color: #475569; font-size: 11px; margin: 4px 0; }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin: 10px 0 6px; }}
  .kpi-card {{ border: 1px solid #cbd5e1; border-radius: 6px; padding: 9px 11px; background: #f8fafc; page-break-inside: avoid; }}
  .kpi-lbl {{ font-size: 10px; text-transform: uppercase; letter-spacing: 0.03em; color: #475569; font-weight: 600; }}
  .kpi-val {{ font-size: 17px; font-weight: 700; color: #0f172a; margin: 3px 0; font-variant-numeric: tabular-nums; }}
  .kpi-sub {{ font-size: 10px; color: #64748b; font-variant-numeric: tabular-nums; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 8px; page-break-inside: auto; }}
  tr {{ page-break-inside: avoid; }}
  th, td {{ border-bottom: 1px solid #e2e8f0; padding: 5px 7px; text-align: left; }}
  th {{ background: #f1f5f9; font-size: 9.5px; text-transform: uppercase; letter-spacing: 0.03em; color: #475569; }}
  tbody tr:nth-child(even) {{ background: #fcfdff; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
  .pill {{ display: inline-block; padding: 1px 6px; border-radius: 999px; font-size: 9.5px; font-weight: 600; background: #e2e8f0; color: #334155; }}
  .pill-pos {{ background: #dcfce7; color: #166534; }}
  .no-print {{ margin-bottom: 12px; display: flex; justify-content: flex-end; gap: 8px; }}
  .print-btn {{ background: #0f172a; color: #fff; border: none; padding: 6px 14px; border-radius: 6px; font-size: 12px; font-weight: 600; cursor: pointer; }}
  .print-btn:hover {{ background: #1e293b; }}
  .excel-btn {{ background: #15803d; color: #fff; text-decoration: none; padding: 6px 14px; border-radius: 6px; font-size: 12px; font-weight: 600; display: inline-flex; align-items: center; }}
  .excel-btn:hover {{ background: #166534; }}
  @media print {{ .no-print {{ display: none; }} body {{ margin: 12px; }} .kpi-grid {{ grid-template-columns: repeat(4, 1fr); }} }}
  @media (max-width: 900px) {{ .kpi-grid {{ grid-template-columns: repeat(2, 1fr); }} }}
</style></head><body>
<div class="no-print">{excel_btn_html}<button class="print-btn" onclick="window.print()">Print / Save as PDF</button></div>
<div class="hdr">
  <div><h1>ROARING LION — Underwriting Deal Tear-Sheet</h1>
  <div class="meta">{esc(programme.cedent_name)} — {esc(programme.programme_name)} ({esc(programme.renewal_period)}) · Direction: <b>{'Hedge (Ceded)' if programme.is_hedge else 'Long (Assumed)'}</b> · Status: <b>{esc(programme.status.value)}</b> · UW: {esc(programme.underwriter)} · Broker: {esc(programme.broker)}{line_meta_str}</div></div>
  <div class="meta" style="text-align:right;white-space:nowrap;">Graph v{dag_eval.graph_version}<br/>Manifest: <code>{esc(dag_eval.manifest.manifest_id)}</code></div>
</div>
{f"<p class='meta'><b>Rate change:</b> {esc(rate_line)}</p>" if rate_line else ""}
{"".join(f"<p class='meta'><b>Check:</b> {esc(line)}</p>" for line in dag_eval.warnings if line not in analytics_notes)}
{analytics_sections}
{model_yoy_html}
<h2>Layer Structure &amp; DAG Statistics (Unadjusted vs Adjusted, {esc(programme.currency)} M)</h2>
<table><thead><tr><th>Node</th><th>Type</th><th>Status</th><th class="num">Our Share</th><th class="num">Unadj EL</th><th class="num">Adj EL</th><th class="num">Uplift Δ</th><th class="num">Adj SD</th><th class="num">Exp RIP</th><th class="num">1-in-250 TVaR</th><th class="num">Adj ELR</th><th class="num">Technical price</th><th class="num">Adequacy</th></tr></thead><tbody>{"".join(rows)}</tbody></table>
{loss_note}
<p class="meta">A technical price marked “not a full technical price” has no saved target return, fronting and tax, operating expense, or margin. Those rates are set in Settings. A brokerage stored on the deal is still used.</p>
</body></html>"""
