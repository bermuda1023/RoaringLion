/**
 * Color key for the live wind field.
 * Ported from ExposureEclipse `WindMapLegend.tsx`.
 */

import type { WindMapMode } from './weatherTypes';

interface RampStop {
  color: string;
  label: string;
}

const SPEED_STOPS: RampStop[] = [
  { color: '#e0f2fe', label: '0' },
  { color: '#a3e635', label: '' },
  { color: '#facc15', label: '25' },
  { color: '#fb923c', label: '34 TS' },
  { color: '#dc2626', label: '' },
  { color: '#7f1d1d', label: '64 Cat 1' },
  { color: '#581c87', label: '96+' },
];

const DIFF_STOPS: RampStop[] = [
  { color: '#1e3a8a', label: '' },
  { color: '#60a5fa', label: '' },
  { color: '#bfdbfe', label: '' },
  { color: '#f8fafc', label: '0' },
  { color: '#fecaca', label: '' },
  { color: '#dc2626', label: '' },
  { color: '#7f1d1d', label: '' },
];

const SHEAR_STOPS: RampStop[] = [
  { color: '#dcfce7', label: '0' },
  { color: '#facc15', label: '10' },
  { color: '#f97316', label: '20' },
  { color: '#dc2626', label: '30' },
  { color: '#581c87', label: '45+' },
];

const MODE_TITLES: Record<WindMapMode, string> = {
  observed: 'Observed wind speed (kt)',
  gfs: 'GFS wind speed (kt)',
  ecmwf: 'ECMWF wind speed (kt)',
  'diff-gfs': 'Obs vs GFS (Δ kt)',
  'diff-ecmwf': 'Obs vs ECMWF (Δ kt)',
  'diff-ec-gfs': 'ECMWF vs GFS (Δ kt)',
  'shear-gfs': 'GFS 850–200 hPa shear (kt)',
  'shear-ecmwf': 'ECMWF 850–200 hPa shear (kt)',
};

const DIFF_ENDS: Partial<Record<WindMapMode, [string, string]>> = {
  'diff-gfs': ['GFS more', 'Obs more'],
  'diff-ecmwf': ['ECMWF more', 'Obs more'],
  'diff-ec-gfs': ['GFS more', 'ECMWF more'],
};

export function WindMapLegend({
  mode,
  hazardActive = false,
}: {
  mode: WindMapMode | null;
  hazardActive?: boolean;
}) {
  if (!mode) return null;
  const shearOn = mode.startsWith('shear-');
  const isDiff = mode.startsWith('diff-');
  const stops = shearOn ? SHEAR_STOPS : isDiff ? DIFF_STOPS : SPEED_STOPS;
  const ends = !shearOn && isDiff ? DIFF_ENDS[mode] : null;
  const bottom = hazardActive ? 84 : 14;

  return (
    <div
      data-testid="ee-wind-map-legend"
      style={{
        position: 'absolute',
        left: 14,
        bottom,
        zIndex: 5,
        background: 'rgba(255,255,255,0.95)',
        border: '1px solid #cbd5e1',
        borderRadius: 8,
        boxShadow: '0 1px 2px rgba(15, 23, 42, 0.08)',
        padding: '6px 10px 8px',
        fontSize: '0.68rem',
        color: '#334155',
        minWidth: 248,
        maxWidth: 320,
        pointerEvents: 'none',
      }}
    >
      <div style={{ fontWeight: 700, fontSize: '0.63rem', textTransform: 'uppercase', letterSpacing: '0.05em', color: '#64748b', marginBottom: 5 }}>
        {MODE_TITLES[mode]}
      </div>
      <div style={{ display: 'flex', height: 10, borderRadius: 2, overflow: 'hidden', border: '1px solid #e2e8f0' }}>
        {stops.map((s, i) => (
          <div key={i} style={{ background: s.color, flex: 1 }} title={s.label} />
        ))}
      </div>
      {isDiff && ends ? (
        <div
          data-testid="ee-wind-diff-legend-labels"
          style={{
            display: 'grid',
            gridTemplateColumns: 'minmax(0, 1fr) auto minmax(0, 1fr)',
            columnGap: 10,
            alignItems: 'center',
            marginTop: 4,
            fontSize: '0.63rem',
          }}
        >
          <span style={{ color: '#1e3a8a', fontWeight: 600, whiteSpace: 'nowrap' }}>− {ends[0]}</span>
          <span style={{ color: '#94a3b8', whiteSpace: 'nowrap', textAlign: 'center' }}>even</span>
          <span style={{ color: '#7f1d1d', fontWeight: 600, whiteSpace: 'nowrap', textAlign: 'right' }}>{ends[1]} +</span>
        </div>
      ) : (
        <div style={{ display: 'flex', justifyContent: 'space-between', marginTop: 3, fontSize: '0.63rem', color: '#64748b' }}>
          {stops.filter((s) => s.label).map((s) => (
            <span key={s.label}>{s.label}</span>
          ))}
        </div>
      )}
      {shearOn && (
        <div style={{ marginTop: 4, fontSize: '0.63rem', color: '#64748b' }}>
          Arrow points downshear. Under 10 favorable, over 20 hostile.
        </div>
      )}
    </div>
  );
}
