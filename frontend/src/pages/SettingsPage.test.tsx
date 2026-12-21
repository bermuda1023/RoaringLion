// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { StrictMode } from 'react';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SettingsPage } from './SettingsPage';

const DIRECTORY = {
  underwriters: [{ id: 'uw-ada', name: 'Ada Underwriter' }],
  pricingAnalysts: [{ id: 'pa-desk', name: 'Cat Modeling Desk' }],
  brokerCompanies: [{ id: 'br-aon', name: 'Aon Re' }],
  brokerContacts: [],
  source: 'bootstrap',
};

const AI = {
  provider: 'GEMINI',
  model: 'gemini-2.5-flash',
  baseUrl: '',
  hasApiKey: true,
  maskedApiKey: 'AIza…9999',
  automationMode: 'COPILOT',
  activeResolvedProvider: 'GEMINI',
  sectionModes: {
    EXECUTIVE_SUMMARY: 'OFF',
    EXPOSURE_TIV: 'OFF',
    STRUCTURE_PRICING: 'OFF',
    LOSS_EXPERIENCE: 'OFF',
    KEY_TERMS: 'OFF',
    LINE_SIZING: 'OFF',
  },
  sectionInstructions: {},
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

afterEach(() => {
  cleanup();
  sessionStorage.clear();
  vi.restoreAllMocks();
});

describe('Settings page', () => {
  it('edits the directory and leaves the saved AI model alone', async () => {
    const puts: { url: string; body: Record<string, unknown> }[] = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.includes('/api/settings/directory') && method === 'PUT') {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
        puts.push({ url, body });
        return json({ ...body, source: 'saved' });
      }
      if (url.includes('/api/settings/directory')) return json(DIRECTORY);
      if (url.includes('/api/ai/settings') && method === 'PUT') {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
        puts.push({ url, body });
        return json({ ...AI, ...body, hasApiKey: true, maskedApiKey: AI.maskedApiKey, activeResolvedProvider: 'GEMINI' });
      }
      if (url.includes('/api/ai/settings')) return json(AI);
      return json({});
    });

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <SettingsPage onBack={() => undefined} />
      </QueryClientProvider>,
    );

    expect((await screen.findByRole('tab', { name: 'Directory & Reference Data' })).getAttribute('aria-selected')).toBe('true');
    const underwriters = await screen.findByTestId('directory-underwriters');
    expect(within(underwriters).getByDisplayValue('Ada Underwriter')).toBeTruthy();
    fireEvent.change(within(underwriters).getByLabelText('New underwriter'), { target: { value: 'New Writer' } });
    fireEvent.click(within(underwriters).getByRole('button', { name: 'Add' }));
    await waitFor(() => expect(puts.length).toBe(1));
    const directoryPut = puts[0].body as { underwriters: { name: string }[] };
    expect(puts[0].url).toContain('/api/settings/directory');
    expect(directoryPut.underwriters.map((row) => row.name)).toEqual(['Ada Underwriter', 'New Writer']);
    expect(directoryPut).not.toHaveProperty('model');

    fireEvent.click(screen.getByRole('tab', { name: 'AI' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Save AI settings' }));
    await waitFor(() => expect(puts.length).toBe(2));
    expect(puts[1].url).toContain('/api/ai/settings');
    expect(puts[1].body.model).toBe('gemini-2.5-flash');
  });

  it('opens fund assumptions and saves the technical rates at the typed percents', async () => {
    sessionStorage.setItem('kraken-settings-section', 'fund');
    const puts: Record<string, unknown>[] = [];
    const saved = {
      collateralYieldPct: 0,
      managementFeePct: 0,
      performanceFeePct: 0,
      performanceHurdlePct: 0,
      targetReturnOnCapital: 0.14,
      brokeragePct: 0.1,
      frontingAndTaxPct: 0.03,
      operatingExpensePct: 0.02,
      marginPct: 0.03,
      technicalAssumptionsSaved: true,
      source: 'saved',
      netYieldPct: 0,
      history: [
        {
          changeId: 'fac-1',
          changedAt: '2026-12-21T21:00:00Z',
          enteredName: 'James',
          nameUnverified: true,
          nameNote: 'Name entered, unverified. There is no login.',
          collateralYieldPct: 0,
          managementFeePct: 0,
          performanceFeePct: 0,
          performanceHurdlePct: 0,
          targetReturnOnCapital: 0.14,
          brokeragePct: 0.1,
          frontingAndTaxPct: 0.03,
          operatingExpensePct: 0.02,
          marginPct: 0.03,
        },
      ],
    };
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.includes('/api/settings/fund-assumptions') && init?.method === 'PUT') {
        puts.push(JSON.parse(String(init.body ?? '{}')));
        return json(saved);
      }
      if (url.includes('/api/settings/fund-assumptions')) {
        return json({
          ...saved,
          targetReturnOnCapital: 0,
          brokeragePct: 0,
          frontingAndTaxPct: 0,
          operatingExpensePct: 0,
          marginPct: 0,
          technicalAssumptionsSaved: false,
          source: 'default',
          history: [],
        });
      }
      return json({});
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <StrictMode>
        <QueryClientProvider client={qc}>
          <SettingsPage onBack={() => undefined} />
        </QueryClientProvider>
      </StrictMode>,
    );
    expect((await screen.findByRole('tab', { name: 'Fund assumptions' })).getAttribute('aria-selected')).toBe('true');
    expect(await screen.findByText(/not a full technical price until you save them/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Target return on capital percent'), { target: { value: '14' } });
    fireEvent.change(screen.getByLabelText('Central brokerage percent'), { target: { value: '10' } });
    fireEvent.change(screen.getByLabelText('Fronting and tax percent'), { target: { value: '3' } });
    fireEvent.change(screen.getByLabelText('Operating expense percent'), { target: { value: '2' } });
    fireEvent.change(screen.getByLabelText('Technical margin percent'), { target: { value: '3' } });
    fireEvent.change(screen.getByLabelText('Name for this change'), { target: { value: 'James' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save fund assumptions' }));
    await waitFor(() => expect(puts.length).toBe(1));
    expect(puts[0]).toMatchObject({
      targetReturnOnCapital: 0.14,
      brokeragePct: 0.1,
      frontingAndTaxPct: 0.03,
      operatingExpensePct: 0.02,
      marginPct: 0.03,
      enteredName: 'James',
    });
    expect(await screen.findByText(/target 14.00%/)).toBeTruthy();
  });
});
