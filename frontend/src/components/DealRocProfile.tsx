import * as echarts from 'echarts';
import { useEffect, useMemo, useRef, useState } from 'react';
import type { PortfolioRoc, RocReading, RocSeries } from '../types/dealAnalytics';
import { fmtMoneyM, fmtNum, fmtPct } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import { chartTheme } from './chartTheme';
import { SortableTh } from './SortableTh';

export type RocCapitalBasis = 'TVAR' | 'VAR' | 'ECONOMIC' | 'COLLATERAL';
type TailBasis = 'AEP' | 'OEP';

const BASIS_LABEL: Record<RocCapitalBasis, string> = {
  TVAR: 'TVaR',
  VAR: 'VaR',
  ECONOMIC: 'Economic Capital',
  COLLATERAL: 'Collateral / Limit',
};

function seriesFor(profile: PortfolioRoc, basis: RocCapitalBasis, tail: TailBasis): RocSeries | undefined {
  if (basis === 'COLLATERAL') return profile.series.find((row) => row.basis === 'COLLATERAL');
  return profile.series.find((row) => row.basis === basis && row.tail === tail);
}

function fmtBps(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—';
  const sign = value > 0 ? '+' : '';
  return `${sign}${fmtNum(value, 1)} bps`;
}

function marginalLabel(point: RocReading | undefined): string {
  if (!point) return '—';
  if (point.marginalRocPct != null) return fmtPct(point.marginalRocPct, 2);
  if (point.capitalReducing) return 'Capital-reducing';
  return '—';
}

function periodLabel(returnPeriod: number): string {
  return `1-in-${fmtNum(returnPeriod, 0)}`;
}

function preferredPeriod(points: RocReading[]): number | null {
  if (!points.length) return null;
  return (
    points.find((point) => Math.abs(point.returnPeriod - 250) < 1e-6)?.returnPeriod
    ?? points.find((point) => Math.abs(point.returnPeriod - 200) < 1e-6)?.returnPeriod
    ?? points[0].returnPeriod
  );
}

function RocCurve({
  points,
  profile,
  currency,
}: {
  points: RocReading[];
  profile: PortfolioRoc;
  currency: string;
}) {
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const host = ref.current;
    if (!host || points.length === 0) return;
    const chart = echarts.init(host);
    const labels = points.map((point) => periodLabel(point.returnPeriod));
    const withName = 'With';
    const withoutName = 'Without';

    chart.setOption({
      backgroundColor: 'transparent',
      legend: {
        top: 0,
        left: 0,
        textStyle: { color: chartTheme.text, fontSize: 12 },
        data: [withName, withoutName],
      },
      tooltip: {
        trigger: 'axis',
        confine: true,
        backgroundColor: chartTheme.tooltipBg,
        borderColor: chartTheme.tooltipBorder,
        textStyle: { color: chartTheme.textStrong, fontSize: 12 },
        formatter: (params: unknown) => {
          const row = (Array.isArray(params) ? params[0] : params) as { dataIndex?: number } | undefined;
          const point = points[row?.dataIndex ?? 0];
          if (!point) return '';
          const marginal = marginalLabel(point);
          return [
            `<b>${periodLabel(point.returnPeriod)}</b>`,
            `Without RoC: <b>${fmtPct(point.withoutRocPct, 2)}</b>`,
            `With RoC: <b>${fmtPct(point.withRocPct, 2)}</b>`,
            `Delta (bps): <b>${fmtBps(point.deltaBps)}</b>`,
            `Expected profit: <b>${fmtMoneyM(profile.withoutExpectedProfit, 2)}</b> without · <b>${fmtMoneyM(profile.withExpectedProfit, 2)}</b> with`,
            `Capital: <b>${fmtMoneyM(point.withoutCapital, 2)}</b> without · <b>${fmtMoneyM(point.withCapital, 2)}</b> with`,
            `Marginal RoC: <b>${marginal}</b>`,
          ].join('<br/>');
        },
      },
      grid: { left: 58, right: 16, top: 32, bottom: 48 },
      xAxis: {
        type: 'category',
        data: labels,
        axisLabel: { color: chartTheme.text, fontSize: 11, interval: 0, rotate: 28 },
        axisLine: { lineStyle: { color: chartTheme.axis } },
      },
      yAxis: {
        type: 'value',
        name: 'RoC (%)',
        nameLocation: 'middle',
        nameGap: 40,
        nameTextStyle: { color: chartTheme.text, fontSize: 12 },
        axisLabel: { color: chartTheme.text, formatter: '{value}%' },
        splitLine: { lineStyle: { color: chartTheme.grid } },
      },
      series: [
        {
          name: withName,
          type: 'line',
          smooth: false,
          showSymbol: true,
          symbolSize: 7,
          connectNulls: false,
          lineStyle: { color: chartTheme.brass, width: 2.5, type: 'solid' },
          itemStyle: { color: chartTheme.brass },
          data: points.map((point) => point.withRocPct),
        },
        {
          name: withoutName,
          type: 'line',
          smooth: false,
          showSymbol: true,
          symbolSize: 6,
          connectNulls: false,
          lineStyle: { color: chartTheme.blue, width: 2, type: 'dashed' },
          itemStyle: { color: chartTheme.blue },
          data: points.map((point) => point.withoutRocPct),
        },
      ],
    });

    const onResize = () => chart.resize();
    window.addEventListener('resize', onResize);
    const observer = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(onResize) : null;
    observer?.observe(host);
    return () => {
      observer?.disconnect();
      window.removeEventListener('resize', onResize);
      chart.dispose();
    };
  }, [currency, points, profile.withExpectedProfit, profile.withoutExpectedProfit]);

  return (
    <div
      ref={ref}
      className="chart-box"
      data-testid="deal-roc-chart"
      data-with-line="solid"
      data-without-line="dashed"
      data-currency={currency}
    />
  );
}

export function DealRocProfile({
  profile,
  tail,
  currency,
}: {
  profile: PortfolioRoc;
  tail: TailBasis;
  currency: string;
}) {
  const [capitalBasis, setCapitalBasis] = useState<RocCapitalBasis>('TVAR');
  const [period, setPeriod] = useState(250);
  const [sort, setSort] = useState<TableSort | null>(null);
  const basis = capitalBasis === 'COLLATERAL' && !profile.collateralAvailable ? 'TVAR' : capitalBasis;
  const series = useMemo(() => seriesFor(profile, basis, tail), [profile, basis, tail]);
  const points = useMemo(
    () => [...(series?.points ?? [])].sort((a, b) => a.returnPeriod - b.returnPeriod),
    [series],
  );
  const chosen = preferredPeriod(points);
  const activePeriod = points.some((point) => Math.abs(point.returnPeriod - period) < 1e-6) ? period : chosen;
  const benchmark = points.find((point) => activePeriod != null && Math.abs(point.returnPeriod - activePeriod) < 1e-6);

  useEffect(() => {
    if (activePeriod != null && Math.abs(activePeriod - period) > 1e-6) setPeriod(activePeriod);
  }, [activePeriod, period]);

  const tailName = tail === 'OEP' ? 'OEP' : 'AEP';
  const basisName = BASIS_LABEL[basis];
  const title = basis === 'COLLATERAL'
    ? 'Portfolio RoC · Collateral / Limit'
    : `Portfolio RoC · ${tailName} · ${basisName}`;

  return (
    <section className="deal-roc" data-testid="deal-roc-profile" aria-label="Portfolio return on capital">
      <div className="deal-roc-head">
        <div>
          <h3 className="deal-section-title" style={{ marginTop: 0 }}>{title}</h3>
          <p className="deal-roc-note">
            Solid line is with the deal. Dashed line is without it. RoC is portfolio expected profit divided by capital.
            Economic capital is tail TVaR minus expected profit. A deal that cuts capital shows Capital-reducing.
          </p>
        </div>
        <label className="deal-line-field">
          Capital basis
          <select
            aria-label="Capital basis"
            data-testid="deal-roc-basis"
            title="TVaR and VaR are the tail at each return period. Economic capital is that TVaR minus expected profit. Collateral / Limit is deployed collateral already stored on the book."
            value={basis}
            onChange={(event) => setCapitalBasis(event.target.value as RocCapitalBasis)}
          >
            <option value="TVAR">TVaR</option>
            <option value="VAR">VaR</option>
            <option value="ECONOMIC">Economic Capital</option>
            {profile.collateralAvailable ? <option value="COLLATERAL">Collateral / Limit</option> : null}
          </select>
        </label>
      </div>

      {points.length === 0 ? (
        <p className="deal-roc-note" data-testid="deal-roc-empty">No capital at these return periods.</p>
      ) : (
        <>
          <div className="deal-roc-layout">
            <RocCurve points={points} profile={profile} currency={currency} />
            <div className="deal-roc-benchmark" data-testid="deal-roc-benchmark">
              <label className="deal-roc-benchmark-label">
                Benchmark return period
                <select
                  aria-label="Benchmark return period"
                  data-testid="deal-roc-benchmark-period"
                  value={activePeriod ?? ''}
                  onChange={(event) => setPeriod(Number(event.target.value))}
                >
                  {points.map((point) => (
                    <option key={point.returnPeriod} value={point.returnPeriod}>
                      {periodLabel(point.returnPeriod)}
                    </option>
                  ))}
                </select>
              </label>
              <div className="deal-roc-metrics">
                <div>
                  <div className="deal-roc-metric-label">Without RoC</div>
                  <div className="deal-roc-metric-value" data-testid="deal-roc-without">{fmtPct(benchmark?.withoutRocPct, 2)}</div>
                </div>
                <div>
                  <div className="deal-roc-metric-label">With RoC</div>
                  <div className="deal-roc-metric-value" data-testid="deal-roc-with">{fmtPct(benchmark?.withRocPct, 2)}</div>
                </div>
                <div>
                  <div className="deal-roc-metric-label">Delta (bps)</div>
                  <div className="deal-roc-metric-value" data-testid="deal-roc-delta">{fmtBps(benchmark?.deltaBps)}</div>
                </div>
                <div>
                  <div className="deal-roc-metric-label">Marginal RoC</div>
                  <div className="deal-roc-metric-value" data-testid="deal-roc-marginal">{marginalLabel(benchmark)}</div>
                </div>
              </div>
              <p className="deal-roc-sub">
                Expected profit {fmtMoneyM(profile.withoutExpectedProfit, 2)} without · {fmtMoneyM(profile.withExpectedProfit, 2)} with
                {benchmark ? ` · capital ${fmtMoneyM(benchmark.withoutCapital, 2)} without · ${fmtMoneyM(benchmark.withCapital, 2)} with` : ''}
              </p>
              {basis === 'COLLATERAL' ? (
                <p className="deal-roc-sub deal-roc-flat">Collateral does not change with the return period.</p>
              ) : null}
            </div>
          </div>

          <div className="table-wrap">
            <table className="dense-table" data-testid="deal-roc-table">
              <thead>
                <tr>
                  <SortableTh column="rp" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))}>Return Period</SortableTh>
                  <SortableTh column="withoutCapital" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">Without Capital</SortableTh>
                  <SortableTh column="withCapital" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">With Capital</SortableTh>
                  <SortableTh column="deltaCapital" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">Δ Capital</SortableTh>
                  <SortableTh column="withoutRoc" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">Without RoC</SortableTh>
                  <SortableTh column="withRoc" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">With RoC</SortableTh>
                  <SortableTh column="deltaBps" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">Delta (bps)</SortableTh>
                  <SortableTh column="marginalRoc" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">Marginal RoC</SortableTh>
                </tr>
              </thead>
              <tbody>
                {sortBy(points, sort, (row, column) => {
                  if (column === 'rp') return row.returnPeriod;
                  if (column === 'withoutCapital') return row.withoutCapital;
                  if (column === 'withCapital') return row.withCapital;
                  if (column === 'deltaCapital') return row.deltaCapital;
                  if (column === 'withoutRoc') return row.withoutRocPct;
                  if (column === 'withRoc') return row.withRocPct;
                  if (column === 'deltaBps') return row.deltaBps;
                  if (column === 'marginalRoc') return row.marginalRocPct;
                  return null;
                }).map((row) => (
                  <tr key={row.returnPeriod} data-testid={`deal-roc-row-${row.returnPeriod}`}>
                    <td>{periodLabel(row.returnPeriod)}</td>
                    <td className="num">{fmtMoneyM(row.withoutCapital, 2)}</td>
                    <td className="num">{fmtMoneyM(row.withCapital, 2)}</td>
                    <td className="num">{fmtMoneyM(row.deltaCapital, 2, { signed: true })}</td>
                    <td className="num">{fmtPct(row.withoutRocPct, 2)}</td>
                    <td className="num">{fmtPct(row.withRocPct, 2)}</td>
                    <td className="num">{fmtBps(row.deltaBps)}</td>
                    <td className="num">{marginalLabel(row)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}
