// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { NoteDraft } from '../ai/types';
import { NoteDraftReview } from './NoteDraftReview';

function draft(overrides: Partial<NoteDraft> & Pick<NoteDraft, 'draftId' | 'section' | 'body'>): NoteDraft {
  return {
    programmeId: 'p1',
    category: 'UNDERWRITING',
    scope: 'programme',
    status: 'PENDING_REVIEW',
    sourcedFallback: false,
    question: '',
    headline: '',
    sources: [],
    comparison: { comparable: false },
    provider: 'GROK',
    model: 'grok-4',
    trigger: 'FILES',
    createdAt: '2026-12-13T12:00:00Z',
    updatedAt: '2026-12-13T12:00:00Z',
    ...overrides,
  };
}

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });
}

function renderReview() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <NoteDraftReview programmeId="p1" />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('Note draft review', () => {
  it('keeps an unsaved edit when another section is saved', async () => {
    const summary = draft({ draftId: 'draft-a', section: 'EXECUTIVE_SUMMARY', body: 'Server summary' });
    const terms = draft({ draftId: 'draft-b', section: 'KEY_TERMS', body: 'Server terms' });
    let rows = [summary, terms];

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (method === 'PATCH' && url.includes('draft-a')) {
        const body = JSON.parse(String(init?.body)) as { body: string };
        rows = [{ ...summary, body: body.body }, terms];
        return json(rows[0]);
      }
      if (url.includes('/api/ai/drafts')) return json(rows);
      return json({});
    });

    renderReview();
    const termsBox = (await screen.findByLabelText('Key terms draft')) as HTMLTextAreaElement;
    fireEvent.change(termsBox, { target: { value: 'Local terms edit' } });
    const summaryCard = screen.getByTestId('note-draft-EXECUTIVE_SUMMARY');
    fireEvent.click(within(summaryCard).getByRole('button', { name: 'Save draft' }));
    await waitFor(() => expect(screen.getByLabelText('Executive summary draft')).toHaveProperty('value', 'Server summary'));
    expect((screen.getByLabelText('Key terms draft') as HTMLTextAreaElement).value).toBe('Local terms edit');
  });

  it('shows a data-only draft when the provider did not write the text', async () => {
    const fallback = draft({
      draftId: 'draft-fallback',
      section: 'EXECUTIVE_SUMMARY',
      body: 'Sourced fallback.',
      sourcedFallback: true,
      provider: 'DATA_SYNTHESIS',
      model: 'actuarial-deterministic-v1',
    });
    const written = draft({ draftId: 'draft-written', section: 'KEY_TERMS', body: 'From the submission.' });
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => json([fallback, written]));

    renderReview();
    const banner = await screen.findByTestId('note-fallback-EXECUTIVE_SUMMARY');
    expect(banner.textContent).toContain('Data-only draft. A provider did not write this text.');
    expect(screen.queryByTestId('note-provider-EXECUTIVE_SUMMARY')).toBeNull();
    expect(screen.getByTestId('note-provider-KEY_TERMS').textContent).toContain('GROK');
    expect(screen.getByTestId('note-provider-KEY_TERMS').textContent).toContain('grok-4');
  });
});
