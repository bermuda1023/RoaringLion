// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AiSettingsPage } from './AiSettingsPage';

const MODES = {
  EXECUTIVE_SUMMARY: 'OFF',
  EXPOSURE_TIV: 'ON_NEW_FILES',
  STRUCTURE_PRICING: 'OFF',
  LOSS_EXPERIENCE: 'OFF',
  KEY_TERMS: 'OFF',
  LINE_SIZING: 'OFF',
};

const SETTINGS = {
  provider: 'GEMINI',
  model: 'gemini-2.5-flash',
  baseUrl: '',
  hasApiKey: true,
  maskedApiKey: 'AIza…9999',
  automationMode: 'COPILOT',
  activeResolvedProvider: 'GEMINI',
  sectionModes: MODES,
  sectionInstructions: { EXPOSURE_TIV: 'Lead with Florida.' },
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function puts(spy: { mock: { calls: unknown[][] } }): unknown[] {
  return spy.mock.calls
    .filter((call) => {
      const init = call[1] as RequestInit | undefined;
      return String(call[0]).includes('/api/ai/settings') && init?.method === 'PUT';
    })
    .map((call) => JSON.parse(String((call[1] as RequestInit).body)));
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

describe('AI settings page', () => {
  it('saves the provider without section maps and keeps every section mode', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/ai/settings')) return json(SETTINGS);
      return json({});
    });

    renderPage();
    expect(await screen.findByTestId('ai-section-LINE_SIZING')).toBeTruthy();
    expect(screen.getAllByText('Import Markdown')).toHaveLength(6);
    fireEvent.click(screen.getByRole('button', { name: 'Save AI settings' }));
    await waitFor(() => expect(puts(fetchSpy).length).toBe(1));
    const providerBody = puts(fetchSpy)[0] as Record<string, unknown>;
    expect(providerBody).not.toHaveProperty('sectionModes');
    expect(providerBody).not.toHaveProperty('sectionInstructions');
    expect(providerBody.apiKey).toBeNull();

    const exposure = screen.getByTestId('ai-section-EXPOSURE_TIV');
    fireEvent.click(within(exposure).getByRole('radio', { name: 'Off' }));
    await waitFor(() => expect(puts(fetchSpy).length).toBe(2));
    const modeBody = puts(fetchSpy)[1] as { sectionModes: Record<string, string> };
    expect(Object.keys(modeBody.sectionModes).sort()).toEqual([
      'EXECUTIVE_SUMMARY',
      'EXPOSURE_TIV',
      'KEY_TERMS',
      'LINE_SIZING',
      'LOSS_EXPERIENCE',
      'STRUCTURE_PRICING',
    ]);
    expect(modeBody.sectionModes.EXPOSURE_TIV).toBe('OFF');
    expect(modeBody.sectionModes.EXECUTIVE_SUMMARY).toBe('OFF');
    const summary = screen.getByTestId('ai-section-EXECUTIVE_SUMMARY');
    fireEvent.click(within(summary).getByRole('radio', { name: 'When new files arrive' }));
    await waitFor(() => expect(puts(fetchSpy).length).toBe(3));
    const onBody = puts(fetchSpy)[2] as { sectionModes: Record<string, string> };
    expect(onBody.sectionModes.EXECUTIVE_SUMMARY).toBe('ON_NEW_FILES');
    expect(modeBody).not.toHaveProperty('sectionInstructions');
  });

  it('keeps imported Markdown local until that section is saved', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/ai/settings')) return json(SETTINGS);
      return json({});
    });

    renderPage();
    const exposure = await screen.findByTestId('ai-section-EXPOSURE_TIV');
    const input = within(exposure).getByLabelText('Import Markdown for Exposure and TIV');
    const file = new File(['Lead with the Gulf.'], 'instruction.md', { type: 'text/markdown' });
    Object.defineProperty(file, 'text', { value: () => Promise.resolve('Lead with the Gulf.') });
    fireEvent.change(input, { target: { files: [file] } });
    await waitFor(() =>
      expect(within(exposure).getByLabelText('Exposure and TIV instruction')).toHaveProperty('value', 'Lead with the Gulf.'),
    );
    expect(puts(fetchSpy)).toHaveLength(0);
    fireEvent.click(within(exposure).getByRole('button', { name: 'Save instruction' }));
    await waitFor(() => expect(puts(fetchSpy).length).toBe(1));
    const body = puts(fetchSpy)[0] as { sectionInstructions: Record<string, string> };
    expect(body.sectionInstructions.EXPOSURE_TIV).toBe('Lead with the Gulf.');
    expect(body).not.toHaveProperty('sectionModes');
  });

  it('selects xAI Grok, edits the model, and keeps a blank key', async () => {
    let current = { ...SETTINGS };
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.includes('/api/ai/settings') && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        current = {
          ...current,
          provider: String(body.provider),
          model: String(body.model),
          baseUrl: String(body.baseUrl ?? ''),
          hasApiKey: body.apiKey ? true : current.hasApiKey,
          activeResolvedProvider: String(body.provider),
        };
        return json(current);
      }
      if (url.includes('/api/ai/settings')) return json(current);
      return json({});
    });

    renderPage();
    const provider = await screen.findByRole('combobox', { name: 'Provider' });
    expect(within(provider as HTMLElement).getByRole('option', { name: 'xAI Grok' })).toBeTruthy();
    fireEvent.change(provider, { target: { value: 'GROK' } });
    expect(screen.getByText(/https:\/\/api\.x\.ai\/v1/)).toBeTruthy();
    expect(screen.queryByLabelText('Endpoint base URL')).toBeNull();
    const model = screen.getByLabelText('Model') as HTMLInputElement;
    expect(model.value).toBe('grok-4');
    fireEvent.change(model, { target: { value: 'grok-4-fast' } });
    fireEvent.change(screen.getByLabelText(/API key/), { target: { value: 'xai-user-pasted-key' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save AI settings' }));
    await waitFor(() => expect(puts(fetchSpy).length).toBe(1));
    const saved = puts(fetchSpy)[0] as Record<string, unknown>;
    expect(saved.provider).toBe('GROK');
    expect(saved.model).toBe('grok-4-fast');
    expect(saved.apiKey).toBe('xai-user-pasted-key');
    expect(saved).not.toHaveProperty('sectionModes');
    await waitFor(() =>
      expect((screen.getByRole('combobox', { name: 'Provider' }) as HTMLSelectElement).value).toBe('GROK'),
    );

    fireEvent.change(screen.getByLabelText(/API key/), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save AI settings' }));
    await waitFor(() => expect(puts(fetchSpy).length).toBe(2));
    const kept = puts(fetchSpy)[1] as Record<string, unknown>;
    expect(kept.provider).toBe('GROK');
    expect(kept.model).toBe('grok-4-fast');
    expect(kept.apiKey).toBeNull();
    expect(screen.queryByRole('radiogroup', { name: 'Automation' })).toBeNull();
  });

  it('selects Modal without replacing a custom model, then saves the Model API URL', async () => {
    let current = {
      ...SETTINGS,
      model: 'my-finetune',
    };
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.includes('/api/ai/settings') && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        current = {
          ...current,
          provider: String(body.provider),
          model: String(body.model),
          baseUrl: String(body.baseUrl ?? ''),
          hasApiKey: body.apiKey ? true : current.hasApiKey,
          activeResolvedProvider: String(body.provider),
        };
        return json(current);
      }
      if (url.includes('/api/ai/settings')) return json(current);
      return json({});
    });

    renderPage();
    const provider = await screen.findByRole('combobox', { name: 'Provider' });
    expect(within(provider as HTMLElement).getByRole('option', { name: 'Modal' })).toBeTruthy();
    fireEvent.change(provider, { target: { value: 'MODAL' } });
    expect(screen.getByText(/your-name\.us-west\.modal\.direct\/v1/)).toBeTruthy();
    expect(screen.getByText(/does not accept a raw PDF/)).toBeTruthy();
    const model = screen.getByLabelText('Model') as HTMLInputElement;
    expect(model.value).toBe('my-finetune');
    const suggested = screen.getByLabelText('Suggested model') as HTMLSelectElement;
    expect(within(suggested).getByRole('option', { name: 'DeepSeek V4.1 Flash 1017 (recommended)' })).toBeTruthy();
    expect(within(suggested).getByRole('option', { name: 'Qwen3.8-Max VL' })).toBeTruthy();
    fireEvent.change(suggested, { target: { value: 'deepseek-ai/DeepSeek-V4.1-Flash-1017-Fast' } });
    expect((screen.getByLabelText('Model') as HTMLInputElement).value).toBe('deepseek-ai/DeepSeek-V4.1-Flash-1017-Fast');
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'custom/served-on-modal' } });
    fireEvent.change(screen.getByLabelText('Model API URL'), {
      target: { value: 'https://example.us-west.modal.direct' },
    });
    fireEvent.change(screen.getByLabelText(/API key/), { target: { value: 'wk-id.ws-secret' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save AI settings' }));
    await waitFor(() => expect(puts(fetchSpy).length).toBe(1));
    const saved = puts(fetchSpy)[0] as Record<string, unknown>;
    expect(saved.provider).toBe('MODAL');
    expect(saved.model).toBe('custom/served-on-modal');
    expect(saved.baseUrl).toBe('https://example.us-west.modal.direct');
    expect(saved.apiKey).toBe('wk-id.ws-secret');
    expect(saved).not.toHaveProperty('sectionModes');
    expect(await screen.findByRole('combobox', { name: 'Provider' })).toHaveProperty('value', 'MODAL');

    fireEvent.change(screen.getByLabelText(/API key/), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save AI settings' }));
    await waitFor(() => expect(puts(fetchSpy).length).toBe(2));
    const kept = puts(fetchSpy)[1] as Record<string, unknown>;
    expect(kept.provider).toBe('MODAL');
    expect(kept.model).toBe('custom/served-on-modal');
    expect(kept.apiKey).toBeNull();
  });

  it('fills the recommended Modal model when the current model is another provider default', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/ai/settings')) return json(SETTINGS);
      return json({});
    });

    renderPage();
    const provider = await screen.findByRole('combobox', { name: 'Provider' });
    fireEvent.change(provider, { target: { value: 'MODAL' } });
    expect((screen.getByLabelText('Model') as HTMLInputElement).value).toBe('deepseek-ai/DeepSeek-V4.1-Flash-1017');
    expect((screen.getByLabelText('Suggested model') as HTMLSelectElement).value).toBe(
      'deepseek-ai/DeepSeek-V4.1-Flash-1017',
    );
  });

  it('asks for the key again when the provider destination changes', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/ai/settings')) return json(SETTINGS);
      return json({});
    });

    renderPage();
    const provider = await screen.findByRole('combobox', { name: 'Provider' });
    fireEvent.change(provider, { target: { value: 'OPENAI_COMPATIBLE' } });
    fireEvent.change(screen.getByLabelText('Endpoint base URL'), {
      target: { value: 'https://llm.example/v1' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save AI settings' }));
    expect(await screen.findByText('Enter the API key again when the provider or endpoint changes.')).toBeTruthy();
    expect(puts(fetchSpy)).toHaveLength(0);
  });

  it('clears a saved key and leaves a blank save as keep', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/ai/settings')) return json(SETTINGS);
      return json({});
    });

    renderPage();
    expect(await screen.findByRole('button', { name: 'Clear key' })).toBeTruthy();
    expect(screen.queryByRole('radiogroup', { name: 'Automation' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Clear key' }));
    await waitFor(() => expect(puts(fetchSpy).length).toBe(1));
    const cleared = puts(fetchSpy)[0] as Record<string, unknown>;
    expect(cleared.apiKey).toBe('');
    expect(cleared.automationMode).toBe('COPILOT');
    expect(cleared.provider).toBe('GEMINI');
    expect(cleared).not.toHaveProperty('sectionModes');
  });
});
