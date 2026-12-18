/**
 * Wind-field click inspection and station hover copy.
 * Ported from ExposureEclipse `LiveStormLayer.tsx` (popup body, confidence
 * breakdown, draggable leader-line popup, buoy / recon / watch hover).
 */

import type { Map as MbMap } from 'mapbox-gl';
import type { WindMapMode } from './weatherTypes';

export const WIND_MAP_COLOR: unknown[] = [
  'interpolate', ['linear'], ['get', 'windKt'],
  0, '#e0f2fe',
  15, '#a3e635',
  25, '#facc15',
  34, '#fb923c',
  50, '#dc2626',
  64, '#7f1d1d',
  96, '#581c87',
];

export const SHEAR_COLOR: unknown[] = [
  'interpolate', ['linear'], ['get', 'windKt'],
  0, '#dcfce7',
  10, '#facc15',
  20, '#f97316',
  30, '#dc2626',
  45, '#581c87',
];

export const WIND_DIFF_COLOR: unknown[] = [
  'interpolate', ['linear'], ['get', 'diff'],
  -30, '#1e3a8a',
  -15, '#60a5fa',
  -5, '#bfdbfe',
  0, '#f8fafc',
  5, '#fecaca',
  15, '#dc2626',
  30, '#7f1d1d',
];

export const OBS_LABEL_MIN_ZOOM = 6.5;

export interface InspectCell {
  windKt: number;
  diff: number;
  windDirDeg: number | null;
  sources: number;
  confidence: number;
  nearestObsKm: number | null;
  distScore: number;
  countScore: number;
  agreementScore: number;
  contributorSpreadKt: number | null;
  lat: number;
  lon: number;
  field?: string;
}

export interface PointForecastModel {
  model: string;
  windKt: number;
  windDirDeg: number | null;
  windGustKt: number | null;
}

export interface WindObsSample {
  lat: number;
  lon: number;
  windKt: number;
}

function num(value: unknown): number | null {
  if (value == null || value === '') return null;
  const n = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

export function escapeHtml(value: string): string {
  return value.replace(/[&<>"']/g, (ch) => {
    if (ch === '&') return '&amp;';
    if (ch === '<') return '&lt;';
    if (ch === '>') return '&gt;';
    if (ch === '"') return '&quot;';
    return '&#39;';
  });
}

export function formatObsTime(raw: string | null | undefined): string {
  if (!raw) return '';
  return raw.replace('T', ' ').replace(/\.\d+/, '').replace('Z', ' UTC');
}

export function cellFromFeature(props: Record<string, unknown>): InspectCell {
  return {
    windKt: num(props.windKt) ?? 0,
    diff: num(props.diff) ?? 0,
    windDirDeg: num(props.windDirDeg),
    sources: Math.round(num(props.sources) ?? 0),
    confidence: num(props.confidence) ?? 0,
    nearestObsKm: num(props.nearestObsKm),
    distScore: num(props.distScore) ?? 0,
    countScore: num(props.countScore) ?? 0,
    agreementScore: num(props.agreementScore) ?? 0,
    contributorSpreadKt: num(props.contributorSpreadKt),
    lat: num(props.lat) ?? 0,
    lon: num(props.lon) ?? 0,
    field: typeof props.field === 'string' ? props.field : '',
  };
}

function kmh(kt: number | null | undefined): number | null {
  return kt == null ? null : Math.round(kt * 1.852);
}
function mph(kt: number | null | undefined): number | null {
  return kt == null ? null : Math.round(kt * 1.15078);
}

function compass(deg: number | null | undefined): string {
  if (deg == null || Number.isNaN(deg)) return '—';
  const dirs = ['N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE', 'S', 'SSW', 'SW', 'WSW', 'W', 'WNW', 'NW', 'NNW'];
  const i = Math.round((((deg % 360) + 360) % 360) / 22.5) % 16;
  return `${dirs[i]} (${Math.round(deg)}°)`;
}

function confBadge(c: number): string {
  if (c >= 0.5) return '<span style="color:#166534;font-weight:600">HIGH</span>';
  if (c >= 0.25) return '<span style="color:#a16207;font-weight:600">MED</span>';
  return '<span style="color:#991b1b;font-weight:600">LOW</span>';
}

function speedTriple(kt: number | null | undefined): string {
  if (kt == null) return '—';
  return `<b>${kt.toFixed(0)} kt</b> · ${mph(kt)} mph · ${kmh(kt)} km/h`;
}

function estimateModelRun(model: 'gfs' | 'ecmwf'): string {
  const latencyHours = model === 'gfs' ? 4 : 8;
  const now = new Date();
  const cycleTime = new Date(now.getTime() - latencyHours * 3_600_000);
  const snappedHour = Math.floor(cycleTime.getUTCHours() / 6) * 6;
  cycleTime.setUTCHours(snappedHour, 0, 0, 0);
  const hh = String(cycleTime.getUTCHours()).padStart(2, '0');
  const todayUtc = new Date(now.getTime());
  todayUtc.setUTCHours(0, 0, 0, 0);
  return cycleTime.getTime() >= todayUtc.getTime() ? `${hh}Z run` : `${hh}Z run · yesterday`;
}

/** Client-side IDW. Mirrors the backend (power 2, radius 3°). */
export function obsIdwAt(lat: number, lon: number, obs: WindObsSample[], radiusDeg = 3): number | null {
  const cosLat = Math.max(Math.cos((lat * Math.PI) / 180), 0.05);
  const r2 = radiusDeg * radiusDeg;
  let wSum = 0;
  let vSum = 0;
  for (const o of obs) {
    const dlat = o.lat - lat;
    const dlon = (o.lon - lon) * cosLat;
    const d2 = dlat * dlat + dlon * dlon;
    if (d2 > r2) continue;
    const w = 1 / (d2 + 0.01);
    wSum += w;
    vSum += w * o.windKt;
  }
  return wSum > 0 ? vSum / wSum : null;
}

function modeLabel(mode: WindMapMode | null): string {
  if (mode === 'observed') return 'Observed (IDW blend)';
  if (mode === 'gfs') return 'GFS forecast';
  if (mode === 'ecmwf') return 'ECMWF forecast';
  if (mode === 'diff-gfs') return 'Obs − GFS';
  if (mode === 'diff-ecmwf') return 'Obs − ECMWF';
  if (mode === 'diff-ec-gfs') return 'ECMWF − GFS';
  if (mode === 'shear-gfs') return 'GFS 850–200 hPa shear';
  if (mode === 'shear-ecmwf') return 'ECMWF 850–200 hPa shear';
  return 'Wind';
}

export function renderShearPopup(cell: InspectCell, mode: WindMapMode | null): string {
  const modelName = mode === 'shear-ecmwf' || mode === 'ecmwf' ? 'ECMWF' : 'GFS';
  const kt = cell.windKt;
  const favor = kt < 10
    ? { color: '#166534', text: 'Generally favorable for a tropical cyclone (under 10 kt).' }
    : kt < 20
      ? { color: '#a16207', text: 'Moderate shear (10-20 kt).' }
      : { color: '#991b1b', text: 'Generally hostile for a tropical cyclone (over 20 kt).' };
  const dirLine = cell.windDirDeg == null
    ? '<div>The two levels agree, so there is no downshear direction.</div>'
    : `<div>From ${compass(cell.windDirDeg)} <span style="color:#64748b">· arrow points downshear</span></div>`;
  return [
    `<div style="font-weight:700;color:#0f172a;margin-bottom:4px">850–200 hPa shear <span style="color:#64748b;font-weight:400">· ${modelName}</span></div>`,
    `<div><b>Magnitude:</b> ${speedTriple(kt)}</div>`,
    dirLine,
    `<div style="color:${favor.color};margin-top:4px">${favor.text}</div>`,
    '<div style="color:#64748b;font-size:10px;margin-top:6px">200 hPa wind minus 850 hPa wind at this forecast hour. Not the 200 hPa wind by itself, and not a landfall or intensity forecast.</div>',
  ].join('');
}

export function renderWindPopupHtml(
  obs: InspectCell,
  forecast: { forecasts: PointForecastModel[] } | null,
  loaded: boolean,
  mode: WindMapMode | null,
  obsAtClick: number | null,
): string {
  const rows: string[] = [];
  const isDiff = !!mode && mode.startsWith('diff-');
  rows.push(
    `<div style="font-weight:700;color:#0f172a;margin-bottom:4px">Wind at point <span style="color:#64748b;font-weight:400">· ${modeLabel(mode)}</span></div>`,
  );
  if (isDiff) {
    const gfs = forecast?.forecasts.find((f) => f.model === 'gfs') ?? null;
    const ecmwf = forecast?.forecasts.find((f) => f.model === 'ecmwf') ?? null;
    let point: { a: number; b: number; aLabel: string; bLabel: string } | null = null;
    if (mode === 'diff-gfs' && obsAtClick != null && gfs) {
      point = { a: obsAtClick, b: gfs.windKt, aLabel: 'Obs', bLabel: 'GFS' };
    } else if (mode === 'diff-ecmwf' && obsAtClick != null && ecmwf) {
      point = { a: obsAtClick, b: ecmwf.windKt, aLabel: 'Obs', bLabel: 'ECMWF' };
    } else if (mode === 'diff-ec-gfs' && ecmwf && gfs) {
      point = { a: ecmwf.windKt, b: gfs.windKt, aLabel: 'ECMWF', bLabel: 'GFS' };
    }
    if (point) {
      const delta = point.a - point.b;
      const sign = delta >= 0 ? '+' : '';
      const color = Math.abs(delta) < 3 ? '#166534' : Math.abs(delta) < 8 ? '#a16207' : '#991b1b';
      rows.push(
        `<div style="font-size:12px"><b>Δ ${point.aLabel} − ${point.bLabel}:</b> <span style="color:${color};font-weight:700">${sign}${delta.toFixed(1)} kt</span></div>`,
        `<div style="color:#64748b;font-size:10px">${point.aLabel} ${point.a.toFixed(1)} kt − ${point.bLabel} ${point.b.toFixed(1)} kt (at click point)</div>`,
      );
    } else {
      const sign = obs.diff >= 0 ? '+' : '';
      rows.push(
        `<div><b>Δ:</b> ${sign}${obs.diff.toFixed(1)} kt <span style="color:#64748b">${loaded ? '' : '(cell value while models load…)'}</span></div>`,
      );
    }
  } else {
    rows.push(
      `<div><b>${modeLabel(mode)}:</b> ${speedTriple(obs.windKt)}</div>`,
      `<div>Direction: ${compass(obs.windDirDeg)}</div>`,
    );
  }
  if (mode === 'observed') {
    const distStr = obs.nearestObsKm == null ? '—' : `${Math.round(obs.nearestObsKm)} km`;
    const spreadStr = obs.contributorSpreadKt == null ? 'n/a' : `${obs.contributorSpreadKt.toFixed(1)} kt σ`;
    rows.push(
      `<div>Confidence: ${confBadge(obs.confidence)} · <b>${(obs.confidence * 100).toFixed(0)}%</b> · nearest obs ${distStr}</div>`,
      `<div>Contributors: <b>${obs.sources} source${obs.sources === 1 ? '' : 's'}</b></div>`,
      `<details style="margin-top:2px"><summary style="font-size:10px;color:#64748b;cursor:pointer">Score breakdown</summary>` +
        `<div style="font-size:10px;color:#475569;margin-top:3px;padding-left:8px;border-left:2px solid #e2e8f0">` +
        `<div>Distance: ${(obs.distScore * 100).toFixed(0)}% <span style="color:#94a3b8">(nearest ${distStr})</span></div>` +
        `<div>Sources: ${(obs.countScore * 100).toFixed(0)}% <span style="color:#94a3b8">(${obs.sources} contributor${obs.sources === 1 ? '' : 's'})</span></div>` +
        `<div>Agreement: ${(obs.agreementScore * 100).toFixed(0)}% <span style="color:#94a3b8">(nearby ${spreadStr})</span></div>` +
        `<div style="margin-top:2px;color:#0f172a">= ${(obs.confidence * 100).toFixed(0)}% composite</div>` +
        '</div></details>',
    );
  }
  rows.push('<hr style="border:0;border-top:1px solid #e2e8f0;margin:6px 0"/>');
  const wantModels: Array<'gfs' | 'ecmwf'> = mode === 'gfs' ? ['ecmwf'] : mode === 'ecmwf' ? ['gfs'] : ['gfs', 'ecmwf'];
  const modelsToShow = (forecast?.forecasts ?? []).filter((m) => wantModels.includes(m.model as 'gfs' | 'ecmwf'));
  if (!loaded) {
    rows.push('<div style="color:#64748b">Fetching model forecasts…</div>');
  } else if (modelsToShow.length > 0) {
    const heading = mode === 'gfs' ? 'Compare with ECMWF (10m)' : mode === 'ecmwf' ? 'Compare with GFS (10m)' : 'Model forecast (10m)';
    rows.push(`<div style="font-weight:700;color:#0f172a;margin-bottom:2px">${heading}</div>`);
    for (const m of modelsToShow) {
      const badge = m.model === 'gfs'
        ? '<span style="background:#1e3a8a;color:white;padding:1px 5px;border-radius:3px;font-size:9px;font-weight:700">GFS</span>'
        : '<span style="background:#065f46;color:white;padding:1px 5px;border-radius:3px;font-size:9px;font-weight:700">ECMWF</span>';
      const runTag = estimateModelRun(m.model === 'ecmwf' ? 'ecmwf' : 'gfs');
      rows.push(
        `<div style="margin-top:3px">${badge} ${speedTriple(m.windKt)}${m.windGustKt != null ? ` · gust ${m.windGustKt.toFixed(0)} kt` : ''}</div>`,
        `<div style="color:#475569;margin-left:38px">Dir ${compass(m.windDirDeg)} <span style="color:#94a3b8;font-size:9px">· ${runTag}</span></div>`,
      );
    }
    if (mode === 'observed') {
      const speeds = modelsToShow.map((m) => m.windKt);
      const modelMean = speeds.reduce((a, b) => a + b, 0) / speeds.length;
      const gap = Math.abs(obs.windKt - modelMean);
      const note = gap < 5
        ? '<span style="color:#166534">obs matches models</span>'
        : gap < 15
          ? `<span style="color:#a16207">obs differs from models by ${gap.toFixed(0)} kt</span>`
          : `<span style="color:#991b1b">obs differs from models by ${gap.toFixed(0)} kt — flag</span>`;
      rows.push(`<div style="margin-top:5px;font-size:10px">Δ vs model mean: ${note}</div>`);
    }
  } else if (mode === 'observed' || isDiff) {
    rows.push('<div style="color:#a16207;font-size:10px">Model forecasts couldn\'t load right now — try again in a moment.</div>');
  }
  return rows.join('');
}

export function buoyHoverHtml(props: Record<string, unknown>, kind: 'buoy' | 'land'): string {
  const fmt = (value: unknown, suffix: string) => {
    const n = num(value);
    return n == null ? '—' : `${n.toFixed(0)}${suffix}`;
  };
  const station = escapeHtml(String(props.stationId ?? 'Station'));
  const name = props.name ? `<div style="color:#475569">${escapeHtml(String(props.name))}</div>` : '';
  const when = formatObsTime(typeof props.observedAt === 'string' ? props.observedAt : '');
  const title = kind === 'land' ? 'NWS land station' : 'NDBC buoy';
  return `<div style="font-size:11px;line-height:1.4;max-width:240px">
    <div><strong>${station}</strong> · ${title}</div>
    ${name}
    <div>Wind ${fmt(props.windKt, ' kt')} · Gust ${fmt(props.gustKt, ' kt')}</div>
    <div>Pressure ${fmt(props.pressureMb, ' mb')}</div>
    ${when ? `<div style="color:#64748b">${escapeHtml(when)}</div>` : ''}
  </div>`;
}

export function reconHoverHtml(props: Record<string, unknown>): string {
  const fmt = (value: unknown, suffix: string) => {
    const n = num(value);
    return n == null ? '—' : `${n.toFixed(0)}${suffix}`;
  };
  const src = props.surfaceSource === 'sfmr' ? 'SFMR surface' : 'flight-level surface';
  const when = formatObsTime(typeof props.observedAt === 'string' ? props.observedAt : '');
  return `<div style="font-size:11px;line-height:1.4">
    <div><strong>${escapeHtml(String(props.aircraft || 'Hunter'))}</strong> · ${escapeHtml(String(props.missionId || 'recon'))}</div>
    <div>Surface ${fmt(props.surfaceKt, ' kt')} · ${src}</div>
    ${when ? `<div style="color:#64748b">${escapeHtml(when)}</div>` : ''}
  </div>`;
}

export function vortexHoverHtml(props: Record<string, unknown>): string {
  const fmt = (value: unknown, suffix: string) => {
    const n = num(value);
    return n == null ? '—' : `${n.toFixed(0)}${suffix}`;
  };
  const when = formatObsTime(typeof props.observedAt === 'string' ? props.observedAt : '');
  return `<div style="font-size:11px;line-height:1.4">
    <div><strong>Vortex fix</strong> · ${escapeHtml(String(props.aircraft || 'recon'))}</div>
    <div>Min pressure ${fmt(props.pressureMb, ' mb')}</div>
    <div>Max FL wind ${fmt(props.maxFlWindKt, ' kt')}</div>
    ${when ? `<div style="color:#64748b">${escapeHtml(when)}</div>` : ''}
  </div>`;
}

export function watchHoverHtml(props: Record<string, unknown>): string {
  const event = escapeHtml(String(props.event ?? 'Watch'));
  const color = escapeHtml(String(props.color ?? '#db2777'));
  const headline = escapeHtml(String(props.headline ?? ''));
  const areas = escapeHtml(String(props.areasAffected ?? ''));
  return `<div style="font-size:11px;line-height:1.4;max-width:280px">
    <div style="display:flex;align-items:center;gap:6px;margin-bottom:2px">
      <span style="display:inline-block;width:10px;height:10px;border-radius:2px;background:${color}"></span>
      <strong>${event}</strong>
    </div>
    <div style="color:#475569;margin-bottom:4px">${headline}</div>
    ${areas ? `<div style="color:#64748b;font-size:10px">Areas: ${areas}</div>` : ''}
  </div>`;
}

const openPopups = new Set<DraggablePopup>();

/** Draggable inspection popup with a leader line. Ported from ExposureEclipse. */
export class DraggablePopup {
  private map: MbMap;
  private anchor: { lng: number; lat: number };
  private wrapper: HTMLDivElement;
  private contentBox: HTMLDivElement;
  private svg: SVGSVGElement;
  private line: SVGLineElement;
  private anchorDot: SVGCircleElement;
  private offset: { dx: number; dy: number };
  private removed = false;
  private closeCallbacks: Array<() => void> = [];
  private mapMoveHandler = () => this.reposition();

  constructor(map: MbMap, lngLat: { lng: number; lat: number }) {
    this.map = map;
    this.anchor = { lng: lngLat.lng, lat: lngLat.lat };
    this.offset = { dx: 24, dy: -140 };
    openPopups.add(this);

    const wrapper = document.createElement('div');
    wrapper.style.cssText = [
      'position:absolute',
      'background:white',
      'border:1px solid #cbd5e1',
      'border-radius:4px',
      'box-shadow:0 4px 14px rgba(0,0,0,0.18)',
      'z-index:10',
      'user-select:none',
      'font-family:inherit',
    ].join(';');

    const header = document.createElement('div');
    header.style.cssText = [
      'display:flex',
      'justify-content:space-between',
      'align-items:center',
      'padding:3px 6px 3px 8px',
      'background:#f1f5f9',
      'border-bottom:1px solid #e2e8f0',
      'cursor:move',
      'border-radius:4px 4px 0 0',
      'font-size:11px',
      'color:#64748b',
    ].join(';');
    header.title = 'Drag to reposition';
    const leftSide = document.createElement('span');
    leftSide.style.cssText = 'display:flex;align-items:center';
    const grip = document.createElement('span');
    grip.textContent = '⋮⋮';
    grip.style.cssText = 'letter-spacing:-3px;color:#94a3b8;font-size:13px;line-height:1;';
    const dragLabel = document.createElement('span');
    dragLabel.textContent = 'drag';
    dragLabel.style.cssText = 'font-size:10px;color:#94a3b8;margin-left:4px;';
    leftSide.appendChild(grip);
    leftSide.appendChild(dragLabel);
    header.appendChild(leftSide);
    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.textContent = '✕';
    closeBtn.setAttribute('aria-label', 'Close');
    closeBtn.style.cssText = 'all:unset;cursor:pointer;padding:0 4px;color:#64748b;font-size:13px;line-height:1;';
    closeBtn.addEventListener('click', () => this.remove());
    header.appendChild(closeBtn);
    wrapper.appendChild(header);
    const contentBox = document.createElement('div');
    contentBox.style.cssText = 'padding:6px 10px;';
    wrapper.appendChild(contentBox);
    header.addEventListener('mousedown', (e) => this.startDrag(e));
    wrapper.addEventListener('click', (e) => e.stopPropagation());
    wrapper.addEventListener('mousedown', (e) => e.stopPropagation());

    const NS = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(NS, 'svg');
    svg.style.cssText = 'position:absolute;pointer-events:none;z-index:9;left:0;top:0;width:100%;height:100%;overflow:visible;';
    const line = document.createElementNS(NS, 'line');
    line.setAttribute('stroke', '#475569');
    line.setAttribute('stroke-width', '1.2');
    line.setAttribute('stroke-dasharray', '4 3');
    line.setAttribute('stroke-linecap', 'round');
    svg.appendChild(line);
    const anchorDot = document.createElementNS(NS, 'circle');
    anchorDot.setAttribute('r', '4');
    anchorDot.setAttribute('fill', '#0f172a');
    anchorDot.setAttribute('stroke', 'white');
    anchorDot.setAttribute('stroke-width', '1.5');
    svg.appendChild(anchorDot);
    const mapContainer = this.map.getContainer();
    mapContainer.appendChild(svg);
    mapContainer.appendChild(wrapper);
    this.wrapper = wrapper;
    this.contentBox = contentBox;
    this.svg = svg;
    this.line = line;
    this.anchorDot = anchorDot;
    this.map.on('move', this.mapMoveHandler);
    requestAnimationFrame(() => this.reposition());
  }

  private anchorPixel(): { x: number; y: number } {
    const p = this.map.project([this.anchor.lng, this.anchor.lat]);
    return { x: p.x, y: p.y };
  }

  private reposition(): void {
    if (this.removed) return;
    const anchor = this.anchorPixel();
    const px = anchor.x + this.offset.dx;
    const py = anchor.y + this.offset.dy;
    this.wrapper.style.left = `${px}px`;
    this.wrapper.style.top = `${py}px`;
    const w = this.wrapper.offsetWidth;
    const h = this.wrapper.offsetHeight;
    let x2: number;
    let y2: number;
    if (anchor.x < px) x2 = px;
    else if (anchor.x > px + w) x2 = px + w;
    else x2 = anchor.x;
    if (anchor.y < py) y2 = py;
    else if (anchor.y > py + h) y2 = py + h;
    else y2 = anchor.y;
    this.line.setAttribute('x1', String(anchor.x));
    this.line.setAttribute('y1', String(anchor.y));
    this.line.setAttribute('x2', String(x2));
    this.line.setAttribute('y2', String(y2));
    this.anchorDot.setAttribute('cx', String(anchor.x));
    this.anchorDot.setAttribute('cy', String(anchor.y));
  }

  private startDrag(e: MouseEvent): void {
    e.preventDefault();
    const startClientX = e.clientX;
    const startClientY = e.clientY;
    const startOffset = { ...this.offset };
    const onMove = (ev: MouseEvent) => {
      this.offset.dx = startOffset.dx + (ev.clientX - startClientX);
      this.offset.dy = startOffset.dy + (ev.clientY - startClientY);
      this.reposition();
    };
    const onUp = () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  }

  setContent(content: HTMLElement | string): this {
    if (this.removed) return this;
    if (typeof content === 'string') this.contentBox.innerHTML = content;
    else {
      this.contentBox.innerHTML = '';
      this.contentBox.appendChild(content);
    }
    requestAnimationFrame(() => this.reposition());
    return this;
  }

  isOpen(): boolean {
    return !this.removed;
  }

  remove(): void {
    openPopups.delete(this);
    if (this.removed) return;
    this.removed = true;
    this.map.off('move', this.mapMoveHandler);
    try { this.wrapper.remove(); } catch { /* already gone */ }
    try { this.svg.remove(); } catch { /* already gone */ }
    this.closeCallbacks.forEach((cb) => { try { cb(); } catch { /* ignore */ } });
    this.closeCallbacks = [];
  }
}
