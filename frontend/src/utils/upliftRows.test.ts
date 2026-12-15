import { describe, expect, it } from 'vitest';
import {
  appliedUpliftFactor,
  paretoCurveSummary,
  perilLabel,
  regionLabel,
  upliftRowsFromSource,
  upliftRulesFromRows,
} from './upliftRows';

const japanFiles = [
  { region: 'JP-TY', peril: 'WS', regionPeril: 'JP-TY-WS', name: 'Japan typhoon' },
  { region: 'JP-KANTO', peril: 'EQ', regionPeril: 'JP-KANTO-EQ', name: 'Japan quake' },
];

describe('uplift rows from the loss source', () => {
  it('offers only the region and peril pairs on the loss files', () => {
    const rows = upliftRowsFromSource(japanFiles, [
      {
        regionPerilKey: 'US-FL-WS',
        flatSeverityFactor: 1.2,
        growthFactor: 1.2,
        itvLoad: 1,
        leLoad: 1,
        curvePoints: [],
        additiveLoad: 0,
      },
      {
        regionPerilKey: 'JP-TY-WS',
        region: 'JP-TY',
        peril: 'WS',
        growthFactor: 1.04,
        itvLoad: 1.1,
        leLoad: 1.05,
        flatSeverityFactor: 1.04 * 1.1 * 1.05,
        curvePoints: [{ lossThreshold: 25, factor: 1.1 }],
        additiveLoad: 0,
        note: 'Typhoon growth',
      },
    ]);
    expect(rows.map((row) => row.regionPerilKey)).toEqual(['JP-KANTO-EQ', 'JP-TY-WS']);
    expect(rows.map((row) => [regionLabel(row.region), perilLabel(row.peril)])).toEqual([
      ['Japan', 'Quake'],
      ['Japan', 'Wind'],
    ]);
    const wind = rows[1];
    expect(wind.growthFactor).toBe(1.04);
    expect(wind.itvLoad).toBe(1.1);
    expect(wind.leLoad).toBe(1.05);
    expect(wind.curvePoints).toEqual([{ lossThreshold: 25, factor: 1.1 }]);
    expect(rows[0].growthFactor).toBe(1);
    expect(rows[0].itvLoad).toBe(1);
    expect(rows[0].leLoad).toBe(1);
  });

  it('keeps a historical single factor as growth and multiplies the three columns', () => {
    const rows = upliftRowsFromSource(japanFiles, [
      { regionPerilKey: 'JP-KANTO-EQ', flatSeverityFactor: 1.06, curvePoints: [], additiveLoad: 0 },
    ]);
    const quake = rows.find((row) => row.regionPerilKey === 'JP-KANTO-EQ');
    expect(quake?.growthFactor).toBe(1.06);
    expect(quake?.itvLoad).toBe(1);
    expect(quake?.leLoad).toBe(1);
    expect(appliedUpliftFactor(1.04, 1.1, 1.05)).toBeCloseTo(1.04 * 1.1 * 1.05);

    const saved = upliftRulesFromRows([
      {
        region: 'JP-TY',
        peril: 'WS',
        regionPerilKey: 'JP-TY-WS',
        growthFactor: 0.4,
        itvLoad: 1.1,
        leLoad: 1.05,
        curvePoints: [],
        additiveLoad: 0,
      },
    ]);
    expect(saved[0].growthFactor).toBe(0.4);
    expect(saved[0].itvLoad).toBe(1.1);
    expect(saved[0].leLoad).toBe(1.05);
    expect(saved[0].flatSeverityFactor).toBeCloseTo(0.4 * 1.1 * 1.05);
    expect(saved[0].regionPerilKey).toBe('JP-TY-WS');
  });

  it('keeps an existing ALL house factor visible and in the save', () => {
    const rows = upliftRowsFromSource(japanFiles, [
      { regionPerilKey: 'ALL', flatSeverityFactor: 1.08, curvePoints: [], additiveLoad: 0, note: 'House' },
    ]);
    expect(rows.map((row) => row.regionPerilKey)).toEqual(['ALL', 'JP-KANTO-EQ', 'JP-TY-WS']);
    expect(rows[0].growthFactor).toBe(1.08);
    expect(rows[0].itvLoad).toBe(1);
    expect(rows[0].leLoad).toBe(1);
    expect(regionLabel(rows[0].region)).toBe('All regions');
    expect(perilLabel(rows[0].peril)).toBe('All perils');

    const saved = upliftRulesFromRows(rows);
    const house = saved.find((rule) => rule.regionPerilKey === 'ALL');
    expect(house?.growthFactor).toBe(1.08);
    expect(house?.flatSeverityFactor).toBeCloseTo(1.08);
    expect(house?.region).toBeUndefined();
    expect(house?.peril).toBeUndefined();
    expect(saved.map((rule) => rule.regionPerilKey)).toContain('JP-TY-WS');
  });

  it('keeps Pareto provenance on the row and does not badge a manual curve', () => {
    const rows = upliftRowsFromSource(japanFiles, [
      {
        regionPerilKey: 'JP-TY-WS',
        flatSeverityFactor: 1,
        growthFactor: 1,
        itvLoad: 1,
        leLoad: 1,
        curvePoints: [
          { lossThreshold: 35, factor: 1.2 },
          { lossThreshold: 90, factor: 1.8 },
        ],
        additiveLoad: 0,
        calibrationSource: 'PARETO',
        calibrationMode: 'LAYER_EL',
        frequencyFactor: 0.42,
      },
      {
        regionPerilKey: 'JP-KANTO-EQ',
        flatSeverityFactor: 1.1,
        curvePoints: [{ lossThreshold: 20, factor: 1.18 }],
        additiveLoad: 0,
      },
    ]);
    const wind = rows.find((row) => row.regionPerilKey === 'JP-TY-WS');
    const quake = rows.find((row) => row.regionPerilKey === 'JP-KANTO-EQ');
    expect(paretoCurveSummary(wind!)).toContain('1.20–1.80×');
    expect(paretoCurveSummary(wind!)).toContain('frequency 0.42×');
    expect(paretoCurveSummary(quake!)).toBeNull();
    const saved = upliftRulesFromRows(rows);
    const savedWind = saved.find((rule) => rule.regionPerilKey === 'JP-TY-WS');
    expect(savedWind?.calibrationSource).toBe('PARETO');
    expect(savedWind?.calibrationMode).toBe('LAYER_EL');
    expect(savedWind?.frequencyFactor).toBeCloseTo(0.42);
    expect(savedWind?.curvePoints).toHaveLength(2);
    expect(saved.find((rule) => rule.regionPerilKey === 'JP-KANTO-EQ')?.calibrationSource).toBeUndefined();
  });
});
