// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { PlanVarianceTrackerCard } from './PlanVarianceTrackerCard';

const variance = {
  planId: 'plan-27',
  planName: '2027 Approved Target Plan',
  targetDate: '2027-07-01',
  gwpAchievedPct: 82.5,
  profitAchievedPct: 85,
  tvarUtilizationVsPlanPct: 79.2,
  currentBound: {
    label: 'Current Bound',
    dealCount: 2,
    assumedCount: 1,
    hedgeCount: 1,
    grossPremiumM: 10,
    netPremiumM: 8,
    expectedLossM: 4,
    expectedProfitM: 6,
    meanRocPct: 12,
    deployedCapitalM: 40,
    oep100M: 8,
    aep100M: 11,
    tvar250M: 16,
  },
  boundPlusPipeline: {
    label: 'Bound + Pipeline',
    dealCount: 4,
    assumedCount: 2,
    hedgeCount: 2,
    grossPremiumM: 14,
    netPremiumM: 10,
    expectedLossM: 1.5,
    expectedProfitM: 9,
    meanRocPct: 13,
    deployedCapitalM: 48,
    oep100M: 6,
    aep100M: 7,
    tvar250M: 10,
  },
  plannedTarget: {
    label: '2027 Approved Target Plan',
    dealCount: 5,
    assumedCount: 3,
    hedgeCount: 2,
    grossPremiumM: 18,
    netPremiumM: 14,
    expectedLossM: 3,
    expectedProfitM: 12,
    meanRocPct: 14,
    deployedCapitalM: 55,
    oep100M: 7,
    aep100M: 8,
    tvar250M: 12,
  },
  bridge: {
    explanation:
      'Bound + Pipeline is lighter in the tail because 1 pipeline outwards hedge recovers loss against the book.',
    steps: [
      {
        stepId: 'PIPELINE_ASSUMED',
        label: 'Assumed pipeline',
        detail: 'Firm order and quoted assumed programmes added to the bound book.',
        assumedCount: 1,
        hedgeCount: 0,
        grossPremiumM: 4,
        expectedLossM: 1.2,
        expectedProfitM: 2,
        aep100M: 1.5,
        tvar250M: 2,
      },
      {
        stepId: 'PIPELINE_HEDGES',
        label: 'Pipeline outwards hedges',
        detail: 'Recoveries are subtracted from portfolio loss and from the tail.',
        assumedCount: 0,
        hedgeCount: 1,
        grossPremiumM: 0,
        expectedLossM: -3.7,
        expectedProfitM: 1,
        aep100M: -5.5,
        tvar250M: -8,
      },
    ],
  },
  epCurve: [{ returnPeriod: 100, boundAep: 11, pipelineAep: 7, plannedAep: 8, boundOep: 8, plannedOep: 7 }],
  dealRows: [
    {
      programmeId: 'prog-assumed',
      cedentName: 'Lone Star',
      programmeName: 'Texas Wind XL',
      currentStatus: 'QUOTED',
      plannedDisposition: 'PIPELINE',
      direction: 'ASSUMED',
      isHedge: false,
      currentSignedPct: 12,
      plannedSignedPct: 12,
      currentOurGwpM: 1.5,
      plannedOurGwpM: 1.6,
      deltaGwpM: -0.1,
      currentOurLimitM: 9.6,
      plannedOurLimitM: 9.6,
      currentRolPct: 21,
      plannedRolPct: 22,
      driftTag: 'PIPELINE_PENDING',
      layers: [
        {
          layerId: 'L1',
          layerName: '1st Texas Wind XL',
          structure: 'OCC_XL · 30m xs 45m',
          currentSharePct: 12,
          plannedSharePct: 12,
          ourLimitM: 3.6,
          plannedOurLimitM: 3.6,
          ourPremiumM: 0.8,
          plannedOurPremiumM: 0.85,
          driftTag: 'PIPELINE_PENDING',
        },
      ],
    },
    {
      programmeId: 'prog-hedge',
      cedentName: 'RoaringLion UNL Retro',
      programmeName: 'Whole-Account Aggregate UNL Retro XL',
      currentStatus: 'QUOTED',
      plannedDisposition: 'PIPELINE',
      direction: 'EXTERNAL_RETRO',
      isHedge: true,
      currentSignedPct: 100,
      plannedSignedPct: 100,
      currentOurGwpM: -3.5,
      plannedOurGwpM: -3.5,
      deltaGwpM: 0,
      currentOurLimitM: 25,
      plannedOurLimitM: 25,
      currentRolPct: 14,
      plannedRolPct: 14,
      driftTag: 'PIPELINE_PENDING',
      layers: [
        {
          layerId: 'L1',
          layerName: 'Whole-Acct Agg Retro',
          structure: 'AGG_XL · 25m xs 55m',
          currentSharePct: 100,
          plannedSharePct: 100,
          ourLimitM: 25,
          plannedOurLimitM: 25,
          ourPremiumM: -3.5,
          plannedOurPremiumM: -3.5,
          driftTag: 'ON_TRACK',
        },
      ],
    },
  ],
};

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('PlanVarianceTrackerCard bridge and programme layers', () => {
  it('links programmes, expands layers under the parent, and shows the hedge bridge', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/business-plans-variance')) {
        return new Response(JSON.stringify(variance), { status: 200, headers: { 'Content-Type': 'application/json' } });
      }
      return new Response('[]', { status: 200, headers: { 'Content-Type': 'application/json' } });
    });

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <PlanVarianceTrackerCard totalCapital={450} portfolioView="ADJUSTED" />
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId('variance-bridge-explanation').textContent).toMatch(/outwards hedge/i);
    });
    expect(screen.getByText('1 assumed, 1 hedge')).toBeTruthy();
    expect(screen.getByTestId('bridge-PIPELINE_HEDGES').textContent).toMatch(/Pipeline outwards hedges/);
    expect(screen.getByTestId('bridge-PIPELINE_HEDGES').textContent).toMatch(/-\$5\.50m/);

    const assumed = screen.getByTestId('programme-link-prog-assumed') as HTMLAnchorElement;
    expect(assumed.getAttribute('href')).toBe('/prog-assumed/contracts');
    const hedgeLink = screen.getByTestId('programme-link-prog-hedge') as HTMLAnchorElement;
    expect(hedgeLink.getAttribute('href')).toBe('/prog-hedge/contracts');
    expect(screen.getByText('Outwards hedge')).toBeTruthy();
    expect(screen.getByText('Assumed')).toBeTruthy();

    expect(screen.queryByText('Whole-Acct Agg Retro')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /Show layers for RoaringLion UNL Retro/i }));
    const layer = await screen.findByTestId('layer-prog-hedge-L1');
    expect(layer.textContent).toMatch(/Whole-Acct Agg Retro/);
    expect(layer.textContent).toMatch(/AGG_XL/);
    expect(layer.textContent).toMatch(/\$25\.00m/);
    expect(screen.getByTestId('deal-row-prog-hedge').nextElementSibling).toBe(layer);

    fireEvent.click(screen.getByRole('button', { name: 'Programme' }));
    expect(screen.getByTestId('deal-row-prog-hedge').nextElementSibling).toBe(screen.getByTestId('layer-prog-hedge-L1'));
    const table = screen.getByTestId('variance-deal-table');
    const rows = within(table).getAllByRole('row');
    const parentIndex = rows.findIndex((row) => row.getAttribute('data-testid') === 'deal-row-prog-hedge');
    const layerIndex = rows.findIndex((row) => row.getAttribute('data-testid') === 'layer-prog-hedge-L1');
    expect(layerIndex).toBe(parentIndex + 1);
  });
});
