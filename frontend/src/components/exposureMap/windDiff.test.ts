import { describe, expect, it } from 'vitest';
import { renderWindPopupHtml, type InspectCell } from './eclipseWindInspect';
import type { WindModelGrid } from './weatherTypes';
import {
  chooseEcGfsStep,
  ecmwfMinusGfs,
  legacyQuarterDegreeMatchCount,
  obsMinusModelAt,
  sampleModelWind,
  windDiffKindForMode,
} from './windDiff';

function lattice(
  west: number,
  south: number,
  east: number,
  north: number,
  step: number,
  windKt: number,
): { lat: number; lon: number; windKt: number }[] {
  const cells: { lat: number; lon: number; windKt: number }[] = [];
  for (let lat = south; lat <= north + 1e-9; lat += step) {
    for (let lon = west; lon <= east + 1e-9; lon += step) {
      cells.push({ lat: Math.round(lat * 1000) / 1000, lon: Math.round(lon * 1000) / 1000, windKt });
    }
  }
  return cells;
}

function modelGrid(model: 'gfs' | 'ecmwf', west: number, south: number, east: number, north: number, step: number, windKt: number): WindModelGrid {
  const cells: { lat: number; lon: number }[] = [];
  const speeds: number[] = [];
  for (let lat = south; lat <= north + 1e-9; lat += step) {
    for (let lon = west; lon <= east + 1e-9; lon += step) {
      cells.push({ lat: Math.round(lat * 1000) / 1000, lon: Math.round(lon * 1000) / 1000 });
      speeds.push(windKt);
    }
  }
  return {
    model,
    stepDeg: step,
    validTimeUtc: '2026-12-18T16:00:00Z',
    cells,
    frames: [{ hour: 0, validTimeUtc: '2026-12-18T16:00:00Z', windKt: speeds, windDirDeg: speeds.map(() => 90) }],
  };
}

describe('wind difference overlays', () => {
  it('maps Obs−GFS, Obs−EC, and EC−GFS modes to backend kinds', () => {
    expect(windDiffKindForMode('diff-gfs')).toBe('obs-gfs');
    expect(windDiffKindForMode('diff-ecmwf')).toBe('obs-ecmwf');
    expect(windDiffKindForMode('diff-ec-gfs')).toBe('ec-gfs');
    expect(windDiffKindForMode('gfs')).toBeNull();
  });

  it('covers the live Gulf bbox even though the old 0.25° matcher dropped most cells', () => {
    const obs = lattice(-98, 18, -72, 36, 0.5, 20);
    const gfs = modelGrid('gfs', -98, 18, -72, 36, 1.75, 12);
    const ecmwf = modelGrid('ecmwf', -98, 18, -72, 36, 1.75, 15);
    expect(legacyQuarterDegreeMatchCount(obs, gfs.cells)).toBeLessThan(obs.length / 10);
    const obsGfs = obsMinusModelAt(obs, gfs);
    const obsEc = obsMinusModelAt(obs, ecmwf);
    expect(obsGfs).toHaveLength(obs.length);
    expect(obsEc).toHaveLength(obs.length);
    expect(obsGfs.every((c) => c.windKt === 8)).toBe(true);
    expect(obsEc.every((c) => c.windKt === 5)).toBe(true);
  });

  it('samples a model value between coarse nodes and builds ECMWF−GFS on the full domain', () => {
    const gfs = modelGrid('gfs', -90, 24, -86.5, 27.5, 1.75, 14);
    const ecmwf = modelGrid('ecmwf', -90, 24, -86.5, 27.5, 1.75, 18);
    expect(sampleModelWind(gfs, 24.8, -89.2)).toBeCloseTo(14, 5);
    const diffs = ecmwfMinusGfs(ecmwf, gfs, [-90, 24, -86.5, 27.5]);
    expect(diffs.length).toBeGreaterThan(ecmwf.cells.length);
    expect(diffs.every((c) => c.windKt === 4)).toBe(true);
  });

  it('resamples live-bbox EC−GFS onto the same 0.5° step as Obs IDW', () => {
    expect(chooseEcGfsStep(-98, 18, -72, 36)).toBe(0.5);
    const gfs = modelGrid('gfs', -98, 18, -72, 36, 1.75, 14);
    const ecmwf = modelGrid('ecmwf', -98, 18, -72, 36, 1.75, 18);
    const diffs = ecmwfMinusGfs(ecmwf, gfs, [-98, 18, -72, 36]);
    expect(gfs.cells).toHaveLength(165);
    expect(diffs.length).toBeGreaterThan(1400);
    const row = diffs.filter((c) => c.lat === 18).map((c) => c.lon).sort((a, b) => a - b);
    expect(row[1] - row[0]).toBeCloseTo(0.5, 5);
  });

  it('returns no cells when a source grid is empty', () => {
    const obs = [{ lat: 25, lon: -90, windKt: 18 }];
    const empty: WindModelGrid = { model: 'gfs', stepDeg: 1.75, validTimeUtc: '', cells: [], frames: [] };
    expect(obsMinusModelAt(obs, empty)).toEqual([]);
    expect(ecmwfMinusGfs(empty, empty)).toEqual([]);
  });

  it('labels inspect popups for Obs−GFS, Obs−EC, and EC−GFS', () => {
    const cell: InspectCell = {
      windKt: 4,
      diff: 4,
      windDirDeg: 90,
      sources: 2,
      confidence: 0.8,
      nearestObsKm: 12,
      distScore: 1,
      countScore: 1,
      agreementScore: 1,
      contributorSpreadKt: 1,
      lat: 25,
      lon: -90,
    };
    const forecast = {
      forecasts: [
        { model: 'gfs', windKt: 12, windDirDeg: 80, windGustKt: 16 },
        { model: 'ecmwf', windKt: 16, windDirDeg: 85, windGustKt: 20 },
      ],
    };
    expect(renderWindPopupHtml(cell, forecast, true, 'diff-gfs', 20)).toContain('Obs − GFS');
    expect(renderWindPopupHtml(cell, forecast, true, 'diff-ecmwf', 20)).toContain('Obs − ECMWF');
    const ecGfs = renderWindPopupHtml(cell, forecast, true, 'diff-ec-gfs', null);
    expect(ecGfs).toContain('ECMWF − GFS');
    expect(ecGfs).toContain('ECMWF − GFS:');
  });
});
