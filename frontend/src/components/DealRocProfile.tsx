import * as echarts from 'echarts';
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import type { EpDeltaPoint } from '../types/contracts';
import type { PortfolioRoc, RocReading, RocSeries } from '../types/dealAnalytics';
import { fmtNum, fmtPct, moneyIn } from '../utils/format';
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

const WITH_DEAL = 'With Deal';
const WITHOUT_DEAL = 'Without Deal';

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

interface ReturnRow {
  returnPeriod: number;
  lossWithout: number | null;
  lossWith: number | null;
  tvarWithout: number | null;
  tvarWith: number | null;
  roc?: RocReading;
}

function returnRows(epDeltas: EpDeltaPoint[], points: RocReading[], tail: TailBasis): ReturnRow[] {
  const byPeriod = new Map<number, ReturnRow>();
  for (const row of epDeltas) {
    const oep = tail === 'OEP';
    byPeriod.set(row.returnPeriod, {
      returnPeriod: row.returnPeriod,
      lossWithout: oep ? row.oepB : row.aepB,
      lossWith: oep ? row.oepA : row.aepA,
      tvarWithout: oep ? row.oepTvarB : row.aepTvarB,
      tvarWith: oep ? row.oepTvarA : row.aepTvarA,
    });
  }
  for (const point of points) {
    const existing = byPeriod.get(point.returnPeriod);
    if (existing) {
      existing.roc = point;
    } else {
      byPeriod.set(point.returnPeriod, {
        returnPeriod: point.returnPeriod,
        lossWithout: null,
        lossWith: null,
        tvarWithout: null,
        tvarWith: null,
        roc: point,
      });
    }
  }
  return [...byPeriod.values()].sort((a, b) => a.returnPeriod - b.returnPeriod);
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
  const { fmtMoneyM } = moneyIn(currency);
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const host = ref.current;
    if (!host || points.length === 0) return;
    const chart = echarts.init(host);
    const labels = points.map((point) => periodLabel(point.returnPeriod));

    chart.setOption({
      backgroundColor: 'transparent',
      legend: {
        top: 0,
        left: 0,
        itemGap: 8,
        textStyle: { color: chartTheme.text, fontSize: 11 },
        data: [WITH_DEAL, WITHOUT_DEAL],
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
          return [
            `<b>${periodLabel(point.returnPeriod)}</b>`,
            `RoC (${WITHOUT_DEAL}): <b>${fmtPct(point.withoutRocPct, 2)}</b>`,
            `RoC (${WITH_DEAL}): <b>${fmtPct(point.withRocPct, 2)}</b>`,
            `Delta (bps): <b>${fmtBps(point.deltaBps)}</b>`,
            `Expected profit: <b>${fmtMoneyM(profile.withoutExpectedProfit, 2)}</b> ${WITHOUT_DEAL} · <b>${fmtMoneyM(profile.withExpectedProfit, 2)}</b> ${WITH_DEAL}`,
            `Capital: <b>${fmtMoneyM(point.withoutCapital, 2)}</b> ${WITHOUT_DEAL} · <b>${fmtMoneyM(point.withCapital, 2)}</b> ${WITH_DEAL}`,
            `Marginal RoC: <b>${marginalLabel(point)}</b>`,
          ].join('<br/>');
        },
      },
      grid: { left: 46, right: 8, top: 28, bottom: 36 },
      xAxis: {
        type: 'category',
        data: labels,
        axisLabel: { color: chartTheme.text, fontSize: 10, interval: 0, rotate: 32 },
        axisLine: { lineStyle: { color: chartTheme.axis } },
      },
      yAxis: {
        type: 'value',
        name: 'RoC (%)',
        nameLocation: 'middle',
        nameGap: 32,
        nameTextStyle: { color: chartTheme.text, fontSize: 11 },
        axisLabel: { color: chartTheme.text, fontSize: 10, formatter: '{value}%' },
        splitLine: { lineStyle: { color: chartTheme.grid } },
      },
      series: [
        {
          name: WITH_DEAL,
          type: 'line',
          smooth: false,
          showSymbol: true,
          symbolSize: 6,
          connectNulls: false,
          lineStyle: { color: chartTheme.brass, width: 2.5, type: 'solid' },
          itemStyle: { color: chartTheme.brass },
          data: points.map((point) => point.withRocPct),
        },
        {
          name: WITHOUT_DEAL,
          type: 'line',
          smooth: false,
          showSymbol: true,
          symbolSize: 5,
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
  epDeltas = [],
  charts = null,
}: {
  profile: PortfolioRoc;
  tail: TailBasis;
  currency: string;
  epDeltas?: EpDeltaPoint[];
  charts?: ReactNode;
}) {
  const { fmtMoneyM } = moneyIn(currency);
  const [capitalBasis, setCapitalBasis] = useState<RocCapitalBasis>('TVAR');
  const [period, setPeriod] = useState(250);
  const [sort, setSort] = useState<TableSort | null>(null);
  const basis = capitalBasis === 'COLLATERAL' && !profile.collateralAvailable ? 'TVAR' : capitalBasis;
  const series = useMemo(() => seriesFor(profile, basis, tail), [profile, basis, tail]);
  const points = useMemo(
    () => [...(series?.points ?? [])].sort((a, b) => a.returnPeriod - b.returnPeriod),
    [series],
  );
  const rows = useMemo(() => returnRows(epDeltas, points, tail), [epDeltas, points, tail]);
  const chosen = preferredPeriod(points);
  const activePeriod = points.some((point) => Math.abs(point.returnPeriod - period) < 1e-6) ? period : chosen;
  const benchmark = points.find((point) => activePeriod != null && Math.abs(point.returnPeriod - activePeriod) < 1e-6);
  const showCapital = basis === 'ECONOMIC' || basis === 'COLLATERAL';
  const tailName = tail === 'OEP' ? 'OEP' : 'AEP';

  useEffect(() => {
    if (activePeriod != null && Math.abs(activePeriod - period) > 1e-6) setPeriod(activePeriod);
  }, [activePeriod, period]);

  return (
    <section className="deal-roc" data-testid="deal-roc-profile" aria-label="Portfolio return on capital">
      <div className="deal-roc-bar">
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
        <div className="deal-roc-benchmark" data-testid="deal-roc-benchmark">
          <label className="deal-line-field">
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
              <div className="deal-roc-metric-label">RoC ({WITHOUT_DEAL})</div>
              <div className="deal-roc-metric-value" data-testid="deal-roc-without">{fmtPct(benchmark?.withoutRocPct, 2)}</div>
            </div>
            <div>
              <div className="deal-roc-metric-label">RoC ({WITH_DEAL})</div>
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
        </div>
        <p className="deal-roc-note">
          Solid is {WITH_DEAL}. Dashed is {WITHOUT_DEAL}.
          {benchmark
            ? ` Expected profit ${fmtMoneyM(profile.withoutExpectedProfit, 2)} ${WITHOUT_DEAL} · ${fmtMoneyM(profile.withExpectedProfit, 2)} ${WITH_DEAL}.`
            : ''}
        </p>
        {basis === 'COLLATERAL' ? (
          <p className="deal-roc-note deal-roc-flat">Collateral does not change with the return period.</p>
        ) : null}
      </div>

      <div className="deal-charts" data-testid="deal-chart-row">
        <section>
          <div className="deal-chart-title">Portfolio RoC</div>
          {points.length === 0 ? (
            <p className="deal-roc-note" data-testid="deal-roc-empty">No capital at these return periods.</p>
          ) : (
            <RocCurve points={points} profile={profile} currency={currency} />
          )}
        </section>
        {charts}
      </div>

      {rows.length === 0 ? null : (
        <div className="table-wrap">
          <table className="dense-table" data-testid="deal-return-table">
            <thead>
              <tr>
                <SortableTh column="rp" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))}>Return Period</SortableTh>
                <SortableTh column="lossWithout" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">{tailName} ({WITHOUT_DEAL})</SortableTh>
                <SortableTh column="lossWith" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">{tailName} ({WITH_DEAL})</SortableTh>
                <SortableTh column="tvarWithout" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">TVaR ({WITHOUT_DEAL})</SortableTh>
                <SortableTh column="tvarWith" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">TVaR ({WITH_DEAL})</SortableTh>
                {showCapital ? (
                  <>
                    <SortableTh column="withoutCapital" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">Capital ({WITHOUT_DEAL})</SortableTh>
                    <SortableTh column="withCapital" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">Capital ({WITH_DEAL})</SortableTh>
                  </>
                ) : null}
                <SortableTh column="withoutRoc" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">RoC ({WITHOUT_DEAL})</SortableTh>
                <SortableTh column="withRoc" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">RoC ({WITH_DEAL})</SortableTh>
                <SortableTh column="marginalRoc" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">Marginal RoC</SortableTh>
              </tr>
            </thead>
            <tbody>
              {sortBy(rows, sort, (row, column) => {
                if (column === 'rp') return row.returnPeriod;
                if (column === 'lossWithout') return row.lossWithout;
                if (column === 'lossWith') return row.lossWith;
                if (column === 'tvarWithout') return row.tvarWithout;
                if (column === 'tvarWith') return row.tvarWith;
                if (column === 'withoutCapital') return row.roc?.withoutCapital;
                if (column === 'withCapital') return row.roc?.withCapital;
                if (column === 'withoutRoc') return row.roc?.withoutRocPct;
                if (column === 'withRoc') return row.roc?.withRocPct;
                if (column === 'marginalRoc') return row.roc?.marginalRocPct;
                return null;
              }).map((row) => (
                <tr key={row.returnPeriod} data-testid={`deal-roc-row-${row.returnPeriod}`}>
                  <td>{periodLabel(row.returnPeriod)}</td>
                  <td className="num">{fmtMoneyM(row.lossWithout, 2)}</td>
                  <td className="num">{fmtMoneyM(row.lossWith, 2)}</td>
                  <td className="num">{fmtMoneyM(row.tvarWithout, 2)}</td>
                  <td className="num">{fmtMoneyM(row.tvarWith, 2)}</td>
                  {showCapital ? (
                    <>
                      <td className="num">{fmtMoneyM(row.roc?.withoutCapital, 2)}</td>
                      <td className="num">{fmtMoneyM(row.roc?.withCapital, 2)}</td>
                    </>
                  ) : null}
                  <td className="num">{fmtPct(row.roc?.withoutRocPct, 2)}</td>
                  <td className="num">{fmtPct(row.roc?.withRocPct, 2)}</td>
                  <td className="num">{marginalLabel(row.roc)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
