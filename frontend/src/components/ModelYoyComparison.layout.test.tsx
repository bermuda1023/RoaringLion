// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ModelYoyComparison } from './ModelYoyComparison';
import { api } from '../api/client';
import { DEFAULT_MODEL_YOY_RETURN_PERIODS, type ModelYoyEpRequest, type ModelYoyEpResponse } from '../types/modelYoyEp';

function makePoints(rps: number[], scale: number) {
  return rps.map((rp) => ({
    returnPeriod: rp,
    probability: 1 / rp,
    oep: Number((scale * Math.log10(rp + 1) * 10).toFixed(2)),
    oepTvar: Number((scale * Math.log10(rp + 1) * 12).toFixed(2)),
    aep: Number((scale * Math.log10(rp + 1) * 11).toFixed(2)),
    aepTvar: Number((scale * Math.log10(rp + 1) * 13).toFixed(2)),
  }));
}

function makeMultiPerilResponse(req?: ModelYoyEpRequest, withPrior = false): ModelYoyEpResponse {
  const rps = req?.returnPeriods ?? [...DEFAULT_MODEL_YOY_RETURN_PERIODS];
  const makePerils = (mult: number) => [
    { key: 'WS', label: 'WS · Windstorm', aal: Number((38.54 * mult).toFixed(2)), sd: 40, maxOcc: 730, maxYear: 730, epPoints: makePoints(rps, 4.0 * mult) },
    { key: 'EQ', label: 'EQ · Earthquake', aal: Number((12.62 * mult).toFixed(2)), sd: 20, maxOcc: 220, maxYear: 220, epPoints: makePoints(rps, 1.5 * mult) },
    { key: 'CS', label: 'CS · Convective Storm', aal: Number((4.69 * mult).toFixed(2)), sd: 8, maxOcc: 60, maxYear: 60, epPoints: makePoints(rps, 0.6 * mult) },
  ];

  return {
    programmeId: 'prog-multi',
    programmeName: 'Multi-Peril Tower 2027',
    treatyYear: 2027,
    currency: 'USD',
    priorProgrammeId: withPrior ? 'prog-multi-26' : null,
    priorProgrammeName: withPrior ? 'Multi-Peril Tower 2026' : null,
    priorTreatyYear: withPrior ? 2026 : null,
    view: req?.view ?? 'UNADJUSTED',
    returnPeriods: rps,
    selectedNodeId: 'src-1',
    selectedNodeLabel: 'Loss Source',
    selectedNodeType: 'LOSS_SOURCE',
    matchedPriorNodeId: withPrior ? 'src-1' : null,
    matchedPriorNodeLabel: withPrior ? 'Loss Source' : null,
    nodes: [{ nodeId: 'src-1', label: 'Loss Source', nodeType: 'LOSS_SOURCE', kind: 'SOURCE' }],
    priorNodes: withPrior ? [{ nodeId: 'src-1', label: 'Loss Source', nodeType: 'LOSS_SOURCE', kind: 'SOURCE' }] : [],
    vendors: [
      {
        vendor: 'RMS',
        current: {
          vendor: 'RMS',
          simSetId: 'sim-rms-27',
          numTrials: 100000,
          nodeId: 'src-1',
          nodeLabel: 'Loss Source',
          total: { key: 'TOTAL', label: 'All Perils', aal: 55.85, sd: 50, maxOcc: 750, maxYear: 800, epPoints: makePoints(rps, 5.0) },
          byPeril: makePerils(1.0),
          byRegionPeril: [],
        },
        prior: withPrior
          ? {
              vendor: 'RMS',
              simSetId: 'sim-rms-26',
              numTrials: 100000,
              nodeId: 'src-1',
              nodeLabel: 'Loss Source',
              total: { key: 'TOTAL', label: 'All Perils', aal: 50.0, sd: 46, maxOcc: 700, maxYear: 740, epPoints: makePoints(rps, 4.5) },
              byPeril: makePerils(0.9),
              byRegionPeril: [],
            }
          : null,
      },
    ],
    allPerils: ['WS', 'EQ', 'CS'],
    allRegionPerils: [],
    perilLabels: { WS: 'WS · Windstorm', EQ: 'EQ · Earthquake', CS: 'CS · Convective Storm' },
  };
}

function renderWithQc(ui: JSX.Element) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe('ModelYoyComparison compact & horizontal layouts', () => {
  afterEach(() => cleanup());
  beforeEach(() => vi.restoreAllMocks());

  it('places all perils side-by-side horizontally in By Peril with clean labels and allows focusing one peril', async () => {
    vi.spyOn(api, 'getModelYoyEp').mockImplementation(async (_id, req) => makeMultiPerilResponse(req, false));
    renderWithQc(<ModelYoyComparison programmeId="prog-multi" />);

    await waitFor(() => expect(screen.getByTestId('yoy-ep-table-TOTAL')).toBeTruthy());

    fireEvent.click(screen.getByRole('button', { name: 'By Peril' }));
    const matrix = screen.getByTestId('yoy-ep-matrix-PERIL');
    expect(within(matrix).getByText('WS')).toBeTruthy();
    expect(within(matrix).getByText('Windstorm')).toBeTruthy();
    expect(within(matrix).getByText('EQ')).toBeTruthy();
    expect(within(matrix).getByText('Earthquake')).toBeTruthy();
    expect(within(matrix).getByText('CS')).toBeTruthy();
    // Redundant "WS · Windstorm" prefix is cleaned to "Windstorm"
    expect(within(matrix).queryByText('WS · Windstorm')).toBeNull();

    // All 3 perils appear on the same AAL row right next to Return Period
    const aalRow = within(matrix).getByTestId('yoy-ep-row-AAL');
    expect(within(aalRow).getByText('$38.54m')).toBeTruthy();
    expect(within(aalRow).getByText('$12.62m')).toBeTruthy();
    expect(within(aalRow).getByText('$4.69m')).toBeTruthy();

    // Clicking a peril pill focuses just that peril; clicking All (3) restores all columns
    fireEvent.click(screen.getByRole('button', { name: /WS Windstorm/i }));
    expect(screen.getByTestId('yoy-ep-table-WS')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'All (3)' }));
    expect(screen.getByTestId('yoy-ep-matrix-PERIL')).toBeTruthy();
  });

  it('supports RPs Across horizontal mode with YoY 2027, 2026, and YoY Δ rows lined up vertically', async () => {
    vi.spyOn(api, 'getModelYoyEp').mockImplementation(async (_id, req) => makeMultiPerilResponse(req, true));
    renderWithQc(<ModelYoyComparison programmeId="prog-multi" />);

    await waitFor(() => expect(screen.getByTestId('yoy-ep-table-TOTAL')).toBeTruthy());

    fireEvent.click(screen.getByRole('button', { name: 'By Peril' }));
    fireEvent.click(screen.getByRole('button', { name: 'RPs Across' }));

    const wide = screen.getByTestId('yoy-ep-horizontal-PERIL');
    expect(within(wide).getByTestId('yoy-ep-col-10000')).toBeTruthy();
    expect(within(wide).getByTestId('yoy-ep-col-5')).toBeTruthy();
    expect(within(wide).getByTestId('yoy-ep-hrow-WS-RMS-cur')).toBeTruthy();
    expect(within(wide).getByTestId('yoy-ep-hrow-WS-RMS-prior')).toBeTruthy();
    expect(within(wide).getByTestId('yoy-ep-hrow-WS-RMS-delta')).toBeTruthy();
    expect(within(wide).getByTestId('yoy-ep-hrow-EQ-RMS-cur')).toBeTruthy();
    expect(within(wide).getByTestId('yoy-ep-hrow-CS-RMS-cur')).toBeTruthy();
  });
});
