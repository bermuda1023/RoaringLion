// @vitest-environment jsdom
/**
 * Runs the optimiser charts on the real ECharts build and opens the tooltip,
 * so the check covers what ECharts writes into the page, not only the string
 * our formatter returns.
 */
import { cleanup, render } from '@testing-library/react';
import type * as EChartsModule from 'echarts';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LayerContributionBarChart, ReturnPeriodStackChart } from './OptimizerCharts';

type ShowTip = { type: 'showTip'; seriesIndex: number; dataIndex: number };
const live = vi.hoisted(() => ({ charts: [] as { dispatchAction: (action: ShowTip) => void }[] }));

vi.mock('echarts', async (importOriginal) => {
  const real = await importOriginal<typeof EChartsModule>();
  // jsdom has no canvas and no layout: estimate text width and draw with SVG at a fixed size.
  real.setPlatformAPI({ measureText: (text?: string) => ({ width: (text ?? '').length * 6 }) });
  return {
    ...real,
    init: (el: HTMLElement) => {
      const chart = real.init(el, undefined, { renderer: 'svg', width: 480, height: 280 });
      live.charts.push(chart);
      return chart;
    },
  };
});

const HOSTILE = '<img src=x onerror=alert(1)>';

function showTip(dataIndex = 0) {
  const chart = live.charts[live.charts.length - 1];
  chart.dispatchAction({ type: 'showTip', seriesIndex: 0, dataIndex });
}

afterEach(() => {
  cleanup();
  live.charts.length = 0;
});

describe('optimiser chart tooltips on real ECharts', () => {
  it('shows a hostile layer name as text in the layer contribution tooltip', () => {
    const { container } = render(
      <LayerContributionBarChart labels={[HOSTILE, 'Cat XL 1st']} values={[4.25, 1.5]} unit="$M" color="#c4782a" />,
    );
    showTip(0);
    expect(container.textContent).toContain(HOSTILE);
    expect(container.textContent).toContain('$4.25m');
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('[onerror]')).toBeNull();
  });

  it('still shows an ordinary layer name in bold with its value', () => {
    const { container } = render(
      <LayerContributionBarChart labels={[HOSTILE, 'Cat XL 1st']} values={[4.25, 1.5]} unit="$M" color="#c4782a" />,
    );
    showTip(1);
    const bold = Array.from(container.querySelectorAll('b')).map((node) => node.textContent);
    expect(bold).toContain('Cat XL 1st');
    expect(container.textContent).toContain('$1.50m');
  });

  it('shows a hostile layer name as text in the default return period tooltip', () => {
    const rows = [
      { returnPeriod: 100, totalLossM: 30, byLayer: { [HOSTILE]: 20, 'Cat XL 1st': 10 } },
      { returnPeriod: 250, totalLossM: 45, byLayer: { [HOSTILE]: 30, 'Cat XL 1st': 15 } },
    ];
    const { container } = render(<ReturnPeriodStackChart rows={rows} />);
    showTip(1);
    expect(container.textContent).toContain(HOSTILE);
    expect(container.textContent).toContain('Cat XL 1st');
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('[onerror]')).toBeNull();
  });
});
