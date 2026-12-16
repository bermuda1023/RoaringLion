// @vitest-environment jsdom
import { render } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { CATASTROPHE_XL_AXIS, CATASTROPHE_XL_X_INTERVAL, CATASTROPHE_XL_Y_INTERVAL, DEFAULT_RETRO_CURVES, chartRelationship, handleAnchor, pointLiesOnRelationship, relationshipRol } from '../utils/retroMarketCurve';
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
    xAxis: { min: number; max: number; interval?: number };
    yAxis: { min: number; max: number; interval?: number };
    series: { type?: string; symbol?: string; data: unknown[] }[];
  };
}

describe('Cat XL and Agg XL chart line', () => {
  beforeEach(() => {
    echartsMock.convertToPixel.mockReset();
    echartsMock.convertToPixel.mockImplementation(() => [12, 18]);
    echartsMock.setOption.mockClear();
  });

  it('locks Catastrophe XL axes to integer ticks and still draws the knots', () => {
    const points = DEFAULT_RETRO_CURVES.occurrence;
    render(<RetroMarketCurveChart title="Catastrophe XL" points={points} onChange={() => undefined} />);
    const view = chartRelationship(points);
    const option = drawnOption();
    const data = option.series[0].data as number[][];

    expect(option.xAxis).toMatchObject({
      min: CATASTROPHE_XL_AXIS.lolMin,
      max: CATASTROPHE_XL_AXIS.lolMax,
      interval: CATASTROPHE_XL_X_INTERVAL,
    });
    expect(option.yAxis).toMatchObject({
      min: CATASTROPHE_XL_AXIS.rolMin,
      max: CATASTROPHE_XL_AXIS.rolMax,
      interval: CATASTROPHE_XL_Y_INTERVAL,
    });
    expect(data[0]).toEqual([view.domain.lolMin, view.line[0].rolPct]);
    expect(data[data.length - 1]).toEqual([view.domain.lolMax, view.line[view.line.length - 1].rolPct]);
    for (const point of points) {
      expect(pointLiesOnRelationship(points, point)).toBe(true);
      expect(data.some((row) => row[0] === point.lolPct && row[1] === point.rolPct)).toBe(true);
    }
  });

  it('keeps the locked axes when the knots sit in a smaller range', () => {
    const points = [
      { lolPct: 8, rolPct: 12 },
      { lolPct: 16, rolPct: 28 },
    ];
    render(<RetroMarketCurveChart title="Catastrophe XL" points={points} onChange={() => undefined} />);
    const option = drawnOption();
    expect(option.xAxis).toMatchObject({ min: 2, max: 20, interval: 3 });
    expect(option.yAxis).toMatchObject({ min: 5, max: 40, interval: 5 });
    const midLol = 12;
    expect(pointLiesOnRelationship(points, { lolPct: midLol, rolPct: relationshipRol(points, midLol) })).toBe(true);
  });

  it('places the far handle where the line leaves the locked plot', () => {
    const points = [
      { lolPct: 12, rolPct: 7 },
      { lolPct: 88, rolPct: 33 },
    ];
    const toPixel = (lol: number, rol: number): [number, number] => [
      40 + ((lol - CATASTROPHE_XL_AXIS.lolMin) / (CATASTROPHE_XL_AXIS.lolMax - CATASTROPHE_XL_AXIS.lolMin)) * 240,
      180 - ((rol - CATASTROPHE_XL_AXIS.rolMin) / (CATASTROPHE_XL_AXIS.rolMax - CATASTROPHE_XL_AXIS.rolMin)) * 160,
    ];
    echartsMock.convertToPixel.mockImplementation((_finder: unknown, value?: number[]) => {
      const [lol = 0, rol = 0] = value ?? [];
      return toPixel(lol, rol);
    });
    setOption.mockClear();
    render(<RetroMarketCurveChart title="Catastrophe XL" points={points} onChange={() => undefined} />);
    const view = chartRelationship(points);
    const graphic = (setOption.mock.calls[1][0] as { graphic: { position: number[] }[] }).graphic;
    const exit = handleAnchor(view.line, 1, CATASTROPHE_XL_AXIS);
    expect(graphic[0].position).toEqual(toPixel(12, 7));
    expect(graphic[1].position[0]).toBeCloseTo(toPixel(exit.lolPct, exit.rolPct)[0]);
    expect(graphic[1].position[1]).toBeCloseTo(toPixel(exit.lolPct, exit.rolPct)[1]);
    expect(exit.lolPct).toBeCloseTo(20);
    expect(exit.rolPct).toBeGreaterThan(5);
    expect(exit.rolPct).toBeLessThan(40);
    const data = drawnOption().series[0].data as number[][];
    expect(data[data.length - 1]).toEqual([88, 33]);
  });

  it('plots inwards retro layers as diamonds, separate from the curve knots', () => {
    const points = [
      { lolPct: 6, rolPct: 12 },
      { lolPct: 14, rolPct: 24 },
    ];
    const deal = {
      programmeId: 'prog-retro',
      programmeName: 'Harbour Retro',
      layerId: 'lyr-1',
      layerName: '1st Cat XL',
      status: 'QUOTED',
      unadjustedLolPct: 8.2,
      quotedRolPct: 15.4,
    };
    render(<RetroMarketCurveChart title="Catastrophe XL" points={points} scatter={[deal]} onChange={() => undefined} />);
    const option = drawnOption();
    const scatter = option.series[1] as {
      type: string;
      symbol: string;
      data: { value: number[] }[];
      tooltip: { formatter: (raw: unknown) => string };
    };
    expect(option.series[0].type).toBe('line');
    expect(scatter.type).toBe('scatter');
    expect(scatter.symbol).toBe('diamond');
    expect(scatter.data[0].value).toEqual([8.2, 15.4]);
    const tip = scatter.tooltip.formatter({ data: deal });
    expect(tip).toContain('Harbour Retro');
    expect(tip).toContain('1st Cat XL');
    expect(tip).toContain('QUOTED');
    expect(tip).toContain('Unadjusted LOL 8.2%');
    expect(tip).toContain('Quoted/Bound ROL 15.4%');
    const graphic = (setOption.mock.calls[1][0] as { graphic: { type: string }[] }).graphic;
    expect(graphic.every((mark) => mark.type === 'circle')).toBe(true);
  });
});
