// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LayerElBlendMatrix, type BlendModelViewColumn } from './LayerElBlendMatrix';
import type { BlendFitPayload, BlendLayerInput, CatElRow } from '../utils/experienceBlend';

afterEach(() => {
  cleanup();
});

const LAYERS: BlendLayerInput[] = [
  {
    layerId: 'l1',
    code: 'L1',
    label: '1st Cat XL',
    attachment: 95,
    limit: 35,
    reinstatements: 1,
    premium: 7.8,
    placedShare: 0.5,
  },
  {
    layerId: 'l2',
    code: 'L2',
    label: '2nd Cat XL',
    attachment: 130,
    limit: 50,
    reinstatements: 1,
    premium: 4.5,
    placedShare: 1.0,
  },
];

const CAT_ROWS: CatElRow[] = [
  {
    layerId: 'l1',
    totalCatEl100M: 1.44,
    unadjustedTotal100M: 1.24,
    byPeril: { WS: 1.44 },
    unadjustedByPeril: { WS: 1.24 },
    modelledPerils: ['WS'],
    byRegionPeril: { 'US-FL-WS': 1.0, 'US-TX-WS': 0.44 },
    unadjustedByRegionPeril: { 'US-FL-WS': 0.86, 'US-TX-WS': 0.38 },
    modelledRegionPerils: ['US-FL-WS', 'US-TX-WS'],
  },
  {
    layerId: 'l2',
    totalCatEl100M: 0.8,
    unadjustedTotal100M: 0.7,
    byPeril: { WS: 0.8 },
    unadjustedByPeril: { WS: 0.7 },
    modelledPerils: ['WS'],
    byRegionPeril: { 'US-FL-WS': 0.55, 'US-TX-WS': 0.25 },
    unadjustedByRegionPeril: { 'US-FL-WS': 0.48, 'US-TX-WS': 0.22 },
    modelledRegionPerils: ['US-FL-WS', 'US-TX-WS'],
  },
];

const MODEL_VIEWS: BlendModelViewColumn[] = [
  { id: 'RMS', label: 'RMS', active: true },
  {
    id: 'AIR',
    label: 'AIR',
    active: true,
    elByLayerPeril: {
      'l1::WS': { unadj: 1.88, adj: 2.16 },
      'l1::US-FL-WS': { unadj: 1.38, adj: 1.6 },
      'l1::US-TX-WS': { unadj: 0.5, adj: 0.56 },
      'l2::WS': { unadj: 1.0, adj: 1.15 },
      'l2::US-FL-WS': { unadj: 0.7, adj: 0.8 },
      'l2::US-TX-WS': { unadj: 0.3, adj: 0.35 },
    },
  },
];

describe('Experience Mix — Expandable Region-Perils, % Limit (LOL) toggle, and Peril/Region-Peril views', () => {
  it('toggles between $M and % Limit (Loss on Line) without mutating weights', () => {
    const onPersist = vi.fn();
    render(
      <LayerElBlendMatrix
        layers={LAYERS}
        perils={['WS']}
        models={[]}
        catRows={CAT_ROWS}
        savedFits={[]}
        saving={false}
        saveError={null}
        onPersist={onPersist}
        modelViews={MODEL_VIEWS}
      />,
    );

    // Default $M basis shows $2.16m for AIR Adjusted on L1
    expect(screen.getByRole('button', { name: '1st Cat XL WS: 100% AIR Adjusted' }).textContent).toBe('$2.16m');

    // Switch to % Limit (LOL): $2.16m / $35.0m = 6.17%
    fireEvent.click(screen.getByRole('button', { name: '% Limit' }));
    expect(screen.getByRole('button', { name: '1st Cat XL WS: 100% AIR Adjusted' }).textContent).toBe('6.17%');
    expect(onPersist).not.toHaveBeenCalled();
  });

  it('expands Peril -> Region-Peril rows, persists independent Region-Peril weights, and supports By region-peril view', () => {
    const emitted: BlendFitPayload[][] = [];
    render(
      <LayerElBlendMatrix
        layers={LAYERS}
        perils={['WS']}
        models={[]}
        catRows={CAT_ROWS}
        savedFits={[]}
        saving={false}
        saveError={null}
        onPersist={(fits) => emitted.push(fits)}
        modelViews={MODEL_VIEWS}
      />,
    );

    // Expand WS on L1
    fireEvent.click(screen.getByRole('button', { name: 'Expand region-perils for 1st Cat XL WS' }));
    const flRow = screen.getByTestId('el-mix-rp-row-l1-US-FL-WS');
    expect(flRow).toBeTruthy();
    expect(screen.getByTestId('el-mix-rp-row-l1-US-TX-WS')).toBeTruthy();

    // Set US-FL-WS on L1 to 100% AIR Adjusted ($1.60m), leaving US-TX-WS at 100% RMS Adjusted ($0.44m)
    fireEvent.click(within(flRow).getByRole('button', { name: '1st Cat XL US-FL-WS: 100% AIR Adjusted' }));

    expect(emitted.length).toBeGreaterThan(0);
    const last = emitted[emitted.length - 1]!;
    const flFit = last.find((f) => f.layerId === 'l1' && f.peril === 'US-FL-WS');
    const txFit = last.find((f) => f.layerId === 'l1' && f.peril === 'US-TX-WS');
    expect(flFit?.extraModels?.[0]?.catModelWeight).toBe(1);
    expect(txFit?.catModelWeight).toBe(1);

    // Parent WS total badge shows RP override and live sum = $1.60m + $0.44m = $2.04m
    expect(screen.getByTestId('el-mix-total-l1-WS').textContent).toBe('RP');
    expect(screen.getByText('$2.04m')).toBeTruthy();

    // Switch to "By region-peril" view and apply 100% AIR A across all layers for US-TX-WS
    fireEvent.click(screen.getByRole('button', { name: 'By region-peril' }));
    const txGroup = screen.getByRole('group', { name: 'Apply US-TX-WS across all layers' });
    fireEvent.click(within(txGroup).getByRole('button', { name: '100% AIR A' }));
    const afterGroup = emitted[emitted.length - 1]!;
    const l2Tx = afterGroup.find((f) => f.layerId === 'l2' && f.peril === 'US-TX-WS');
    expect(l2Tx?.extraModels?.[0]?.catModelWeight).toBe(1);
  });
});
