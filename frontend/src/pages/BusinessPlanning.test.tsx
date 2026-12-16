// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { BusinessPlanning } from './BusinessPlanning';

const mockEvalResponse = {
  spec: {
    snapshotDate: '2027-01-15',
    targetDate: '2028-01-15',
    view: 'ADJUSTED',
    baselineCapitalM: 450,
    targetCapitalM: 450,
    includeHedges: true,
    includePipeline: false,
    applyRulesToCarryover: false,
    cohortRules: [],
    dealOverrides: [],
    hypotheticalDeals: [],
  },
  counts: {
    snapshotDeals: 2,
    carryoverDeals: 0,
    renewedDeals: 2,
    nonRenewedDeals: 0,
    pipelineDeals: 0,
    hypotheticalDeals: 0,
    proformaDeals: 2,
  },
  deals: [
    {
      programmeId: 'prog-farmers-us-27',
      cedentName: 'Farmers Group',
      programmeName: 'US Wind Tower',
      direction: 'ASSUMED',
      isHedge: false,
      structure: 'OCC_XL',
      status: 'BOUND',
      renewalPeriod: 'J27',
      projectedRenewalPeriod: 'J28',
      regionPerils: ['US-FL-WS'],
      inceptionDate: '2027-01-01',
      expiryDate: '2027-12-31',
      projectedInceptionDate: '2028-01-01',
      projectedExpiryDate: '2028-12-31',
      renewalCycles: 1,
      disposition: 'RENEWED',
      matchedRules: [],
      effectiveRateChangePct: 0,
      effectiveExposureGrowthPct: 0,
      baselineSignedLine: 0.2,
      projectedSignedLine: 0.2,
      baselineOurLimitM: 17,
      projectedOurLimitM: 17,
      baselineOurPremiumM: 3.86,
      projectedOurPremiumM: 3.86,
      baselineRolPct: 22.7,
      projectedRolPct: 22.7,
      layers: [
        {
          nodeId: 'lyr-1',
          layerCode: 'L1',
          layerName: '1st Cat XL',
          layerType: 'OCC_XL',
          excluded: false,
          baselineAttachmentM: 80,
          projectedAttachmentM: 80,
          baselineLimit1xM: 50,
          projectedLimit1xM: 50,
          baselineRolPct: 23,
          projectedRolPct: 23,
          baselineShare: 0.2,
          projectedShare: 0.2,
          baselineOurPremiumM: 2.3,
          projectedOurPremiumM: 2.3,
        },
      ],
    },
  ],
  comparison: {
    currency: 'USD',
    programmeCountA: 2,
    programmeCountB: 2,
    portfolioA: {
      portfolioId: 'compare-a',
      portfolioName: 'Pro-Forma',
      view: 'ADJUSTED',
      currency: 'USD',
      totalCapital: 450,
      deployedCollateral: 120,
      grossPremium: 28,
      netPremium: 28,
      expectedRip: 0.5,
      expectedLoss: 12,
      expectedProfit: 16.5,
      meanRocPct: 3.67,
      medianRocPct: 5.2,
      noEventRocPct: 6.22,
      probNegativeReturn: 0.12,
      breakEvenProbPct: 88,
      portfolioVar100: 60,
      portfolioVar250: 95,
      portfolioTvar250: 118,
      rocCdf: [],
      guidelines: [],
      layerAllocations: [],
      epCurve: [],
      computeMs: 5,
      manifest: {
        manifestId: 'm1',
        runType: 'COMPARE',
        createdAt: '2027-01-01T00:00:00Z',
        actor: 'test',
        engineVersion: '0.1',
        inputHashes: {},
        parameters: {},
        outputHash: 'h',
        breadcrumb: [],
      },
    },
    portfolioB: {
      portfolioId: 'compare-b',
      portfolioName: 'Snapshot',
      view: 'ADJUSTED',
      currency: 'USD',
      totalCapital: 450,
      deployedCollateral: 110,
      grossPremium: 24,
      netPremium: 24,
      expectedRip: 0.5,
      expectedLoss: 11,
      expectedProfit: 13.5,
      meanRocPct: 3.0,
      medianRocPct: 4.5,
      noEventRocPct: 5.33,
      probNegativeReturn: 0.14,
      breakEvenProbPct: 86,
      portfolioVar100: 58,
      portfolioVar250: 90,
      portfolioTvar250: 112,
      rocCdf: [],
      guidelines: [],
      layerAllocations: [],
      epCurve: [],
      computeMs: 5,
      manifest: {
        manifestId: 'm2',
        runType: 'COMPARE',
        createdAt: '2027-01-01T00:00:00Z',
        actor: 'test',
        engineVersion: '0.1',
        inputHashes: {},
        parameters: {},
        outputHash: 'h2',
        breadcrumb: [],
      },
    },
    delta: {
      programmeCountA: 2,
      programmeCountB: 2,
      layerCountA: 2,
      layerCountB: 2,
      deltaGrossPremiumM: 4,
      deltaNetPremiumM: 4,
      deltaExpectedLossM: 1,
      deltaExpectedProfitM: 3,
      deltaMeanRocPct: 0.67,
      deltaNoEventRocPct: 0.89,
      deltaBreakEvenProbPct: 2,
      deltaReturnOnTvarPct: 0.5,
      deltaVar250M: 5,
      deltaTvar250M: 6,
      deltaOep100M: 2,
      deltaOep250M: 4,
      deltaAep100M: 2,
      deltaAep250M: 5,
    },
    epDeltas: [],
    regionDeltas: [],
    perilDeltas: [],
    regionPerilDeltas: [],
    manifest: {
      manifestId: 'm3',
      runType: 'COMPARE',
      createdAt: '2027-01-01T00:00:00Z',
      actor: 'test',
      engineVersion: '0.1',
      inputHashes: {},
      parameters: {},
      outputHash: 'h3',
      breadcrumb: [],
    },
  },
};

describe('BusinessPlanning workbench', () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it('evaluates snapshot roll-forward, supports layer expansion, cohort rules, and saving plans', async () => {
    const evalBodies: any[] = [];
    const savedBodies: any[] = [];

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? 'GET').toUpperCase();
        if (url.endsWith('/api/business-plans') && method === 'GET') {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.endsWith('/api/business-plans/evaluate') && method === 'POST') {
          evalBodies.push(JSON.parse(String(init?.body ?? '{}')));
          return new Response(JSON.stringify(mockEvalResponse), { status: 200 });
        }
        if (url.endsWith('/api/business-plans') && method === 'POST') {
          const body = JSON.parse(String(init?.body ?? '{}'));
          savedBodies.push(body);
          return new Response(
            JSON.stringify({
              planId: 'plan-2028-test',
              name: body.name,
              description: body.description,
              spec: body.spec,
              contentHash: 'abc',
              createdAt: '2027-01-01T00:00:00Z',
              updatedAt: '2027-01-01T00:00:00Z',
            }),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify({}), { status: 200 });
      }),
    );

    const onPlanId = vi.fn();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <BusinessPlanning onChangeActivePlanId={onPlanId} />
      </QueryClientProvider>,
    );

    expect(await screen.findByTestId('proforma-kpi-summary')).toBeTruthy();
    expect(screen.getByText('Farmers Group')).toBeTruthy();

    // Expand deal row to inspect & edit individual layer attachment/ROL
    fireEvent.click(screen.getByText('Farmers Group'));
    const attachInput = await screen.findByLabelText('Attachment for L1');
    const layerTable = attachInput.closest('table');
    expect(layerTable?.classList.contains('plan-layer-table')).toBe(true);
    expect(layerTable?.querySelector('col.plan-layer-col-drop')).toBeTruthy();
    expect(layerTable?.closest('.plan-layer-scroll')).toBeTruthy();
    expect(layerTable?.closest('td')?.getAttribute('colspan')).toBe('11');
    fireEvent.change(attachInput, { target: { value: '100' } });

    // Add a bulk market rule via preset
    fireEvent.click(screen.getByRole('button', { name: /2\. Bulk Market/i }));
    fireEvent.click(screen.getByRole('button', { name: /\+ Preset: US Wind Hardening/i }));
    await waitFor(() => expect(evalBodies.length).toBeGreaterThanOrEqual(2));
    expect(evalBodies.at(-1).cohortRules).toHaveLength(1);
    expect(evalBodies.at(-1).dealOverrides[0].layerOverrides[0].attachment).toBe(100);

    // Save the Business Plan and verify URL callback receives planId
    fireEvent.click(screen.getByRole('button', { name: 'Save Plan' }));
    await waitFor(() => expect(savedBodies).toHaveLength(1));
    expect(onPlanId).toHaveBeenCalledWith('plan-2028-test');
  });
});
