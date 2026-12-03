// @vitest-environment jsdom
import { render } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AXIS_CAP_PCT, DEFAULT_RETRO_CURVES, chartRelationship, handleAnchor, pointLiesOnRelationship, relationshipRol } from '../utils/retroMarketCurve';
import { RetroMarketCurveChart } from './RetroMarketCurveChart';

const echartsMock = vi.hoisted(() => ({
  setOption: vi.fn(),
  convertToPixel: vi.fn((_finder: unknown, _value?: number[]) => [12, 18] as number[]),
  convertFromPixel: vi.fn((_finder: unknown, _value?: number[]) => [15, 22] as number[]),
}));

vi.mock('echarts', () => ({
  init: () => ({
    setOption: echartsMock.setOption,
    resize: vi.fn(),
    dispose: vi.fn(),
    convertToPixel: (finder: unknown, value?: number[]) => echartsMock.convertToPixel(finder, value),
    convertFromPixel: (finder: unknown, value?: number[]) => echartsMock.convertFromPixel(finder, value),
  }),
}));

const setOption = echartsMock.setOption;

function drawnOption() {
  return setOption.mock.calls[0][0] as {
    xAxis: { min: number; max: number };
    yAxis: { min: number; max: number };
    series: { data: number[][] }[];
  };
}

describe('Cat XL and Agg XL chart line', () => {
  beforeEach(() => {
    echartsMock.convertToPixel.mockReset();
    echartsMock.convertToPixel.mockImplementation(() => [12, 18]);
    echartsMock.setOption.mockClear();
  });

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

  it('places the far handle where the line leaves the plot', () => {
    const points = [
      { lolPct: 12, rolPct: 7 },
      { lolPct: 88, rolPct: 33 },
    ];
    const toPixel = (lol: number, rol: number): [number, number] => [
      40 + ((lol - 12) / (40 - 12)) * 240,
      180 - ((rol - 7) / (33 - 7)) * 160,
    ];
    echartsMock.convertToPixel.mockImplementation((_finder: unknown, value?: number[]) => {
      const [lol = 0, rol = 0] = value ?? [];
      return toPixel(lol, rol);
    });
    setOption.mockClear();
    render(<RetroMarketCurveChart title="Catastrophe XL" points={points} onChange={() => undefined} />);
    const view = chartRelationship(points);
    const graphic = (setOption.mock.calls[1][0] as { graphic: { position: number[] }[] }).graphic;
    const exit = handleAnchor(view.line, 1, view.axis);
    expect(graphic[0].position).toEqual(toPixel(12, 7));
    expect(graphic[1].position[0]).toBeCloseTo(toPixel(exit.lolPct, exit.rolPct)[0]);
    expect(graphic[1].position[1]).toBeCloseTo(toPixel(exit.lolPct, exit.rolPct)[1]);
    expect(exit.rolPct).toBeLessThan(20);
    const data = drawnOption().series[0].data;
    expect(data[data.length - 1]).toEqual([88, 33]);
  });
});
