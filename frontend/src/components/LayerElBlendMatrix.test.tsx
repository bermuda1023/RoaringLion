// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LayerElBlendMatrix, WEIGHT_SAVE_MS } from './LayerElBlendMatrix';
import type { BlendLayerInput, CatElRow, SavedLayerPerilFit } from '../utils/experienceBlend';
import type { FittedPerilModel } from '../utils/paretoMath';

const layers: BlendLayerInput[] = [
  {
    layerId: 'L1',
    code: 'A',
    label: 'Layer A',
    attachment: 10,
    limit: 10,
    reinstatements: null,
    premium: 4,
  },
];

const catRows: CatElRow[] = [
  {
    layerId: 'L1',
    totalCatEl100M: 2,
    byPeril: { WS: 1.5, EQ: 0.5 },
    unadjustedTotal100M: 3,
    unadjustedByPeril: { WS: 2.2, EQ: 0.8 },
  },
];

afterEach(() => cleanup());

function renderMatrix(onPersist = vi.fn(), perils = ['WS', 'EQ', 'ALL']) {
  render(
    <LayerElBlendMatrix
      layers={layers}
      perils={perils}
      models={[]}
      catRows={catRows}
      savedFits={[]}
      saving={false}
      saveError={null}
      onPersist={onPersist}
    />,
  );
  return onPersist;
}

describe('layer EL blend matrix', () => {
  it('shows named perils and hides ALL', () => {
    renderMatrix();
    expect(screen.getByText('WS')).toBeTruthy();
    expect(screen.getByText('EQ')).toBeTruthy();
    expect(screen.queryByText('ALL')).toBeNull();
    expect(screen.queryByRole('columnheader', { name: /This row/ })).toBeNull();
  });

  it('starts at 100% adjusted and flags a column set to 50%', () => {
    const onPersist = renderMatrix();
    expect(screen.getByTestId('el-mix-total-L1-WS').textContent).toBe('100%');
    expect(screen.getByTestId('el-mix-total-L1-WS').className).not.toContain('is-off');

    fireEvent.click(screen.getByRole('button', { name: 'Set every layer and peril to 50% Burn' }));

    expect(screen.getByTestId('el-mix-total-L1-WS').textContent).toBe('50%');
    expect(screen.getByTestId('el-mix-total-L1-WS').className).toContain('is-off');
    expect(screen.getByTestId('el-mix-total-L1-EQ').className).toContain('is-off');
    const payload = onPersist.mock.calls.at(-1)?.[0];
    expect(payload).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ layerId: 'L1', peril: 'WS', histBurnWeight: 0.5, catModelWeight: 0, unadjustedWeight: 0, paretoWeight: 0 }),
        expect.objectContaining({ layerId: 'L1', peril: 'EQ', histBurnWeight: 0.5 }),
      ]),
    );
  });

  it('sets one row to 100% unadjusted and leaves the other peril on adjusted', () => {
    const onPersist = renderMatrix();
    fireEvent.click(screen.getByRole('button', { name: 'Layer A WS: 100% Unadjusted' }));
    expect(screen.getByTestId('el-mix-total-L1-WS').textContent).toBe('100%');
    expect((screen.getByLabelText('Layer A WS Unadjusted weight') as HTMLInputElement).value).toBe('100');
    expect((screen.getByLabelText('Layer A EQ Adjusted weight') as HTMLInputElement).value).toBe('100');
    const payload = onPersist.mock.calls.at(-1)?.[0];
    const ws = payload.find((row: { peril: string }) => row.peril === 'WS');
    const eq = payload.find((row: { peril: string }) => row.peril === 'EQ');
    expect(ws.unadjustedWeight).toBe(1);
    expect(ws.catModelWeight).toBe(0);
    expect(eq.catModelWeight).toBe(1);
    expect(eq.unadjustedWeight).toBe(0);
  });

  it('refreshes stored losses from the saved mix', () => {
    const onPersist = vi.fn();
    const saved: SavedLayerPerilFit[] = [
      {
        layerId: 'L1',
        peril: 'WS',
        unadjustedWeight: 0,
        catModelWeight: 0.6,
        histBurnWeight: 0.4,
        paretoWeight: 0,
        catModelEl100M: 1,
        unadjustedEl100M: 2.2,
        histBurnEl100M: null,
        paretoEl100M: null,
      },
    ];
    render(
      <LayerElBlendMatrix
        layers={layers}
        perils={['WS', 'EQ']}
        models={[]}
        catRows={catRows}
        savedFits={saved}
        saving={false}
        saveError={null}
        onPersist={onPersist}
        onRefreshLosses={onPersist}
      />,
    );
    expect((screen.getByLabelText('Layer A WS Adjusted weight') as HTMLInputElement).value).toBe('60');
    expect(onPersist).toHaveBeenCalledTimes(1);
    const payload = onPersist.mock.calls.at(-1)?.[0] as Array<{ peril: string; catModelWeight: number; histBurnWeight: number; catModelEl100M: number | null }>;
    const ws = payload.find((row) => row.peril === 'WS');
    expect(ws?.catModelWeight).toBeCloseTo(0.6);
    expect(ws?.histBurnWeight).toBeCloseTo(0.4);
    expect(ws?.catModelEl100M).toBe(1.5);
  });

  it('highlights a typed total above 100%', () => {
    renderMatrix();
    fireEvent.change(screen.getByLabelText('Layer A WS Burn weight'), { target: { value: '40' } });
    expect(screen.getByTestId('el-mix-total-L1-WS').textContent).toBe('140%');
    expect(screen.getByTestId('el-mix-total-L1-WS').className).toContain('is-off');
  });

  it('stacks each expected loss over its weight and keeps the percent inside that box', () => {
    renderMatrix();
    const row = screen.getByText('WS').closest('tr');
    expect(row).toBeTruthy();
    const cells = row!.querySelectorAll('td.el-mix-source-col');
    expect(cells).toHaveLength(4);
    for (const cell of cells) {
      const stack = cell.querySelector('.el-mix-source');
      const figure = stack?.querySelector('.el-mix-el');
      const weight = stack?.querySelector('.el-mix-weight');
      const input = weight?.querySelector('input');
      const pct = weight?.querySelector('.el-mix-pct');
      expect(stack).toBeTruthy();
      expect(figure).toBeTruthy();
      expect(input).toBeTruthy();
      expect(pct?.textContent).toBe('%');
      expect(figure!.compareDocumentPosition(weight!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(weight!.contains(pct!)).toBe(true);
    }
    expect(row!.querySelector('td.el-mix-total-col')).toBeTruthy();

    const headers = screen.getAllByRole('columnheader').filter((header) => header.classList.contains('el-mix-source-col'));
    expect(headers.map((header) => header.querySelector('.el-mix-coltitle')?.textContent)).toEqual([
      'Unadjusted',
      'Adjusted',
      'Burn',
      'Pareto',
    ]);
    for (const header of headers) {
      expect(header.querySelector('.el-mix-colhead')).toBeTruthy();
      expect(header.querySelectorAll('.el-mix-pills button')).toHaveLength(2);
    }
    expect(screen.getAllByRole('columnheader').some((header) => header.classList.contains('el-mix-total-col'))).toBe(true);
  });

  it('highlights weights above zero and leaves a zero weight quiet', () => {
    const model: FittedPerilModel = {
      peril: 'WS',
      modelFamily: 'PARETO',
      thresholdM: 1,
      tailCapM: null,
      annualFrequencyLambda: 0.4,
      alpha: 1.2,
      xi: null,
      sigma: null,
      mu: null,
      numYears: 10,
      trendedEvents: [{ year: 2020, lossM: 30 }],
      catWeightPct: 100,
      burnWeightPct: 0,
      paretoWeightPct: 0,
    };
    render(
      <LayerElBlendMatrix
        layers={layers}
        perils={['WS']}
        models={[model]}
        catRows={catRows}
        savedFits={[]}
        saving={false}
        saveError={null}
        onPersist={vi.fn()}
      />,
    );
    const weightOf = (name: string) => screen.getByLabelText(name).closest('.el-mix-weight');
    expect(weightOf('Layer A WS Adjusted weight')?.className).toContain('is-active');
    expect(weightOf('Layer A WS Burn weight')?.className).not.toContain('is-active');
    expect(weightOf('Layer A WS Unadjusted weight')?.className).not.toContain('is-active');

    fireEvent.change(screen.getByLabelText('Layer A WS Adjusted weight'), { target: { value: '50' } });
    fireEvent.change(screen.getByLabelText('Layer A WS Burn weight'), { target: { value: '50' } });

    expect(weightOf('Layer A WS Adjusted weight')?.className).toContain('is-active');
    expect(weightOf('Layer A WS Burn weight')?.className).toContain('is-active');
    expect(weightOf('Layer A WS Pareto weight')?.className).not.toContain('is-active');
    expect(screen.getByTestId('el-mix-total-L1-WS').textContent).toBe('100%');
    expect(screen.getByTestId('el-mix-total-L1-WS').className).not.toContain('is-off');
  });

  it('debounces typed weights and lets a preset replace a pending edit', () => {
    vi.useFakeTimers();
    try {
      const onPersist = renderMatrix();
      fireEvent.change(screen.getByLabelText('Layer A WS Burn weight'), { target: { value: '40' } });
      expect(screen.getByTestId('el-mix-total-L1-WS').textContent).toBe('140%');
      expect(onPersist).not.toHaveBeenCalled();

      vi.advanceTimersByTime(WEIGHT_SAVE_MS - 50);
      fireEvent.change(screen.getByLabelText('Layer A WS Burn weight'), { target: { value: '25' } });
      vi.advanceTimersByTime(WEIGHT_SAVE_MS - 50);
      expect(onPersist).not.toHaveBeenCalled();

      vi.advanceTimersByTime(50);
      expect(onPersist).toHaveBeenCalledTimes(1);
      const typed = onPersist.mock.calls[0][0].find((row: { peril: string }) => row.peril === 'WS');
      expect(typed.histBurnWeight).toBeCloseTo(0.25);

      fireEvent.change(screen.getByLabelText('Layer A WS Burn weight'), { target: { value: '10' } });
      fireEvent.click(screen.getByRole('button', { name: 'Set every layer and peril to 50% Burn' }));
      expect(onPersist).toHaveBeenCalledTimes(2);
      const preset = onPersist.mock.calls[1][0].find((row: { peril: string }) => row.peril === 'WS');
      expect(preset.histBurnWeight).toBeCloseTo(0.5);
      vi.advanceTimersByTime(WEIGHT_SAVE_MS);
      expect(onPersist).toHaveBeenCalledTimes(2);

      fireEvent.click(screen.getByRole('button', { name: 'Set every layer and peril to 50% Burn' }));
      expect(onPersist).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });
});
