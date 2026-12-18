/**
 * PerilVista-faithful floating Live Storm panel (top-left of map canvas):
 * - Active Atlantic NHC storms (or "No active Atlantic storms right now.")
 * - Replay retired storms picker (Milton, Helene, Ian, Ida, Laura, Michael, Irma, Harvey, Sandy, Katrina, Andrew)
 * - Custom parametric Holland/Willoughby wind field generator
 * - Smart layer toggles (Hurricane hunters live/replay HDOB + VDM recon, Run county impact ->)
 */

import { useState, type CSSProperties } from 'react';
import type { HurricaneOverlayStorm, ReconOverlayData } from './ExposureMap';
import type { ImageryStatus, WindMapMode } from './exposureMap/weatherTypes';

export interface LiveWeatherControlsState {
  showGtwo: boolean;
  onToggleGtwo: () => void;
  gtwoCount?: number;
  showNhcGis: boolean;
  onToggleNhcGis: () => void;
  showModelTracks: boolean;
  onToggleModelTracks: () => void;
  modelTrackCount?: number;
  showStrikeProb: boolean;
  onToggleStrikeProb: () => void;
  showObsStations: boolean;
  onToggleObsStations: () => void;
  obsCount?: number;
  showSst: boolean;
  onToggleSst: () => void;
  showSatellite: boolean;
  onToggleSatellite: () => void;
  showRadar: boolean;
  onToggleRadar: () => void;
  showLightning: boolean;
  onToggleLightning: () => void;
  imageryStatus?: ImageryStatus | null;
  windMode: WindMapMode | null;
  onWindMode: (mode: WindMapMode | null) => void;
  showWindParticles: boolean;
  onToggleWindParticles: () => void;
  watchesWarnCount?: number;
  watchesWarnTivM?: number | null;
}

export interface LiveStormRow {
  stormId: string;
  name: string;
  year?: number;
  classification: string;
  intensityKt: number;
  pressureMb?: number | null;
  landfallState?: string;
  landfallCategory?: number;
  isLive: boolean;
  label?: string;
}

export interface LiveStormsListResponse {
  active: LiveStormRow[];
  replay: LiveStormRow[];
  hasActive: boolean;
  note: string | null;
}

const WIND_GEN_HUBS = [
  { label: 'Miami, FL', lat: 25.76, lon: -80.19, heading: 305 },
  { label: 'Tampa Bay, FL', lat: 27.77, lon: -82.64, heading: 40 },
  { label: 'Houston / Galveston, TX', lat: 29.30, lon: -94.80, heading: 340 },
  { label: 'New Orleans, LA', lat: 29.95, lon: -90.07, heading: 350 },
  { label: 'Charleston, SC', lat: 32.78, lon: -79.93, heading: 325 },
  { label: 'Long Island, NY', lat: 40.65, lon: -73.50, heading: 15 },
];

const headerBtn: CSSProperties = {
  all: 'unset',
  cursor: 'pointer',
  padding: '2px 7px',
  borderRadius: 4,
  border: '1px solid var(--ee-ink-300)',
  fontSize: 10.5,
  color: 'var(--ee-ink-700)',
  fontWeight: 600,
};

export function LiveStormPanel({
  open,
  collapsed,
  onCollapsed,
  onClose,
  listData,
  listLoading,
  activeStormId,
  activeStorm,
  onPickStorm,
  reconEnabled,
  onToggleRecon,
  reconData,
  onRunCountyImpact,
  onGenerateCustomStorm,
  generatingCustom,
  weatherControls,
}: {
  open: boolean;
  collapsed: boolean;
  onCollapsed: (v: boolean) => void;
  onClose: () => void;
  listData?: LiveStormsListResponse;
  listLoading: boolean;
  activeStormId: string | null;
  activeStorm: HurricaneOverlayStorm | null;
  onPickStorm: (stormId: string) => void;
  reconEnabled: boolean;
  onToggleRecon: () => void;
  reconData?: ReconOverlayData;
  onRunCountyImpact: () => void;
  onGenerateCustomStorm: (params: {
    name: string;
    landfallLat: number;
    landfallLon: number;
    headingDeg: number;
    peakWindKt: number;
    rmaxNm: number;
    hollandB: number;
  }) => void;
  generatingCustom: boolean;
  weatherControls?: LiveWeatherControlsState;
}) {
  const [customOpen, setCustomOpen] = useState(false);
  const [customName, setCustomName] = useState('');
  const [hubIdx, setHubIdx] = useState(0);
  const [peakKt, setPeakKt] = useState(130);
  const [rmaxNm, setRmaxNm] = useState(20);
  const [hollandB, setHollandB] = useState(1.4);

  if (!open) return null;

  const stormLabel = activeStorm ? `${activeStorm.name} (${activeStorm.year})` : activeStormId || 'Live storm';

  if (collapsed) {
    return (
      <div
        data-testid="ee-live-storm-collapsed"
        style={{
          position: 'absolute',
          top: 12,
          left: 12,
          zIndex: 7,
          display: 'flex',
          alignItems: 'center',
          gap: 8,
          padding: '5px 10px',
          background: 'rgba(255,255,255,0.96)',
          border: '1px solid var(--ee-ink-300)',
          borderRadius: 6,
          boxShadow: '0 4px 10px rgba(15,23,42,0.1)',
          fontSize: 11.5,
          fontWeight: 600,
          color: 'var(--ee-ink-900)',
        }}
      >
        <span style={{ color: '#0891b2' }}>●</span>
        {stormLabel}
        <button type="button" style={headerBtn} onClick={() => onCollapsed(false)}>
          Expand
        </button>
        <button type="button" onClick={onClose} style={{ ...headerBtn, border: 'none' }} aria-label="Close live storm panel">
          ✕
        </button>
      </div>
    );
  }

  return (
    <div
      data-testid="ee-live-storm-panel"
      style={{
        position: 'absolute',
        top: 12,
        left: 12,
        width: 344,
        maxHeight: '72%',
        zIndex: 7,
        background: 'rgba(255,255,255,0.97)',
        border: '1px solid var(--ee-ink-300)',
        borderRadius: 8,
        boxShadow: '0 10px 20px rgba(15,23,42,0.12)',
        display: 'grid',
        gridTemplateRows: 'auto 1fr',
        overflow: 'hidden',
        fontSize: 12,
      }}
    >
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 6,
          padding: '7px 10px',
          background: 'var(--ee-ink-50)',
          borderBottom: '1px solid var(--ee-ink-200)',
          fontWeight: 700,
          color: 'var(--ee-ink-900)',
          fontSize: 11,
          textTransform: 'uppercase',
          letterSpacing: '0.05em',
        }}
      >
        <span>Live storm &amp; recon</span>
        <div style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
          <button type="button" style={headerBtn} onClick={() => onCollapsed(true)}>
            Collapse
          </button>
          <button
            type="button"
            onClick={onClose}
            style={{ all: 'unset', cursor: 'pointer', color: 'var(--ee-ink-500)', fontWeight: 700, padding: '0 4px' }}
            aria-label="Close live storm panel"
          >
            ✕
          </button>
        </div>
      </div>

      <div style={{ padding: 10, display: 'grid', gap: 9, overflowY: 'auto', alignContent: 'start' }}>
        {listLoading && <div style={{ color: 'var(--ee-ink-500)', fontSize: 11.5 }}>Loading NHC feed…</div>}

        {/* Active NHC Atlantic storms */}
        {listData && (
          <div>
            <div style={{ fontSize: 10, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--ee-ink-500)', marginBottom: 4 }}>
              Active in Atlantic (NHC)
            </div>
            {listData.active.length > 0 ? (
              <div style={{ display: 'grid', gap: 4 }}>
                {listData.active.map((s) => (
                  <button
                    key={s.stormId}
                    type="button"
                    onClick={() => onPickStorm(s.stormId)}
                    className={`ee-btn ${activeStormId === s.stormId ? 'ee-btn-primary' : ''}`}
                    style={{ justifyContent: 'space-between', fontSize: 11.5 }}
                  >
                    <span>● {s.name} ({s.classification})</span>
                    <strong>{s.intensityKt} kt</strong>
                  </button>
                ))}
              </div>
            ) : (
              <div
                style={{
                  fontSize: 11,
                  color: '#92400e',
                  background: '#fef3c7',
                  border: '1px solid #fbbf24',
                  padding: '5px 8px',
                  borderRadius: 5,
                }}
              >
                {listData.note ?? 'No active Atlantic storms right now.'}
              </div>
            )}
          </div>
        )}

        {/* Active Storm Overlays: Hurricane Hunters + Run County Impact */}
        <div
          style={{
            padding: 8,
            background: 'var(--ee-ink-50)',
            border: '1px solid var(--ee-ink-200)',
            borderRadius: 6,
            display: 'grid',
            gap: 6,
          }}
        >
          <div style={{ fontSize: 10, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--ee-ink-500)' }}>
            Live Overlays &amp; Impact
          </div>
          <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap' }}>
            <button
              type="button"
              className="ee-chip"
              aria-pressed={reconEnabled}
              onClick={onToggleRecon}
              style={reconEnabled ? { background: '#a21caf', borderColor: '#a21caf', color: '#fff' } : undefined}
              title="USAF WC-130J & NOAA WP-3D Hurricane Hunter HDOB flight tracks, SFMR surface wind, and VDM eye fix"
            >
              Hurricane hunters
            </button>
            <button
              type="button"
              className="ee-chip"
              aria-pressed={customOpen}
              onClick={() => setCustomOpen((v) => !v)}
              style={customOpen ? { background: '#b45309', borderColor: '#b45309', color: '#fff' } : undefined}
            >
              Custom wind field
            </button>
          </div>

          {reconEnabled && reconData && (
            <div
              data-testid="ee-recon-status-bar"
              style={{
                fontSize: 10.5,
                padding: '5px 7px',
                borderRadius: 5,
                background: '#fdf4ff',
                border: '1px solid #e879f9',
                color: '#701a75',
              }}
            >
              <strong>{reconData.live ? 'LIVE RECON' : 'REPLAY RECON'}</strong> ·{' '}
              {reconData.aircraft.map((a) => `${a.aircraft} (${Math.round(a.peakSurfaceKt)} kt)`).join(' · ') || 'No active aircraft'}{' '}
              · {reconData.counts.fixes} HDOB fixes
            </div>
          )}

          {activeStorm && (
            <button
              type="button"
              className="ee-btn ee-btn-primary"
              style={{ justifyContent: 'center', fontSize: 11.5 }}
              onClick={onRunCountyImpact}
            >
              Run county impact ({activeStorm.name}) →
            </button>
          )}

          {weatherControls && (
            <div
              data-testid="ee-live-weather-controls"
              style={{
                display: 'grid',
                gap: 6,
                paddingTop: 6,
                borderTop: '1px solid var(--ee-ink-200)',
              }}
            >
              <div style={{ fontSize: 10, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--ee-ink-500)' }}>
                Wind Field &amp; NWP
              </div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                {(
                  [
                    [null, 'Off'],
                    ['observed', 'Obs IDW'],
                    ['gfs', 'GFS'],
                    ['ecmwf', 'ECMWF'],
                    ['diff-gfs', 'Obs−GFS'],
                    ['diff-ecmwf', 'Obs−EC'],
                    ['diff-ec-gfs', 'EC−GFS'],
                    ['shear-gfs', 'Shear'],
                  ] as [WindMapMode | null, string][]
                ).map(([m, label]) => (
                  <button
                    key={label}
                    type="button"
                    className="ee-chip"
                    aria-pressed={weatherControls.windMode === m}
                    onClick={() => weatherControls.onWindMode(m)}
                    style={
                      weatherControls.windMode === m && m !== null
                        ? { background: '#0369a1', borderColor: '#0369a1', color: '#fff' }
                        : undefined
                    }
                  >
                    {label}
                  </button>
                ))}
                {weatherControls.windMode && !weatherControls.windMode.startsWith('diff-') && (
                  <button
                    type="button"
                    className="ee-chip"
                    aria-pressed={weatherControls.showWindParticles}
                    onClick={weatherControls.onToggleWindParticles}
                    style={
                      weatherControls.showWindParticles
                        ? { background: '#0f766e', borderColor: '#0f766e', color: '#fff' }
                        : undefined
                    }
                  >
                    Particles
                  </button>
                )}
              </div>

              <div style={{ fontSize: 10, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--ee-ink-500)' }}>
                NHC / ATCF / Ocean / Obs
              </div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                <button
                  type="button"
                  className="ee-chip"
                  aria-pressed={weatherControls.showNhcGis}
                  onClick={weatherControls.onToggleNhcGis}
                  style={weatherControls.showNhcGis ? { background: '#be123c', borderColor: '#be123c', color: '#fff' } : undefined}
                >
                  NHC GIS / Surge
                </button>
                <button
                  type="button"
                  className="ee-chip"
                  aria-pressed={weatherControls.showGtwo}
                  onClick={weatherControls.onToggleGtwo}
                  style={weatherControls.showGtwo ? { background: '#0f766e', borderColor: '#0f766e', color: '#fff' } : undefined}
                >
                  7-day GTWO{weatherControls.gtwoCount ? ` (${weatherControls.gtwoCount})` : ''}
                </button>
                <button
                  type="button"
                  className="ee-chip"
                  aria-pressed={weatherControls.showModelTracks}
                  onClick={weatherControls.onToggleModelTracks}
                  style={weatherControls.showModelTracks ? { background: '#7c3aed', borderColor: '#7c3aed', color: '#fff' } : undefined}
                >
                  ATCF Models{weatherControls.modelTrackCount ? ` (${weatherControls.modelTrackCount})` : ''}
                </button>
                <button
                  type="button"
                  className="ee-chip"
                  aria-pressed={weatherControls.showStrikeProb}
                  onClick={weatherControls.onToggleStrikeProb}
                  style={weatherControls.showStrikeProb ? { background: '#dc2626', borderColor: '#dc2626', color: '#fff' } : undefined}
                >
                  Strike Prob
                </button>
                <button
                  type="button"
                  className="ee-chip"
                  aria-pressed={weatherControls.showObsStations}
                  onClick={weatherControls.onToggleObsStations}
                  style={weatherControls.showObsStations ? { background: '#059669', borderColor: '#059669', color: '#fff' } : undefined}
                >
                  Buoys &amp; METAR{weatherControls.obsCount ? ` (${weatherControls.obsCount})` : ''}
                </button>
                <button
                  type="button"
                  className="ee-chip"
                  aria-pressed={weatherControls.showSst}
                  onClick={weatherControls.onToggleSst}
                  style={weatherControls.showSst ? { background: '#c2410c', borderColor: '#c2410c', color: '#fff' } : undefined}
                >
                  SST (MUR)
                </button>
              </div>

              <div style={{ fontSize: 10, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--ee-ink-500)' }}>
                Live Imagery
              </div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                <button
                  type="button"
                  className="ee-chip"
                  aria-pressed={weatherControls.showSatellite}
                  onClick={weatherControls.onToggleSatellite}
                  style={weatherControls.showSatellite ? { background: '#1e293b', borderColor: '#1e293b', color: '#fff' } : undefined}
                >
                  GOES / Himawari
                </button>
                <button
                  type="button"
                  className="ee-chip"
                  aria-pressed={weatherControls.showRadar}
                  onClick={weatherControls.onToggleRadar}
                  style={weatherControls.showRadar ? { background: '#0284c7', borderColor: '#0284c7', color: '#fff' } : undefined}
                >
                  NEXRAD Radar
                </button>
                <button
                  type="button"
                  className="ee-chip"
                  aria-pressed={weatherControls.showLightning}
                  onClick={weatherControls.onToggleLightning}
                  style={weatherControls.showLightning ? { background: '#eab308', borderColor: '#eab308', color: '#0f172a' } : undefined}
                >
                  GLM Lightning
                </button>
              </div>

              {weatherControls.imageryStatus && (
                <div style={{ fontSize: 10, color: 'var(--ee-ink-600)', lineHeight: 1.35 }}>
                  {[
                    weatherControls.imageryStatus.satellite,
                    weatherControls.imageryStatus.radar,
                    weatherControls.imageryStatus.lightning,
                  ]
                    .filter(Boolean)
                    .join(' · ')}
                </div>
              )}

              {(weatherControls.watchesWarnCount ?? 0) > 0 && (
                <div style={{ fontSize: 10.5, padding: '4px 6px', borderRadius: 4, background: '#fdf2f8', border: '1px solid #f472b6', color: '#831843' }}>
                  <strong>{weatherControls.watchesWarnCount}</strong> coastal watch/warning alert(s)
                  {weatherControls.watchesWarnTivM != null && (
                    <> · Exposed TIV: <strong>${weatherControls.watchesWarnTivM.toFixed(1)}M</strong></>
                  )}
                </div>
              )}
            </div>
          )}
        </div>

        {/* Custom Parametric Wind Field Generator */}
        {customOpen && (
          <div
            data-testid="ee-wind-field-generator"
            style={{
              padding: 8,
              background: '#fffbeb',
              border: '1px solid #fcd34d',
              borderRadius: 6,
              display: 'grid',
              gap: 6,
              fontSize: 11,
            }}
          >
            <div style={{ fontWeight: 700, color: '#92400e', fontSize: 10.5, textTransform: 'uppercase' }}>
              Synthetic Holland / Willoughby Wind Field
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6 }}>
              <label>
                <div style={{ fontSize: 10, color: '#92400e' }}>Name</div>
                <input className="ee-input" value={customName} autoComplete="off" placeholder="Storm name" onChange={(e) => setCustomName(e.target.value)} aria-label="Synthetic storm name" style={{ width: '100%', fontSize: 11 }} />
              </label>
              <label>
                <div style={{ fontSize: 10, color: '#92400e' }}>Landfall Hub</div>
                <select className="ee-select" value={hubIdx} onChange={(e) => setHubIdx(Number(e.target.value))} aria-label="Wind field landfall hub" style={{ width: '100%', fontSize: 11 }}>
                  {WIND_GEN_HUBS.map((h, i) => (
                    <option key={h.label} value={i}>{h.label}</option>
                  ))}
                </select>
              </label>
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 6 }}>
              <label>
                <div style={{ fontSize: 10, color: '#92400e' }}>Peak (kt)</div>
                <input className="ee-input" type="number" min={40} max={180} value={peakKt} onChange={(e) => setPeakKt(Number(e.target.value) || 120)} style={{ width: '100%', fontSize: 11 }} />
              </label>
              <label>
                <div style={{ fontSize: 10, color: '#92400e' }}>Rmax (nm)</div>
                <input className="ee-input" type="number" min={8} max={65} value={rmaxNm} onChange={(e) => setRmaxNm(Number(e.target.value) || 20)} style={{ width: '100%', fontSize: 11 }} />
              </label>
              <label>
                <div style={{ fontSize: 10, color: '#92400e' }}>Holland B</div>
                <input className="ee-input" type="number" min={0.8} max={2.4} step={0.05} value={hollandB} onChange={(e) => setHollandB(Number(e.target.value) || 1.35)} style={{ width: '100%', fontSize: 11 }} />
              </label>
            </div>
            <button
              type="button"
              className="ee-btn ee-btn-amber"
              style={{ justifyContent: 'center' }}
              disabled={generatingCustom || !customName.trim()}
              onClick={() => {
                const hub = WIND_GEN_HUBS[hubIdx] ?? WIND_GEN_HUBS[0];
                onGenerateCustomStorm({
                  name: customName.trim(),
                  landfallLat: hub.lat,
                  landfallLon: hub.lon,
                  headingDeg: hub.heading,
                  peakWindKt: peakKt,
                  rmaxNm,
                  hollandB,
                });
              }}
            >
              {generatingCustom ? 'Generating…' : 'Generate Wind Field'}
            </button>
          </div>
        )}

        {/* Replay retired storms */}
        {listData && listData.replay.length > 0 && (
          <div>
            <div style={{ fontSize: 10, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--ee-ink-500)', marginBottom: 4 }}>
              Replay (recent retired storms)
            </div>
            <div style={{ display: 'grid', gap: 3 }}>
              {listData.replay.map((r) => {
                const active = activeStormId === r.stormId;
                return (
                  <button
                    key={r.stormId}
                    type="button"
                    onClick={() => onPickStorm(r.stormId)}
                    style={{
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      padding: '4px 8px',
                      borderRadius: 5,
                      fontSize: 11.5,
                      cursor: 'pointer',
                      border: `1px solid ${active ? '#0891b2' : 'var(--ee-ink-200)'}`,
                      background: active ? '#ecfeff' : 'var(--ee-ink-0)',
                      color: 'var(--ee-ink-900)',
                      fontWeight: active ? 700 : 500,
                      textAlign: 'left',
                    }}
                  >
                    <span>{r.label ?? `${r.name} (${r.year})`}</span>
                    <span style={{ fontSize: 10.5, color: 'var(--ee-ink-500)' }}>{r.intensityKt} kt</span>
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
