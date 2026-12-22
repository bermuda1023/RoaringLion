"""Phase 6/9: Excel-ready CSV and printable PDF Tear-Sheet exports with full Breadcrumb Manifest provenance."""

from __future__ import annotations

import csv
import html
import io

from app.models.domain import DagEvalResponse, PortfolioRollupResponse, ProgrammeDeal


def build_portfolio_csv(rollup: PortfolioRollupResponse) -> str:
    """Serialize a PortfolioRollupResponse to an Excel-compatible CSV with manifest provenance."""
    buf = io.StringIO()
    w = csv.writer(buf)

    w.writerow(["RoaringLion Portfolio Rollup Export"])
    w.writerow(["Portfolio", rollup.portfolio_name])
    w.writerow(["View", rollup.view.value])
    w.writerow(["Currency", rollup.currency])
    w.writerow(["Trials", rollup.num_trials])
    w.writerow(["Manifest ID", rollup.manifest.manifest_id])
    w.writerow(["Output Hash", rollup.manifest.output_hash])
    w.writerow(["Engine Version", rollup.manifest.engine_version])
    w.writerow([])

    w.writerow(["Metric", "Value"])
    w.writerow(["Fund Capital ($M)", rollup.total_capital])
    w.writerow(["Deployed Capital ($M)", rollup.deployed_collateral])
    w.writerow(["Capital Utilization (%)", rollup.capital_utilization_pct])
    w.writerow(["Capital Headroom ($M)", rollup.capital_headroom_m])
    w.writerow(["Include Hedges", rollup.include_hedges])
    w.writerow(["Gross Premium ($M)", rollup.gross_premium])
    w.writerow(["Hedge Premium ($M)", rollup.hedge_premium])
    w.writerow(["Net Premium ($M)", rollup.net_premium])
    w.writerow(["Expected RIP ($M)", rollup.expected_rip])
    w.writerow(["Expected Loss ($M)", "unknown" if rollup.loss_data_incomplete and rollup.expected_loss == 0 else rollup.expected_loss])
    if rollup.loss_data_incomplete:
        w.writerow([
            "Expected Loss note",
            "A deal in this book has no loss file. Its expected loss is unknown, not zero.",
        ])
    w.writerow(["Expected Hedge Recovery ($M)", rollup.expected_hedge_recovery])
    w.writerow(["Expected Profit ($M)", rollup.expected_profit])
    w.writerow(["Mean ROC (%)", rollup.mean_roc_pct])
    w.writerow(["No-Event ROC (%)", rollup.no_event_roc_pct])
    w.writerow(["Break-Even Prob (%)", rollup.break_even_prob_pct])
    w.writerow(["Return on 1-in-250 TVaR (%)", rollup.return_on_tvar_pct])
    w.writerow(["1-in-250 VaR ($M)", rollup.portfolio_var_250])
    w.writerow(["1-in-250 TVaR ($M)", rollup.portfolio_tvar_250])
    w.writerow(["Euler Co-TVaR Conservation Diff", rollup.cotvar_sum_check_diff])
    w.writerow([])

    if rollup.ep_curve:
        w.writerow(["Exceedance Probability Curve (OEP / AEP / TVaR, $M)"])
        w.writerow(["Return Period (yr)", "Exceedance Prob (%)", "OEP ($M)", "OEP TVaR ($M)", "AEP ($M)", "AEP TVaR ($M)"])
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
        "Limit ($M)",
        "Premium ($M)",
        "Signed Line",
        "EL ($M)",
        "Expected RIP ($M)",
        "Standalone TVaR 250 ($M)",
        "Euler Co-TVaR 250 ($M)",
        "Div Credit (%)",
        "Marginal ROC (%)",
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
        ])
    w.writerow([])
    w.writerow(["Breadcrumb Trail"])
    w.writerow(["Entity Type", "Entity ID", "Label", "Version", "Content Hash"])
    for b in rollup.manifest.breadcrumb:
        w.writerow([b.entity_type, b.entity_id, b.label, b.version or "", b.content_hash or ""])

    return buf.getvalue()


def build_portfolio_tearsheet_html(rollup: PortfolioRollupResponse) -> str:
    """Render a self-contained, print-to-PDF institutional portfolio tear-sheet."""
    esc = html.escape
    ep_rows = "".join(
        f"<tr><td>1-in-{int(pt.return_period)}</td><td class='num'>{pt.probability * 100.0:.2f}%</td>"
        f"<td class='num'>${pt.oep:.2f}m</td><td class='num'>${pt.oep_tvar:.2f}m</td>"
        f"<td class='num'><b>${pt.aep:.2f}m</b></td><td class='num'><b>${pt.aep_tvar:.2f}m</b></td></tr>"
        for pt in rollup.ep_curve
    )
    def _alloc_el(amount: float | None, missing: bool) -> str:
        if missing or amount is None:
            return "unknown"
        return f"${amount:.2f}m"

    def _alloc_roc(pct: float | None, note: str | None) -> str:
        # A return past six digits is stored as None with note "n/m".
        if pct is None:
            return note or "n/m"
        return f"{pct:.1f}%"

    alloc_rows = "".join(
        f"<tr><td>{esc(r.cedent_name)}</td><td>{esc(r.layer_name)}</td>"
        f"<td>{'Hedge' if r.is_hedge else 'Long'}</td>"
        f"<td class='num'>${r.limit:.1f}m</td><td class='num'>${r.premium:.2f}m</td>"
        f"<td class='num'>{_alloc_el(r.el, r.no_loss_data)}</td><td class='num'>${r.standalone_tvar_250:.2f}m</td>"
        f"<td class='num'><b>${r.euler_cotvar_250:.2f}m</b></td>"
        f"<td class='num'>{r.diversification_credit_pct:.1f}%</td>"
        f"<td class='num'>{_alloc_roc(r.marginal_roc_pct, r.marginal_roc_note)}</td></tr>"
        for r in rollup.layer_allocations
    )
    crumbs = " &rsaquo; ".join(
        f"<span><b>{esc(b.entity_type)}</b>: {esc(b.label)}{' ' + esc(b.version) if b.version else ''}</span>"
        for b in rollup.manifest.breadcrumb
    )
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
<div class="kpis">
  <div class="kpi"><div class="lbl">Mean ROC</div><div class="val">{rollup.mean_roc_pct:.2f}%</div></div>
  <div class="kpi"><div class="lbl">Return on 1-in-250 TVaR</div><div class="val">{rollup.return_on_tvar_pct:.2f}%</div></div>
  <div class="kpi"><div class="lbl">Net / Hedge Prem</div><div class="val">${rollup.net_premium:.2f}m / ${rollup.hedge_premium:.2f}m</div></div>
  <div class="kpi"><div class="lbl">Expected Profit</div><div class="val">${rollup.expected_profit:.2f}m</div></div>
  <div class="kpi"><div class="lbl">1-in-250 TVaR</div><div class="val">${rollup.portfolio_tvar_250:.2f}m</div></div>
  <div class="kpi"><div class="lbl">Fund / Deployed Cap</div><div class="val">${rollup.total_capital:.0f}m / ${rollup.deployed_collateral:.1f}m</div></div>
</div>
<h2>Computed Return Period Losses (OEP / AEP / TVaR)</h2>
<table><thead><tr><th>Return Period</th><th class="num">Exceedance Prob</th><th class="num">OEP</th><th class="num">OEP TVaR</th><th class="num">AEP</th><th class="num">AEP TVaR</th></tr></thead><tbody>{ep_rows}</tbody></table>
<h2>Euler Co-TVaR Marginal Capital Allocation (1-in-250 / 99.6th%)</h2>
<table><thead><tr><th>Cedent</th><th>Layer</th><th>Dir</th><th class="num">Limit</th><th class="num">Premium</th><th class="num">EL</th><th class="num">Standalone TVaR</th><th class="num">Euler Co-TVaR</th><th class="num">Div Credit</th><th class="num">Marginal ROC</th></tr></thead><tbody>{alloc_rows}</tbody></table>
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
    return f"${amount:.{digits}f}m"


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


def build_programme_tearsheet_html(
    programme: ProgrammeDeal,
    dag_eval: DagEvalResponse,
    *,
    rate_line: str | None = None,
) -> str:
    """Render an underwriting committee deal tear-sheet comparing Unadjusted vs Adjusted DAG stats."""
    esc = html.escape
    missing_loss = _programme_nodes_missing_loss(programme)
    unadj = {m.node_id: m for m in dag_eval.views.get("UNADJUSTED", [])}
    adj = dag_eval.views.get("ADJUSTED", [])
    rows = []
    for a in adj:
        u = unadj.get(a.node_id)
        missing = a.node_id in missing_loss
        u_el = u.el if u else 0.0
        delta = "—" if missing else (f"{((a.el - u_el) / u_el * 100.0):+.1f}%" if u_el > 1e-6 else f"{0.0:+.1f}%")
        tvar250 = next((pt.tvar for pt in a.ep_points if abs(pt.return_period - 250.0) < 1e-6), 0.0)
        elr_str = "unknown" if missing else (f"{a.elr * 100.0:.1f}%" if a.elr is not None else "—")
        pricing = a.pricing
        if pricing is not None and pricing.technical_price is not None:
            note = " (not a full technical price)" if pricing.technical_assumptions_unset else ""
            adeq = f"{pricing.rate_adequacy_pct:.1f}%" if pricing.rate_adequacy_pct is not None else "—"
            tech_cells = f"<td class='num'>${pricing.technical_price:.3f}m{esc(note)}</td><td class='num'>{adeq}</td>"
        else:
            tech_cells = "<td class='num'>—</td><td class='num'>—</td>"
        rows.append(
            f"<tr><td>{esc(a.node_label)}</td><td>{esc(a.node_type.value)}</td>"
            f"<td class='num'>{_money_or_unknown(u_el, missing, 3)}</td><td class='num'><b>{_money_or_unknown(a.el, missing, 3)}</b></td>"
            f"<td class='num'>{delta}</td><td class='num'>${a.sd:.3f}m</td>"
            f"<td class='num'>${a.expected_rip:.3f}m</td><td class='num'>${tvar250:.2f}m</td>"
            f"<td class='num'>{elr_str}</td>{tech_cells}</tr>"
        )
    loss_note = (
        "<p class='meta'>A layer with no loss file shows expected loss as unknown. That is not a modelled zero. A loss file whose losses never reach the layer stays at zero.</p>"
        if missing_loss
        else ""
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/>
<title>RoaringLion Deal Paper — {esc(programme.cedent_name)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; color: #0f172a; margin: 28px; font-size: 12px; }}
  .hdr {{ display: flex; justify-content: space-between; border-bottom: 2px solid #0f172a; padding-bottom: 8px; margin-bottom: 14px; }}
  h1 {{ margin: 0; font-size: 18px; }}
  .meta {{ color: #475569; font-size: 11px; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 10px; }}
  th, td {{ border-bottom: 1px solid #e2e8f0; padding: 6px 8px; text-align: left; }}
  th {{ background: #f1f5f9; font-size: 10px; text-transform: uppercase; color: #475569; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  @media print {{ .no-print {{ display: none; }} body {{ margin: 12px; }} }}
</style></head><body>
<div class="no-print"><button onclick="window.print()">Print / Save as PDF</button></div>
<div class="hdr">
  <div><h1>ROARING LION — Underwriting Deal Tear-Sheet</h1>
  <div class="meta">{esc(programme.cedent_name)} — {esc(programme.programme_name)} ({esc(programme.renewal_period)}) · Direction: <b>{'Hedge (Ceded)' if programme.is_hedge else 'Long (Assumed)'}</b> · Status: <b>{esc(programme.status.value)}</b> · UW: {esc(programme.underwriter)} · Broker: {esc(programme.broker)}</div></div>
  <div class="meta">Graph v{dag_eval.graph_version} · Manifest: <code>{esc(dag_eval.manifest.manifest_id)}</code></div>
</div>
{f"<p class='meta'><b>Rate change:</b> {esc(rate_line)}</p>" if rate_line else ""}
<table><thead><tr><th>Node</th><th>Type</th><th class="num">Unadj EL</th><th class="num">Adj EL</th><th class="num">Uplift Δ</th><th class="num">Adj SD</th><th class="num">Exp RIP</th><th class="num">1-in-250 TVaR</th><th class="num">Adj ELR</th><th class="num">Technical price</th><th class="num">Adequacy</th></tr></thead><tbody>{"".join(rows)}</tbody></table>
{loss_note}
<p class="meta">A technical price marked “not a full technical price” has no saved target return, fronting and tax, operating expense, or margin. Those rates are set in Settings. A brokerage stored on the deal is still used.</p>
</body></html>"""
