// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { normalizeSettings } from '../ai/deskApi';
import { AiSettingsPage } from './AiSettingsPage';

const SETTINGS = {
  provider: 'GEMINI',
  model: 'gemini-2.5-flash',
  baseUrl: '',
  hasApiKey: true,
  maskedApiKey: 'AIza…9999',
  automationMode: 'COPILOT',
  activeResolvedProvider: 'GEMINI',
  sectionModes: {},
  sectionInstructions: {},
};

const NOT_APPROVED =
  'The AI endpoint host llm-gateway.example.com is not on the approved list for this deployment. An administrator can approve it with KRAKEN_AI_ALLOWED_HOSTS.';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <AiSettingsPage onBack={() => undefined} />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('AI settings page: a refused endpoint is shown, not hidden', () => {
  it('reads the two fields from the API reply', () => {
    expect(normalizeSettings({ aiDisabled: true, unavailableReason: ' AI is disabled for this deployment. ' })).toMatchObject({
      aiDisabled: true,
      unavailableReason: 'AI is disabled for this deployment.',
    });
    expect(normalizeSettings({})).toMatchObject({ aiDisabled: false, unavailableReason: '' });
  });

  it('shows no warning when calls can go out', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => json(SETTINGS));
    renderPage();
    await screen.findByRole('combobox', { name: 'Provider' });
    expect(screen.queryByTestId('ai-unavailable-reason')).toBeNull();
  });

  it('shows why no AI calls are made right after a save of an unapproved endpoint', async () => {
    let current: Record<string, unknown> = { ...SETTINGS };
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input).includes('/api/ai/settings') && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        current = {
          ...current,
          provider: body.provider,
          baseUrl: body.baseUrl,
          activeResolvedProvider: body.provider,
          unavailableReason: NOT_APPROVED,
        };
      }
      return json(current);
    });

    renderPage();
    const provider = await screen.findByRole('combobox', { name: 'Provider' });
    fireEvent.change(provider, { target: { value: 'OPENAI_COMPATIBLE' } });
    expect(screen.getByText(/must be approved by an administrator/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Endpoint base URL'), {
      target: { value: 'https://llm-gateway.example.com/v1' },
    });
    fireEvent.change(screen.getByLabelText(/API key/), { target: { value: 'gateway-key-123456' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save AI settings' }));

    const banner = await screen.findByTestId('ai-unavailable-reason');
    expect(banner.textContent).toContain('No AI calls are being made');
    expect(banner.textContent).toContain('llm-gateway.example.com is not on the approved list');
    expect(banner.getAttribute('role')).toBe('alert');
  });

  it('says AI is switched off for the deployment', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
      json({
        ...SETTINGS,
        activeResolvedProvider: 'DATA_SYNTHESIS',
        aiDisabled: true,
        unavailableReason: 'AI is disabled for this deployment.',
      }),
    );
    renderPage();
    const banner = await screen.findByTestId('ai-unavailable-reason');
    await waitFor(() => expect(banner.textContent).toBe('AI is disabled for this deployment.'));
  });
});
