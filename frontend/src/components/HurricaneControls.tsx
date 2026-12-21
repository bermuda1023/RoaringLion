/**
 * PerilVista-faithful inline hurricane controls:
 *   [Hurricanes] [2010 – 2026] [>= Cat 1] [Landfall only] [Landfall: ME ... TX PR] [SSHWS]
 */

import { useEffect, useState } from 'react';
import { SAFFIR_SIMPSON_COLORS, type HurricaneOverlayStorm } from './ExposureMap';

const CURRENT_YEAR = new Date().getUTCFullYear();
const MIN_YEAR = 1950;

const CATEGORIES = [
  { value: -1, label: 'All (incl. TD/TS)' },
  { value: 0, label: '≥ TS' },
  { value: 1, label: '≥ Cat 1' },
  { value: 2, label: '≥ Cat 2' },
  { value: 3, label: '≥ Cat 3' },
  { value: 4, label: '≥ Cat 4' },
  { value: 5, label: 'Cat 5 only' },
];

const LANDFALL_STATES = [
  'ME', 'MA', 'RI', 'CT', 'NY', 'NJ', 'DE', 'MD', 'VA',
  'NC', 'SC', 'GA', 'FL', 'AL', 'MS', 'LA', 'TX', 'PR', 'VI',
];

function YearInput({
  value,
  min,
  max,
  onCommit,
  ariaLabel,
}: {
  value: number;
  min: number;
  max: number;
  onCommit: (v: number) => void;
  ariaLabel: string;
}) {
  const [local, setLocal] = useState(String(value));
  useEffect(() => {
    setLocal((cur) => (cur === String(value) ? cur : String(value)));
  }, [value]);

  const commit = () => {
    const n = parseInt(local, 10);
    if (Number.isNaN(n)) {
      setLocal(String(value));
      return;
    }
    const clamped = Math.max(min, Math.min(max, n));
    setLocal(String(clamped));
    if (clamped !== value) onCommit(clamped);
  };

  return (
    <input
      type="number"
      className="ee-input"
      value={local}
      onChange={(e) => setLocal(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === 'Enter') {
          commit();
          e.currentTarget.blur();
        } else if (e.key === 'Escape') {
          setLocal(String(value));
          e.currentTarget.blur();
        }
      }}
      inputMode="numeric"
      aria-label={ariaLabel}
      style={{ width: 58, fontSize: 11.5, padding: '2px 5px' }}
    />
  );
}

export function HurricaneControls({
  enabled,
  onToggle,
  yearMin,
  yearMax,
  onYearRange,
  minCategory,
  onMinCategory,
  landfallOnly,
  onLandfallOnly,
  landfallStates,
  onToggleState,
  onClearStates,
  storms,
  activeStormId,
  onSelectStorm,
  loading,
}: {
  enabled: boolean;
  onToggle: () => void;
  yearMin: number;
  yearMax: number;
  onYearRange: (min: number, max: number) => void;
  minCategory: number;
  onMinCategory: (cat: number) => void;
  landfallOnly: boolean;
  onLandfallOnly: (v: boolean) => void;
  landfallStates: string[];
  onToggleState: (code: string) => void;
  onClearStates: () => void;
  storms: HurricaneOverlayStorm[];
  activeStormId: string | null;
  onSelectStorm: (stormId: string | null) => void;
  loading?: boolean;
}) {
  const activeStates = new Set(landfallStates);

  return (
    <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
      <button
        type="button"
        onClick={onToggle}
        aria-pressed={enabled}
        className={`ee-btn ${enabled ? 'ee-btn-amber' : ''}`}
        title={enabled ? 'Hide historical NOAA HURDAT2 tracks' : 'Show NOAA HURDAT2 hurricane tracks since 1950 (click any track for wind-field impact)'}
        style={{ padding: '3px 9px', fontSize: 11.5 }}
      >
        Hurricanes
      </button>

      {enabled && (
        <>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 3, fontSize: 11, color: 'var(--ee-ink-600)' }}>
            <YearInput
              value={yearMin}
              min={MIN_YEAR}
              max={CURRENT_YEAR}
              ariaLabel="Earliest year"
              onCommit={(v) => onYearRange(v, Math.max(yearMax, v))}
            />
            <span>–</span>
            <YearInput
              value={yearMax}
              min={MIN_YEAR}
              max={CURRENT_YEAR}
              ariaLabel="Latest year"
              onCommit={(v) => onYearRange(Math.min(yearMin, v), v)}
            />
          </span>

          <select
            className="ee-select"
            value={minCategory}
            onChange={(e) => onMinCategory(Number(e.target.value))}
            aria-label="Minimum hurricane category"
            style={{ fontSize: 11.5, padding: '2px 5px' }}
          >
            {CATEGORIES.map((c) => (
              <option key={c.value} value={c.value}>
                {c.label}
              </option>
            ))}
          </select>

          <button
            type="button"
            onClick={() => onLandfallOnly(!landfallOnly)}
            aria-pressed={landfallOnly}
            className={`ee-chip ${landfallOnly ? 'active' : ''}`}
            title={
              landfallOnly
                ? 'Showing US landfalling storms only. Click to include open-ocean storms.'
                : 'Including open-ocean storms. Click to restrict to US landfalls.'
            }
          >
            Landfall only
          </button>

          <select
            className="ee-select"
            value={activeStormId ?? ''}
            onChange={(e) => onSelectStorm(e.target.value || null)}
            aria-label="Select hurricane wind field"
            style={{ fontSize: 11.5, padding: '2px 6px', maxWidth: 205 }}
          >
            <option value="">
              {loading ? 'Loading HURDAT2…' : `${storms.length} tracks — click map or pick…`}
            </option>
            {storms.map((s) => (
              <option key={s.stormId} value={s.stormId}>
                {s.name} ({s.year}) · {s.landfallStatus === 'unknown'
                  ? 'landfall unknown'
                  : s.landfallState
                    ? `Cat ${s.landfallCategory} ${s.landfallState}`
                    : 'no US landfall'}
              </option>
            ))}
          </select>

          <div
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 2,
              padding: '2px 6px',
              background: 'var(--ee-ink-0)',
              border: '1px solid var(--ee-ink-200)',
              borderRadius: 999,
              fontSize: 10,
              color: 'var(--ee-ink-600)',
            }}
            title="Saffir-Simpson colour scale (Cat 1–5)"
          >
            <span style={{ marginRight: 3, fontWeight: 700 }}>SSHWS</span>
            {[1, 2, 3, 4, 5].map((c) => (
              <span
                key={c}
                style={{
                  width: 11,
                  height: 7,
                  borderRadius: 2,
                  background: SAFFIR_SIMPSON_COLORS[c],
                  display: 'inline-block',
                }}
                title={`Cat ${c}`}
              />
            ))}
          </div>

          <div
            data-testid="ee-landfall-state-picker"
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: 2,
              padding: '2px 5px',
              background: 'var(--ee-ink-0)',
              border: '1px solid var(--ee-ink-200)',
              borderRadius: 999,
              fontSize: 10,
              color: 'var(--ee-ink-600)',
            }}
            title="Filter to storms that made landfall in these states"
          >
            <span style={{ fontWeight: 700, marginRight: 2 }}>Landfall:</span>
            {LANDFALL_STATES.map((code) => {
              const on = activeStates.has(code);
              return (
                <button
                  key={code}
                  type="button"
                  onClick={() => onToggleState(code)}
                  style={{
                    all: 'unset',
                    cursor: 'pointer',
                    padding: '0 4px',
                    borderRadius: 3,
                    fontSize: 13,
                    fontWeight: 600,
                    color: on ? '#fff' : 'var(--ee-ink-600)',
                    background: on ? '#0f766e' : 'transparent',
                    border: `1px solid ${on ? '#0f766e' : 'var(--ee-ink-300)'}`,
                  }}
                >
                  {code}
                </button>
              );
            })}
            {landfallStates.length > 0 && (
              <button
                type="button"
                onClick={onClearStates}
                style={{
                  all: 'unset',
                  cursor: 'pointer',
                  marginLeft: 3,
                  color: 'var(--ee-brand-700)',
                  textDecoration: 'underline',
                  fontSize: 9.5,
                }}
              >
                clear
              </button>
            )}
          </div>
        </>
      )}
    </div>
  );
}
