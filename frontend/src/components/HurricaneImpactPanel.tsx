import { useState } from 'react';
import { SortableTh } from './SortableTh';
import { moneyIn } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import {
  DEFAULT_SSHWS,
  SSHWS_KEYS,
  SSHWS_LABEL,
  representativeBand,
  roundBandPercents,
  type DamageModel,
  type LossBand,
  type SshwsAssumptions,
  type WindBand,
} from '../utils/hurricaneLoss';
import { SAFFIR_SIMPSON_COLORS } from './ExposureMap';

export interface ImpactCounty {
  geoid: string;
  geographyId: string;
  name: string;
  state: string;
  lat: number;
  lon: number;
  maxWindKt: number;
  maxWindMph: number;
  maxCategory: number;
  closestDistanceNm: number;
  rmaxAtClosestNm: number;
  rmaxSource: string;
  windBands: WindBand[];
  speedBins: { mphLo: number; mphHi: number; category: number; areaFraction: number }[];
  hasTiv: boolean;
  tivM: number;
  residentialTivM: number;
  commercialTivM: number;
  autoTivM: number;
  pcsLossM: number;
  customLossM: number;
  programmeCount: number;
  byProgramme: { programmeId: string; cedentName: string; programmeName: string; tivM: number; lossMeanM: number; pcsLossM?: number }[];
}

export interface HurricaneImpactResponse {
  stormId: string;
  stormName: string;
  year: number;
  synthetic: boolean;
  scope: 'deal' | 'portfolio';
  programmeId: string | null;
  programmeCount: number;
  currency: string;
  panelBand: { lowFactor: number | null; highFactor: number | null };
  reconRmaxShare: number;
  footprint: { lat: number; lon: number; windKt: number; rmaxNm: number; r64Nm: number; r64Source: string }[];
  geojson: GeoJSON.FeatureCollection;
  summary: {
    countiesImpacted: number;
    countiesWithTiv: number;
    peakWindKt: number;
    peakWindMph: number;
    scopeTivM: number;
    tivInFieldM: number;
    exposedFraction: number;
    residentialTivM: number;
    commercialTivM: number;
    autoTivM: number;
  };
  counties: ImpactCounty[];
  tivBasis: string;
  notes: string[];
}

export interface PricedCounty extends ImpactCounty {
  exposedFraction: number;
  loss: LossBand;
}

function moneyText(m: number, currency: string | undefined): string {
  const { fmtMoneyM, fmtMoneyB } = moneyIn(currency);
  return Math.abs(m) >= 1000 ? fmtMoneyB(m / 1000, 2) : fmtMoneyM(m, m >= 100 ? 0 : 1);
}

function WindSlices({ bands }: { bands: WindBand[] }) {
  const pcts = roundBandPercents(bands);
  return (
    <div
      className="ee-impact-slices"
      title={bands
        .map((b, i) => `${b.category < 0 ? 'Clear' : b.category === 0 ? 'TS' : `Cat ${b.category}`} ${pcts[i] ?? 0}%`)
        .join(' · ')}
    >
      {bands.map((b) => (
        <span
          key={b.category}
          style={{
            width: `${b.areaFraction * 100}%`,
            background: b.category < 0 ? 'transparent' : SAFFIR_SIMPSON_COLORS[b.category] ?? '#94a3b8',
          }}
        />
      ))}
    </div>
  );
}

export function HurricaneImpactPanel({
  data,
  rows,
  totals,
  damageModel,
  onDamageModel,
  assumptions,
  onAssumptions,
  onCountyExposure,
  onAction,
  actionLabel,
  actionPending,
  onExport,
  isLoading,
  error,
  floating = false,
  onDockToDetail,
  onPopToMap,
  onClose,
  selectedCountyGeoid = null,
  onSelectCounty,
  onOpenProgramme,
}: {
  data: HurricaneImpactResponse | undefined;
  rows: PricedCounty[];
  totals: LossBand;
  damageModel: DamageModel;
  onDamageModel: (m: DamageModel) => void;
  assumptions: SshwsAssumptions;
  onAssumptions: (a: SshwsAssumptions) => void;
  onCountyExposure: (geoid: string, fraction: number | null) => void;
  onAction?: () => void;
  actionLabel?: string;
  actionPending?: boolean;
  onExport: () => void;
  isLoading: boolean;
  error: string | null;
  floating?: boolean;
  onDockToDetail?: () => void;
  onPopToMap?: () => void;
  onClose?: () => void;
  selectedCountyGeoid?: string | null;
  onSelectCounty?: (county: PricedCounty | null) => void;
  onOpenProgramme?: (programmeId: string) => void;
}) {
  const money = (m: number) => moneyText(m, data?.currency);
  const [showAssumptions, setShowAssumptions] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const [countySort, setCountySort] = useState<TableSort | null>(null);
  const onCountySort = (column: string) => setCountySort((current) => toggleSort(current, column));
  // Expansion follows the map focus. Storm changes clear focusedCounty, which
  // collapses any leftover row so the next click focuses that county again.
  const expandedGeoid = selectedCountyGeoid ?? null;

  const floatingBox: React.CSSProperties | undefined = floating
    ? {
        position: 'absolute',
        bottom: 12,
        left: 12,
        width: 356,
        maxHeight: '62%',
        zIndex: 7,
        background: 'rgba(255,255,255,0.98)',
        border: '1px solid var(--ee-ink-300)',
        borderRadius: 8,
        boxShadow: '0 10px 24px rgba(15,23,42,0.14)',
        overflowY: 'auto',
      }
    : undefined;

  if (isLoading && !data) {
    return (
      <div className="ee-card" style={{ ...floatingBox, fontSize: 12, color: 'var(--ee-ink-500)' }}>
        Computing county wind field…
      </div>
    );
  }
  if (error) {
    return (
      <div className="ee-card" style={{ ...floatingBox, fontSize: 12, color: 'var(--ee-error-700)' }}>
        Impact lookup failed: {error}
      </div>
    );
  }
  if (!data) return null;

  const visible = showAll ? rows : rows.slice(0, 40);
  const s = data.summary;
  const rangeLabel = damageModel === 'pcs' ? 'PCS holdout range' : 'Loss band ±1 SD';

  return (
    <div
      className="ee-card"
      data-testid="ee-hurricane-impact-panel"
      style={{ ...floatingBox, display: 'grid', gap: 8 }}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 6 }}>
        <div>
          <div className="ee-section-label" style={{ margin: 0 }}>
            Hurricane impact · {data.scope === 'deal' ? 'this deal' : `${data.programmeCount} programmes`}
          </div>
          <div style={{ fontWeight: 700, fontSize: 13 }}>
            {data.stormName} ({data.year}){data.synthetic ? ' · custom' : ''}
          </div>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
          {floating && onDockToDetail && (
            <button
              type="button"
              className="ee-btn"
              style={{ fontSize: 10.5, padding: '2px 6px' }}
              onClick={onDockToDetail}
              title="Move to right-hand Detail rail"
            >
              → detail
            </button>
          )}
          {!floating && onPopToMap && (
            <button
              type="button"
              className="ee-btn"
              style={{ fontSize: 10.5, padding: '2px 6px' }}
              onClick={onPopToMap}
              title="Float back over map"
            >
              ↩ map
            </button>
          )}
          <button type="button" className="ee-btn" style={{ fontSize: 10.5, padding: '2px 7px' }} onClick={onExport}>
            ↓ CSV
          </button>
          {onClose && (
            <button
              type="button"
              onClick={onClose}
              aria-label="Close impact panel"
              style={{ all: 'unset', cursor: 'pointer', color: 'var(--ee-ink-500)', fontWeight: 700, padding: '0 4px', fontSize: 13 }}
            >
              ✕
            </button>
          )}
        </div>
      </div>

      <div
        style={{
          display: 'grid',
          gridTemplateColumns: '1fr 1fr',
          gap: 6,
          padding: 8,
          background: 'var(--ee-brand-50)',
          border: '1px solid var(--ee-brand-100)',
          borderRadius: 6,
          fontSize: 11,
        }}
      >
        <Stat label="Counties in wind field" value={String(s.countiesImpacted)} />
        <Stat label="With TIV" value={`${s.countiesWithTiv} / ${s.countiesImpacted}`} />
        <Stat label="TIV in field" value={money(s.tivInFieldM)} />
        <Stat label="Peak wind" value={`${s.peakWindKt} kt · ${Math.round(s.peakWindMph)} mph`} />
        <Stat label="Loss (mean)" value={money(totals.mean)} testId="ee-impact-loss-mean" />
        <Stat label={rangeLabel} value={`${money(totals.low)} – ${money(totals.high)}`} />
      </div>

      <div style={{ display: 'flex', gap: 4, alignItems: 'center', flexWrap: 'wrap' }}>
        <span style={{ fontSize: 10.5, fontWeight: 700, color: 'var(--ee-ink-500)' }}>Damage:</span>
        {(['custom', 'pcs'] as const).map((m) => (
          <button
            key={m}
            type="button"
            className={`ee-chip ${damageModel === m ? 'active' : ''}`}
            onClick={() => onDamageModel(m)}
          >
            {m === 'custom' ? 'SSHWS mean / SD' : 'PCS-calibrated'}
          </button>
        ))}
        {damageModel === 'custom' && (
          <button
            type="button"
            className="ee-btn-ghost"
            style={{ fontSize: 10.5, border: 'none', cursor: 'pointer', marginLeft: 'auto' }}
            onClick={() => setShowAssumptions((v) => !v)}
          >
            {showAssumptions ? 'Hide ratios' : 'Edit ratios'}
          </button>
        )}
      </div>

      {damageModel === 'custom' && showAssumptions && (
        <div data-testid="ee-sshws-editor">
          <div className="ee-sshws-grid">
            <span />
            <span style={{ fontWeight: 700, color: 'var(--ee-ink-500)' }}>Mean DR %</span>
            <span style={{ fontWeight: 700, color: 'var(--ee-ink-500)' }}>SD %</span>
            {SSHWS_KEYS.map((k) => (
              <SshwsRow key={k} k={k} assumptions={assumptions} onAssumptions={onAssumptions} />
            ))}
          </div>
          <button
            type="button"
            className="ee-btn-ghost"
            style={{ fontSize: 10.5, border: 'none', cursor: 'pointer', padding: '3px 0' }}
            onClick={() => onAssumptions({ ...DEFAULT_SSHWS })}
          >
            Reset to trained defaults
          </button>
        </div>
      )}

      {onAction && (
        <button
          type="button"
          className="ee-btn ee-btn-amber"
          style={{ justifyContent: 'center' }}
          onClick={onAction}
          disabled={actionPending || totals.mean <= 0}
          data-testid="ee-impact-action-btn"
        >
          {actionPending ? 'Running…' : actionLabel}
        </button>
      )}

      <div className="ee-section-label" style={{ margin: '2px 0 0' }}>Per-county breakdown (core first)</div>
      <table className="ee-table" style={{ fontSize: 11 }} data-testid="ee-impact-county-table">
        <thead>
          <tr>
            <SortableTh column="county" sort={countySort} onSort={onCountySort}>County</SortableTh>
            <SortableTh column="wind" sort={countySort} onSort={onCountySort} className="num">Wind</SortableTh>
            <SortableTh column="tiv" sort={countySort} onSort={onCountySort} className="num">TIV / Loss</SortableTh>
          </tr>
        </thead>
        <tbody>
          {sortBy(visible, countySort, (c, column) => {
            const main = representativeBand(c.windBands);
            const chipKt = main?.maxWindKt || c.maxWindKt;
            switch (column) {
              case 'county':
                return `${c.name} ${c.state}`;
              case 'wind':
                return chipKt;
              case 'tiv':
                return c.hasTiv ? c.tivM : null;
              default:
                return null;
            }
          }).map((c) => {
            const main = representativeBand(c.windBands);
            const chipCat = main?.category ?? c.maxCategory;
            const chipKt = main?.maxWindKt || c.maxWindKt;
            const isExpanded = expandedGeoid === c.geoid;
            const isSelected = selectedCountyGeoid === c.geoid;
            const canExpand = c.byProgramme.length > 0;
            const effDr = c.tivM > 0 ? c.loss.mean / c.tivM : 0;
            return (
              <CountyImpactRow
                currency={data?.currency}
                key={c.geoid}
                c={c}
                chipCat={chipCat}
                chipKt={chipKt}
                damageModel={damageModel}
                isExpanded={isExpanded}
                isSelected={isSelected}
                canExpand={canExpand}
                effDr={effDr}
                onToggle={() => {
                  onSelectCounty?.(isExpanded ? null : c);
                }}
                onCountyExposure={onCountyExposure}
                onOpenProgramme={onOpenProgramme}
              />
            );
          })}
        </tbody>
      </table>
      {rows.length > 40 && (
        <button type="button" className="ee-btn-ghost" style={{ fontSize: 10.5, border: 'none', cursor: 'pointer' }} onClick={() => setShowAll((v) => !v)}>
          {showAll ? 'Show top 40' : `Show all ${rows.length} counties`}
        </button>
      )}
      <div style={{ fontSize: 10, color: 'var(--ee-ink-500)', lineHeight: 1.4 }}>
        Wind: Willoughby Rmax, R64 from HURDAT2 quadrants where published ({Math.round(data.reconRmaxShare * 100)}% of fixes),
        else 2.5×Rmax. Each county is split by the peak wind at sample points across its area. {data.tivBasis}
      </div>
    </div>
  );
}

function CountyImpactRow({
  c,
  currency,
  chipCat,
  chipKt,
  damageModel,
  isExpanded,
  isSelected,
  canExpand,
  effDr,
  onToggle,
  onCountyExposure,
  onOpenProgramme,
}: {
  currency: string | undefined;
  c: PricedCounty;
  chipCat: number;
  chipKt: number;
  damageModel: DamageModel;
  isExpanded: boolean;
  isSelected: boolean;
  canExpand: boolean;
  effDr: number;
  onToggle: () => void;
  onCountyExposure: (geoid: string, fraction: number | null) => void;
  onOpenProgramme?: (programmeId: string) => void;
}) {
  const money = (m: number) => moneyText(m, currency);
  return (
    <>
      <tr
        data-testid={`ee-impact-county-row-${c.geoid}`}
        onClick={onToggle}
        style={{
          cursor: 'pointer',
          opacity: c.hasTiv ? 1 : 0.6,
          background: isSelected ? '#fef3c7' : undefined,
        }}
        title="Click to highlight county on map and view exposure/loss by client"
      >
        <td>
          <div style={{ fontWeight: c.hasTiv ? 600 : 400, display: 'flex', alignItems: 'center', gap: 4 }}>
            <span style={{ fontSize: 9, color: 'var(--ee-brand-600)', width: 10 }}>
              {canExpand ? (isExpanded ? '▾' : '▸') : '·'}
            </span>
            <span>
              {c.name} <span style={{ color: 'var(--ee-ink-500)', fontWeight: 400 }}>· {c.state}</span>
            </span>
            {c.programmeCount > 1 && (
              <span style={{ fontSize: 9.5, color: 'var(--ee-brand-700)', background: 'var(--ee-brand-50)', padding: '0 4px', borderRadius: 999 }}>
                {c.programmeCount} deals
              </span>
            )}
          </div>
          <div style={{ fontSize: 9.5, color: 'var(--ee-ink-500)', paddingLeft: 14 }}>
            {c.closestDistanceNm.toFixed(0)} nm from eye · Rmax {c.rmaxAtClosestNm.toFixed(0)} nm
          </div>
          <div style={{ paddingLeft: 14 }}>
            <WindSlices bands={c.windBands} />
          </div>
        </td>
        <td className="num">
          <span
            title={c.maxWindKt > chipKt ? `Most of the county ${chipKt} kt; peak ${c.maxWindKt} kt` : 'Wind over most of the county'}
            style={{
              display: 'inline-block',
              padding: '1px 6px',
              borderRadius: 999,
              fontSize: 10,
              fontWeight: 700,
              background: SAFFIR_SIMPSON_COLORS[chipCat] ?? '#cbd5e1',
              color: chipCat >= 3 ? '#fff' : '#0f172a',
            }}
          >
            {chipKt} kt
          </span>
        </td>
        <td className="num" onClick={(e) => e.stopPropagation()}>
          <div>{c.hasTiv ? money(c.tivM) : '—'}</div>
          {c.hasTiv && (
            <>
              <div style={{ color: '#b91c1c', fontWeight: 700, fontSize: 10.5 }}>{money(c.loss.mean)}</div>
              <label style={{ fontSize: 9.5, color: 'var(--ee-ink-500)', display: 'inline-flex', gap: 2, alignItems: 'center' }}>
                exp
                <input
                  type="number"
                  min={0}
                  max={100}
                  aria-label={`${c.name} exposed %`}
                  value={Math.round(c.exposedFraction * 100)}
                  onChange={(e) => {
                    const v = Number(e.target.value);
                    onCountyExposure(c.geoid, Number.isFinite(v) && v !== 100 ? Math.max(0, Math.min(100, v)) / 100 : null);
                  }}
                  style={{ width: 46, fontSize: 10, padding: '1px 3px' }}
                />
                %
              </label>
            </>
          )}
        </td>
      </tr>
      {isExpanded && canExpand && (
        <tr data-testid={`ee-impact-county-clients-${c.geoid}`}>
          <td colSpan={3} style={{ background: '#f8fafc', padding: '6px 8px 6px 18px', borderTop: 'none' }}>
            <div style={{ fontSize: 9.5, fontWeight: 700, textTransform: 'uppercase', color: 'var(--ee-ink-500)', marginBottom: 4 }}>
              Clients &amp; Programmes in {c.name}, {c.state}
            </div>
            <div style={{ display: 'grid', gap: 4 }}>
              {c.byProgramme.map((p) => {
                const clientLoss =
                  damageModel === 'pcs' && typeof p.pcsLossM === 'number'
                    ? p.pcsLossM * c.exposedFraction
                    : p.tivM * effDr;
                return (
                  <div
                    key={p.programmeId}
                    style={{
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      gap: 6,
                      fontSize: 10.5,
                      paddingBottom: 3,
                      borderBottom: '1px solid var(--ee-ink-200)',
                    }}
                  >
                    <div style={{ minWidth: 0 }}>
                      {onOpenProgramme ? (
                        <button
                          type="button"
                          data-testid={`ee-impact-programme-${p.programmeId}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            onOpenProgramme(p.programmeId);
                          }}
                          style={{
                            fontWeight: 600,
                            color: 'var(--ee-brand-700)',
                            background: 'none',
                            border: 'none',
                            padding: 0,
                            cursor: 'pointer',
                            textAlign: 'left',
                            textDecoration: 'underline',
                          }}
                        >
                          {p.cedentName}
                        </button>
                      ) : (
                        <div style={{ fontWeight: 600, color: 'var(--ee-ink-900)' }}>{p.cedentName}</div>
                      )}
                      <div style={{ fontSize: 9.5, color: 'var(--ee-ink-500)' }}>{p.programmeName}</div>
                    </div>
                    <div style={{ textAlign: 'right', flexShrink: 0, display: 'flex', alignItems: 'center', gap: 6 }}>
                      <div>
                        <div style={{ fontWeight: 600 }}>{money(p.tivM)}</div>
                        <div style={{ color: '#b91c1c', fontWeight: 700, fontSize: 10 }}>{money(clientLoss)}</div>
                      </div>
                      {onOpenProgramme && (
                        <button
                          type="button"
                          className="ee-btn"
                          style={{ fontSize: 9.5, padding: '1px 5px' }}
                          onClick={(e) => {
                            e.stopPropagation();
                            onOpenProgramme(p.programmeId);
                          }}
                        >
                          Deal →
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

function Stat({ label, value, testId }: { label: string; value: string; testId?: string }) {
  return (
    <div>
      <div style={{ fontSize: 9.5, fontWeight: 700, color: 'var(--ee-brand-700)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
        {label}
      </div>
      <div style={{ fontWeight: 700, color: 'var(--ee-ink-900)' }} data-testid={testId}>
        {value}
      </div>
    </div>
  );
}

function SshwsRow({
  k,
  assumptions,
  onAssumptions,
}: {
  k: (typeof SSHWS_KEYS)[number];
  assumptions: SshwsAssumptions;
  onAssumptions: (a: SshwsAssumptions) => void;
}) {
  const a = assumptions[k];
  const update = (field: 'mean' | 'sd', raw: string) => {
    const v = Number(raw);
    if (!Number.isFinite(v)) return;
    onAssumptions({ ...assumptions, [k]: { ...a, [field]: Math.max(0, Math.min(100, v)) } });
  };
  return (
    <>
      <span style={{ fontWeight: 700, color: SAFFIR_SIMPSON_COLORS[Number(k)] === '#facc15' ? '#a16207' : SAFFIR_SIMPSON_COLORS[Number(k)] }}>
        {SSHWS_LABEL[k]}
      </span>
      <input className="ee-input" type="number" step={0.1} aria-label={`${SSHWS_LABEL[k]} mean`} value={a.mean} onChange={(e) => update('mean', e.target.value)} />
      <input className="ee-input" type="number" step={0.1} aria-label={`${SSHWS_LABEL[k]} SD`} value={a.sd} onChange={(e) => update('sd', e.target.value)} />
    </>
  );
}
