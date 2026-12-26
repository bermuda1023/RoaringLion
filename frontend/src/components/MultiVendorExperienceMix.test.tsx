// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LayerElBlendMatrix, type BlendModelViewColumn } from './LayerElBlendMatrix';
import { ProgrammeRateChange, type RateChangeComparison } from './ProgrammeRateChange';
import type { BlendLayerInput, CatElRow, SavedLayerPerilFit } from '../utils/experienceBlend';
import type { FittedPerilModel } from '../utils/paretoMath';

afterEach(() => {
  cleanup();
});

const LAYER_1: BlendLayerInput = {
  layerId: 'lyr-1',
  code: 'L1',
  label: '1st Cat XL',
  attachment: 50,
  limit: 50,
  reinstatements: 1,
  premium: 10,
  placedShare: 1.0,
};

const PARETO_EQ_MODEL: FittedPerilModel = {
  peril: 'EQ',
  modelFamily: 'GPD',
  thresholdM: 10,
  tailCapM: null,
  annualFrequencyLambda: 0.4,
  alpha: null,
  xi: 0.15,
  sigma: 25,
  mu: null,
  numYears: 20,
  trendedEvents: [
    { year: 2010, lossM: 65 },
    { year: 2015, lossM: 80 },
    { year: 2021, lossM: 110 },
  ],
  catWeightPct: 0,
  burnWeightPct: 0,
  paretoWeightPct: 100,
};

describe('Multi-vendor LayerElBlendMatrix & YoY Rate Change invariants', () => {
  it('Default 100% Adjusted keeps secondary-only perils on 100% secondary vendor instead of resetting to unmodelled primary', () => {
    const onPersist = vi.fn();
    // Primary = RMS (only WS modelled; EQ is unmodelled -> null)
    const catRows: CatElRow[] = [
      {
        layerId: 'lyr-1',
        totalCatEl100M: 2.4,
        byPeril: { WS: 2.4 },
        unadjustedTotal100M: 2.0,
        unadjustedByPeril: { WS: 2.0 },
        modelledPerils: ['WS'],
      },
    ];
    const modelViews: BlendModelViewColumn[] = [
      { id: 'RMS', label: 'RMS', active: true },
      {
        id: 'AIR',
        label: 'AIR',
        active: true,
        elByLayerPeril: {
          'lyr-1::WS': { unadj: 1.9, adj: 2.2 },
          'lyr-1::EQ': { unadj: 1.1, adj: 1.35 },
        },
      },
    ];
    // Start with a custom mix so clicking Default 100% Adjusted changes & persists
    const savedFits: SavedLayerPerilFit[] = [
      {
        layerId: 'lyr-1',
        peril: 'WS',
        primaryVendor: 'RMS',
        unadjustedWeight: 1.0,
        catModelWeight: 0.0,
        histBurnWeight: 0.0,
        paretoWeight: 0.0,
      },
    ];

    render(
      <LayerElBlendMatrix
        layers={[LAYER_1]}
        perils={['WS', 'EQ']}
        models={[]}
        catRows={catRows}
        savedFits={savedFits}
        saving={false}
        saveError={null}
        onPersist={onPersist}
        modelViews={modelViews}
      />,
    );

    // Partial savedFits: WS was saved at 100% RMS Unadj, while unsaved EQ auto-resolved to 100% AIR Adjusted
    const eqRmsAdj = screen.getByLabelText('1st Cat XL EQ Adjusted weight') as HTMLInputElement;
    expect(eqRmsAdj.value).toBe('0');

    // Click Default 100% Adjusted -> WS goes to 100% RMS Adjusted, EQ stays on 100% AIR Adjusted (not 100% RMS '—')
    fireEvent.click(screen.getByRole('button', { name: 'Default 100% Adjusted' }));
    expect(onPersist).toHaveBeenCalledTimes(1);
    const persisted = onPersist.mock.calls[0][0];
    const wsPayload = persisted.find((p: { peril: string }) => p.peril === 'WS');
    const eqPayload = persisted.find((p: { peril: string }) => p.peril === 'EQ');

    expect(wsPayload.catModelWeight).toBe(1);
    expect(eqPayload.catModelWeight).toBe(0);
    expect(eqPayload.extraModels).toEqual([
      expect.objectContaining({
        vendor: 'AIR',
        catModelWeight: 1,
        unadjustedWeight: 0,
      }),
    ]);
  });

  it('treats a secondary-only peril weighted 100% Pareto as active and computes Mix EL', () => {
    const catRows: CatElRow[] = [
      {
        layerId: 'lyr-1',
        totalCatEl100M: 2.4,
        byPeril: { WS: 2.4 },
        unadjustedTotal100M: 2.0,
        unadjustedByPeril: { WS: 2.0 },
        modelledPerils: ['WS'],
      },
    ];
    const modelViews: BlendModelViewColumn[] = [
      { id: 'RMS', label: 'RMS', active: true },
      {
        id: 'AIR',
        label: 'AIR',
        active: true,
        elByLayerPeril: {
          'lyr-1::EQ': { unadj: 1.1, adj: 1.35 },
        },
      },
    ];
    const savedFits: SavedLayerPerilFit[] = [
      {
        layerId: 'lyr-1',
        peril: 'EQ',
        primaryVendor: 'RMS',
        unadjustedWeight: 0,
        catModelWeight: 0,
        histBurnWeight: 0,
        paretoWeight: 1,
        extraModels: [
          {
            vendor: 'AIR',
            unadjustedWeight: 0,
            catModelWeight: 0,
            unadjustedEl100M: 1.1,
            catModelEl100M: 1.35,
          },
        ],
      },
    ];

    const { container } = render(
      <LayerElBlendMatrix
        layers={[LAYER_1]}
        perils={['EQ']}
        models={[PARETO_EQ_MODEL]}
        catRows={catRows}
        savedFits={savedFits}
        saving={false}
        saveError={null}
        onPersist={() => {}}
        modelViews={modelViews}
      />,
    );

    // Row must NOT be marked el-mix-off because AIR provides the external cat baseline and Pareto provides the weighted EL
    expect(container.querySelector('tr.el-mix-off')).toBeNull();
  });

  it('discloses cross-vendor YoY mismatch when current and prior years lack a common model vendor', () => {
    const comparison: RateChangeComparison = {
      priorProgrammeId: 'prog-2026',
      priorProgrammeName: 'Prior Tower',
      priorTreatyYear: 2026,
      currency: 'USD',
      basis: 'power-curve',
      headlineLabel: 'Power curve',
      modelVendorBasis: 'AIR',
      resolvedModelVendor: 'AIR vs RMS',
      views: {
        ADJUSTED: {
          view: 'ADJUSTED',
          priorLayers: [],
          currentLayers: [],
          priorCurve: [],
          powerCurve: [],
          curveNote: 'Log slope fit.',
          headlinePct: 4.2,
          methods: [
            {
              methodId: 'power-curve',
              label: 'Power curve',
              primary: true,
              usesExpectedLoss: true,
              independentOfUplift: false,
              programmeRateChangePct: 4.2,
              note: 'Log slope fit.',
              layers: [],
            },
          ],
        },
      },
    };

    render(
      <ProgrammeRateChange
        comparison={comparison}
        programmeId="prog-2027"
      />,
    );

    const alert = screen.getByTestId('rate-change-vendor-mismatch');
    expect(alert.textContent).toContain('AIR vs RMS');
  });
});
