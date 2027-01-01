import * as echarts from 'echarts';
import { useEffect, useMemo, useRef, useState } from 'react';
import { api, type ProgrammeProfile } from '../api/client';
import { rememberedAuditName } from '../audit/rememberedName';
import { escapeHtml } from '../utils/escapeHtml';
import { fmtPct, moneyIn } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import { chartTheme } from './chartTheme';
import { SortableTh } from './SortableTh';

export interface RateCurvePoint {
  elPct: number;
  rolPct: number;
}

export interface RateMethodLayer {
  layerId: string;
  label: string;
  elPct?: number | null;
  rolPct?: number | null;
  premiumM?: number | null;
  attachmentM?: number | null;
  matchedLabel?: string | null;
  matchedElPct?: number | null;
  elGapPts?: number | null;
  theoreticalRolPct?: number | null;
  theoreticalPremiumM?: number | null;
  rateChangePct?: number | null;
  inHeadline: boolean;
  note?: string | null;
}

export interface RateMethod {
  methodId: string;
  label: string;
  primary: boolean;
  usesExpectedLoss: boolean;
  independentOfUplift: boolean;
  programmeRateChangePct?: number | null;
  thisYearPremiumM?: number | null;
  theoreticalPremiumM?: number | null;
  premiumGapM?: number | null;
  note: string;
  layers: RateMethodLayer[];
}

export interface RateChangeLayerPoint {
  layerId: string;
  label: string;
  elPct?: number | null;
  rolPct?: number | null;
}

export interface RateChangeView {
  view: 'ADJUSTED' | 'UNADJUSTED';
  priorLayers: RateChangeLayerPoint[];
  currentLayers: RateChangeLayerPoint[];
  priorCurve: RateCurvePoint[];
  powerCurve: RateCurvePoint[];
  curveNote: string;
  methods: RateMethod[];
  headlinePct?: number | null;
  headlineUnavailable?: string | null;
}

export interface RateChangeComparison {
  priorProgrammeId: string;
  priorProgrammeName?: string | null;
  priorTreatyYear?: number | null;
  currency?: string;
  unavailableReason?: string | null;
  basis?: string;
  headlineLabel?: string;
  customNote?: string | null;
  enteredName?: string | null;
  nameUnverified?: boolean;
  storedRarcPct?: number | null;
  rarcNote?: string | null;
  modelVendorBasis?: 'PRIMARY' | 'RMS' | 'AIR' | string;
  resolvedModelVendor?: string | null;
  views: Partial<Record<'ADJUSTED' | 'UNADJUSTED', RateChangeView>>;
}

const PRIMARY_METHOD = 'curve-interpolation';

function methodOf(view: RateChangeView | undefined, methodId: string): RateMethod | undefined {
  return view?.methods.find((method) => method.methodId === methodId);
}

function rateColor(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return 'var(--text-faint)';
  return value >= 0 ? 'var(--positive)' : 'var(--negative)';
}

function RateChart({ view }: { view: RateChangeView }) {
  const ref = useRef<HTMLDivElement | null>(null);
  const curve = methodOf(view, PRIMARY_METHOD);

  useEffect(() => {
    const host = ref.current;
    if (!host || view.priorCurve.length === 0) return;
    const chart = echarts.init(host);
    const gaps: (number[] | null)[] = [];
    for (const row of curve?.layers ?? []) {
      if (row.elPct == null || row.rolPct == null || row.theoreticalRolPct == null) continue;
      gaps.push([row.elPct, row.theoreticalRolPct], [row.elPct, row.rolPct], null);
    }
    const series: echarts.SeriesOption[] = [
      {
        name: "Last year's curve",
        type: 'line',
        showSymbol: false,
        data: view.priorCurve.map((point) => [point.elPct, point.rolPct]),
        lineStyle: { color: chartTheme.blue, width: 2 },
        z: 1,
      },
    ];
    if (view.powerCurve.length > 1) {
      series.push({
        name: 'Power fit',
        type: 'line',
        showSymbol: false,
        data: view.powerCurve.map((point) => [point.elPct, point.rolPct]),
        lineStyle: { color: chartTheme.slate, width: 1.5, type: 'dashed' },
        z: 1,
      });
    }
    series.push(
      {
        name: 'Last year',
        type: 'scatter',
        data: view.priorLayers
          .filter((layer) => layer.elPct != null && layer.rolPct != null)
          .map((layer) => ({ name: layer.label, value: [layer.elPct, layer.rolPct] })),
        itemStyle: { color: chartTheme.blue },
        symbolSize: 9,
        z: 3,
      },
      {
        name: 'This year',
        type: 'scatter',
        data: view.currentLayers
          .filter((layer) => layer.elPct != null && layer.rolPct != null)
          .map((layer) => ({ name: layer.label, value: [layer.elPct, layer.rolPct] })),
        itemStyle: { color: chartTheme.brass },
        symbolSize: 9,
        z: 4,
      },
    );
    if (gaps.length > 0) {
      series.push({
        name: 'Gap to last year',
        type: 'line',
        showSymbol: false,
        data: gaps as [number, number][],
        lineStyle: { color: chartTheme.teal, width: 1.25, type: 'dotted' },
        tooltip: { show: false },
        z: 2,
      });
    }
    chart.setOption({
      backgroundColor: 'transparent',
      animation: false,
      grid: { left: 52, right: 16, top: 28, bottom: 42 },
      legend: {
        type: 'scroll',
        top: 0,
        left: 0,
        right: 8,
        textStyle: { color: chartTheme.text, fontSize: 11 },
      },
      tooltip: {
        trigger: 'item',
        backgroundColor: chartTheme.tooltipBg,
        borderColor: chartTheme.tooltipBorder,
        textStyle: { color: chartTheme.textStrong, fontSize: 12 },
        formatter: (params: unknown) => {
          const item = params as { seriesName?: string; name?: string; value?: number[] };
          const value = item.value;
          const seriesName = escapeHtml(item.seriesName);
          if (!value || value.length < 2) return seriesName;
          const name = item.name ? `${escapeHtml(item.name)}<br/>` : '';
          return `${name}${seriesName}<br/>EL ${fmtPct(value[0], 2)} · ROL ${fmtPct(value[1], 2)}`;
        },
      },
      xAxis: {
        type: 'value',
        name: 'EL % of limit',
        nameLocation: 'middle',
        nameGap: 26,
        nameTextStyle: { color: chartTheme.text, fontSize: 11 },
        axisLabel: { color: chartTheme.text, formatter: '{value}%' },
        splitLine: { lineStyle: { color: chartTheme.grid } },
      },
      yAxis: {
        type: 'value',
        name: 'ROL %',
        nameLocation: 'middle',
        nameGap: 40,
        nameTextStyle: { color: chartTheme.text, fontSize: 11 },
        axisLabel: { color: chartTheme.text, formatter: '{value}%' },
        splitLine: { lineStyle: { color: chartTheme.grid } },
      },
      series,
    });
    const fit = () => {
      const width = host.parentElement?.clientWidth || host.clientWidth;
      if (width > 0) chart.resize({ width });
      else chart.resize();
    };
    fit();
    const onResize = () => fit();
    window.addEventListener('resize', onResize);
    const observer = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(onResize) : null;
    observer?.observe(host);
    return () => {
      observer?.disconnect();
      window.removeEventListener('resize', onResize);
      chart.dispose();
    };
  }, [view, curve]);

  if (view.priorCurve.length === 0) {
    return <div style={{ color: 'var(--text-muted)', fontSize: 12 }}>{view.curveNote}</div>;
  }
  return (
    <div>
      <div ref={ref} className="chart-box" data-testid="rate-change-chart" style={{ width: '100%', maxWidth: '100%', height: 280, minWidth: 0 }} />
      <div style={{ fontSize: 11, color: 'var(--text-faint)', marginTop: 4 }}>{view.curveNote}</div>
    </div>
  );
}

function ViewCard({
  title,
  detail,
  method,
  selected,
  onSelect,
  testId,
  currency,
}: {
  title: string;
  detail: string;
  method: RateMethod | undefined;
  selected: boolean;
  onSelect: () => void;
  testId: string;
  currency?: string;
}) {
  const { fmtMoneyM } = moneyIn(currency);
  const rate = method?.programmeRateChangePct;
  return (
    <button
      type="button"
      data-testid={testId}
      onClick={onSelect}
      style={{
        flex: '1 1 240px',
        textAlign: 'left',
        background: selected ? 'rgba(23, 55, 98, 0.06)' : 'var(--surface)',
        border: selected ? '1px solid var(--accent)' : '1px solid var(--border-strong)',
        borderRadius: 6,
        padding: 10,
        cursor: 'pointer',
      }}
    >
      <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>{title}</div>
      <div style={{ fontSize: 11, color: 'var(--text-faint)' }}>{detail}</div>
      <div data-testid={`${testId}-rate`} style={{ fontSize: 20, fontWeight: 700, color: rateColor(rate), marginTop: 4 }}>
        {fmtPct(rate, 2, { signed: true })}
      </div>
      <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 2 }}>
        This year {fmtMoneyM(method?.thisYearPremiumM, 2)} · last year would have charged{' '}
        {fmtMoneyM(method?.theoreticalPremiumM, 2)} · gap {fmtMoneyM(method?.premiumGapM, 2, { signed: true })}
      </div>
    </button>
  );
}

/** The programme dossier sits in a ledger row that is wider than the screen. Keep this panel inside the visible scrollport. */
function useVisibleFrame(active: boolean) {
  const ref = useRef<HTMLDivElement | null>(null);
  const [width, setWidth] = useState<number | null>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el || !active) return;
    const wrap = el.closest('.table-wrap');
    if (!(wrap instanceof HTMLElement)) return;
    const measure = () => {
      const cell = el.closest('td');
      const card = el.closest('.dossier-inline-card');
      const cellPad = cell instanceof HTMLElement
        ? parseFloat(getComputedStyle(cell).paddingLeft) + parseFloat(getComputedStyle(cell).paddingRight)
        : 0;
      const cardPad = card instanceof HTMLElement
        ? parseFloat(getComputedStyle(card).paddingLeft) + parseFloat(getComputedStyle(card).paddingRight)
        : 0;
      const next = Math.floor(wrap.clientWidth - cellPad - cardPad);
      if (next > 0) setWidth(next);
    };
    measure();
    const observer = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(measure) : null;
    observer?.observe(wrap);
    window.addEventListener('resize', measure);
    return () => {
      observer?.disconnect();
      window.removeEventListener('resize', measure);
    };
  }, [active]);
  return { ref, width };
}

export function ProgrammeRateChange({
  comparison,
  programmeId,
  profile,
  expectedVersion,
  onSaved,
}: {
  comparison: RateChangeComparison | null;
  programmeId?: string;
  profile?: ProgrammeProfile;
  expectedVersion?: number;
  onSaved?: (savedProfile?: ProgrammeProfile) => void;
}) {
  const { fmtMoneyM } = moneyIn(comparison?.currency);
  const [viewName, setViewName] = useState<'ADJUSTED' | 'UNADJUSTED'>('ADJUSTED');
  const [layerSort, setLayerSort] = useState<TableSort | null>(null);
  const savedBasis = comparison?.basis || PRIMARY_METHOD;
  const savedModelVendor =
    comparison?.modelVendorBasis || profile?.rateChangeModelVendor || 'PRIMARY';
  const [methodId, setMethodId] = useState(savedBasis === 'custom' ? 'power-curve' : savedBasis);
  const [basis, setBasis] = useState(savedBasis);
  const [modelVendor, setModelVendor] = useState<string>(savedModelVendor);
  const [customPct, setCustomPct] = useState(comparison?.views.ADJUSTED?.headlinePct != null && savedBasis === 'custom' ? String(comparison.views.ADJUSTED.headlinePct) : '');
  const [note, setNote] = useState(comparison?.customNote || '');
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    const nextBasis = comparison?.basis || PRIMARY_METHOD;
    setBasis(nextBasis);
    setMethodId(nextBasis === 'custom' ? 'power-curve' : nextBasis);
    setNote(comparison?.customNote || '');
    setModelVendor(comparison?.modelVendorBasis || profile?.rateChangeModelVendor || 'PRIMARY');
    setCustomPct(
      comparison?.views.ADJUSTED?.headlinePct != null && nextBasis === 'custom'
        ? String(comparison.views.ADJUSTED.headlinePct)
        : '',
    );
  }, [
    programmeId,
    comparison?.basis,
    comparison?.customNote,
    comparison?.modelVendorBasis,
    comparison?.views.ADJUSTED?.headlinePct,
    profile?.rateChangeModelVendor,
  ]);
  const saveChoice = async () => {
    if (!programmeId || !profile) return;
    setSaving(true);
    setSaveError(null);
    try {
      const number = basis === 'custom' ? Number(customPct) : null;
      if (basis === 'custom' && !Number.isFinite(number)) {
        throw new Error('Enter the custom rate change');
      }
      const nextProfile: ProgrammeProfile = {
        ...profile,
        rateChangeBasis: basis,
        rateChangeCustomPct: basis === 'custom' ? number : null,
        rateChangeNote: note.trim(),
        rateChangeEnteredName: rememberedAuditName().trim(),
        rateChangeModelVendor: modelVendor || 'PRIMARY',
      };
      await api.updateContract(programmeId, {
        expectedVersion,
        profile: nextProfile,
      });
      onSaved?.(nextProfile);
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };
  const frame = useVisibleFrame(comparison != null);
  const adjusted = comparison?.views.ADJUSTED;
  const unadjusted = comparison?.views.UNADJUSTED;
  const shown = viewName === 'ADJUSTED' ? adjusted : unadjusted;
  const methods = shown?.methods ?? adjusted?.methods ?? unadjusted?.methods ?? [];
  const selected = useMemo(() => methods.find((method) => method.methodId === methodId) ?? methods[0], [methods, methodId]);

  if (!comparison) {
    return (
      <div className="panel" data-testid="programme-rate-change">
        <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)' }}>Rate change vs prior year</div>
        <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 6 }}>
          A prior year is linked, but the comparison is not available.
        </div>
      </div>
    );
  }

  const priorLabel = [comparison.priorTreatyYear, comparison.priorProgrammeName].filter(Boolean).join(' · ');

  return (
    <div
      ref={frame.ref}
      className="panel"
      data-testid="programme-rate-change"
      style={{
        width: frame.width ?? '100%',
        maxWidth: '100%',
        minWidth: 0,
        overflow: 'hidden',
        position: frame.width ? 'sticky' : undefined,
        left: frame.width ? 0 : undefined,
      }}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
        <div>
          <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)' }}>Rate change vs prior year</div>
          <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 2 }}>
            {priorLabel || comparison.priorProgrammeId}.
            {comparison.resolvedModelVendor ? ` Model basis: ${comparison.resolvedModelVendor}.` : ''} Headline:{' '}
            {comparison.headlineLabel || 'Power curve'}
            {comparison.basis === 'custom' ? ' (manual)' : ''}
            {adjusted?.headlinePct != null ? ` ${fmtPct(adjusted.headlinePct, 2, { signed: true })}` : ''}.
            {comparison.enteredName ? ` Chosen by ${comparison.enteredName} (unverified).` : ''}
            {comparison.customNote ? ` ${comparison.customNote}` : ''} Calculated methods stay visible. Saving a choice does not change stored RARC, premium, brokerage, or modelled loss.
          </div>
        </div>
      </div>

      {comparison.resolvedModelVendor && comparison.resolvedModelVendor.includes('vs') ? (
        <div
          role="alert"
          data-testid="rate-change-vendor-mismatch"
          style={{
            fontSize: 11.5,
            marginBottom: 8,
            padding: '6px 9px',
            borderRadius: 5,
            border: '1px solid var(--warning, #d97706)',
            background: 'rgba(217, 119, 6, 0.12)',
            color: 'var(--text)',
          }}
        >
          <strong style={{ color: 'var(--warning, #d97706)' }}>Cross-vendor YoY comparison ({comparison.resolvedModelVendor}):</strong>{' '}
          The current and prior treaty years do not share a common vendor model run for the selected model basis.
        </div>
      ) : null}
      {comparison.rarcNote ? (
        <div style={{ fontSize: 12, marginBottom: 8 }} data-testid="rate-change-rarc-note">{comparison.rarcNote}</div>
      ) : null}
      {(adjusted?.headlineUnavailable || unadjusted?.headlineUnavailable) && (
        <div style={{ fontSize: 12, marginBottom: 8 }} data-testid="rate-change-unavailable">
          {adjusted?.headlineUnavailable || unadjusted?.headlineUnavailable}
        </div>
      )}
      {programmeId && profile ? (
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'end', marginBottom: 10 }} data-testid="rate-change-choice">
          <label>
            Headline basis
            <select aria-label="Rate change headline basis" value={basis} onChange={(e) => setBasis(e.target.value)}>
              <option value="power-curve">Power curve</option>
              <option value="matched-el">Matched EL</option>
              <option value="same-attachment">Same attachment</option>
              <option value="custom">Custom number</option>
            </select>
          </label>
          <label>
            YoY Model Basis
            <select
              aria-label="Rate change model vendor basis"
              data-testid="rate-change-model-vendor"
              value={modelVendor}
              onChange={(e) => setModelVendor(e.target.value)}
              title="Defaults to the firm-wide Primary Portfolio Rollup Model. Swap to RMS or AIR for an apples-to-apples YoY comparison if last year was priced in the other model."
            >
              <option value="PRIMARY">
                Firm Primary
                {comparison.resolvedModelVendor &&
                (comparison.modelVendorBasis || 'PRIMARY') === 'PRIMARY' &&
                !comparison.resolvedModelVendor.includes('vs')
                  ? ` (${comparison.resolvedModelVendor})`
                  : ''}
              </option>
              <option value="RMS">Moody&apos;s RMS (Apples-to-Apples)</option>
              <option value="AIR">Verisk AIR (Apples-to-Apples)</option>
            </select>
          </label>
          {basis === 'custom' ? (
            <label>
              Custom %
              <input aria-label="Custom rate change percent" value={customPct} onChange={(e) => setCustomPct(e.target.value)} />
            </label>
          ) : null}
          <label>
            Note
            <input aria-label="Rate change note" value={note} onChange={(e) => setNote(e.target.value)} />
          </label>
          <button type="button" className="btn" disabled={saving} onClick={() => void saveChoice()}>
            Save headline
          </button>
          {saveError ? <div className="error-banner">{saveError}</div> : null}
        </div>
      ) : null}
      {comparison.unavailableReason ? (
        <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>{comparison.unavailableReason}</div>
      ) : (
        <>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 10 }} role="tablist" aria-label="Rate change method">
            {methods.map((method) => (
              <button
                key={method.methodId}
                type="button"
                className={`tab ${selected?.methodId === method.methodId ? 'active' : ''}`}
                data-testid={`rate-method-${method.methodId}`}
                onClick={() => setMethodId(method.methodId)}
              >
                {method.primary ? `${method.label} · primary` : method.label}
              </button>
            ))}
          </div>

          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
            <ViewCard
              currency={comparison?.currency}
              testId="rate-change-adjusted"
              title="Adjusted"
              detail="After the house uplift"
              method={methodOf(adjusted, selected?.methodId ?? PRIMARY_METHOD)}
              selected={viewName === 'ADJUSTED'}
              onSelect={() => setViewName('ADJUSTED')}
            />
            <ViewCard
              currency={comparison?.currency}
              testId="rate-change-unadjusted"
              title="Unadjusted"
              detail="Before the house uplift"
              method={methodOf(unadjusted, selected?.methodId ?? PRIMARY_METHOD)}
              selected={viewName === 'UNADJUSTED'}
              onSelect={() => setViewName('UNADJUSTED')}
            />
          </div>

          {selected && (
            <div style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 10 }} data-testid="rate-change-method-note">
              {selected.label}. {selected.note}
              {selected.independentOfUplift ? ' Both views show the same figure.' : ''}
            </div>
          )}

          {shown && <RateChart view={shown} />}

          {selected && (
            <div className="table-wrap" style={{ marginTop: 10, maxWidth: '100%' }}>
              <table className="dense-table" data-testid="rate-change-layers">
                <colgroup>
                  <col style={{ width: '34%' }} />
                  <col style={{ width: '11%' }} />
                  <col style={{ width: '11%' }} />
                  <col style={{ width: '14%' }} />
                  <col style={{ width: '16%' }} />
                  <col style={{ width: '14%' }} />
                </colgroup>
                <thead>
                  <tr>
                    <SortableTh column="layer" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))}>Layer</SortableTh>
                    <SortableTh column="el" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num">EL %</SortableTh>
                    <SortableTh column="rol" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num">ROL %</SortableTh>
                    <SortableTh column="prem" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num">Premium</SortableTh>
                    <SortableTh column="last" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num">Last year would pay</SortableTh>
                    <SortableTh column="rate" sort={layerSort} onSort={(column) => setLayerSort((current) => toggleSort(current, column))} className="num">Rate change</SortableTh>
                  </tr>
                </thead>
                <tbody>
                  {sortBy(selected.layers, layerSort, (row, column) => {
                    if (column === 'layer') return row.label;
                    if (column === 'el') return row.elPct;
                    if (column === 'rol') return row.rolPct;
                    if (column === 'prem') return row.premiumM;
                    if (column === 'last') return row.theoreticalPremiumM;
                    if (column === 'rate') return row.rateChangePct;
                    return null;
                  }).map((row) => {
                    const shortLabel = row.label.split(' — ')[0] || row.label;
                    const reference = row.matchedLabel
                      ? `Paired with ${row.matchedLabel.split(' — ')[0]}${row.elGapPts != null ? ` (${fmtPct(row.elGapPts, 2, { signed: true })} EL)` : ''}.`
                      : row.theoreticalRolPct != null
                        ? `On last year's curve at ROL ${fmtPct(row.theoreticalRolPct, 2)}.`
                        : '';
                    const detail = [reference, row.note].filter(Boolean).join(' ');
                    return (
                      <tr key={row.layerId} data-testid={`rate-layer-${row.layerId}`}>
                        <td style={{ fontWeight: 600 }} title={row.label}>
                          {shortLabel}
                          {detail ? (
                            <div style={{ fontWeight: 400, color: 'var(--text-muted)', fontSize: 11, marginTop: 2 }}>{detail}</div>
                          ) : null}
                        </td>
                        <td className="num">{fmtPct(row.elPct, 2)}</td>
                        <td className="num">{fmtPct(row.rolPct, 2)}</td>
                        <td className="num">{fmtMoneyM(row.premiumM, 2)}</td>
                        <td className="num">{fmtMoneyM(row.theoreticalPremiumM, 2)}</td>
                        <td
                          className="num"
                          style={{ color: row.inHeadline ? rateColor(row.rateChangePct) : 'var(--text-faint)', fontWeight: 600 }}
                          title={row.inHeadline ? 'Included in the programme rate' : 'Not included in the programme rate'}
                        >
                          {row.rateChangePct != null ? fmtPct(row.rateChangePct, 2, { signed: true }) : '—'}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </div>
  );
}
