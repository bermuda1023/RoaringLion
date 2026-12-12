// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AskKrakenPanel } from './AskKrakenPanel';

const PROGRAMME = {
  programmeId: 'prog-new',
  cedentName: 'Harbour Mutual',
  programmeName: 'Harbour XL 2027',
  renewalPeriod: '2027',
};

const MODES = {
  EXECUTIVE_SUMMARY: 'MANUAL',
  EXPOSURE_TIV: 'DRAFT_ON_RENEWAL',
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

const COMPARISON = {
  comparable: true,
  metrics: [
    {
      key: 'limit',
      label: 'Limit',
      kind: 'MONEY',
      unit: 'M',
      current: 100,
      prior: 91.7,
      delta: 8.3,
      deltaPct: 9.1364,
      currentCurrency: 'USD',
      priorCurrency: 'USD',
      source: 'contract.limit',
    },
  ],
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function draft(overrides: Record<string, unknown>) {
  return {
    programmeId: 'prog-new',
    section: 'EXECUTIVE_SUMMARY',
    category: 'UNDERWRITING',
    scope: 'programme',
    status: 'PENDING_REVIEW',
    sourcedFallback: false,
    question: '',
    instruction: 'Keep it short.',
    headline: 'Executive summary against the prior bound programme',
    sources: [],
    comparison: COMPARISON,
    provider: 'GEMINI',
    model: 'gemini-2.5-flash',
    trigger: 'RENEWAL',
    acceptedNoteId: null,
    createdAt: '2026-12-12T13:00:00+00:00',
    updatedAt: '2026-12-12T13:00:00+00:00',
    ...overrides,
  };
}

function generation(state: string, draftId: string | null) {
  return {
    generationId: 'aig-1',
    programmeId: 'prog-new',
    section: 'EXECUTIVE_SUMMARY',
    trigger: 'RENEWAL',
    state,
    draftId,
    startedAt: '2026-12-12T13:00:00+00:00',
    finishedAt: state === 'RUNNING' ? null : '2026-12-12T13:00:08+00:00',
  };
}

function renderPanel(open = true, onOpenSettings: () => void = () => undefined) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <AskKrakenPanel
        open={open}
        onOpenChange={() => undefined}
        onOpenSettings={onOpenSettings}
        programme={PROGRAMME}
        onOpenSource={() => undefined}
      />
    </QueryClientProvider>,
  );
}

function puts(spy: { mock: { calls: unknown[][] } }): unknown[] {
  return spy.mock.calls
    .filter((call) => {
      const init = call[1] as RequestInit | undefined;
      return String(call[0]).includes('/api/ai/settings') && init?.method === 'PUT';
    })
    .map((call) => JSON.parse(String((call[1] as RequestInit).body)));
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('Ask Kraken panel', () => {
  it('does not fetch while the panel is closed', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(json({}));
    renderPanel(false);
    await Promise.resolve();
    expect(screen.getByRole('button', { name: 'Ask Kraken' })).toBeTruthy();
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it('hides accept while a generation is running and loads the draft when it is ready', async () => {
    const ready = draft({
      draftId: 'aid-ready',
      body: 'Provider prose that follows the section instruction.',
    });
    let generationCalls = 0;
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? 'GET').toUpperCase();
      if (url.includes('/api/ai/settings')) return json(SETTINGS);
      if (url.includes('/api/ai/generations')) {
        generationCalls += 1;
        return json(generationCalls === 1 ? [generation('RUNNING', null)] : [generation('READY', 'aid-ready')]);
      }
      if (url.includes('/accept')) return json({ ...ready, status: 'ACCEPTED', acceptedNoteId: 'note-1' });
      if (url.includes('/api/ai/drafts/aid-ready')) return json(ready);
      if (url.includes('/api/ai/drafts?') && method === 'GET') return json([]);
      return json({});
    });

    renderPanel();
    expect(await screen.findByTestId('ask-generating')).toBeTruthy();
    expect(screen.queryByTestId('ask-accept')).toBeNull();

    expect(await screen.findByTestId('ask-review-body', {}, { timeout: 4000 })).toHaveProperty(
      'textContent',
      'Provider prose that follows the section instruction.',
    );
    const acceptPosts = () =>
      fetchSpy.mock.calls.filter((call) => String(call[0]).includes('/accept') && (call[1] as RequestInit | undefined)?.method === 'POST');
    expect(acceptPosts()).toHaveLength(0);

    fireEvent.click(screen.getByTestId('ask-accept'));
    await waitFor(() => expect(acceptPosts()).toHaveLength(1));
    expect(String(acceptPosts()[0][0])).toContain('/api/ai/drafts/aid-ready/accept');
    const listCalls = fetchSpy.mock.calls.filter((call) => String(call[0]).includes('/api/ai/drafts?'));
    expect(listCalls.length).toBeGreaterThan(1);
  });

  it('refreshes a superseded draft and does not accept the id that was on screen', async () => {
    const shown = draft({ draftId: 'aid-old', body: 'Text the reviewer is holding.' });
    const next = draft({ draftId: 'aid-new', body: 'Text from the later run.' });
    let showNext = false;
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? 'GET').toUpperCase();
      if (url.includes('/api/ai/settings')) return json(SETTINGS);
      if (url.includes('/api/ai/generations')) return json([]);
      if (url.includes('/api/ai/drafts?') && method === 'GET') return json(showNext ? [next] : [shown]);
      if (url.includes('/api/ai/drafts/aid-old') && method === 'GET') {
        showNext = true;
        return json({ ...shown, status: 'SUPERSEDED' });
      }
      if (url.includes('/accept')) return json({ detail: 'should not accept' }, 500);
      return json({});
    });

    renderPanel();
    expect(await screen.findByTestId('ask-review-body')).toHaveProperty('textContent', 'Text the reviewer is holding.');
    fireEvent.click(screen.getByTestId('ask-accept'));
    expect(await screen.findByTestId('ask-superseded')).toBeTruthy();
    await waitFor(() =>
      expect(screen.getByTestId('ask-review-body').textContent).toBe('Text from the later run.'),
    );
    expect(fetchSpy.mock.calls.some((call) => String(call[0]).includes('/accept'))).toBe(false);
  });

  it('treats a 409 superseded accept as a review refresh', async () => {
    const shown = draft({ draftId: 'aid-old', body: 'Text the reviewer is holding.' });
    const next = draft({ draftId: 'aid-new', body: 'Text from the later run.' });
    let showNext = false;
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? 'GET').toUpperCase();
      if (url.includes('/api/ai/settings')) return json(SETTINGS);
      if (url.includes('/api/ai/generations')) return json([]);
      if (url.includes('/accept')) {
        showNext = true;
        return json({ detail: 'This draft was superseded by a later run.' }, 409);
      }
      if (url.includes('/api/ai/drafts?') && method === 'GET') return json(showNext ? [next] : [shown]);
      if (url.includes('/api/ai/drafts/aid-old') && method === 'GET') return json(shown);
      return json({});
    });

    renderPanel();
    expect(await screen.findByTestId('ask-review-body')).toHaveProperty('textContent', 'Text the reviewer is holding.');
    fireEvent.click(screen.getByTestId('ask-accept'));
    await waitFor(() => expect(screen.getByTestId('ask-review-body').textContent).toBe('Text from the later run.'));
    const accepts = fetchSpy.mock.calls.filter((call) => String(call[0]).includes('/accept'));
    expect(accepts).toHaveLength(1);
    expect(String(accepts[0][0])).toContain('aid-old');
    expect(accepts.some((call) => String(call[0]).includes('aid-new'))).toBe(false);
  });

  it('opens AI settings from the panel without a provider form in the drawer', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/ai/settings')) return json(SETTINGS);
      if (url.includes('/api/ai/generations') || url.includes('/api/ai/drafts')) return json([]);
      return json({});
    });
    const onOpenSettings = vi.fn();
    renderPanel(true, onOpenSettings);
    fireEvent.click(await screen.findByRole('button', { name: 'Settings' }));
    expect(onOpenSettings).toHaveBeenCalledOnce();
    expect(screen.queryByRole('button', { name: 'Save AI settings' })).toBeNull();
  });

  it('sends every section mode when the open section changes', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/ai/settings')) return json(SETTINGS);
      if (url.includes('/api/ai/generations') || url.includes('/api/ai/drafts')) return json([]);
      return json({});
    });

    renderPanel();
    fireEvent.click(await screen.findByRole('radio', { name: 'Manual' }));
    await waitFor(() => expect(puts(fetchSpy).length).toBe(1));
    const modeBody = puts(fetchSpy)[0] as { sectionModes: Record<string, string>; sectionInstructions?: unknown };
    expect(Object.keys(modeBody.sectionModes).sort()).toEqual([
      'EXECUTIVE_SUMMARY',
      'EXPOSURE_TIV',
      'KEY_TERMS',
      'LINE_SIZING',
      'LOSS_EXPERIENCE',
      'STRUCTURE_PRICING',
    ]);
    expect(modeBody.sectionModes.EXECUTIVE_SUMMARY).toBe('MANUAL');
    expect(modeBody.sectionModes.EXPOSURE_TIV).toBe('DRAFT_ON_RENEWAL');
    expect(modeBody).not.toHaveProperty('sectionInstructions');
  });

  it('labels a data-only answer and prints the server delta percent', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? 'GET').toUpperCase();
      if (url.includes('/api/ai/settings')) return json(SETTINGS);
      if (url.includes('/api/ai/generations') || url.includes('/api/ai/drafts')) return json([]);
      if (url.includes('/api/ai/ask') && method === 'POST') {
        return json({
          programmeId: 'prog-new',
          section: 'EXECUTIVE_SUMMARY',
          scope: 'programme',
          question: 'What changed?',
          headline: 'No provider response',
          answer: 'Sourced fallback. No provider response was available.\nLimit moved.',
          sourcedFallback: true,
          providerUsed: 'DATA_SYNTHESIS',
          modelUsed: '',
          sources: [
            {
              id: 'contract.limit',
              label: 'Limit',
              detail: 'Limit: USD 50m versus USD 40m. Change USD 10m (25%). Source contract.limit.',
            },
          ],
          comparison: COMPARISON,
          generatedAt: '2026-12-12T13:00:00+00:00',
          wroteNote: false,
        });
      }
      return json({});
    });

    renderPanel();
    fireEvent.change(await screen.findByLabelText('Question'), { target: { value: 'What changed?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }));
    expect(await screen.findByTestId('ask-fallback')).toBeTruthy();
    expect(screen.getByTestId('ask-answer').textContent).toContain('Sourced fallback. No provider response was available.');
    expect(screen.getByTestId('ask-source-detail').textContent).toContain(
      'Limit: USD 50m versus USD 40m. Change USD 10m (25%). Source contract.limit.',
    );
    expect(screen.getByText('USD 100m')).toBeTruthy();
    expect(screen.getByText(/relative\s+\+9\.1364%/)).toBeTruthy();
  });

  it('keeps an imported instruction local until it is saved', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/ai/settings')) return json(SETTINGS);
      if (url.includes('/api/ai/generations') || url.includes('/api/ai/drafts')) return json([]);
      return json({});
    });

    renderPanel();
    const input = await screen.findByLabelText('Import Markdown');
    const file = new File(['Lead with the Gulf.'], 'instruction.md', { type: 'text/markdown' });
    Object.defineProperty(file, 'text', { value: () => Promise.resolve('Lead with the Gulf.') });
    fireEvent.change(input, { target: { files: [file] } });
    await waitFor(() => expect(screen.getByLabelText('Section instruction')).toHaveProperty('value', 'Lead with the Gulf.'));
    expect(puts(fetchSpy)).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: 'Save instruction' }));
    await waitFor(() => expect(puts(fetchSpy).length).toBe(1));
    const body = puts(fetchSpy)[0] as { sectionInstructions: Record<string, string> };
    expect(body.sectionInstructions.EXECUTIVE_SUMMARY).toBe('Lead with the Gulf.');
    expect(body.sectionInstructions.EXPOSURE_TIV).toBe('Lead with Florida.');
    expect(body).not.toHaveProperty('sectionModes');
  });

  it('opens the section whose renewal draft just became ready', async () => {
    const ready = draft({
      draftId: 'aid-exposure',
      section: 'EXPOSURE_TIV',
      category: 'MODELING',
      body: 'Exposure draft from the renewal.',
      headline: 'Exposure and TIV against the prior bound programme',
    });
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? 'GET').toUpperCase();
      if (url.includes('/api/ai/settings')) return json(SETTINGS);
      if (url.includes('/api/ai/generations')) {
        return json([
          {
            generationId: 'aig-exposure',
            programmeId: 'prog-new',
            section: 'EXPOSURE_TIV',
            trigger: 'RENEWAL',
            state: 'READY',
            draftId: 'aid-exposure',
            startedAt: '2026-12-12T13:00:00+00:00',
            finishedAt: '2026-12-12T13:00:08+00:00',
          },
        ]);
      }
      if (url.includes('/api/ai/drafts/aid-exposure')) return json(ready);
      if (url.includes('/api/ai/drafts?') && method === 'GET') return json([]);
      return json({});
    });

    renderPanel();
    expect(await screen.findByTestId('ask-review-body')).toHaveProperty('textContent', 'Exposure draft from the renewal.');
    expect(screen.getByLabelText('Notes section')).toHaveProperty('value', 'EXPOSURE_TIV');
  });

  it('leaves a discarded generation on the draft that is already pending', async () => {
    const manual = draft({
      draftId: 'aid-manual',
      body: 'Manual draft that must stay.',
      trigger: 'MANUAL',
    });
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/ai/settings')) return json(SETTINGS);
      if (url.includes('/api/ai/generations')) return json([generation('DISCARDED', null)]);
      if (url.includes('/api/ai/drafts?')) return json([manual]);
      if (url.includes('/api/ai/drafts/aid-manual')) return json(manual);
      return json({});
    });

    renderPanel();
    expect(await screen.findByTestId('ask-review-body')).toHaveProperty('textContent', 'Manual draft that must stay.');
    expect(screen.queryByTestId('ask-generating')).toBeNull();
    expect(screen.getByTestId('ask-accept')).toBeTruthy();
  });
});
