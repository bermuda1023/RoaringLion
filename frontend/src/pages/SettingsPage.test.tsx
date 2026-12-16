// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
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
});
