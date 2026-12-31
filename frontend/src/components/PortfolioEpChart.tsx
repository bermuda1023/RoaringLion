import * as echarts from 'echarts';
import { chartTheme } from './chartTheme';
import { useEffect, useRef } from 'react';
import type { EpDeltaPoint, PortfolioEpPoint, PortfolioEpSlice } from '../types/contracts';
import { escapeHtml } from '../utils/escapeHtml';
import { fmtMoneyM } from '../utils/format';

export type EpMetricKey = 'aep' | 'oep' | 'aepTvar' | 'oepTvar';
export type EpDimension = 'TOTAL' | 'REGION' | 'PERIL' | 'REGION_PERIL';

function fmtChartMoney(value: number, currency: string): string {
  if (currency === 'USD') return fmtMoneyM(value, 2);
  const abs = Math.abs(value).toFixed(2);
  return `${value < 0 ? '-' : ''}${currency} ${abs}m`;
}

function formatAxisTooltip(params: unknown, currency: string): string {
  const arr = params as { seriesName: string; value: unknown; marker: string; axisValue: string }[];
  if (!arr?.length) return '';
  const lines = [`<b>${escapeHtml(arr[0].axisValue)}</b>`];
  for (const item of arr) {
    const value = item.value;
    const shown = typeof value === 'number' && Number.isFinite(value) ? fmtChartMoney(value, currency) : '—';
    // item.marker is the colour swatch markup ECharts builds itself; the rest is data.
    lines.push(`${item.marker} ${escapeHtml(item.seriesName)}: <b>${escapeHtml(shown)}</b>`);
  }
  return lines.join('<br/>');
}

function currencyAxisLabel(currency: string): string {
  return currency === 'USD' ? '${value}m' : `${currency} {value}m`;
}

const METRIC_LABELS: Record<EpMetricKey, string> = {
  aep: 'AEP',
  oep: 'OEP',
  aepTvar: 'AEP TVaR',
  oepTvar: 'OEP TVaR',
};

type EpValueField = 'aep' | 'oep' | 'aepTvar' | 'oepTvar';
type LineSymbol = 'circle' | 'diamond' | 'none';
type LineType = 'solid' | 'dashed' | 'dotted';

/** Exceedance and TVaR, in the same order, for AEP then OEP. */
const MATCHED_MEASURES: { field: EpValueField; label: string; symbol: LineSymbol; tvar: boolean }[] = [
  { field: 'aep', label: 'AEP', symbol: 'circle', tvar: false },
  { field: 'oep', label: 'OEP', symbol: 'diamond', tvar: false },
  { field: 'aepTvar', label: 'AEP TVaR', symbol: 'circle', tvar: true },
  { field: 'oepTvar', label: 'OEP TVaR', symbol: 'diamond', tvar: true },
];

const MEASURE_COLOR: Record<'primary' | 'comparison', Record<EpValueField, string>> = {
  primary: {
    aep: chartTheme.brass,
    oep: chartTheme.positive,
    aepTvar: chartTheme.negative,
    oepTvar: chartTheme.violet,
  },
  comparison: {
    aep: chartTheme.blue,
    oep: chartTheme.teal,
    aepTvar: chartTheme.cyan,
    oepTvar: chartTheme.slate,
  },
};

function sharedReturnPeriods(curves: { returnPeriod: number }[][]): number[] {
  const values: number[] = [];
  for (const curve of curves) {
    for (const point of curve) {
      if (!values.some((rp) => Math.abs(rp - point.returnPeriod) < 1e-6)) values.push(point.returnPeriod);
    }
  }
  values.sort((a, b) => a - b);
  return values;
}

function pointAt<T extends { returnPeriod: number }>(curve: T[] | null | undefined, returnPeriod: number): T | undefined {
  return curve?.find((point) => Math.abs(point.returnPeriod - returnPeriod) < 1e-6);
}

function lossLine(
  name: string,
  data: (number | null)[],
  color: string,
  symbol: LineSymbol,
  lineType: LineType,
  width: number,
): echarts.SeriesOption {
  return {
    name,
    type: 'line',
    smooth: false,
    symbol,
    symbolSize: 6,
    lineStyle: { color, width, type: lineType },
    itemStyle: { color },
    data,
  };
}

function viewRole(label: string, index: number): 'primary' | 'comparison' {
  if (label === 'Adjusted') return 'primary';
  if (label === 'Unadjusted') return 'comparison';
  return index === 0 ? 'primary' : 'comparison';
}

function measureFor(metric: EpMetricKey): (typeof MATCHED_MEASURES)[number] {
  return MATCHED_MEASURES.find((item) => item.field === metric) ?? MATCHED_MEASURES[0];
}

function publishSeries(el: HTMLDivElement, series: echarts.SeriesOption[]) {
  el.dataset.series = series.map((item) => String(item.name ?? '')).join('|');
}

function legendGridTop(names: string[], width: number, showEveryName: boolean, compact = false): number {
  if (!showEveryName && !compact) return width < 520 ? 64 : 36;
  const longest = names.reduce((max, name) => Math.max(max, name.length), 8);
  const itemWidth = longest * (compact ? 6.1 : 6.6) + (compact ? 32 : 44);
  const perRow = Math.max(1, Math.floor(Math.max(width - 8, itemWidth) / itemWidth));
  const rows = Math.ceil(Math.max(names.length, 1) / perRow);
  return (compact ? 6 : 14) + rows * (compact ? 16 : 22);
}

const SPLIT_PALETTE = [chartTheme.brass, chartTheme.blue, chartTheme.positive, chartTheme.negative, chartTheme.violet, chartTheme.teal, chartTheme.cyan, chartTheme.slate];

export function PortfolioEpChart({
  epCurve,
  comparisonEpCurve,
  slices,
  dimension,
  metric,
  selectedSliceKey,
  primaryLabel = 'Net',
  comparisonLabel = 'Without Hedges',
  currency = 'USD',
  pairMeasures = false,
  compact = false,
}: {
  epCurve: PortfolioEpPoint[];
  comparisonEpCurve?: PortfolioEpPoint[] | null;
  slices: PortfolioEpSlice[];
  dimension: EpDimension;
  metric: EpMetricKey;
  selectedSliceKey?: string | null;
  primaryLabel?: string;
  comparisonLabel?: string;
  currency?: string;
  /** Programme total: draw only `metric`, in the color for that view. The page dropdowns choose the view and the basis. */
  pairMeasures?: boolean;
  /** Tighter axis margins for a short chart. Does not change which series are drawn. */
  compact?: boolean;
}) {
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!ref.current) return;
    const chart = echarts.init(ref.current);
    const isNarrow = ref.current.clientWidth < (compact ? 420 : 520);

    const series: echarts.SeriesOption[] = [];
    const matchedTotal = pairMeasures && dimension === 'TOTAL';
    const axisReturnPeriods = matchedTotal
      ? sharedReturnPeriods([epCurve])
      : epCurve.map((p) => p.returnPeriod);
    const rps = axisReturnPeriods.map((rp) => `1-in-${Math.round(rp)}`);

    if (matchedTotal) {
      const measure = measureFor(metric);
      const primaryRole = viewRole(primaryLabel, 0);
      series.push(
        lossLine(
          `${primaryLabel} ${measure.label}`,
          axisReturnPeriods.map((rp) => pointAt(epCurve, rp)?.[measure.field] ?? null),
          MEASURE_COLOR[primaryRole][measure.field],
          measure.symbol,
          measure.tvar ? 'dotted' : 'solid',
          measure.tvar ? 2 : measure.field === 'oep' ? 2.2 : 2.5,
        ),
      );
    } else if (dimension === 'TOTAL') {
      series.push(
        {
          name: `${primaryLabel} AEP TVaR`,
          type: 'line',
          smooth: false,
          symbol: 'circle',
          symbolSize: 6,
          lineStyle: { color: chartTheme.negative, width: 2, type: 'dotted' },
          itemStyle: { color: chartTheme.negative },
          data: epCurve.map((p) => p.aepTvar),
        },
        {
          name: `${primaryLabel} AEP`,
          type: 'line',
          smooth: false,
          symbol: 'circle',
          symbolSize: 6,
          lineStyle: { color: chartTheme.brass, width: 2.5 },
          itemStyle: { color: chartTheme.brass },
          data: epCurve.map((p) => p.aep),
        },
        {
          name: `${primaryLabel} OEP`,
          type: 'line',
          smooth: false,
          symbol: 'diamond',
          symbolSize: 6,
          lineStyle: { color: chartTheme.positive, width: 2.2 },
          itemStyle: { color: chartTheme.positive },
          data: epCurve.map((p) => p.oep),
        },
      );
      if (comparisonEpCurve && comparisonEpCurve.length > 0) {
        series.push({
          name: `${comparisonLabel} AEP`,
          type: 'line',
          smooth: false,
          symbol: 'none',
          lineStyle: { color: chartTheme.blue, width: 1.8, type: 'dashed' },
          itemStyle: { color: chartTheme.blue },
          data: comparisonEpCurve.map((p) => p.aep),
        });
      }
    } else if (selectedSliceKey) {
      const target = slices.find((s) => s.key === selectedSliceKey);
      if (target) {
        series.push(
          {
            name: `${target.label} · AEP TVaR`,
            type: 'line',
            smooth: false,
            symbol: 'circle',
            symbolSize: 6,
            lineStyle: { color: chartTheme.negative, width: 2, type: 'dotted' },
            itemStyle: { color: chartTheme.negative },
            data: target.epPoints.map((p) => p.aepTvar),
          },
          {
            name: `${target.label} · AEP`,
            type: 'line',
            smooth: false,
            symbol: 'circle',
            symbolSize: 6,
            lineStyle: { color: chartTheme.brass, width: 2.5 },
            itemStyle: { color: chartTheme.brass },
            data: target.epPoints.map((p) => p.aep),
          },
          {
            name: `${target.label} · OEP`,
            type: 'line',
            smooth: false,
            symbol: 'diamond',
            symbolSize: 6,
            lineStyle: { color: chartTheme.positive, width: 2.2 },
            itemStyle: { color: chartTheme.positive },
            data: target.epPoints.map((p) => p.oep),
          },
        );
      }
    } else {
      const topSlices = slices.slice(0, 6);
      topSlices.forEach((s, idx) => {
        const color = SPLIT_PALETTE[idx % SPLIT_PALETTE.length];
        series.push({
          name: s.label,
          type: 'line',
          smooth: false,
          symbol: 'circle',
          symbolSize: 5,
          lineStyle: { color, width: idx === 0 ? 2.4 : 1.9 },
          itemStyle: { color },
          data: s.epPoints.map((p) => p[metric]),
        });
      });
    }

    chart.setOption({
      backgroundColor: 'transparent',
      legend: {
        type: matchedTotal ? 'plain' : 'scroll',
        selectedMode: matchedTotal ? false : true,
        top: 0,
        left: 0,
        right: 8,
        itemGap: compact ? 8 : 10,
        textStyle: { color: chartTheme.text, fontSize: compact ? 11 : 12 },
      },
      tooltip: {
        trigger: 'axis',
        confine: true,
        backgroundColor: chartTheme.tooltipBg,
        borderColor: chartTheme.axis,
        textStyle: { color: chartTheme.textStrong, fontSize: 12 },
        formatter: (params: unknown) => formatAxisTooltip(params, currency),
      },
      grid: {
        left: compact ? 46 : isNarrow ? 58 : 72,
        right: compact ? 8 : 16,
        top: legendGridTop(series.map((item) => String(item.name ?? '')), ref.current.clientWidth, matchedTotal, compact),
        bottom: compact ? 26 : 42,
      },
      xAxis: {
        type: 'category',
        data: rps,
        name: 'Return Period',
        nameLocation: 'middle',
        nameGap: compact ? 16 : 26,
        axisLabel: { color: chartTheme.text, fontSize: compact ? 10 : 11 },
        axisLine: { lineStyle: { color: chartTheme.axis } },
      },
      yAxis: {
        type: 'value',
        name: compact
          ? ''
          : dimension === 'TOTAL' || selectedSliceKey
            ? `Loss (${currency} M)`
            : `${METRIC_LABELS[metric]} (${currency} M)`,
        nameLocation: 'middle',
        nameGap: compact ? 8 : isNarrow ? 38 : 50,
        nameTextStyle: { color: chartTheme.text, fontSize: compact ? 11 : 12 },
        axisLabel: { color: chartTheme.text, fontSize: compact ? 10 : 12, formatter: currencyAxisLabel(currency) },
        splitLine: { lineStyle: { color: chartTheme.grid } },
      },
      series,
    });
    publishSeries(ref.current, series);

    const names = series.map((item) => String(item.name ?? ''));
    const onResize = () => {
      const width = ref.current?.clientWidth ?? 0;
      chart.setOption({
        grid: {
          left: compact ? 46 : width < 520 ? 58 : 72,
          top: legendGridTop(names, width, matchedTotal, compact),
          bottom: compact ? 26 : 42,
        },
      });
      chart.resize();
    };
    window.addEventListener('resize', onResize);
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(onResize) : null;
    ro?.observe(ref.current);
    return () => {
      ro?.disconnect();
      window.removeEventListener('resize', onResize);
      chart.dispose();
    };
  }, [epCurve, comparisonEpCurve, slices, dimension, metric, selectedSliceKey, primaryLabel, comparisonLabel, currency, pairMeasures, compact]);

  return (
    <div
      ref={ref}
      className="chart-box"
      data-testid="portfolio-ep-chart"
    />
  );
}

export type CompareCurveMode = 'oep_aep' | 'aep_tvar' | 'oep_tvar' | 'matched';

export type MatchedEpView = {
  label: string;
  epDeltas: EpDeltaPoint[];
};

const DELTA_SIDE: Record<EpValueField, { withDeal: keyof EpDeltaPoint; withoutDeal: keyof EpDeltaPoint }> = {
  aep: { withDeal: 'aepA', withoutDeal: 'aepB' },
  oep: { withDeal: 'oepA', withoutDeal: 'oepB' },
  aepTvar: { withDeal: 'aepTvarA', withoutDeal: 'aepTvarB' },
  oepTvar: { withDeal: 'oepTvarA', withoutDeal: 'oepTvarB' },
};

function deltaValue(point: EpDeltaPoint | undefined, field: keyof EpDeltaPoint): number | null {
  const value = point?.[field];
  return typeof value === 'number' ? value : null;
}

function matchedCompareSeries(
  labelA: string,
  labelB: string,
  views: MatchedEpView[],
  axis: number[],
  metric: EpMetricKey,
): echarts.SeriesOption[] {
  const measure = measureFor(metric);
  const series: echarts.SeriesOption[] = [];
  views.forEach((view, index) => {
    const role = viewRole(view.label, index);
    const viewName = view.label ? `${view.label} ` : '';
    const sides = DELTA_SIDE[measure.field];
    const color = MEASURE_COLOR[role][measure.field];
    series.push(
      lossLine(
        `${labelA} · ${viewName}${measure.label}`,
        axis.map((rp) => deltaValue(pointAt(view.epDeltas, rp), sides.withDeal)),
        color,
        measure.symbol,
        measure.tvar ? 'dotted' : 'solid',
        measure.tvar ? 2 : 2.4,
      ),
      lossLine(
        `${labelB} · ${viewName}${measure.label}`,
        axis.map((rp) => deltaValue(pointAt(view.epDeltas, rp), sides.withoutDeal)),
        color,
        'none',
        'dashed',
        1.8,
      ),
    );
  });
  return series;
}

export function PortfolioCompareEpChart({
  epDeltas,
  labelA,
  labelB,
  curveMode = 'oep_aep',
  views,
  metric = 'aep',
  currency = 'USD',
  compact = false,
}: {
  epDeltas: EpDeltaPoint[];
  labelA: string;
  labelB: string;
  curveMode?: CompareCurveMode;
  /** With and without for each view. Matched mode draws only `metric`. */
  views?: MatchedEpView[] | null;
  /** Matched mode draws this measure for with and without. Other modes ignore it. Defaults to AEP. */
  metric?: EpMetricKey;
  currency?: string;
  /** Tighter axis margins for a short chart. Does not change which series are drawn. */
  compact?: boolean;
}) {
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!ref.current) return;
    const chart = echarts.init(ref.current);
    const isNarrow = ref.current.clientWidth < (compact ? 420 : 520);
    const matchedViews =
      curveMode === 'matched' ? (views && views.length > 0 ? views : [{ label: '', epDeltas }]) : null;
    const axisReturnPeriods = matchedViews
      ? sharedReturnPeriods(matchedViews.map((view) => view.epDeltas))
      : epDeltas.map((point) => point.returnPeriod);
    const rps = axisReturnPeriods.map((rp) => `1-in-${Math.round(rp)}`);

    const series: echarts.SeriesOption[] = [];
    if (matchedViews) {
      series.push(...matchedCompareSeries(labelA, labelB, matchedViews, axisReturnPeriods, metric));
    } else if (curveMode === 'oep_aep') {
      series.push(
        {
          name: `${labelA} · AEP`,
          type: 'line',
          symbol: 'circle',
          symbolSize: 6,
          lineStyle: { color: chartTheme.brass, width: 2.5 },
          itemStyle: { color: chartTheme.brass },
          data: epDeltas.map((p) => p.aepA),
        },
        {
          name: `${labelB} · AEP`,
          type: 'line',
          symbol: 'circle',
          symbolSize: 5,
          lineStyle: { color: chartTheme.blue, width: 2.2, type: 'dashed' },
          itemStyle: { color: chartTheme.blue },
          data: epDeltas.map((p) => p.aepB),
        },
        {
          name: `${labelA} · OEP`,
          type: 'line',
          symbol: 'diamond',
          symbolSize: 6,
          lineStyle: { color: chartTheme.positive, width: 2.2 },
          itemStyle: { color: chartTheme.positive },
          data: epDeltas.map((p) => p.oepA),
        },
        {
          name: `${labelB} · OEP`,
          type: 'line',
          symbol: 'diamond',
          symbolSize: 5,
          lineStyle: { color: chartTheme.violet, width: 2, type: 'dashed' },
          itemStyle: { color: chartTheme.violet },
          data: epDeltas.map((p) => p.oepB),
        },
      );
    } else if (curveMode === 'aep_tvar') {
      series.push(
        {
          name: `${labelA} · AEP TVaR`,
          type: 'line',
          symbol: 'circle',
          symbolSize: 6,
          lineStyle: { color: chartTheme.negative, width: 2.5 },
          itemStyle: { color: chartTheme.negative },
          data: epDeltas.map((p) => p.aepTvarA),
        },
        {
          name: `${labelB} · AEP TVaR`,
          type: 'line',
          symbol: 'circle',
          symbolSize: 5,
          lineStyle: { color: chartTheme.violet, width: 2.2, type: 'dashed' },
          itemStyle: { color: chartTheme.violet },
          data: epDeltas.map((p) => p.aepTvarB),
        },
        {
          name: `${labelA} · AEP`,
          type: 'line',
          symbol: 'diamond',
          symbolSize: 5,
          lineStyle: { color: chartTheme.brass, width: 2 },
          itemStyle: { color: chartTheme.brass },
          data: epDeltas.map((p) => p.aepA),
        },
        {
          name: `${labelB} · AEP`,
          type: 'line',
          symbol: 'diamond',
          symbolSize: 5,
          lineStyle: { color: chartTheme.blue, width: 2, type: 'dashed' },
          itemStyle: { color: chartTheme.blue },
          data: epDeltas.map((p) => p.aepB),
        },
      );
    } else {
      series.push(
        {
          name: `${labelA} · OEP TVaR`,
          type: 'line',
          symbol: 'circle',
          symbolSize: 6,
          lineStyle: { color: chartTheme.negative, width: 2.5 },
          itemStyle: { color: chartTheme.negative },
          data: epDeltas.map((p) => p.oepTvarA),
        },
        {
          name: `${labelB} · OEP TVaR`,
          type: 'line',
          symbol: 'circle',
          symbolSize: 5,
          lineStyle: { color: chartTheme.violet, width: 2.2, type: 'dashed' },
          itemStyle: { color: chartTheme.violet },
          data: epDeltas.map((p) => p.oepTvarB),
        },
        {
          name: `${labelA} · OEP`,
          type: 'line',
          symbol: 'diamond',
          symbolSize: 5,
          lineStyle: { color: chartTheme.positive, width: 2 },
          itemStyle: { color: chartTheme.positive },
          data: epDeltas.map((p) => p.oepA),
        },
        {
          name: `${labelB} · OEP`,
          type: 'line',
          symbol: 'diamond',
          symbolSize: 5,
          lineStyle: { color: chartTheme.blue, width: 2, type: 'dashed' },
          itemStyle: { color: chartTheme.blue },
          data: epDeltas.map((p) => p.oepB),
        },
      );
    }

    chart.setOption({
      backgroundColor: 'transparent',
      legend: {
        type: matchedViews ? 'plain' : 'scroll',
        selectedMode: matchedViews ? false : true,
        top: 0,
        left: 0,
        right: 8,
        itemGap: compact ? 8 : 10,
        textStyle: { color: chartTheme.text, fontSize: compact ? 11 : 12 },
      },
      tooltip: {
        trigger: 'axis',
        confine: true,
        backgroundColor: chartTheme.tooltipBg,
        borderColor: chartTheme.axis,
        textStyle: { color: chartTheme.textStrong, fontSize: 12 },
        formatter: (params: unknown) => formatAxisTooltip(params, currency),
      },
      grid: {
        left: compact ? 46 : isNarrow ? 58 : 72,
        right: compact ? 8 : 16,
        top: legendGridTop(series.map((item) => String(item.name ?? '')), ref.current.clientWidth, Boolean(matchedViews), compact),
        bottom: compact ? 26 : 42,
      },
      xAxis: {
        type: 'category',
        data: rps,
        name: 'Return Period',
        nameLocation: 'middle',
        nameGap: compact ? 16 : 26,
        axisLabel: { color: chartTheme.text, fontSize: compact ? 10 : 11 },
        axisLine: { lineStyle: { color: chartTheme.axis } },
      },
      yAxis: {
        type: 'value',
        name: compact ? '' : `Loss (${currency} M)`,
        nameLocation: 'middle',
        nameGap: compact ? 8 : isNarrow ? 38 : 50,
        nameTextStyle: { color: chartTheme.text, fontSize: compact ? 11 : 12 },
        axisLabel: { color: chartTheme.text, fontSize: compact ? 10 : 12, formatter: currencyAxisLabel(currency) },
        splitLine: { lineStyle: { color: chartTheme.grid } },
      },
      series,
    });
    publishSeries(ref.current, series);

    const names = series.map((item) => String(item.name ?? ''));
    const onResize = () => {
      const width = ref.current?.clientWidth ?? 0;
      chart.setOption({
        grid: {
          left: compact ? 46 : width < 520 ? 58 : 72,
          top: legendGridTop(names, width, Boolean(matchedViews), compact),
          bottom: compact ? 26 : 42,
        },
      });
      chart.resize();
    };
    window.addEventListener('resize', onResize);
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(onResize) : null;
    ro?.observe(ref.current);
    return () => {
      ro?.disconnect();
      window.removeEventListener('resize', onResize);
      chart.dispose();
    };
  }, [epDeltas, labelA, labelB, curveMode, views, metric, currency, compact]);

  return (
    <div
      ref={ref}
      className="chart-box"
      data-testid="portfolio-compare-ep-chart"
    />
  );
}
