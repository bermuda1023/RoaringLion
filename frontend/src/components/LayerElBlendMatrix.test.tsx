// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LayerElBlendMatrix } from './LayerElBlendMatrix';
import type { BlendLayerInput, CatElRow } from '../utils/experienceBlend';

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

function renderMatrix(onPersist = vi.fn()) {
  render(
    <LayerElBlendMatrix
      layers={layers}
      perils={['WS', 'EQ']}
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

  it('highlights a typed total above 100%', () => {
    renderMatrix();
    fireEvent.change(screen.getByLabelText('Layer A WS Burn weight'), { target: { value: '40' } });
    expect(screen.getByTestId('el-mix-total-L1-WS').textContent).toBe('140%');
    expect(screen.getByTestId('el-mix-total-L1-WS').className).toContain('is-off');
  });
});
