import { describe, expect, it } from 'vitest';
import {
  AXIS_CAP_PCT,
  DEFAULT_RETRO_CURVES,
  chartRelationship,
  clampPixelToPlot,
  handleAnchor,
  pointLiesOnRelationship,
  relationshipRol,
} from './retroMarketCurve';

function expectLineEndsAndPoints(points: { lolPct: number; rolPct: number }[]) {
  const { domain, axis, line } = chartRelationship(points);
  expect(domain).toEqual({
    lolMin: Math.min(...points.map((p) => p.lolPct)),
    lolMax: Math.max(...points.map((p) => p.lolPct)),
    rolMin: Math.min(...points.map((p) => p.rolPct)),
    rolMax: Math.max(...points.map((p) => p.rolPct)),
  });
  expect(line[0]).toEqual({ lolPct: domain.lolMin, rolPct: domain.rolMin });
  expect(line[line.length - 1]).toEqual({ lolPct: domain.lolMax, rolPct: domain.rolMax });
  expect(axis.lolMax).toBeLessThanOrEqual(AXIS_CAP_PCT);
  expect(axis.rolMax).toBeLessThanOrEqual(AXIS_CAP_PCT);
  expect(axis.lolMin).toBe(Math.min(domain.lolMin, AXIS_CAP_PCT));
  expect(axis.rolMin).toBe(Math.min(domain.rolMin, AXIS_CAP_PCT));
  expect(axis.lolMax).toBe(Math.min(domain.lolMax, AXIS_CAP_PCT));
  expect(axis.rolMax).toBe(Math.min(domain.rolMax, AXIS_CAP_PCT));
  for (const point of points) {
    expect(pointLiesOnRelationship(line, point)).toBe(true);
  }
  for (const t of [0, 0.25, 0.5, 0.75, 1]) {
    const lolPct = domain.lolMin + t * (domain.lolMax - domain.lolMin);
    expect(pointLiesOnRelationship(line, { lolPct, rolPct: relationshipRol(line, lolPct) })).toBe(true);
  }
}

describe('Cat XL and Agg XL relationship line', () => {
  it('keeps Cat XL line ends at the natural min and max and caps the axes at 40%', () => {
    expectLineEndsAndPoints(DEFAULT_RETRO_CURVES.occurrence);
    const { axis } = chartRelationship(DEFAULT_RETRO_CURVES.occurrence);
    expect(axis).toEqual({ lolMin: 5, lolMax: 40, rolMin: 10, rolMax: 40 });
  });

  it('keeps Agg XL line ends at the natural min and max and caps the axes at 40%', () => {
    expectLineEndsAndPoints(DEFAULT_RETRO_CURVES.aggregate);
    const { axis } = chartRelationship(DEFAULT_RETRO_CURVES.aggregate);
    expect(axis).toEqual({ lolMin: 5, lolMax: 40, rolMin: 6, rolMax: 40 });
  });

  it('zooms tighter than 40% when the curve already sits inside the cap', () => {
    const points = [
      { lolPct: 8, rolPct: 6 },
      { lolPct: 22, rolPct: 18 },
    ];
    const { domain, axis } = chartRelationship(points);
    expect(axis).toEqual(domain);
    expect(axis.lolMax).toBe(22);
    expect(axis.rolMax).toBe(18);
    expect(pointLiesOnRelationship(points, { lolPct: 15, rolPct: 99 })).toBe(false);
  });

  it('keeps a real axis when the whole curve sits above 40%', () => {
    const points = [
      { lolPct: 45, rolPct: 50 },
      { lolPct: 70, rolPct: 80 },
    ];
    const { domain, axis, line } = chartRelationship(points);
    expect(domain).toEqual({ lolMin: 45, lolMax: 70, rolMin: 50, rolMax: 80 });
    expect(line[0]).toEqual({ lolPct: 45, rolPct: 50 });
    expect(line[line.length - 1]).toEqual({ lolPct: 70, rolPct: 80 });
    expect(axis).toEqual({ lolMin: 0, lolMax: 40, rolMin: 0, rolMax: 40 });
    expect(axis.lolMax - axis.lolMin).toBeGreaterThan(0);
    expect(axis.rolMax - axis.rolMin).toBeGreaterThan(0);
    for (const point of points) expect(pointLiesOnRelationship(line, point)).toBe(true);
  });
});

describe('drag handles past the axis cap', () => {
  it('pins an off-plot handle to the visible plot', () => {
    const plot = { left: 40, right: 280, top: 20, bottom: 180 };
    expect(clampPixelToPlot([460, -40], plot, 8)).toEqual([272, 28]);
    expect(clampPixelToPlot([120, 90], plot, 8)).toEqual([120, 90]);
  });

  it('puts a handle where the line leaves the plot, not at the corner', () => {
    const cat = [
      { lolPct: 12, rolPct: 7 },
      { lolPct: 88, rolPct: 33 },
    ];
    const catView = chartRelationship(cat);
    expect(handleAnchor(catView.line, 0, catView.axis)).toEqual(cat[0]);
    const catExit = handleAnchor(catView.line, 1, catView.axis);
    expect(catExit.lolPct).toBeCloseTo(40);
    expect(catExit.rolPct).toBeCloseTo(7 + ((40 - 12) / (88 - 12)) * (33 - 7));
    expect(pointLiesOnRelationship(cat, catExit)).toBe(true);

    const agg = [
      { lolPct: 5, rolPct: 6 },
      { lolPct: 50, rolPct: 45 },
    ];
    const aggView = chartRelationship(agg);
    const aggExit = handleAnchor(aggView.line, 1, aggView.axis);
    expect(aggExit.lolPct).toBeCloseTo(40);
    expect(aggExit.rolPct).toBeCloseTo(6 + ((40 - 5) / (50 - 5)) * (45 - 6));
    expect(pointLiesOnRelationship(agg, aggExit)).toBe(true);
  });
});
