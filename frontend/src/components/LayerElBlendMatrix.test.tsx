// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LayerElBlendMatrix } from './LayerElBlendMatrix';
import type { BlendLayerInput, CatElRow, SavedLayerPerilFit } from '../utils/experienceBlend';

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
});
