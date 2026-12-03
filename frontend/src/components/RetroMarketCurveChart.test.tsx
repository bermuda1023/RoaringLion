// @vitest-environment jsdom
import { render } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { AXIS_CAP_PCT, DEFAULT_RETRO_CURVES, chartRelationship, pointLiesOnRelationship, relationshipRol } from '../utils/retroMarketCurve';
import { RetroMarketCurveChart } from './RetroMarketCurveChart';

const setOption = vi.hoisted(() => vi.fn());

vi.mock('echarts', () => ({
  init: () => ({
    setOption,
    resize: vi.fn(),
    dispose: vi.fn(),
    convertToPixel: () => [12, 18],
    convertFromPixel: () => [15, 22],
  }),
}));

function drawnOption() {
  return setOption.mock.calls[0][0] as {
    xAxis: { min: number; max: number };
    yAxis: { min: number; max: number };
    series: { data: number[][] }[];
  };
}

describe('Cat XL and Agg XL chart line', () => {
  it('draws each line from its natural ends and caps both axes at 40%', () => {
    for (const [title, points] of [
      ['Catastrophe XL', DEFAULT_RETRO_CURVES.occurrence],
      ['Aggregate XL', DEFAULT_RETRO_CURVES.aggregate],
    ] as const) {
      setOption.mockClear();
      const { unmount } = render(<RetroMarketCurveChart title={title} points={points} onChange={() => undefined} />);
      const view = chartRelationship(points);
      const option = drawnOption();
      const data = option.series[0].data;

      expect(option.xAxis).toMatchObject({ min: view.axis.lolMin, max: view.axis.lolMax });
      expect(option.yAxis).toMatchObject({ min: view.axis.rolMin, max: view.axis.rolMax });
      expect(option.xAxis.max).toBeLessThanOrEqual(AXIS_CAP_PCT);
      expect(option.yAxis.max).toBeLessThanOrEqual(AXIS_CAP_PCT);
      expect(data[0]).toEqual([view.domain.lolMin, view.line[0].rolPct]);
      expect(data[data.length - 1]).toEqual([view.domain.lolMax, view.line[view.line.length - 1].rolPct]);
      for (const point of points) {
        expect(pointLiesOnRelationship(points, point)).toBe(true);
        expect(data.some((row) => row[0] === point.lolPct && row[1] === point.rolPct)).toBe(true);
      }
      unmount();
    }
  });

  it('uses the data min and max when both are inside 40%', () => {
    const points = [
      { lolPct: 8, rolPct: 6 },
      { lolPct: 22, rolPct: 18 },
    ];
    setOption.mockClear();
    render(<RetroMarketCurveChart title="Catastrophe XL" points={points} onChange={() => undefined} />);
    const option = drawnOption();
    expect(option.xAxis).toMatchObject({ min: 8, max: 22 });
    expect(option.yAxis).toMatchObject({ min: 6, max: 18 });
    const midLol = 15;
    expect(pointLiesOnRelationship(points, { lolPct: midLol, rolPct: relationshipRol(points, midLol) })).toBe(true);
  });
});
