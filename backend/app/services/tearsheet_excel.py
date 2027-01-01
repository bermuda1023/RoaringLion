"""Formula-driven institutional Excel (.xlsx) Deal Tear-Sheet export.

Produces a transparent, multi-tab underwriting workbook using live Excel formulas
(`SUM`, `IF`, `ABS`, `AND`, `ISNUMBER`, arithmetic ratios, and cross-sheet links)
so underwriters and committee reviewers can audit every calculation directly in Excel:

  1. Executive Summary   — Deal profile, cross-sheet KPI summary, vendor models & notes
  2. Layer Structure     — Active/bound vs excluded canvas layers with Status, Share & live economics formulas
  3. Experience Mix      — Per-layer / per-peril (and region-peril) weights & blended EL reconciliation formulas
  4. Marginal & RoC      — Portfolio RoC (single Collateral row + High->Low tail RPs linked to Marginal table),
                           Standalone EP (High->Low), Marginal Tail Impact (High->Low), Splits & Retro Drag
  5. Model EP YoY (Unadj)— Raw Loss Source Unadjusted OEP/AEP VaR & TVaR (High->Low), Total + By Peril + By Region-Peril
  6. Model EP YoY (Adj)  — Loss Source Adjusted OEP/AEP VaR & TVaR (High->Low), Total + By Peril + By Region-Peril
"""

from __future__ import annotations

import io
from typing import Any, Sequence

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.engine.pricing_link import _node_brokerage_pct
from app.models.deal_analytics import DealAnalyticsResponse
from app.models.domain import DagEvalResponse, GraphNodeSpec, ProgrammeDeal
from app.models.enums import NodeType
from app.services.currency import fx_rate
from app.services.layer_bind import layer_counts_in_bound_totals, layer_status
from app.services.model_yoy_ep import ModelYoyEpResponse, ModelYoyEpSlice, ModelYoyVendorComparison
from app.services.our_share import layer_share, tower_amounts
from app.services.spreadsheet_safety import excel_text_cell

_LAYER_NODE_TYPES = {
    NodeType.OCC_XL,
    NodeType.AGG_XL,
    NodeType.QUOTA_SHARE,
    NodeType.AGG_QUOTA_SHARE,
    NodeType.SURPLUS_SHARE,
    NodeType.ILW_OPTION,
    NodeType.CASCADING_TOWER,
}

# ── Institutional Colour & Typography Palette ──
_NAVY_FILL = PatternFill("solid", fgColor="0F172A")
_SECTION_FILL = PatternFill("solid", fgColor="1E293B")
_SUBHEADER_FILL = PatternFill("solid", fgColor="E2E8F0")
_VENDOR_FILL = PatternFill("solid", fgColor="DBEAFE")
_TOTAL_FILL = PatternFill("solid", fgColor="F1F5F9")
_ZEBRA_FILL = PatternFill("solid", fgColor="F8FAFC")
_WARN_FILL = PatternFill("solid", fgColor="FEF3C7")

_FONT_TITLE = Font(name="Calibri", size=13, bold=True, color="FFFFFF")
_FONT_SUBTITLE = Font(name="Calibri", size=9.5, italic=True, color="CBD5E1")
_FONT_SECTION = Font(name="Calibri", size=10.5, bold=True, color="FFFFFF")
_FONT_HEADER = Font(name="Calibri", size=9.5, bold=True, color="0F172A")
_FONT_INPUT = Font(name="Calibri", size=10, color="1D4ED8")  # Classic financial-model blue for raw inputs
_FONT_FORMULA = Font(name="Calibri", size=10, color="0F172A")  # Black for same-sheet formulas
_FONT_LINK = Font(name="Calibri", size=10, color="047857")  # Green for cross-sheet formula links
_FONT_TEXT = Font(name="Calibri", size=10, color="0F172A")
_FONT_BOLD = Font(name="Calibri", size=10, bold=True, color="0F172A")
_FONT_MUTED = Font(name="Calibri", size=9, italic=True, color="64748B")

_THIN_SIDE = Side(style="thin", color="CBD5E1")
_DARK_SIDE = Side(style="thin", color="0F172A")
_DOUBLE_SIDE = Side(style="double", color="0F172A")

_BORDER_CELL = Border(bottom=Side(style="hair", color="E2E8F0"))
_BORDER_HEADER = Border(top=_DARK_SIDE, bottom=_DARK_SIDE, left=_THIN_SIDE, right=_THIN_SIDE)
_BORDER_TOTAL = Border(top=_DARK_SIDE, bottom=_DOUBLE_SIDE)

_FMT_MONEY_2 = '$#,##0.00"m";-$#,##0.00"m";"$0.00m"'
_FMT_MONEY_3 = '$#,##0.000"m";-$#,##0.000"m";"$0.000m"'
_FMT_MONEY_SIGNED = '+$#,##0.00"m";-$#,##0.00"m";"$0.00m"'
_FMT_PCT_1 = "0.0%"
_FMT_PCT_2 = "0.00%"
_FMT_PCT_SIGNED = "+0.0%;-0.0%;0.0%"
_FMT_BPS_SIGNED = '+0.0" bps";-0.0" bps";"0.0 bps"'
_FMT_RP = '#,##0" yr"'

_ALIGN_LEFT = Alignment(horizontal="left", vertical="center")
_ALIGN_RIGHT = Alignment(horizontal="right", vertical="center")
_ALIGN_CENTER = Alignment(horizontal="center", vertical="center")


def _c(col_idx: int) -> str:
    return get_column_letter(col_idx)


def _write_banner(ws: Any, title: str, subtitle: str, max_col: int = 10) -> int:
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max_col)
    cell = excel_text_cell(ws.cell(row=1, column=1, value=title))
    cell.font = _FONT_TITLE
    cell.fill = _NAVY_FILL
    cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 24

    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=max_col)
    sub = excel_text_cell(ws.cell(row=2, column=1, value=subtitle))
    sub.font = _FONT_SUBTITLE
    sub.fill = _NAVY_FILL
    sub.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 17
    return 4


def _write_section_bar(ws: Any, row: int, title: str, max_col: int) -> int:
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=max_col)
    cell = excel_text_cell(ws.cell(row=row, column=1, value=title))
    cell.font = _FONT_SECTION
    cell.fill = _SECTION_FILL
    cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[row].height = 20
    return row + 1


def _style_header_row(ws: Any, row: int, headers: Sequence[str], num_cols_from: int = 2) -> int:
    for idx, text in enumerate(headers, start=1):
        cell = excel_text_cell(ws.cell(row=row, column=idx, value=text))
        cell.font = _FONT_HEADER
        cell.fill = _SUBHEADER_FILL
        cell.border = _BORDER_HEADER
        cell.alignment = _ALIGN_RIGHT if idx >= num_cols_from else _ALIGN_LEFT
    ws.row_dimensions[row].height = 19
    return row + 1


def _set_cell(
    ws: Any,
    row: int,
    col: int,
    value: Any,
    *,
    num_fmt: str | None = None,
    font: Font | None = None,
    align: Alignment | None = None,
    fill: PatternFill | None = None,
    border: Border | None = None,
    text: bool = False,
) -> Any:
    """Write one cell. Pass ``text=True`` for any value that comes from user data
    (names, labels, ids), so it is stored as text and can never run as a formula."""
    cell = ws.cell(row=row, column=col, value=value)
    if text:
        excel_text_cell(cell)
    if num_fmt:
        cell.number_format = num_fmt
    if font:
        cell.font = font
    if align:
        cell.alignment = align
    if fill:
        cell.fill = fill
    if border:
        cell.border = border
    return cell


def _auto_fit_columns(ws: Any, min_width: float = 11.0, max_width: float = 42.0) -> None:
    widths: dict[int, float] = {}
    for row in ws.iter_rows():
        for cell in row:
            if cell.value is None:
                continue
            val = str(cell.value)
            est = 14.0 if val.startswith("=") else float(len(val)) + 3.0
            col_idx = cell.column
            if est > widths.get(col_idx, 0.0):
                widths[col_idx] = est
    for col_idx, width in widths.items():
        ws.column_dimensions[_c(col_idx)].width = max(min_width, min(max_width, width))


def _node_param_float(params: dict[str, Any], *keys: str, default: float = 0.0) -> float:
    for k in keys:
        v = params.get(k)
        if v is not None:
            try:
                return float(v)
            except (TypeError, ValueError):
                continue
    return default


def _foreign_pricing_feeders(programme: ProgrammeDeal) -> dict[str, str]:
    """Return {layer_node_id: target_contract_id} for layers feeding a PRICING_OUTPUT of another deal."""
    out: dict[str, str] = {}
    nodes_by_id = {n.node_id: n for n in programme.graph.nodes}
    for px in programme.graph.nodes:
        if px.node_type != NodeType.PRICING_OUTPUT:
            continue
        cid = str((px.params or {}).get("contractId") or "").strip()
        if not cid or cid == programme.programme_id:
            continue
        for edge in programme.graph.edges:
            if edge.target == px.node_id and edge.source in nodes_by_id:
                if nodes_by_id[edge.source].node_type in _LAYER_NODE_TYPES:
                    out[edge.source] = cid
    return out


def _effective_layer_share(
    programme: ProgrammeDeal,
    node: GraphNodeSpec | None,
    *,
    counts_in_programme: bool,
) -> float:
    """Resolve the exact display share for a layer without mis-applying programme signed_line to excluded layers."""
    if node is None:
        return 0.0
    params = node.params or {}
    if not counts_in_programme:
        # Excluded / unplaced / non-bound layer on a bound deal: only show an explicit stored share, else 0%.
        if node.node_type == NodeType.CASCADING_TOWER:
            layers = [l for l in (params.get("layers") or []) if isinstance(l, dict)]
            if layers:
                raw = _node_param_float(layers[0], "placedShare", "signedLine", default=-1.0)
                return max(0.0, raw) if raw >= 0 else 0.0
        raw = _node_param_float(params, "placedShare", "signedLine", default=-1.0)
        return max(0.0, raw) if raw >= 0 else 0.0
    share, _, _ = layer_share(programme, node)
    return float(share) if share is not None else 0.0


def _metrics_at_row_line(programme: ProgrammeDeal, node: GraphNodeSpec | None, m: Any) -> Any:
    """A node's figures in the programme's currency.

    A Pricing Output linked to a deal in another currency states its technical price in that
    currency."""
    if node is not None and node.node_type in _LAYER_NODE_TYPES:
        return m
    px = m.pricing
    if px is not None and px.technical_price is not None and px.currency and px.currency != programme.currency:
        rate = fx_rate(px.currency, programme.currency)
        return m.model_copy(update={"pricing": px.model_copy(update={"technical_price": px.technical_price * rate})})
    return m


def _limit_100_for_node(node: GraphNodeSpec | None) -> float:
    if node is None:
        return 0.0
    params = node.params or {}
    if node.node_type == NodeType.CASCADING_TOWER:
        return sum(
            _node_param_float(l, "occLimit", "limit", default=0.0)
            for l in (params.get("layers") or [])
            if isinstance(l, dict)
        )
    if node.node_type in (NodeType.OCC_XL, NodeType.ILW_OPTION):
        return _node_param_float(params, "occLimit", "limit", default=0.0)
    if node.node_type == NodeType.AGG_XL:
        return _node_param_float(params, "aggLimit", "limit", default=0.0)
    return _node_param_float(params, "limit", "occLimit", "aggLimit", default=0.0)


def _attachment_for_node(node: GraphNodeSpec | None) -> float:
    if node is None:
        return 0.0
    params = node.params or {}
    if node.node_type == NodeType.CASCADING_TOWER:
        layers = [l for l in (params.get("layers") or []) if isinstance(l, dict)]
        return _node_param_float(layers[0], "occAttachment", "attachment", default=0.0) if layers else 0.0
    if node.node_type == NodeType.AGG_XL:
        return _node_param_float(params, "aggRetention", "aggAttachment", "attachment", default=0.0)
    return _node_param_float(params, "occAttachment", "attachment", default=0.0)


def _premium_100_for_node(node: GraphNodeSpec | None) -> float:
    if node is None:
        return 0.0
    params = node.params or {}
    if node.node_type == NodeType.CASCADING_TOWER:
        return sum(
            _node_param_float(l, "depositPremium", "premium", default=0.0)
            for l in (params.get("layers") or [])
            if isinstance(l, dict)
        )
    return _node_param_float(params, "depositPremium", "premium", default=0.0)


def _slice_for(
    vc: ModelYoyVendorComparison,
    side: str,
    kind: str,
    key: str,
) -> ModelYoyEpSlice | None:
    yr = vc.current if side == "current" else vc.prior
    if yr is None:
        return None
    if kind == "TOTAL":
        return yr.total
    lst = yr.by_peril if kind == "PERIL" else yr.by_region_peril
    for s in lst:
        if s.key == key:
            return s
    return None


def _ep_point_val(sl: ModelYoyEpSlice | None, rp: float, field_name: str) -> float | None:
    if sl is None:
        return None
    for pt in sl.ep_points:
        if abs(float(pt.return_period) - float(rp)) < 1e-4:
            return float(getattr(pt, field_name))
    return None


def _write_yoy_ep_table(
    ws: Any,
    start_row: int,
    *,
    section_title: str,
    yoy: ModelYoyEpResponse,
    kind: str,
    slice_key: str,
    metric_field: str,  # "oep" | "oep_tvar" | "aep" | "aep_tvar"
) -> int:
    has_prior = bool(yoy.prior_programme_id)
    vendors = yoy.vendors
    if not vendors:
        return start_row

    cols_per_vendor = 4 if has_prior else 1
    show_cross = len(vendors) == 2
    total_cols = 2 + len(vendors) * cols_per_vendor + (2 if show_cross else 0)

    r = _write_section_bar(ws, start_row, section_title, total_cols)

    # Row 1 of header: Vendor group banners
    _set_cell(ws, r, 1, "Return Period", font=_FONT_HEADER, fill=_SUBHEADER_FILL, align=_ALIGN_LEFT, border=_BORDER_HEADER)
    _set_cell(ws, r, 2, "Exceed. Prob.", font=_FONT_HEADER, fill=_SUBHEADER_FILL, align=_ALIGN_RIGHT, border=_BORDER_HEADER)
    col = 3
    vendor_cur_cols: list[int] = []
    for vc in vendors:
        vendor_cur_cols.append(col)
        if has_prior:
            ws.merge_cells(start_row=r, start_column=col, end_row=r, end_column=col + 3)
            label = f"{vc.vendor}"
            if vc.current and not vc.prior:
                label += f" (no {yoy.prior_treaty_year or 'prior'} run)"
            elif not vc.current and vc.prior:
                label += " (prior only)"
            for cc in range(col, col + 4):
                _set_cell(
                    ws,
                    r,
                    cc,
                    label if cc == col else None,
                    font=_FONT_HEADER,
                    fill=_VENDOR_FILL,
                    align=_ALIGN_CENTER,
                    border=_BORDER_HEADER,
                    text=True,
                )
            col += 4
        else:
            _set_cell(
                ws,
                r,
                col,
                f"{vc.vendor} ({yoy.treaty_year})",
                font=_FONT_HEADER,
                fill=_VENDOR_FILL,
                align=_ALIGN_RIGHT,
                border=_BORDER_HEADER,
                text=True,
            )
            col += 1
    cross_start_col = col
    if show_cross:
        ws.merge_cells(start_row=r, start_column=col, end_row=r, end_column=col + 1)
        cross_lbl = f"{vendors[1].vendor} vs {vendors[0].vendor} ({yoy.treaty_year})"
        _set_cell(ws, r, col, cross_lbl, font=_FONT_HEADER, fill=_SUBHEADER_FILL, align=_ALIGN_CENTER, border=_BORDER_HEADER, text=True)
        _set_cell(ws, r, col + 1, None, font=_FONT_HEADER, fill=_SUBHEADER_FILL, align=_ALIGN_CENTER, border=_BORDER_HEADER)
    ws.row_dimensions[r].height = 19
    r += 1

    if has_prior or show_cross:
        _set_cell(ws, r, 1, "(High → Low)", font=_FONT_MUTED, fill=_SUBHEADER_FILL, align=_ALIGN_LEFT, border=_BORDER_HEADER)
        _set_cell(ws, r, 2, "= 1 / RP", font=_FONT_MUTED, fill=_SUBHEADER_FILL, align=_ALIGN_RIGHT, border=_BORDER_HEADER)
        col = 3
        for _ in vendors:
            if has_prior:
                for sub_lbl in (str(yoy.treaty_year), str(yoy.prior_treaty_year or "Prior"), "YoY $ Δ", "YoY % Δ"):
                    _set_cell(ws, r, col, sub_lbl, font=_FONT_HEADER, fill=_SUBHEADER_FILL, align=_ALIGN_RIGHT, border=_BORDER_HEADER, text=True)
                    col += 1
            else:
                _set_cell(ws, r, col, "$M", font=_FONT_HEADER, fill=_SUBHEADER_FILL, align=_ALIGN_RIGHT, border=_BORDER_HEADER)
                col += 1
        if show_cross:
            _set_cell(ws, r, col, "$ Δ", font=_FONT_HEADER, fill=_SUBHEADER_FILL, align=_ALIGN_RIGHT, border=_BORDER_HEADER)
            _set_cell(ws, r, col + 1, "% Δ", font=_FONT_HEADER, fill=_SUBHEADER_FILL, align=_ALIGN_RIGHT, border=_BORDER_HEADER)
        ws.row_dimensions[r].height = 18
        r += 1

    # AAL row (pinned at top)
    _set_cell(ws, r, 1, "AAL", font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_LEFT, border=_BORDER_TOTAL)
    _set_cell(ws, r, 2, "Mean", font=_FONT_MUTED, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
    col = 3
    for vc in vendors:
        cur_s = _slice_for(vc, "current", kind, slice_key)
        pri_s = _slice_for(vc, "prior", kind, slice_key)
        cur_val = cur_s.aal if cur_s is not None else None
        pri_val = pri_s.aal if pri_s is not None else None
        if has_prior:
            c_cur, c_pri = _c(col), _c(col + 1)
            _set_cell(ws, r, col, cur_val, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
            _set_cell(ws, r, col + 1, pri_val, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
            _set_cell(
                ws,
                r,
                col + 2,
                f'=IF(AND(ISNUMBER({c_cur}{r}),ISNUMBER({c_pri}{r})),{c_cur}{r}-{c_pri}{r},"")',
                num_fmt=_FMT_MONEY_SIGNED,
                font=_FONT_FORMULA,
                fill=_TOTAL_FILL,
                align=_ALIGN_RIGHT,
                border=_BORDER_TOTAL,
            )
            _set_cell(
                ws,
                r,
                col + 3,
                f'=IF(AND(ISNUMBER({c_cur}{r}),ISNUMBER({c_pri}{r})),IF({c_pri}{r}=0,IF({c_cur}{r}=0,0,""),({c_cur}{r}-{c_pri}{r})/{c_pri}{r}),"")',
                num_fmt=_FMT_PCT_SIGNED,
                font=_FONT_FORMULA,
                fill=_TOTAL_FILL,
                align=_ALIGN_RIGHT,
                border=_BORDER_TOTAL,
            )
            col += 4
        else:
            _set_cell(ws, r, col, cur_val, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
            col += 1
    if show_cross:
        v0_c, v1_c = _c(vendor_cur_cols[0]), _c(vendor_cur_cols[1])
        _set_cell(
            ws,
            r,
            cross_start_col,
            f'=IF(AND(ISNUMBER({v1_c}{r}),ISNUMBER({v0_c}{r})),{v1_c}{r}-{v0_c}{r},"")',
            num_fmt=_FMT_MONEY_SIGNED,
            font=_FONT_FORMULA,
            fill=_TOTAL_FILL,
            align=_ALIGN_RIGHT,
            border=_BORDER_TOTAL,
        )
        _set_cell(
            ws,
            r,
            cross_start_col + 1,
            f'=IF(AND(ISNUMBER({v1_c}{r}),ISNUMBER({v0_c}{r})),IF({v0_c}{r}=0,"",({v1_c}{r}-{v0_c}{r})/{v0_c}{r}),"")',
            num_fmt=_FMT_PCT_SIGNED,
            font=_FONT_FORMULA,
            fill=_TOTAL_FILL,
            align=_ALIGN_RIGHT,
            border=_BORDER_TOTAL,
        )
    r += 1

    # Return period rows sorted High → Low
    rps_desc = sorted(yoy.return_periods, reverse=True)
    for idx, rp in enumerate(rps_desc):
        row_fill = _ZEBRA_FILL if idx % 2 == 1 else None
        _set_cell(ws, r, 1, float(rp), num_fmt=_FMT_RP, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_LEFT, border=_BORDER_CELL)
        _set_cell(ws, r, 2, f"=IF(A{r}>0,1/A{r},0)", num_fmt=_FMT_PCT_2, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        col = 3
        for vc in vendors:
            cur_s = _slice_for(vc, "current", kind, slice_key)
            pri_s = _slice_for(vc, "prior", kind, slice_key)
            cur_val = _ep_point_val(cur_s, rp, metric_field)
            pri_val = _ep_point_val(pri_s, rp, metric_field)
            if has_prior:
                c_cur, c_pri = _c(col), _c(col + 1)
                _set_cell(ws, r, col, cur_val, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                _set_cell(ws, r, col + 1, pri_val, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                _set_cell(
                    ws,
                    r,
                    col + 2,
                    f'=IF(AND(ISNUMBER({c_cur}{r}),ISNUMBER({c_pri}{r})),{c_cur}{r}-{c_pri}{r},"")',
                    num_fmt=_FMT_MONEY_SIGNED,
                    font=_FONT_FORMULA,
                    fill=row_fill,
                    align=_ALIGN_RIGHT,
                    border=_BORDER_CELL,
                )
                _set_cell(
                    ws,
                    r,
                    col + 3,
                    f'=IF(AND(ISNUMBER({c_cur}{r}),ISNUMBER({c_pri}{r})),IF({c_pri}{r}=0,IF({c_cur}{r}=0,0,""),({c_cur}{r}-{c_pri}{r})/{c_pri}{r}),"")',
                    num_fmt=_FMT_PCT_SIGNED,
                    font=_FONT_FORMULA,
                    fill=row_fill,
                    align=_ALIGN_RIGHT,
                    border=_BORDER_CELL,
                )
                col += 4
            else:
                _set_cell(ws, r, col, cur_val, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                col += 1
        if show_cross:
            v0_c, v1_c = _c(vendor_cur_cols[0]), _c(vendor_cur_cols[1])
            _set_cell(
                ws,
                r,
                cross_start_col,
                f'=IF(AND(ISNUMBER({v1_c}{r}),ISNUMBER({v0_c}{r})),{v1_c}{r}-{v0_c}{r},"")',
                num_fmt=_FMT_MONEY_SIGNED,
                font=_FONT_FORMULA,
                fill=row_fill,
                align=_ALIGN_RIGHT,
                border=_BORDER_CELL,
            )
            _set_cell(
                ws,
                r,
                cross_start_col + 1,
                f'=IF(AND(ISNUMBER({v1_c}{r}),ISNUMBER({v0_c}{r})),IF({v0_c}{r}=0,"",({v1_c}{r}-{v0_c}{r})/{v0_c}{r}),"")',
                num_fmt=_FMT_PCT_SIGNED,
                font=_FONT_FORMULA,
                fill=row_fill,
                align=_ALIGN_RIGHT,
                border=_BORDER_CELL,
            )
        r += 1
    return r + 2


def _populate_model_ep_sheet(
    ws: Any,
    programme: ProgrammeDeal,
    yoy: ModelYoyEpResponse | None,
    view_label: str,
) -> None:
    title = f"ROARING LION — Model Comparison Year-over-Year EP ({view_label})"
    prior_note = (
        f"{yoy.treaty_year} vs {yoy.prior_treaty_year or 'Prior'} ({yoy.prior_programme_name or yoy.prior_programme_id})"
        if yoy and yoy.prior_programme_id
        else f"{programme.treaty_year} (No linked prior year)"
    )
    node_note = f"Node: {yoy.selected_node_label}" if yoy and yoy.selected_node_label else "Node: Loss Source"
    r = _write_banner(ws, title, f"{programme.cedent_name} — {programme.programme_name} · {prior_note} · {node_note} · 100% Basis ({programme.currency} M)", max_col=12)

    if yoy is None or not yoy.vendors:
        _set_cell(ws, r, 1, "No active cat model runs available for this view.", font=_FONT_MUTED)
        _auto_fit_columns(ws)
        return

    r = _write_yoy_ep_table(ws, r, section_title=f"All Perils — OEP VaR ({view_label}, 100% Basis)", yoy=yoy, kind="TOTAL", slice_key="TOTAL", metric_field="oep")
    r = _write_yoy_ep_table(ws, r, section_title=f"All Perils — OEP TVaR ({view_label}, 100% Basis)", yoy=yoy, kind="TOTAL", slice_key="TOTAL", metric_field="oep_tvar")
    r = _write_yoy_ep_table(ws, r, section_title=f"All Perils — AEP VaR ({view_label}, 100% Basis)", yoy=yoy, kind="TOTAL", slice_key="TOTAL", metric_field="aep")
    r = _write_yoy_ep_table(ws, r, section_title=f"All Perils — AEP TVaR ({view_label}, 100% Basis)", yoy=yoy, kind="TOTAL", slice_key="TOTAL", metric_field="aep_tvar")

    for p in yoy.all_perils:
        p_lbl = yoy.peril_labels.get(p, p)
        heading = f"Peril: {p} ({p_lbl}) — OEP VaR ({view_label})" if p_lbl != p else f"Peril: {p} — OEP VaR ({view_label})"
        r = _write_yoy_ep_table(ws, r, section_title=heading, yoy=yoy, kind="PERIL", slice_key=p, metric_field="oep")

    for rp_key in yoy.all_region_perils:
        r = _write_yoy_ep_table(ws, r, section_title=f"Region-Peril: {rp_key} — OEP VaR ({view_label})", yoy=yoy, kind="REGION_PERIL", slice_key=rp_key, metric_field="oep")

    ws.freeze_panes = "C4"
    _auto_fit_columns(ws)


def _currency_number_format(fmt: str, prefix: str) -> str:
    """Swap the dollar sign in an Excel number format for another currency prefix.

    A dollar sign outside quotes becomes a quoted literal. Inside quotes it is plain text.
    """
    out: list[str] = []
    in_quotes = False
    for ch in fmt:
        if ch == '"':
            in_quotes = not in_quotes
            out.append(ch)
        elif ch == "$":
            out.append(prefix if in_quotes else f'"{prefix}"')
        else:
            out.append(ch)
    return "".join(out)


def _print_in_currency(wb: Any, currency: str | None) -> None:
    """Print amounts in the programme's currency. A USD workbook is left exactly as built."""
    from app.services.currency import money_prefix, normalise_currency

    code = normalise_currency(currency) or "USD"
    if code == "USD":
        return
    prefix = money_prefix(code)
    labels = {
        "$M": f"{code} M",
        "YoY $ Δ": f"YoY {code} Δ",
        "$ Δ": f"{code} Δ",
        "Cost / $1 EL": f"Cost / {prefix}1 EL",
    }
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                fmt = cell.number_format
                if isinstance(fmt, str) and "$" in fmt:
                    cell.number_format = _currency_number_format(fmt, prefix)
                value = cell.value
                if isinstance(value, str) and value in labels:
                    cell.value = labels[value]


def build_programme_tearsheet_excel(
    programme: ProgrammeDeal,
    dag_eval: DagEvalResponse,
    *,
    rate_line: str | None = None,
    deal_analytics: DealAnalyticsResponse | None = None,
    experience_fits: Sequence[Any] | None = None,
    model_yoy_unadj: ModelYoyEpResponse | None = None,
    model_yoy_adj: ModelYoyEpResponse | None = None,
) -> bytes:
    """Build a multi-tab, formula-driven .xlsx underwriting Deal Tear-Sheet."""
    wb = openpyxl.Workbook()
    ws_exec = wb.active
    ws_exec.title = "Executive Summary"
    ws_layers = wb.create_sheet("Layer Structure")
    ws_mix = wb.create_sheet("Experience Mix")
    ws_marg = wb.create_sheet("Marginal & RoC")
    ws_yoy_u = wb.create_sheet("Model EP YoY (Unadj)")
    ws_yoy_a = wb.create_sheet("Model EP YoY (Adj)")

    for sheet in (ws_exec, ws_layers, ws_mix, ws_marg, ws_yoy_u, ws_yoy_a):
        sheet.views.sheetView[0].showGridLines = True

    is_hedge = bool(programme.is_hedge)
    graph_nodes_by_id = {n.node_id: n for n in programme.graph.nodes}
    foreign_feeders = _foreign_pricing_feeders(programme)

    # ═══════════════════════════════════════════════════════════════════════
    # TAB 2: LAYER STRUCTURE & DAG (Active/Bound layers separated from excluded/exploratory layers)
    # ═══════════════════════════════════════════════════════════════════════
    layer_headers = [
        "Node",
        "Type",
        "Status",
        "In Rollup",
        "Limit 100%",
        "Attachment",
        "Our Share",
        "Our Limit",
        "Prem 100%",
        "Our Prem",
        "Brok %",
        "Our Brok",
        "ROL",
        "Unadj EL",
        "Adj EL",
        "Uplift Δ",
        "Exp RIP",
        "Adj SD",
        "1-in-250 TVaR",
        "LOL",
        "Adj ELR",
        "Exp Profit",
        "Tech Price",
        "Adequacy",
    ]
    n_lcols = len(layer_headers)
    r = _write_banner(
        ws_layers,
        f"ROARING LION — Layer Structure & DAG Statistics ({programme.currency} M)",
        f"{programme.cedent_name} — {programme.programme_name} ({programme.renewal_period}) · Graph v{dag_eval.graph_version} · Manifest {dag_eval.manifest.manifest_id}",
        max_col=n_lcols,
    )

    unadj_map = {m.node_id: m for m in dag_eval.views.get("UNADJUSTED", [])}
    adj_list = dag_eval.views.get("ADJUSTED", [])

    active_layer_nodes: list[Any] = []
    excluded_layer_nodes: list[tuple[Any, str]] = []
    supporting_nodes: list[Any] = []

    from app.engine.pricing_link import pricing_wired_layer_ids

    wired_layer_ids = pricing_wired_layer_ids(programme.graph, programme.programme_id)
    deal_no_loss = bool(getattr(deal_analytics, "no_loss_data", False)) or (
        not str(getattr(programme, "sim_set_id", "") or "").strip()
        and not any(
            n.node_type in (NodeType.PORTFOLIO_ROLLUP, NodeType.INDUSTRY_INDEX_SOURCE)
            for n in programme.graph.nodes
        )
    )

    for a in adj_list:
        if a.node_type not in _LAYER_NODE_TYPES:
            supporting_nodes.append(a)
            continue
        gnode = graph_nodes_by_id.get(a.node_id)
        params = (gnode.params if gnode is not None else {}) or {}
        foreign_cid = foreign_feeders.get(a.node_id)
        if foreign_cid:
            excluded_layer_nodes.append((a, f"Linked to {foreign_cid}"))
            continue
        counts = layer_counts_in_bound_totals(programme.status, params)
        if not counts:
            st = layer_status(params, programme.status).value
            excluded_layer_nodes.append((a, f"Excluded ({st})"))
            continue
        # Respect explicit pricing links on open deals too so unlinked canvas layers stay out of totals (`H-15.1`).
        if wired_layer_ids is not None and a.node_id not in wired_layer_ids:
            excluded_layer_nodes.append((a, "Unlinked canvas layer"))
            continue
        active_layer_nodes.append(a)

    def _write_layer_row(row_idx: int, a: Any, *, is_layer: bool, counts_in_prog: bool, status_text: str, rollup_note: str, zebra: bool) -> None:
        gnode = graph_nodes_by_id.get(a.node_id)
        a = _metrics_at_row_line(programme, gnode, a)
        u = unadj_map.get(a.node_id)
        u = _metrics_at_row_line(programme, gnode, u) if u else None
        u_el = float(u.el) if u else 0.0
        a_el = float(a.el)
        tvar250 = next((float(pt.tvar) for pt in a.ep_points if abs(pt.return_period - 250.0) < 1e-6), 0.0)
        tech_price = float(a.pricing.technical_price) if (a.pricing and a.pricing.technical_price is not None) else None
        lim_100 = _limit_100_for_node(gnode) if is_layer else None
        att_100 = _attachment_for_node(gnode) if is_layer else None
        share = _effective_layer_share(programme, gnode, counts_in_programme=counts_in_prog) if is_layer else None
        prem_100 = _premium_100_for_node(gnode) if is_layer else None
        brok_pct = (
            _node_brokerage_pct(
                gnode,
                is_hedge=is_hedge,
                default_brokerage=float(getattr(programme, "brokerage_pct", 0.0) or 0.0),
            )
            if is_layer
            else None
        )
        # A tower with its tranches on their own lines: our premium is summed per tranche.
        tower = tower_amounts(programme, gnode) if is_layer and counts_in_prog else None
        our_prem = f"=I{row_idx}*G{row_idx}" if tower is None else round(tower[2], 6)
        row_fill = _WARN_FILL if (is_layer and not counts_in_prog) else (_ZEBRA_FILL if zebra else None)

        # If a layer is excluded with 0% share, keep its 100% terms visible while showing 0% share & $0 Our Limit/Prem
        _set_cell(ws_layers, row_idx, 1, a.node_label, font=_FONT_BOLD if is_layer else _FONT_TEXT, fill=row_fill, align=_ALIGN_LEFT, border=_BORDER_CELL, text=True)
        _set_cell(ws_layers, row_idx, 2, a.node_type.value, font=_FONT_MUTED, fill=row_fill, align=_ALIGN_LEFT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 3, status_text, font=_FONT_BOLD if status_text == "BOUND" else _FONT_MUTED, fill=row_fill, align=_ALIGN_CENTER, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 4, rollup_note, font=_FONT_TEXT if counts_in_prog else _FONT_MUTED, fill=row_fill, align=_ALIGN_CENTER, border=_BORDER_CELL, text=True)
        _set_cell(ws_layers, row_idx, 5, lim_100, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 6, att_100, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 7, share, num_fmt=_FMT_PCT_1, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 8, f"=E{row_idx}*G{row_idx}" if is_layer else None, num_fmt=_FMT_MONEY_2, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 9, prem_100, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 10, our_prem if is_layer else None, num_fmt=_FMT_MONEY_2, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 11, brok_pct, num_fmt=_FMT_PCT_1, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 12, f"=J{row_idx}*K{row_idx}" if is_layer else None, num_fmt=_FMT_MONEY_2, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 13, f"=IF(E{row_idx}>0,I{row_idx}/E{row_idx},0)" if is_layer else None, num_fmt=_FMT_PCT_2, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        if deal_no_loss:
            # Never fabricate $0.000m EL or 100%-net-premium profit when no loss file is loaded (`H-15.1`).
            for c_blank in range(14, 25):
                _set_cell(ws_layers, row_idx, c_blank, "n/a" if c_blank in (14, 15, 22) else None, font=_FONT_MUTED, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            return
        _set_cell(ws_layers, row_idx, 14, round(u_el, 4), num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 15, round(a_el, 4), num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 16, f"=IF(N{row_idx}>0,(O{row_idx}-N{row_idx})/N{row_idx},0)", num_fmt=_FMT_PCT_SIGNED, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 17, round(float(a.expected_rip), 4), num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 18, round(float(a.sd), 4), num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 19, round(tvar250, 4), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 20, f"=IF(H{row_idx}>0,O{row_idx}/H{row_idx},0)" if is_layer else None, num_fmt=_FMT_PCT_2, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 21, f"=IF(J{row_idx}>0,O{row_idx}/J{row_idx},0)" if is_layer else None, num_fmt=_FMT_PCT_1, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        profit_formula = (f"=O{row_idx}-J{row_idx}-Q{row_idx}" if is_hedge else f"=J{row_idx}-L{row_idx}+Q{row_idx}-O{row_idx}") if is_layer else None
        _set_cell(ws_layers, row_idx, 22, profit_formula, num_fmt=_FMT_MONEY_2, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 23, round(tech_price, 4) if tech_price is not None else None, num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_layers, row_idx, 24, f'=IF(ISNUMBER(W{row_idx}),IF(W{row_idx}>0,J{row_idx}/W{row_idx},""),"")' if is_layer else None, num_fmt=_FMT_PCT_1, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)

    # Section 1: Active / Bound Programme Layers (included in totals)
    r = _write_section_bar(ws_layers, r, "1. Active / Bound Programme Layers (Included in Programme Totals & Rollup)", n_lcols)
    r = _style_header_row(ws_layers, r, layer_headers, num_cols_from=5)
    layer_tot_row: int | None = None
    layer_start_row: int | None = None
    layer_end_row: int | None = None
    if active_layer_nodes:
        s_r = r
        for idx, a in enumerate(active_layer_nodes):
            gnode = graph_nodes_by_id.get(a.node_id)
            st = layer_status((gnode.params if gnode else {}) or {}, programme.status).value
            _write_layer_row(r, a, is_layer=True, counts_in_prog=True, status_text=st, rollup_note="YES", zebra=idx % 2 == 1)
            r += 1
        e_r = r - 1
        layer_start_row = s_r
        layer_end_row = e_r
        tot_r = r
        _set_cell(ws_layers, tot_r, 1, "TOTAL PROGRAMME LAYERS", font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_LEFT, border=_BORDER_TOTAL)
        _set_cell(ws_layers, tot_r, 2, f"{len(active_layer_nodes)} active", font=_FONT_MUTED, fill=_TOTAL_FILL, align=_ALIGN_LEFT, border=_BORDER_TOTAL)
        _set_cell(ws_layers, tot_r, 3, programme.status.value, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_CENTER, border=_BORDER_TOTAL)
        _set_cell(ws_layers, tot_r, 4, "Included", font=_FONT_MUTED, fill=_TOTAL_FILL, align=_ALIGN_CENTER, border=_BORDER_TOTAL)
        for col_i, fmt in (
            (5, _FMT_MONEY_2),
            (8, _FMT_MONEY_2),
            (9, _FMT_MONEY_2),
            (10, _FMT_MONEY_2),
            (12, _FMT_MONEY_2),
            (14, _FMT_MONEY_3),
            (15, _FMT_MONEY_3),
            (17, _FMT_MONEY_3),
            (22, _FMT_MONEY_2),
            (23, _FMT_MONEY_3),
        ):
            col_l = _c(col_i)
            _set_cell(ws_layers, tot_r, col_i, f"=SUM({col_l}{s_r}:{col_l}{e_r})", num_fmt=fmt, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
        for empty_c in (6, 18, 19):
            _set_cell(ws_layers, tot_r, empty_c, None, fill=_TOTAL_FILL, border=_BORDER_TOTAL)
        _set_cell(ws_layers, tot_r, 7, f"=IF(E{tot_r}>0,H{tot_r}/E{tot_r},0)", num_fmt=_FMT_PCT_1, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
        _set_cell(ws_layers, tot_r, 11, f"=IF(J{tot_r}>0,L{tot_r}/J{tot_r},0)", num_fmt=_FMT_PCT_1, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
        _set_cell(ws_layers, tot_r, 13, f"=IF(E{tot_r}>0,I{tot_r}/E{tot_r},0)", num_fmt=_FMT_PCT_2, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
        _set_cell(ws_layers, tot_r, 16, f"=IF(N{tot_r}>0,(O{tot_r}-N{tot_r})/N{tot_r},0)", num_fmt=_FMT_PCT_SIGNED, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
        _set_cell(ws_layers, tot_r, 20, f"=IF(H{tot_r}>0,O{tot_r}/H{tot_r},0)", num_fmt=_FMT_PCT_2, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
        _set_cell(ws_layers, tot_r, 21, f"=IF(J{tot_r}>0,O{tot_r}/J{tot_r},0)", num_fmt=_FMT_PCT_1, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
        _set_cell(ws_layers, tot_r, 24, f'=IF(W{tot_r}>0,J{tot_r}/W{tot_r},"")', num_fmt=_FMT_PCT_1, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
        layer_tot_row = tot_r
        r += 2
    else:
        _set_cell(ws_layers, r, 1, "No active/bound layers on this programme.", font=_FONT_MUTED)
        r += 2

    # Section 2: Excluded / Non-Bound / Exploratory Layers on Canvas (shown for transparency, NOT in totals)
    if excluded_layer_nodes:
        r = _write_section_bar(ws_layers, r, "2. Other Layers on Structuring Canvas (Not Bound / Excluded from Programme Totals)", n_lcols)
        r = _style_header_row(ws_layers, r, layer_headers, num_cols_from=5)
        for idx, (a, reason) in enumerate(excluded_layer_nodes):
            gnode = graph_nodes_by_id.get(a.node_id)
            st = layer_status((gnode.params if gnode else {}) or {}, programme.status).value
            _write_layer_row(r, a, is_layer=True, counts_in_prog=False, status_text=st, rollup_note=reason, zebra=idx % 2 == 1)
            r += 1
        r += 1

    # Section 3: Supporting Upstream DAG Nodes
    if supporting_nodes:
        sec_num = 3 if excluded_layer_nodes else 2
        r = _write_section_bar(ws_layers, r, f"{sec_num}. Upstream / Supporting DAG Nodes (Loss Sources, Filters & Outputs)", n_lcols)
        r = _style_header_row(ws_layers, r, layer_headers, num_cols_from=5)
        for idx, a in enumerate(supporting_nodes):
            _write_layer_row(r, a, is_layer=False, counts_in_prog=False, status_text="—", rollup_note="—", zebra=idx % 2 == 1)
            r += 1

    ws_layers.freeze_panes = "E6"
    _auto_fit_columns(ws_layers)

    # ═══════════════════════════════════════════════════════════════════════
    # TAB 3: EXPERIENCE MIX (100% Basis Blending Audit with Live Formulas)
    # ═══════════════════════════════════════════════════════════════════════
    fits_list = list(experience_fits or [])
    extra_vendors: list[str] = []
    primary_vendor_lbl = "Primary"
    for f in fits_list:
        pv = str(getattr(f, "primary_vendor", "") or "").strip().upper()
        if pv and primary_vendor_lbl == "Primary":
            primary_vendor_lbl = pv
        for em in getattr(f, "extra_models", None) or []:
            ev = str(getattr(em, "vendor", "") or "").strip().upper()
            if ev and ev not in extra_vendors and ev != pv:
                extra_vendors.append(ev)

    mix_headers = [
        "Layer",
        "Peril / RP",
        "Rollup Base EL",
        f"{primary_vendor_lbl} Unadj EL",
        f"{primary_vendor_lbl} Unadj Wt",
        f"{primary_vendor_lbl} Adj EL",
        f"{primary_vendor_lbl} Adj Wt",
    ]
    for ev in extra_vendors:
        mix_headers.extend([f"{ev} Unadj EL", f"{ev} Unadj Wt", f"{ev} Adj EL", f"{ev} Adj Wt"])
    mix_headers.extend(["Burn EL", "Burn Wt", "Pareto EL", "Pareto Wt", "Total Wt", "Active?", "Blended EL (100%)", "Mix Δ vs Base"])

    mr = _write_banner(
        ws_mix,
        f"ROARING LION — Experience Mix Blending Audit (100% Basis, {programme.currency} M)",
        f"{programme.cedent_name} — {programme.programme_name} · Every Blended EL and Delta cell is a live Excel formula",
        max_col=len(mix_headers),
    )
    if not fits_list:
        _set_cell(ws_mix, mr, 1, "No saved Experience Mix weights on this programme (all perils default to 100% Adjusted cat model).", font=_FONT_MUTED)
        _auto_fit_columns(ws_mix)
    else:
        mr = _write_section_bar(ws_mix, mr, "Saved Per-Layer / Per-Peril Weights & Blended Expected Loss Reconciliation", len(mix_headers))
        mr = _style_header_row(ws_mix, mr, mix_headers, num_cols_from=3)
        node_label_map = {n.node_id: n.label for n in programme.graph.nodes}
        sorted_fits = sorted(
            fits_list,
            key=lambda x: (str(x.layer_id), 1 if "-" in str(x.peril) else 0, str(x.peril)),
        )
        mix_start_r = mr

        def _norm_p(code: str) -> str:
            p = str(code or "").strip().upper()
            if p == "SCS":
                return "CS"
            if p == "FR":
                return "WF"
            return p

        # Pre-map excel row numbers of hyphenated child Region-Peril rows per (layer_id, parent_peril)
        # so parent peril rows dynamically switch to "RP OVERRIDE" when any child row sums to 100%.
        rp_child_rows_by_parent: dict[tuple[str, str], list[int]] = {}
        for idx, f in enumerate(sorted_fits):
            p_str = str(f.peril or "").strip().upper()
            if "-" in p_str:
                parent_code = _norm_p(p_str.rsplit("-", 1)[-1])
                rp_child_rows_by_parent.setdefault((str(f.layer_id), parent_code), []).append(mix_start_r + idx)

        for idx, f in enumerate(sorted_fits):
            row_fill = _ZEBRA_FILL if idx % 2 == 1 else None
            p_str = str(f.peril or "").strip().upper()
            is_rp = "-" in p_str
            child_rows = [] if is_rp else rp_child_rows_by_parent.get((str(f.layer_id), _norm_p(p_str)), [])
            base_el = (
                f.rollup_baseline_el_100_m
                if getattr(f, "rollup_baseline_el_100_m", None) is not None
                else f.cat_model_el_100_m
            )
            _set_cell(ws_mix, mr, 1, node_label_map.get(f.layer_id, f.layer_id), font=_FONT_BOLD, fill=row_fill, align=_ALIGN_LEFT, border=_BORDER_CELL, text=True)
            _set_cell(ws_mix, mr, 2, f"  ↳ {p_str}" if is_rp else p_str, font=_FONT_MUTED if is_rp else _FONT_BOLD, fill=row_fill, align=_ALIGN_LEFT, border=_BORDER_CELL, text=True)
            _set_cell(ws_mix, mr, 3, base_el, num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            _set_cell(ws_mix, mr, 4, f.unadjusted_el_100_m, num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            _set_cell(ws_mix, mr, 5, float(f.unadjusted_weight or 0.0), num_fmt=_FMT_PCT_1, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            _set_cell(ws_mix, mr, 6, f.cat_model_el_100_m, num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            _set_cell(ws_mix, mr, 7, float(f.cat_model_weight or 0.0), num_fmt=_FMT_PCT_1, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)

            weight_refs = [f"E{mr}", f"G{mr}"]
            prod_terms = [f"IF(ISNUMBER(D{mr}),D{mr}*E{mr},0)", f"IF(ISNUMBER(F{mr}),F{mr}*G{mr},0)"]
            col = 8
            extra_by_v = {str(em.vendor).strip().upper(): em for em in (getattr(f, "extra_models", None) or []) if getattr(em, "vendor", None)}
            for ev in extra_vendors:
                em = extra_by_v.get(ev)
                _set_cell(ws_mix, mr, col, em.unadjusted_el_100_m if em else None, num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                _set_cell(ws_mix, mr, col + 1, float(em.unadjusted_weight or 0.0) if em else 0.0, num_fmt=_FMT_PCT_1, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                _set_cell(ws_mix, mr, col + 2, em.cat_model_el_100_m if em else None, num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                _set_cell(ws_mix, mr, col + 3, float(em.cat_model_weight or 0.0) if em else 0.0, num_fmt=_FMT_PCT_1, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                weight_refs.extend([f"{_c(col + 1)}{mr}", f"{_c(col + 3)}{mr}"])
                prod_terms.extend([
                    f"IF(ISNUMBER({_c(col)}{mr}),{_c(col)}{mr}*{_c(col + 1)}{mr},0)",
                    f"IF(ISNUMBER({_c(col + 2)}{mr}),{_c(col + 2)}{mr}*{_c(col + 3)}{mr},0)",
                ])
                col += 4

            c_burn_el, c_burn_w, c_par_el, c_par_w = col, col + 1, col + 2, col + 3
            _set_cell(ws_mix, mr, c_burn_el, f.hist_burn_el_100_m, num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            _set_cell(ws_mix, mr, c_burn_w, float(f.hist_burn_weight or 0.0), num_fmt=_FMT_PCT_1, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            _set_cell(ws_mix, mr, c_par_el, f.pareto_el_100_m, num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            _set_cell(ws_mix, mr, c_par_w, float(f.pareto_weight or 0.0), num_fmt=_FMT_PCT_1, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            weight_refs.extend([f"{_c(c_burn_w)}{mr}", f"{_c(c_par_w)}{mr}"])
            prod_terms.extend([
                f"IF(ISNUMBER({_c(c_burn_el)}{mr}),{_c(c_burn_el)}{mr}*{_c(c_burn_w)}{mr},0)",
                f"IF(ISNUMBER({_c(c_par_el)}{mr}),{_c(c_par_el)}{mr}*{_c(c_par_w)}{mr},0)",
            ])

            c_tot_w = col + 4
            c_active = col + 5
            c_blend = col + 6
            c_delta = col + 7
            tot_w_col_l = _c(c_tot_w)
            active_col_l = _c(c_active)
            blend_col_l = _c(c_blend)

            _set_cell(ws_mix, mr, c_tot_w, f"={'+'.join(weight_refs)}", num_fmt=_FMT_PCT_1, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            if child_rows:
                or_terms = ",".join(f"ABS({tot_w_col_l}{cr}-1)<=0.005" for cr in child_rows)
                active_f = f'=IF(OR({or_terms}),"RP OVERRIDE",IF(ABS({tot_w_col_l}{mr}-1)<=0.005,"YES","NO"))'
            else:
                active_f = f'=IF(ABS({tot_w_col_l}{mr}-1)<=0.005,"YES","NO")'
            _set_cell(ws_mix, mr, c_active, active_f, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_CENTER, border=_BORDER_CELL)
            _set_cell(
                ws_mix,
                mr,
                c_blend,
                f'=IF(ABS({tot_w_col_l}{mr}-1)<=0.005,{"+".join(prod_terms)},IF(ISNUMBER(C{mr}),C{mr},0))',
                num_fmt=_FMT_MONEY_3,
                font=_FONT_FORMULA,
                fill=row_fill,
                align=_ALIGN_RIGHT,
                border=_BORDER_CELL,
            )
            _set_cell(
                ws_mix,
                mr,
                c_delta,
                f'=IF({active_col_l}{mr}="YES",IF(ISNUMBER(C{mr}),{blend_col_l}{mr}-C{mr},0),0)',
                num_fmt=_FMT_MONEY_SIGNED,
                font=_FONT_FORMULA,
                fill=row_fill,
                align=_ALIGN_RIGHT,
                border=_BORDER_CELL,
            )
            mr += 1

        mix_end_r = mr - 1
        c_active = len(mix_headers) - 2
        c_blend = len(mix_headers) - 1
        c_delta = len(mix_headers)
        act_l = _c(c_active)
        bld_l = _c(c_blend)
        dlt_l = _c(c_delta)
        _set_cell(ws_mix, mr, 1, "TOTAL ACTIVE MIX (100%-WEIGHTED ACTIVE ROWS ONLY)", font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_LEFT, border=_BORDER_TOTAL)
        for ci in range(2, len(mix_headers) + 1):
            _set_cell(ws_mix, mr, ci, None, fill=_TOTAL_FILL, border=_BORDER_TOTAL)
        _set_cell(ws_mix, mr, 3, f'=SUMIF({act_l}{mix_start_r}:{act_l}{mix_end_r},"YES",C{mix_start_r}:C{mix_end_r})', num_fmt=_FMT_MONEY_3, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
        _set_cell(ws_mix, mr, c_blend, f'=SUMIF({act_l}{mix_start_r}:{act_l}{mix_end_r},"YES",{bld_l}{mix_start_r}:{bld_l}{mix_end_r})', num_fmt=_FMT_MONEY_3, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
        _set_cell(ws_mix, mr, c_delta, f'=SUMIF({act_l}{mix_start_r}:{act_l}{mix_end_r},"YES",{dlt_l}{mix_start_r}:{dlt_l}{mix_end_r})', num_fmt=_FMT_MONEY_SIGNED, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
        ws_mix.freeze_panes = "C6"
        _auto_fit_columns(ws_mix)

    # ═══════════════════════════════════════════════════════════════════════
    # TAB 4: MARGINAL & RoC (Deal Analytics Parity with Live Formulas)
    # ═══════════════════════════════════════════════════════════════════════
    dr = _write_banner(
        ws_marg,
        f"ROARING LION — Deal Analytics, Marginal Impact & Portfolio RoC ({programme.currency} M)",
        f"{programme.cedent_name} — {programme.programme_name} · Adjusted View · Every Delta, RoC, and Ratio is a live Excel formula",
        max_col=12,
    )

    marg_refs: dict[str, str] = {}
    if deal_analytics is not None:
        da = deal_analytics
        adj_view = da.views.get("ADJUSTED") or next(iter(da.views.values()), None)
        unadj_view = da.views.get("UNADJUSTED")
        if adj_view is not None:
            p_full = adj_view.programme_full
            p_line = adj_view.programme_line
            cur = adj_view.current
            m_net = cur.net_line
            m_pln = adj_view.planned.net_line

            # Block 1: Programme Economics Summary (100% vs At Line)
            dr = _write_section_bar(ws_marg, dr, "1. Programme Economics (Adjusted · Active Rollup Layers · 100% Basis vs At Line)", 6)
            dr = _style_header_row(ws_marg, dr, ["Metric", "100% Basis", "At Line", "Notes"], num_cols_from=2)
            r_prem = dr
            _set_cell(ws_marg, dr, 1, "Deposit Premium", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
            _set_cell(ws_marg, dr, 2, float(p_full.premium), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            _set_cell(ws_marg, dr, 3, float(p_line.premium), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            _set_cell(ws_marg, dr, 4, da.line_basis_label, font=_FONT_MUTED, align=_ALIGN_LEFT, border=_BORDER_CELL, text=True)
            dr += 1
            r_brok = dr
            _set_cell(ws_marg, dr, 1, "Less: Brokerage", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
            _set_cell(ws_marg, dr, 2, float(getattr(p_full, "brokerage", 0.0) or 0.0), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            _set_cell(ws_marg, dr, 3, float(getattr(p_line, "brokerage", 0.0) or 0.0), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            _set_cell(ws_marg, dr, 4, "Layer brokerage (falls back to contract brokerage)", font=_FONT_MUTED, align=_ALIGN_LEFT, border=_BORDER_CELL)
            dr += 1
            r_el = dr
            _set_cell(ws_marg, dr, 1, "Expected Loss (Adjusted / Experience Mix)", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
            _set_cell(ws_marg, dr, 2, float(p_full.expected_loss), num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            _set_cell(ws_marg, dr, 3, float(p_line.expected_loss), num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            _set_cell(ws_marg, dr, 4, "Reflects active Experience Mix where weights = 100%", font=_FONT_MUTED, align=_ALIGN_LEFT, border=_BORDER_CELL)
            dr += 1
            r_rip = dr
            _set_cell(ws_marg, dr, 1, "Expected RIP", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
            _set_cell(ws_marg, dr, 2, float(p_full.expected_rip), num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            _set_cell(ws_marg, dr, 3, float(p_line.expected_rip), num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            dr += 1
            r_prof = dr
            _set_cell(ws_marg, dr, 1, "Expected Profit", font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_LEFT, border=_BORDER_TOTAL)
            pf_full_f = f"=B{r_el}-B{r_prem}-B{r_rip}" if is_hedge else f"=B{r_prem}-B{r_brok}+B{r_rip}-B{r_el}"
            pf_line_f = f"=C{r_el}-C{r_prem}-C{r_rip}" if is_hedge else f"=C{r_prem}-C{r_brok}+C{r_rip}-C{r_el}"
            _set_cell(ws_marg, dr, 2, pf_full_f, num_fmt=_FMT_MONEY_2, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
            _set_cell(ws_marg, dr, 3, pf_line_f, num_fmt=_FMT_MONEY_2, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
            _set_cell(ws_marg, dr, 4, "Hedge: EL - Prem - RIP" if is_hedge else "Long: Prem - Brok + RIP - EL", font=_FONT_MUTED, fill=_TOTAL_FILL, align=_ALIGN_LEFT, border=_BORDER_TOTAL)
            dr += 1
            r_elr = dr
            _set_cell(ws_marg, dr, 1, "Upfront Loss Ratio (EL / Prem)", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
            _set_cell(ws_marg, dr, 2, f"=IF(B{r_prem}>0,B{r_el}/B{r_prem},0)", num_fmt=_FMT_PCT_1, font=_FONT_FORMULA, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            _set_cell(ws_marg, dr, 3, f"=IF(C{r_prem}>0,C{r_el}/C{r_prem},0)", num_fmt=_FMT_PCT_1, font=_FONT_FORMULA, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            dr += 1
            r_tlr = dr
            _set_cell(ws_marg, dr, 1, "Total Loss Ratio (EL / (Prem + RIP))", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
            _set_cell(ws_marg, dr, 2, f"=IF((B{r_prem}+B{r_rip})>0,B{r_el}/(B{r_prem}+B{r_rip}),0)", num_fmt=_FMT_PCT_1, font=_FONT_FORMULA, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            _set_cell(ws_marg, dr, 3, f"=IF((C{r_prem}+C{r_rip})>0,C{r_el}/(C{r_prem}+C{r_rip}),0)", num_fmt=_FMT_PCT_1, font=_FONT_FORMULA, align=_ALIGN_RIGHT, border=_BORDER_CELL)
            dr += 2

            marg_refs["prem_full"] = f"'Marginal & RoC'!B{r_prem}"
            marg_refs["prem_line"] = f"'Marginal & RoC'!C{r_prem}"
            marg_refs["brok_full"] = f"'Marginal & RoC'!B{r_brok}"
            marg_refs["brok_line"] = f"'Marginal & RoC'!C{r_brok}"
            marg_refs["el_full"] = f"'Marginal & RoC'!B{r_el}"
            marg_refs["el_line"] = f"'Marginal & RoC'!C{r_el}"
            marg_refs["rip_full"] = f"'Marginal & RoC'!B{r_rip}"
            marg_refs["rip_line"] = f"'Marginal & RoC'!C{r_rip}"
            marg_refs["prof_full"] = f"'Marginal & RoC'!B{r_prof}"
            marg_refs["prof_line"] = f"'Marginal & RoC'!C{r_prof}"
            marg_refs["elr_full"] = f"'Marginal & RoC'!B{r_elr}"
            marg_refs["elr_line"] = f"'Marginal & RoC'!C{r_elr}"

            # Block 2: Marginal Portfolio Tail Impact FIRST (so RoC table right below links directly to its exact High->Low rows!)
            marg_rp_row_map: dict[int, int] = {}
            if m_net.ep_deltas:
                dr = _write_section_bar(ws_marg, dr, "2. Marginal Portfolio Tail Impact — Current Book Net (High → Low)", 10)
                dr = _style_header_row(
                    ws_marg,
                    dr,
                    [
                        "Return Period",
                        "Without AEP",
                        "With AEP",
                        "Δ AEP",
                        "Without AEP TVaR",
                        "With AEP TVaR",
                        "Δ AEP TVaR",
                        "Without OEP",
                        "With OEP",
                        "Δ OEP",
                    ],
                    num_cols_from=2,
                )
                for idx, dpt in enumerate(sorted(m_net.ep_deltas, key=lambda x: x.return_period, reverse=True)):
                    row_fill = _ZEBRA_FILL if idx % 2 == 1 else None
                    rp_int = int(round(dpt.return_period))
                    marg_rp_row_map[rp_int] = dr
                    _set_cell(ws_marg, dr, 1, float(dpt.return_period), num_fmt=_FMT_RP, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_LEFT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 2, float(dpt.aep_b), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 3, float(dpt.aep_a), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 4, f"=C{dr}-B{dr}", num_fmt=_FMT_MONEY_SIGNED, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 5, float(dpt.aep_tvar_b), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 6, float(dpt.aep_tvar_a), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 7, f"=F{dr}-E{dr}", num_fmt=_FMT_MONEY_SIGNED, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 8, float(dpt.oep_b), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 9, float(dpt.oep_a), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 10, f"=I{dr}-H{dr}", num_fmt=_FMT_MONEY_SIGNED, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    dr += 1
                dr += 1

            # Block 3: Portfolio Return on Capital (RoC) Impact — single Collateral row + High->Low tail RPs linked to Section 2
            roc = m_net.portfolio_roc
            dr = _write_section_bar(ws_marg, dr, "3. Portfolio Return on Capital (RoC) Impact — Current Book Net (Adjusted, High → Low)", 10)
            _set_cell(ws_marg, dr, 1, "Portfolio Expected Profit (Without Deal)", font=_FONT_BOLD, align=_ALIGN_LEFT)
            _set_cell(ws_marg, dr, 2, float(roc.without_expected_profit), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, align=_ALIGN_RIGHT)
            _set_cell(ws_marg, dr, 3, "With Deal", font=_FONT_BOLD, align=_ALIGN_RIGHT)
            _set_cell(ws_marg, dr, 4, float(roc.with_expected_profit), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, align=_ALIGN_RIGHT)
            _set_cell(ws_marg, dr, 5, "Δ Profit", font=_FONT_BOLD, align=_ALIGN_RIGHT)
            _set_cell(ws_marg, dr, 6, f"=D{dr}-B{dr}", num_fmt=_FMT_MONEY_SIGNED, font=_FONT_BOLD, align=_ALIGN_RIGHT)
            _set_cell(ws_marg, dr, 7, "Planned Net Δ Profit", font=_FONT_MUTED, align=_ALIGN_RIGHT)
            _set_cell(ws_marg, dr, 8, float(m_pln.delta_profit), num_fmt=_FMT_MONEY_SIGNED, font=_FONT_INPUT, align=_ALIGN_RIGHT)
            r_port_prof = dr
            marg_refs["without_profit"] = f"'Marginal & RoC'!B{r_port_prof}"
            marg_refs["with_profit"] = f"'Marginal & RoC'!D{r_port_prof}"
            marg_refs["delta_profit"] = f"'Marginal & RoC'!F{r_port_prof}"
            marg_refs["planned_delta_profit"] = f"'Marginal & RoC'!H{r_port_prof}"
            dr += 1

            dr = _style_header_row(
                ws_marg,
                dr,
                [
                    "Return Period",
                    "Capital Basis",
                    "Without Cap",
                    "With Cap",
                    "Δ Cap",
                    "Without RoC",
                    "With RoC",
                    "Δ RoC (bps)",
                    "Marginal RoC",
                ],
                num_cols_from=3,
            )

            # 3a. Single Deployed Collateral row (never repeated per return period)
            coll_series = next((s for s in roc.series if s.basis == "COLLATERAL" and s.points), None)
            if coll_series is not None:
                cpt = coll_series.points[0]
                _set_cell(ws_marg, dr, 1, "Book", font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_LEFT, border=_BORDER_TOTAL)
                _set_cell(ws_marg, dr, 2, "Deployed Collateral", font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_LEFT, border=_BORDER_TOTAL)
                _set_cell(ws_marg, dr, 3, cpt.without_capital, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
                _set_cell(ws_marg, dr, 4, cpt.with_capital, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
                _set_cell(ws_marg, dr, 5, f'=IF(AND(ISNUMBER(C{dr}),ISNUMBER(D{dr})),D{dr}-C{dr},"")', num_fmt=_FMT_MONEY_SIGNED, font=_FONT_FORMULA, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
                _set_cell(ws_marg, dr, 6, f'=IF(ISNUMBER(C{dr}),IF(C{dr}>0,$B${r_port_prof}/C{dr},""),"")', num_fmt=_FMT_PCT_2, font=_FONT_FORMULA, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
                _set_cell(ws_marg, dr, 7, f'=IF(ISNUMBER(D{dr}),IF(D{dr}>0,$D${r_port_prof}/D{dr},""),"")', num_fmt=_FMT_PCT_2, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
                _set_cell(ws_marg, dr, 8, f'=IF(AND(ISNUMBER(G{dr}),ISNUMBER(F{dr})),(G{dr}-F{dr})*10000,"")', num_fmt=_FMT_BPS_SIGNED, font=_FONT_FORMULA, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
                _set_cell(ws_marg, dr, 9, f'=IF(ISNUMBER(E{dr}),IF(E{dr}>0,$F${r_port_prof}/E{dr},""),"")', num_fmt=_FMT_PCT_2, font=_FONT_FORMULA, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
                dr += 1

            # 3b. AEP TVaR & AEP VaR ordered High -> Low, matching Section 2 return periods & linked by formula
            for basis_code, basis_title, without_col_l, with_col_l in (
                ("TVAR", "AEP TVaR", "E", "F"),
                ("VAR", "AEP VaR", "B", "C"),
            ):
                series = next((s for s in roc.series if s.tail == "AEP" and s.basis == basis_code), None)
                if series is None:
                    continue
                pts_desc = sorted(series.points, key=lambda p: p.return_period, reverse=True)
                for idx, pt in enumerate(pts_desc):
                    rp_int = int(round(pt.return_period))
                    row_fill = _ZEBRA_FILL if idx % 2 == 1 else None
                    m_row = marg_rp_row_map.get(rp_int)
                    rp_val: Any = f"=A{m_row}" if m_row is not None else float(pt.return_period)
                    without_val: Any = f"={without_col_l}{m_row}" if m_row is not None else pt.without_capital
                    with_val: Any = f"={with_col_l}{m_row}" if m_row is not None else pt.with_capital
                    cap_font = _FONT_FORMULA if m_row is not None else _FONT_INPUT

                    _set_cell(ws_marg, dr, 1, rp_val, num_fmt=_FMT_RP, font=cap_font, fill=row_fill, align=_ALIGN_LEFT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 2, basis_title, font=_FONT_BOLD, fill=row_fill, align=_ALIGN_LEFT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 3, without_val, num_fmt=_FMT_MONEY_2, font=cap_font, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 4, with_val, num_fmt=_FMT_MONEY_2, font=cap_font, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 5, f'=IF(AND(ISNUMBER(C{dr}),ISNUMBER(D{dr})),D{dr}-C{dr},"")', num_fmt=_FMT_MONEY_SIGNED, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 6, f'=IF(ISNUMBER(C{dr}),IF(C{dr}>0,$B${r_port_prof}/C{dr},""),"")', num_fmt=_FMT_PCT_2, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 7, f'=IF(ISNUMBER(D{dr}),IF(D{dr}>0,$D${r_port_prof}/D{dr},""),"")', num_fmt=_FMT_PCT_2, font=_FONT_BOLD, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 8, f'=IF(AND(ISNUMBER(G{dr}),ISNUMBER(F{dr})),(G{dr}-F{dr})*10000,"")', num_fmt=_FMT_BPS_SIGNED, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 9, f'=IF(ISNUMBER(E{dr}),IF(E{dr}>0,$F${r_port_prof}/E{dr},""),"")', num_fmt=_FMT_PCT_2, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    dr += 1
            dr += 1

            # Block 4: Standalone Deal Exceedance Curve (High → Low)
            full_by_rp = {round(pt.return_period): pt for pt in p_full.ep_curve}
            unadj_by_rp = (
                {round(pt.return_period): pt for pt in unadj_view.programme_line.ep_curve}
                if unadj_view is not None
                else {}
            )
            if p_line.ep_curve:
                dr = _write_section_bar(ws_marg, dr, f"4. Standalone Deal Exceedance Curve (High → Low, {da.currency} M)", 10)
                dr = _style_header_row(
                    ws_marg,
                    dr,
                    [
                        "Return Period",
                        "Prob (=1/RP)",
                        "Unadj AEP (Line)",
                        "Adj OEP (Line)",
                        "Adj OEP TVaR",
                        "Adj AEP (Line)",
                        "Uplift Δ",
                        "Adj AEP TVaR",
                        "Adj AEP (100%)",
                        "Adj AEP TVaR (100%)",
                    ],
                    num_cols_from=2,
                )
                for idx, pt in enumerate(sorted(p_line.ep_curve, key=lambda x: x.return_period, reverse=True)):
                    row_fill = _ZEBRA_FILL if idx % 2 == 1 else None
                    rp_int = int(round(pt.return_period))
                    f_pt = full_by_rp.get(rp_int)
                    u_pt = unadj_by_rp.get(rp_int)
                    _set_cell(ws_marg, dr, 1, float(pt.return_period), num_fmt=_FMT_RP, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_LEFT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 2, f"=IF(A{dr}>0,1/A{dr},0)", num_fmt=_FMT_PCT_2, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 3, float(u_pt.aep) if u_pt else None, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 4, float(pt.oep), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 5, float(pt.oep_tvar), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 6, float(pt.aep), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 7, f'=IF(ISNUMBER(C{dr}),IF(C{dr}>0,(F{dr}-C{dr})/C{dr},0),"")', num_fmt=_FMT_PCT_SIGNED, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 8, float(pt.aep_tvar), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 9, float(f_pt.aep) if f_pt else None, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 10, float(f_pt.aep_tvar) if f_pt else None, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    dr += 1
                dr += 1

            # Block 5: Region-Peril / Peril Loss Contribution
            rp_slices = sorted(p_line.ep_by_region_peril, key=lambda s: s.aal, reverse=True)
            peril_slices = sorted(p_line.ep_by_peril, key=lambda s: s.aal, reverse=True)
            chosen_slices = rp_slices if rp_slices else peril_slices
            if chosen_slices:
                split_name = "Region-Peril" if rp_slices else "Peril"
                dr = _write_section_bar(ws_marg, dr, f"5. {split_name} Loss Contribution (Adjusted · At Line)", 7)
                dr = _style_header_row(ws_marg, dr, [split_name, "AAL", "% of EL", "SD", "1-in-100 AEP", "1-in-250 AEP", "1-in-250 TVaR"], num_cols_from=2)
                s_start = dr
                s_tot_row = dr + len(chosen_slices)
                for idx, sl in enumerate(chosen_slices):
                    row_fill = _ZEBRA_FILL if idx % 2 == 1 else None
                    aep100 = next((float(p.aep) for p in sl.ep_points if abs(p.return_period - 100.0) < 1e-4), 0.0)
                    aep250 = next((float(p.aep) for p in sl.ep_points if abs(p.return_period - 250.0) < 1e-4), 0.0)
                    tvar250 = next((float(p.aep_tvar) for p in sl.ep_points if abs(p.return_period - 250.0) < 1e-4), 0.0)
                    _set_cell(ws_marg, dr, 1, sl.label or sl.key, font=_FONT_BOLD, fill=row_fill, align=_ALIGN_LEFT, border=_BORDER_CELL, text=True)
                    _set_cell(ws_marg, dr, 2, float(sl.aal), num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 3, f"=IF($B${s_tot_row}>0,B{dr}/$B${s_tot_row},0)", num_fmt=_FMT_PCT_1, font=_FONT_FORMULA, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 4, float(sl.sd), num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 5, aep100, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 6, aep250, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    _set_cell(ws_marg, dr, 7, tvar250, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, fill=row_fill, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                    dr += 1
                _set_cell(ws_marg, dr, 1, "TOTAL", font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_LEFT, border=_BORDER_TOTAL)
                _set_cell(ws_marg, dr, 2, f"=SUM(B{s_start}:B{dr - 1})", num_fmt=_FMT_MONEY_3, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
                _set_cell(ws_marg, dr, 3, f"=SUM(C{s_start}:C{dr - 1})", num_fmt=_FMT_PCT_1, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
                for ci in range(4, 8):
                    _set_cell(ws_marg, dr, ci, None, fill=_TOTAL_FILL, border=_BORDER_TOTAL)
                dr += 2

            # Block 6: Outwards Retro Drag & Layer Accretion
            if cur.covers or cur.layers:
                dr = _write_section_bar(ws_marg, dr, "6. Outwards Retro Purchase & Layer Accretion (At Line)", 6)
                if cur.covers:
                    dr = _style_header_row(ws_marg, dr, ["Retro Layer", "Programme", "Cost (At Line)", "Extra Recovery", "Cost / $1 EL"], num_cols_from=3)
                    c_start = dr
                    for cov in cur.covers:
                        _set_cell(ws_marg, dr, 1, cov.layer_name, font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL, text=True)
                        _set_cell(ws_marg, dr, 2, cov.programme_name, font=_FONT_TEXT, align=_ALIGN_LEFT, border=_BORDER_CELL, text=True)
                        _set_cell(ws_marg, dr, 3, cov.cost_line, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                        _set_cell(ws_marg, dr, 4, float(cov.added_el_line), num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                        _set_cell(ws_marg, dr, 5, f'=IF(AND(ISNUMBER(C{dr}),D{dr}>0),C{dr}/D{dr},"")', num_fmt='$#,##0.00', font=_FONT_FORMULA, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                        dr += 1
                    _set_cell(ws_marg, dr, 1, "TOTAL RETRO COST", font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_LEFT, border=_BORDER_TOTAL)
                    _set_cell(ws_marg, dr, 2, f"{len(cur.covers)} open covers", font=_FONT_MUTED, fill=_TOTAL_FILL, align=_ALIGN_LEFT, border=_BORDER_TOTAL)
                    _set_cell(ws_marg, dr, 3, f"=SUM(C{c_start}:C{dr - 1})", num_fmt=_FMT_MONEY_2, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
                    _set_cell(ws_marg, dr, 4, f"=SUM(D{c_start}:D{dr - 1})", num_fmt=_FMT_MONEY_3, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
                    _set_cell(ws_marg, dr, 5, f'=IF(D{dr}>0,C{dr}/D{dr},"")', num_fmt='$#,##0.00', font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
                    marg_refs["retro_cost_line"] = f"'Marginal & RoC'!C{dr}"
                    dr += 2
                if cur.layers:
                    dr = _style_header_row(ws_marg, dr, ["Deal Layer", "Expected Profit", "Extra Recovery", "Retro Cost", "Net Profit After Retro", "Verdict"], num_cols_from=2)
                    for lyr in cur.layers:
                        _set_cell(ws_marg, dr, 1, lyr.layer_name, font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL, text=True)
                        _set_cell(ws_marg, dr, 2, float(lyr.profit_line), num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                        _set_cell(ws_marg, dr, 3, float(lyr.added_el_line), num_fmt=_FMT_MONEY_3, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                        _set_cell(ws_marg, dr, 4, lyr.retro_cost_line, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                        _set_cell(ws_marg, dr, 5, f"=B{dr}-IF(ISNUMBER(D{dr}),D{dr},0)", num_fmt=_FMT_MONEY_2, font=_FONT_FORMULA, align=_ALIGN_RIGHT, border=_BORDER_CELL)
                        _set_cell(ws_marg, dr, 6, f'=IF(E{dr}>0,"Accretive","Dilutive")', font=_FONT_FORMULA, align=_ALIGN_LEFT, border=_BORDER_CELL)
                        dr += 1
    else:
        _set_cell(ws_marg, dr, 1, "Deal Analytics snapshot unavailable for this export.", font=_FONT_MUTED)

    ws_marg.freeze_panes = "B4"
    _auto_fit_columns(ws_marg)

    # ═══════════════════════════════════════════════════════════════════════
    # TAB 5 & TAB 6: MODEL EP YOY (UNADJUSTED & ADJUSTED, HIGH → LOW)
    # ═══════════════════════════════════════════════════════════════════════
    _populate_model_ep_sheet(ws_yoy_u, programme, model_yoy_unadj, "Unadjusted")
    _populate_model_ep_sheet(ws_yoy_a, programme, model_yoy_adj, "Adjusted")

    # ═══════════════════════════════════════════════════════════════════════
    # TAB 1: EXECUTIVE SUMMARY (Cross-sheet formula dashboard)
    # ═══════════════════════════════════════════════════════════════════════
    er = _write_banner(
        ws_exec,
        f"ROARING LION — Underwriting Deal Tear-Sheet ({programme.cedent_name})",
        f"{programme.programme_name} ({programme.renewal_period}) · Status: {programme.status.value} · Direction: {'Hedge (Ceded)' if is_hedge else 'Long (Assumed)'} · Currency: {programme.currency} M",
        max_col=6,
    )
    _set_cell(ws_exec, er, 1, "Formula Color Key:", font=_FONT_BOLD, align=_ALIGN_LEFT)
    _set_cell(ws_exec, er, 2, "Blue = Raw Input", font=_FONT_INPUT, align=_ALIGN_LEFT)
    _set_cell(ws_exec, er, 3, "Black = Same-Sheet Formula", font=_FONT_FORMULA, align=_ALIGN_LEFT)
    _set_cell(ws_exec, er, 4, "Green = Cross-Sheet Formula", font=_FONT_LINK, align=_ALIGN_LEFT)
    er += 2

    total_canvas_layers = len(active_layer_nodes) + len(excluded_layer_nodes)
    layers_summary_str = (
        f"{len(active_layer_nodes)} active of {total_canvas_layers} on canvas (see Layer Structure tab for per-layer shares & statuses)"
        if total_canvas_layers > 0
        else "0 layers"
    )

    er = _write_section_bar(ws_exec, er, "1. Programme Profile & Lineage", 6)
    profile_pairs = [
        ("Cedent", programme.cedent_name, "Programme ID", programme.programme_id),
        ("Programme", programme.programme_name, "Treaty Year / Renewal", f"{programme.treaty_year} ({programme.renewal_period})"),
        ("Underwriter", programme.underwriter, "Broker", programme.broker),
        ("Deal Status", programme.status.value, "Direction", "Hedge (Ceded)" if is_hedge else "Long (Assumed)"),
        ("Line Basis", deal_analytics.line_basis_label if deal_analytics else "Per-Layer Signed / Estimated", "Graph Version / Manifest", f"v{dag_eval.graph_version} · {dag_eval.manifest.manifest_id}"),
    ]
    for lbl1, val1, lbl2, val2 in profile_pairs:
        _set_cell(ws_exec, er, 1, lbl1, font=_FONT_BOLD, fill=_ZEBRA_FILL, align=_ALIGN_LEFT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 2, val1, font=_FONT_TEXT, align=_ALIGN_LEFT, border=_BORDER_CELL, text=True)
        _set_cell(ws_exec, er, 3, lbl2, font=_FONT_BOLD, fill=_ZEBRA_FILL, align=_ALIGN_LEFT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 4, val2, font=_FONT_TEXT, align=_ALIGN_LEFT, border=_BORDER_CELL, text=True)
        er += 1
    _set_cell(ws_exec, er, 1, "Layer Participation", font=_FONT_BOLD, fill=_ZEBRA_FILL, align=_ALIGN_LEFT, border=_BORDER_CELL)
    ws_exec.merge_cells(start_row=er, start_column=2, end_row=er, end_column=6)
    _set_cell(ws_exec, er, 2, layers_summary_str, font=_FONT_TEXT, align=_ALIGN_LEFT, border=_BORDER_CELL)
    er += 1
    if rate_line:
        _set_cell(ws_exec, er, 1, "Rate Change", font=_FONT_BOLD, fill=_ZEBRA_FILL, align=_ALIGN_LEFT, border=_BORDER_CELL)
        ws_exec.merge_cells(start_row=er, start_column=2, end_row=er, end_column=6)
        _set_cell(ws_exec, er, 2, rate_line, font=_FONT_TEXT, align=_ALIGN_LEFT, border=_BORDER_CELL, text=True)
        er += 1
    er += 1

    # Cross-sheet Executive KPI Table (strictly Active / Bound Programme Layers)
    er = _write_section_bar(ws_exec, er, f"2. Executive Economics Summary (Adjusted · Active Programme Layers · {programme.currency} M)", 6)
    er = _style_header_row(ws_exec, er, ["Metric", "100% Basis", "At Line", "Formula / Source"], num_cols_from=2)

    r_lim = er
    _set_cell(ws_exec, er, 1, "Total Active Limit", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
    if layer_tot_row is not None:
        _set_cell(ws_exec, er, 2, f"='Layer Structure'!E{layer_tot_row}", num_fmt=_FMT_MONEY_2, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, f"='Layer Structure'!H{layer_tot_row}", num_fmt=_FMT_MONEY_2, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    else:
        _set_cell(ws_exec, er, 2, 0.0, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, 0.0, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    _set_cell(ws_exec, er, 4, "Linked to Active/Bound layers on Layer Structure", font=_FONT_MUTED, align=_ALIGN_LEFT, border=_BORDER_CELL)
    er += 1

    r_eprem = er
    _set_cell(ws_exec, er, 1, "Deposit Premium", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
    if "prem_full" in marg_refs:
        _set_cell(ws_exec, er, 2, f"={marg_refs['prem_full']}", num_fmt=_FMT_MONEY_2, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, f"={marg_refs['prem_line']}", num_fmt=_FMT_MONEY_2, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    elif layer_tot_row is not None:
        _set_cell(ws_exec, er, 2, f"='Layer Structure'!I{layer_tot_row}", num_fmt=_FMT_MONEY_2, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, f"='Layer Structure'!J{layer_tot_row}", num_fmt=_FMT_MONEY_2, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    _set_cell(ws_exec, er, 4, "Linked to Deal Analytics / Active Programme Layers", font=_FONT_MUTED, align=_ALIGN_LEFT, border=_BORDER_CELL)
    er += 1

    _set_cell(ws_exec, er, 1, "Weighted Rate on Line (ROL)", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
    _set_cell(ws_exec, er, 2, f"=IF(B{r_lim}>0,B{r_eprem}/B{r_lim},0)", num_fmt=_FMT_PCT_2, font=_FONT_FORMULA, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    _set_cell(ws_exec, er, 3, f"=IF(C{r_lim}>0,C{r_eprem}/C{r_lim},0)", num_fmt=_FMT_PCT_2, font=_FONT_FORMULA, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    _set_cell(ws_exec, er, 4, "= Premium / Limit", font=_FONT_MUTED, align=_ALIGN_LEFT, border=_BORDER_CELL)
    er += 1

    r_ebrok = er
    _set_cell(ws_exec, er, 1, "Less: Brokerage", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
    if "brok_full" in marg_refs:
        _set_cell(ws_exec, er, 2, f"={marg_refs['brok_full']}", num_fmt=_FMT_MONEY_2, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, f"={marg_refs['brok_line']}", num_fmt=_FMT_MONEY_2, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    elif layer_tot_row is not None and layer_start_row is not None and layer_end_row is not None:
        _set_cell(ws_exec, er, 2, f"=SUMPRODUCT('Layer Structure'!I{layer_start_row}:I{layer_end_row},'Layer Structure'!K{layer_start_row}:K{layer_end_row})", num_fmt=_FMT_MONEY_2, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, f"='Layer Structure'!L{layer_tot_row}", num_fmt=_FMT_MONEY_2, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    else:
        _set_cell(ws_exec, er, 2, 0.0, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, 0.0, num_fmt=_FMT_MONEY_2, font=_FONT_INPUT, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    _set_cell(ws_exec, er, 4, "Linked to Deal Analytics / Active Programme Layers", font=_FONT_MUTED, align=_ALIGN_LEFT, border=_BORDER_CELL)
    er += 1

    # Without Deal Analytics (or when no loss file is loaded) avoid evaluating blank cells as $0.00m (`H-15.1`).
    full_basis_missing = deal_no_loss or ("el_full" not in marg_refs)
    line_loss_missing = deal_no_loss or ("el_line" not in marg_refs and layer_tot_row is None)
    _NA = "n/a"

    r_eel = er
    _set_cell(ws_exec, er, 1, "Expected Loss (Adjusted / Mix)", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
    if deal_no_loss:
        _set_cell(ws_exec, er, 2, _NA, font=_FONT_MUTED, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, _NA, font=_FONT_MUTED, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    elif "el_full" in marg_refs:
        _set_cell(ws_exec, er, 2, f"={marg_refs['el_full']}", num_fmt=_FMT_MONEY_3, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, f"={marg_refs['el_line']}", num_fmt=_FMT_MONEY_3, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    elif layer_tot_row is not None:
        _set_cell(ws_exec, er, 2, _NA, font=_FONT_MUTED, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, f"='Layer Structure'!O{layer_tot_row}", num_fmt=_FMT_MONEY_3, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    else:
        _set_cell(ws_exec, er, 2, _NA, font=_FONT_MUTED, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, _NA, font=_FONT_MUTED, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    _set_cell(
        ws_exec,
        er,
        4,
        "No loss file loaded — expected loss is unknown (not zero)"
        if deal_no_loss
        else (
            "Deal Analytics unavailable: 100% basis not available; At Line is modelled loss from Layer Structure"
            if full_basis_missing
            else "Includes active Experience Mix weights"
        ),
        font=_FONT_MUTED,
        align=_ALIGN_LEFT,
        border=_BORDER_CELL,
    )
    er += 1

    r_erip = er
    _set_cell(ws_exec, er, 1, "Expected RIP", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
    if deal_no_loss:
        _set_cell(ws_exec, er, 2, _NA, font=_FONT_MUTED, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, _NA, font=_FONT_MUTED, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    elif "rip_full" in marg_refs:
        _set_cell(ws_exec, er, 2, f"={marg_refs['rip_full']}", num_fmt=_FMT_MONEY_3, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, f"={marg_refs['rip_line']}", num_fmt=_FMT_MONEY_3, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    elif layer_tot_row is not None:
        _set_cell(ws_exec, er, 2, _NA, font=_FONT_MUTED, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, f"='Layer Structure'!Q{layer_tot_row}", num_fmt=_FMT_MONEY_3, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    else:
        _set_cell(ws_exec, er, 2, _NA, font=_FONT_MUTED, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, _NA, font=_FONT_MUTED, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    er += 1

    r_eprof = er
    _set_cell(ws_exec, er, 1, "Expected Profit", font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_LEFT, border=_BORDER_TOTAL)
    if full_basis_missing:
        _set_cell(ws_exec, er, 2, _NA, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
    else:
        _set_cell(ws_exec, er, 2, f"=B{r_eel}-B{r_eprem}-B{r_erip}" if is_hedge else f"=B{r_eprem}-B{r_ebrok}+B{r_erip}-B{r_eel}", num_fmt=_FMT_MONEY_2, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
    if line_loss_missing:
        _set_cell(ws_exec, er, 3, _NA, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
    else:
        _set_cell(ws_exec, er, 3, f"=C{r_eel}-C{r_eprem}-C{r_erip}" if is_hedge else f"=C{r_eprem}-C{r_ebrok}+C{r_erip}-C{r_eel}", num_fmt=_FMT_MONEY_2, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
    _set_cell(ws_exec, er, 4, "= EL - Prem - RIP" if is_hedge else "= Prem - Brok + RIP - EL", font=_FONT_MUTED, fill=_TOTAL_FILL, align=_ALIGN_LEFT, border=_BORDER_TOTAL)
    er += 1

    _set_cell(ws_exec, er, 1, "Upfront Loss Ratio", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
    if full_basis_missing:
        _set_cell(ws_exec, er, 2, _NA, font=_FONT_MUTED, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    else:
        _set_cell(ws_exec, er, 2, f"=IF(B{r_eprem}>0,B{r_eel}/B{r_eprem},0)", num_fmt=_FMT_PCT_1, font=_FONT_FORMULA, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    if line_loss_missing:
        _set_cell(ws_exec, er, 3, _NA, font=_FONT_MUTED, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    else:
        _set_cell(ws_exec, er, 3, f"=IF(C{r_eprem}>0,C{r_eel}/C{r_eprem},0)", num_fmt=_FMT_PCT_1, font=_FONT_FORMULA, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    _set_cell(ws_exec, er, 4, "= Expected Loss / Deposit Premium", font=_FONT_MUTED, align=_ALIGN_LEFT, border=_BORDER_CELL)
    er += 1

    _set_cell(ws_exec, er, 1, "Total Loss Ratio", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
    if full_basis_missing:
        _set_cell(ws_exec, er, 2, _NA, font=_FONT_MUTED, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    else:
        _set_cell(ws_exec, er, 2, f"=IF((B{r_eprem}+B{r_erip})>0,B{r_eel}/(B{r_eprem}+B{r_erip}),0)", num_fmt=_FMT_PCT_1, font=_FONT_FORMULA, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    if line_loss_missing:
        _set_cell(ws_exec, er, 3, _NA, font=_FONT_MUTED, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    else:
        _set_cell(ws_exec, er, 3, f"=IF((C{r_eprem}+C{r_erip})>0,C{r_eel}/(C{r_eprem}+C{r_erip}),0)", num_fmt=_FMT_PCT_1, font=_FONT_FORMULA, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    _set_cell(ws_exec, er, 4, "= Expected Loss / (Deposit Premium + Expected RIP)", font=_FONT_MUTED, align=_ALIGN_LEFT, border=_BORDER_CELL)
    er += 1

    _set_cell(ws_exec, er, 1, "Loss on Line (LOL)", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
    if full_basis_missing:
        _set_cell(ws_exec, er, 2, _NA, font=_FONT_MUTED, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    else:
        _set_cell(ws_exec, er, 2, f"=IF(B{r_lim}>0,B{r_eel}/B{r_lim},0)", num_fmt=_FMT_PCT_2, font=_FONT_FORMULA, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    if line_loss_missing:
        _set_cell(ws_exec, er, 3, _NA, font=_FONT_MUTED, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    else:
        _set_cell(ws_exec, er, 3, f"=IF(C{r_lim}>0,C{r_eel}/C{r_lim},0)", num_fmt=_FMT_PCT_2, font=_FONT_FORMULA, align=_ALIGN_RIGHT, border=_BORDER_CELL)
    _set_cell(ws_exec, er, 4, "= Expected Loss / Limit", font=_FONT_MUTED, align=_ALIGN_LEFT, border=_BORDER_CELL)
    er += 1

    # Surface DAG warnings (e.g. unstated loss-table currency `XXX`) on Executive Summary (`H-15.1`).
    for w_msg in (getattr(dag_eval, "warnings", None) or []):
        _set_cell(ws_exec, er, 1, "Warning", font=_FONT_BOLD, fill=_WARN_FILL, align=_ALIGN_LEFT, border=_BORDER_CELL)
        ws_exec.merge_cells(start_row=er, start_column=2, end_row=er, end_column=4)
        _set_cell(ws_exec, er, 2, str(w_msg), font=_FONT_TEXT, fill=_WARN_FILL, align=_ALIGN_LEFT, border=_BORDER_CELL, text=True)
        er += 1

    if "delta_profit" in marg_refs:
        _set_cell(ws_exec, er, 1, "Portfolio Profit Δ (Current Net)", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 2, None, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, f"={marg_refs['delta_profit']}", num_fmt=_FMT_MONEY_SIGNED, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 4, "= With Deal Profit - Without Deal Profit", font=_FONT_MUTED, align=_ALIGN_LEFT, border=_BORDER_CELL)
        er += 1
    if "retro_cost_line" in marg_refs:
        r_rcost = er
        _set_cell(ws_exec, er, 1, "Outwards Retro Cost (Open Covers)", font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 2, None, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 3, f"={marg_refs['retro_cost_line']}", num_fmt=_FMT_MONEY_2, font=_FONT_LINK, align=_ALIGN_RIGHT, border=_BORDER_CELL)
        _set_cell(ws_exec, er, 4, "Linked to Marginal & RoC retro covers", font=_FONT_MUTED, align=_ALIGN_LEFT, border=_BORDER_CELL)
        er += 1
        _set_cell(ws_exec, er, 1, "Net Profit After Outwards Retro", font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_LEFT, border=_BORDER_TOTAL)
        _set_cell(ws_exec, er, 2, None, fill=_TOTAL_FILL, border=_BORDER_TOTAL)
        _set_cell(ws_exec, er, 3, f"=C{r_eprof}-C{r_rcost}", num_fmt=_FMT_MONEY_2, font=_FONT_BOLD, fill=_TOTAL_FILL, align=_ALIGN_RIGHT, border=_BORDER_TOTAL)
        _set_cell(ws_exec, er, 4, "= Expected Profit - Outwards Retro Cost", font=_FONT_MUTED, fill=_TOTAL_FILL, align=_ALIGN_LEFT, border=_BORDER_TOTAL)
        er += 1
    er += 1

    # Attached Model Views & Limitations
    if getattr(programme, "model_views", None):
        er = _write_section_bar(ws_exec, er, "3. Attached Vendor Models", 6)
        er = _style_header_row(ws_exec, er, ["Vendor", "Native Table", "Book View", "Format"], num_cols_from=99)
        for mv in programme.model_views:
            v_str = mv.vendor.value if hasattr(mv.vendor, "value") else str(mv.vendor)
            _set_cell(ws_exec, er, 1, v_str, font=_FONT_BOLD, align=_ALIGN_LEFT, border=_BORDER_CELL, text=True)
            _set_cell(ws_exec, er, 2, mv.native_sim_set_id, font=_FONT_TEXT, align=_ALIGN_LEFT, border=_BORDER_CELL, text=True)
            _set_cell(ws_exec, er, 3, mv.book_sim_set_id, font=_FONT_TEXT, align=_ALIGN_LEFT, border=_BORDER_CELL, text=True)
            _set_cell(ws_exec, er, 4, mv.source_format, font=_FONT_MUTED, align=_ALIGN_LEFT, border=_BORDER_CELL, text=True)
            er += 1
        er += 1

    if deal_analytics and deal_analytics.limitations:
        er = _write_section_bar(ws_exec, er, "4. Actuarial & Modeling Notes", 6)
        for note in deal_analytics.limitations:
            ws_exec.merge_cells(start_row=er, start_column=1, end_row=er, end_column=6)
            _set_cell(ws_exec, er, 1, f"• {note}", font=_FONT_MUTED, align=_ALIGN_LEFT, text=True)
            er += 1

    ws_exec.freeze_panes = "A4"
    _auto_fit_columns(ws_exec)

    buf = io.BytesIO()
    _print_in_currency(wb, programme.currency)
    wb.save(buf)
    return buf.getvalue()
