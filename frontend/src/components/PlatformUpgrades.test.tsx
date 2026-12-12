// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AiAgentBar } from './AiAgentCoPilot';
import { CatModelRecipeWorkbench } from './CatModelRecipeCard';
import { PlanVarianceTrackerCard } from './PlanVarianceTrackerCard';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('AiAgentBar (LLM-agnostic embedded agent)', () => {
  it('runs domain AI agent on demand and opens LLM-agnostic provider settings', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/ai/agent-run')) {
        return new Response(
          JSON.stringify({
            agentRole: 'CAT_MODEL_QC',
            programmeId: 'prog-1',
            headline: 'Cat Modeling & EDM/CEDE Recipe QC — Farmers (LOCKED_AT_BIND)',
            summary: 'Portfolios 1-3 mapped to WS and Portfolio 4 mapped to CS.',
            riskFlags: ['Secondary peril SCS active: confirm hail deductible schedule.'],
            recommendations: [
              { title: 'Test Warm-SST Sensitivity', detail: 'Run v23 -> v24 book revaluation.', priority: 'HIGH' },
            ],
            providerUsed: 'GEMINI',
            modelUsed: 'gemini-2.5-flash',
            manifestId: 'man-ai-123',
            generatedAt: '2026-12-11T00:00:00Z',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/ai/settings')) {
        return new Response(
          JSON.stringify({
            provider: 'GEMINI',
            model: 'gemini-2.5-flash',
            baseUrl: '',
            hasApiKey: true,
            maskedApiKey: 'AIza…9999',
            automationMode: 'COPILOT',
            activeResolvedProvider: 'GEMINI',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response('{}', { status: 200 });
    });

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <AiAgentBar agentRole="CAT_MODEL_QC" programmeId="prog-1" />
      </QueryClientProvider>,
    );

    // Zero fetch calls on mount (lazy load keeps all existing tests clean)
    expect(fetchSpy).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: /Run AI Agent/i }));
    await waitFor(() => {
      expect(screen.getByText(/Portfolios 1-3 mapped to WS/i)).toBeTruthy();
      expect(screen.getByText(/Test Warm-SST Sensitivity/i)).toBeTruthy();
    });

    fireEvent.click(screen.getByRole('button', { name: /AI Settings/i }));
    expect(screen.getByTestId('ai-settings-drawer')).toBeTruthy();
    await waitFor(() => {
      expect(screen.getAllByText(/Google Gemini/i).length).toBeGreaterThan(0);
    });
  });
});

describe('CatModelRecipeWorkbench & Book Revaluation', () => {
  it('renders EDM/CEDE portfolios, per-peril portfolio pills, and runs book revaluation', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/cat-models/exposure-dbs')) {
        return new Response(
          JSON.stringify([
            {
              dbName: 'EDM_FARMERS_2027_Q1',
              vendorFormat: 'RMS_EDM',
              cedentName: 'Farmers',
              programmeId: 'prog-1',
              valuationDate: '2027-01-01',
              currency: 'USD',
              totalTivM: 12000,
              totalLocations: 85000,
              contentHash: 'abcdef123456',
              portfolios: [
                { portfolioNum: 1, portfolioCode: 'P1', name: 'Portfolio 1 — Coastal', lob: 'Personal', region: 'US', tivM: 5000, locationCount: 40000, geocodingPct: 98.5, supportedPerils: ['WS'] },
                { portfolioNum: 4, portfolioCode: 'P4', name: 'Portfolio 4 — Inland SCS', lob: 'Inland', region: 'US', tivM: 3000, locationCount: 25000, geocodingPct: 96.2, supportedPerils: ['CS'] },
              ],
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/model-recipe')) {
        return new Response(
          JSON.stringify({
            programmeId: 'prog-1',
            recipeVersion: 1,
            status: 'LOCKED_AT_BIND',
            perilRuns: [
              {
                runId: 'r1',
                perils: ['WS'],
                vendor: 'RMS',
                edmDatabaseName: 'EDM_FARMERS_2027_Q1',
                portfolioNums: [1],
                modelVersion: 'v23.0',
                eventRateSet: 'LONG_TERM',
                demandSurge: true,
                stormSurge: true,
                secondaryUncertainty: true,
                lossAmplificationFactor: 1.0,
                activeTivM: 5000,
              },
            ],
            perilExposureTivM: { WS: 5000 },
            contentHash: '1234567890abcdef',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/cat-models/book-revaluation')) {
        return new Response(
          JSON.stringify({
            vendor: 'ALL',
            targetPeril: 'WS',
            toVersion: 'v24.0',
            scope: 'BOUND_ONLY',
            affectedDealsCount: 6,
            totalDealsEvaluated: 10,
            beforePortfolioElM: 28.4,
            afterPortfolioElM: 31.1,
            deltaPortfolioElM: 2.7,
            deltaPortfolioElPct: 9.5,
            beforeExpectedProfitM: 42.0,
            afterExpectedProfitM: 39.3,
            beforeOep100M: 120,
            afterOep100M: 131,
            beforeAep100M: 145,
            afterAep100M: 158,
            beforeTvar250M: 210,
            afterTvar250M: 229,
            deltaTvar250M: 19,
            manifestId: 'man-reval-99',
            deals: [],
            note: 'Replayed 6 matching deal recipes.',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response('[]', { status: 200 });
    });

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <CatModelRecipeWorkbench programmes={[]} selectedProgId="prog-1" />
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText(/Portfolio 1 — Coastal/i)).toBeTruthy();
      expect(screen.getByText(/LOCKED AT BIND/i)).toBeTruthy();
    });

    fireEvent.click(screen.getByRole('button', { name: /Rerun Portfolio on Updated Model/i }));
    await waitFor(() => {
      expect(screen.getByText(/man-reval-99/i)).toBeTruthy();
    });
  });
});

describe('PlanVarianceTrackerCard', () => {
  it('renders Current Bound vs Bound + Pipeline vs Target Plan drift metrics', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/business-plans-variance')) {
        return new Response(
          JSON.stringify({
            planId: 'plan-27',
            planName: '2027 Approved Target Plan',
            targetDate: '2027-07-01',
            gwpAchievedPct: 82.5,
            profitAchievedPct: 85.0,
            tvarUtilizationVsPlanPct: 79.2,
            currentBound: { label: 'Current Bound', dealCount: 12, grossPremiumM: 82.5, netPremiumM: 74, expectedLossM: 28, expectedProfitM: 46, meanRocPct: 14.2, deployedCapitalM: 310, oep100M: 130, aep100M: 155, tvar250M: 215 },
            boundPlusPipeline: { label: 'Bound + Pipeline', dealCount: 16, grossPremiumM: 96.0, netPremiumM: 87, expectedLossM: 33, expectedProfitM: 54, meanRocPct: 15.1, deployedCapitalM: 365, oep100M: 145, aep100M: 172, tvar250M: 248 },
            plannedTarget: { label: '2027 Approved Target Plan', dealCount: 18, grossPremiumM: 100.0, netPremiumM: 90, expectedLossM: 35, expectedProfitM: 55, meanRocPct: 15.5, deployedCapitalM: 380, oep100M: 150, aep100M: 180, tvar250M: 271 },
            epCurve: [{ returnPeriod: 100, boundAep: 155, pipelineAep: 172, plannedAep: 180, boundOep: 130, plannedOep: 150 }],
            dealRows: [
              { programmeId: 'prog-1', cedentName: 'Farmers', programmeName: 'US Cat XL', currentStatus: 'BOUND', plannedDisposition: 'RENEW', currentSignedPct: 10, plannedSignedPct: 10, currentOurGwpM: 8.5, plannedOurGwpM: 8.5, deltaGwpM: 0, currentRolPct: 12.0, plannedRolPct: 12.0, driftTag: 'ON_TRACK' },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response('[]', { status: 200 });
    });

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <PlanVarianceTrackerCard totalCapital={450} portfolioView="ADJUSTED" />
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText(/82\.5%/)).toBeTruthy();
      expect(screen.getByText(/2027 Approved Target Plan/)).toBeTruthy();
      expect(screen.getByText(/ON TRACK/)).toBeTruthy();
    });
  });
});
