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

function makeResponse(req?: ModelYoyEpRequest, withPrior = true): ModelYoyEpResponse {
  const rps = req?.returnPeriods ?? [...DEFAULT_MODEL_YOY_RETURN_PERIODS];
  const view = req?.view ?? 'UNADJUSTED';
  const mult = view === 'ADJUSTED' ? 1.15 : 1.0;
  const nodeId = req?.nodeId ?? 'src-1';
  const nodeScale = nodeId === 'l1' ? 0.4 : 1.0;
  return {
    programmeId: 'prog-2027',
    programmeName: 'Farmers US Wind 2027',
    treatyYear: 2027,
    currency: 'USD',
    priorProgrammeId: withPrior ? 'prog-2026' : null,
    priorProgrammeName: withPrior ? 'Farmers US Wind 2026' : null,
    priorTreatyYear: withPrior ? 2026 : null,
    view,
    returnPeriods: rps,
    selectedNodeId: nodeId,
    selectedNodeLabel: nodeId === 'l1' ? 'Layer 1 XL' : 'Loss Source',
    selectedNodeType: nodeId === 'l1' ? 'OCC_XL' : 'LOSS_SOURCE',
    matchedPriorNodeId: withPrior ? nodeId : null,
    matchedPriorNodeLabel: withPrior ? (nodeId === 'l1' ? 'Layer 1 XL' : 'Loss Source') : null,
    nodes: [
      { nodeId: 'src-1', label: 'Loss Source', nodeType: 'LOSS_SOURCE', kind: 'SOURCE' },
      { nodeId: 'l1', label: 'Layer 1 XL', nodeType: 'OCC_XL', kind: 'LAYER' },
    ],
    priorNodes: withPrior
      ? [
          { nodeId: 'src-1', label: 'Loss Source', nodeType: 'LOSS_SOURCE', kind: 'SOURCE' },
          { nodeId: 'l1', label: 'Layer 1 XL', nodeType: 'OCC_XL', kind: 'LAYER' },
        ]
      : [],
    vendors: [
      {
        vendor: 'RMS',
        current: {
          vendor: 'RMS',
          simSetId: 'sim-rms-27',
          numTrials: 100000,
          nodeId,
          nodeLabel: nodeId === 'l1' ? 'Layer 1 XL' : 'Loss Source',
          total: {
            key: 'TOTAL',
            label: 'All Perils',
            aal: Number((22.0 * mult * nodeScale).toFixed(2)),
            sd: 35.0,
            maxOcc: 400.0,
            maxYear: 450.0,
            epPoints: makePoints(rps, 2.0 * mult * nodeScale),
          },
          byPeril: [
            {
              key: 'WS',
              label: 'Windstorm',
              aal: Number((18.0 * mult * nodeScale).toFixed(2)),
              sd: 30.0,
              maxOcc: 380.0,
              maxYear: 410.0,
              epPoints: makePoints(rps, 1.6 * mult * nodeScale),
            },
          ],
          byRegionPeril: [
            {
              key: 'US-FL-WS',
              label: 'US-FL-WS',
              aal: Number((12.0 * mult * nodeScale).toFixed(2)),
              sd: 22.0,
              maxOcc: 300.0,
              maxYear: 320.0,
              epPoints: makePoints(rps, 1.2 * mult * nodeScale),
            },
          ],
        },
        prior: withPrior
          ? {
              vendor: 'RMS',
              simSetId: 'sim-rms-26',
              numTrials: 100000,
              nodeId,
              nodeLabel: nodeId === 'l1' ? 'Layer 1 XL' : 'Loss Source',
              total: {
                key: 'TOTAL',
                label: 'All Perils',
                aal: Number((20.0 * mult * nodeScale).toFixed(2)),
                sd: 32.0,
                maxOcc: 380.0,
                maxYear: 420.0,
                epPoints: makePoints(rps, 1.8 * mult * nodeScale),
              },
              byPeril: [
                {
                  key: 'WS',
                  label: 'Windstorm',
                  aal: Number((16.0 * mult * nodeScale).toFixed(2)),
                  sd: 28.0,
                  maxOcc: 350.0,
                  maxYear: 390.0,
                  epPoints: makePoints(rps, 1.45 * mult * nodeScale),
                },
              ],
              byRegionPeril: [
                {
                  key: 'US-FL-WS',
                  label: 'US-FL-WS',
                  aal: Number((10.0 * mult * nodeScale).toFixed(2)),
                  sd: 20.0,
                  maxOcc: 280.0,
                  maxYear: 300.0,
                  epPoints: makePoints(rps, 1.0 * mult * nodeScale),
                },
              ],
            }
          : null,
      },
      {
        vendor: 'AIR',
        current: {
          vendor: 'AIR',
          simSetId: 'sim-air-27',
          numTrials: 100000,
          nodeId,
          nodeLabel: nodeId === 'l1' ? 'Layer 1 XL' : 'Loss Source',
          total: {
            key: 'TOTAL',
            label: 'All Perils',
            aal: Number((25.0 * mult * nodeScale).toFixed(2)),
            sd: 40.0,
            maxOcc: 450.0,
            maxYear: 500.0,
            epPoints: makePoints(rps, 2.3 * mult * nodeScale),
          },
          byPeril: [
            {
              key: 'WS',
              label: 'Windstorm',
              aal: Number((25.0 * mult * nodeScale).toFixed(2)),
              sd: 40.0,
              maxOcc: 450.0,
              maxYear: 500.0,
              epPoints: makePoints(rps, 2.3 * mult * nodeScale),
            },
          ],
          byRegionPeril: [
            {
              key: 'US-FL-WS',
              label: 'US-FL-WS',
              aal: Number((15.0 * mult * nodeScale).toFixed(2)),
              sd: 26.0,
              maxOcc: 340.0,
              maxYear: 370.0,
              epPoints: makePoints(rps, 1.5 * mult * nodeScale),
            },
          ],
        },
        prior: null,
      },
    ],
    allPerils: ['WS'],
    allRegionPerils: ['US-FL-WS'],
    perilLabels: { WS: 'Windstorm' },
  };
}

function renderWithQc(ui: JSX.Element) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe('ModelYoyComparison', () => {
  afterEach(() => {
    cleanup();
  });

  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('defaults to Unadjusted, VaR, OEP, Loss Source, AAL + default return periods, and updates when toggled or edited', async () => {
    const spy = vi.spyOn(api, 'getModelYoyEp').mockImplementation(async (_id, req) => makeResponse(req, true));

    renderWithQc(<ModelYoyComparison programmeId="prog-2027" />);

    await waitFor(() => expect(screen.getByTestId('yoy-ep-table-TOTAL')).toBeTruthy());
    expect(spy).toHaveBeenCalledWith('prog-2027', {
      nodeId: null,
      priorNodeId: null,
      view: 'UNADJUSTED',
      returnPeriods: [...DEFAULT_MODEL_YOY_RETURN_PERIODS],
    });

    // AAL row + 10000 yr default row visible with YoY % (+10.0% for RMS AAL: 22 vs 20)
    const aalRow = screen.getByTestId('yoy-ep-row-AAL');
    expect(within(aalRow).getByText('$22.00m')).toBeTruthy();
    expect(within(aalRow).getByText('$20.00m')).toBeTruthy();
    expect(within(aalRow).getByText('+10.0%')).toBeTruthy();
    expect(screen.getByTestId('yoy-ep-row-10000')).toBeTruthy();

    // Default return period ordering is High -> Low (10,000 yr first after AAL, 5 yr last)
    const totalTable = screen.getByTestId('yoy-ep-table-TOTAL');
    const initialRowIds = Array.from(totalTable.querySelectorAll('tbody tr')).map((tr) =>
      tr.getAttribute('data-testid'),
    );
    expect(initialRowIds[0]).toBe('yoy-ep-row-AAL');
    expect(initialRowIds[1]).toBe('yoy-ep-row-10000');
    expect(initialRowIds[initialRowIds.length - 1]).toBe('yoy-ep-row-5');

    // Clicking the Return Period column header flips sort direction to Low -> High
    fireEvent.click(screen.getByRole('button', { name: /^Return Period/i }));
    const ascRowIds = Array.from(totalTable.querySelectorAll('tbody tr')).map((tr) =>
      tr.getAttribute('data-testid'),
    );
    expect(ascRowIds[0]).toBe('yoy-ep-row-AAL');
    expect(ascRowIds[1]).toBe('yoy-ep-row-5');
    expect(ascRowIds[ascRowIds.length - 1]).toBe('yoy-ep-row-10000');

    // Switch to TVaR (client-side instant update, no extra request)
    const callsBeforeTvar = spy.mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: 'TVaR' }));
    expect(spy.mock.calls.length).toBe(callsBeforeTvar);

    // Switch to By Peril and By Region-Peril
    fireEvent.click(screen.getByRole('button', { name: 'By Peril' }));
    expect(screen.getByTestId('yoy-ep-table-WS')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'By Region-Peril' }));
    expect(screen.getByTestId('yoy-ep-table-US-FL-WS')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'All Perils' }));

    // Add a custom return period (75) and verify re-fetch includes 75 sorted
    const addInput = screen.getByLabelText('Add return period in years');
    fireEvent.change(addInput, { target: { value: '75' } });
    fireEvent.click(screen.getByRole('button', { name: '+ Add RP' }));
    await waitFor(() => expect(screen.getByTestId('yoy-ep-row-75')).toBeTruthy());

    // Switch to Adjusted view and Layer node
    fireEvent.click(screen.getByRole('button', { name: 'Adjusted' }));
    await waitFor(() =>
      expect(spy).toHaveBeenLastCalledWith(
        'prog-2027',
        expect.objectContaining({ view: 'ADJUSTED' }),
      ),
    );

    const nodeSelect = screen.getByLabelText('Model comparison node');
    fireEvent.change(nodeSelect, { target: { value: 'l1' } });
    await waitFor(() =>
      expect(spy).toHaveBeenLastCalledWith(
        'prog-2027',
        expect.objectContaining({ nodeId: 'l1', view: 'ADJUSTED' }),
      ),
    );
  });

  it('shows current-year numbers cleanly without prior columns when no prior year is linked', async () => {
    vi.spyOn(api, 'getModelYoyEp').mockImplementation(async (_id, req) => makeResponse(req, false));

    renderWithQc(<ModelYoyComparison programmeId="prog-2027" />);

    await waitFor(() => expect(screen.getByTestId('yoy-ep-table-TOTAL')).toBeTruthy());
    expect(screen.getByText('2027 · No linked prior year')).toBeTruthy();
    expect(screen.getByText('RMS (2027)')).toBeTruthy();
    expect(screen.getByText('AIR (2027)')).toBeTruthy();
    expect(screen.getByText('AIR vs RMS')).toBeTruthy();
    expect(screen.queryByText('YoY Δ')).toBeNull();
  });
});
