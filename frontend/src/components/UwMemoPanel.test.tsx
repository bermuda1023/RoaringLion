// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { UwMemoPanel } from './UwMemoPanel';

const TITLES = [
  '1. Executive Summary',
  '2. Exposure & TIV Movement',
  '3. Loss Experience & Burn',
  '4. Structure, Pricing & EP Movement',
  '5. Key Terms, Exclusions & Concerns',
  '6. Recommendation & Line Sizing',
];

function memo(sections: Record<string, string> = {}) {
  return {
    programmeId: 'p1',
    sections: {
      executiveSummary: '',
      exposureTivMovement: '',
      lossExperienceBurn: '',
      structurePricingEp: '',
      keyTermsConcerns: '',
      recommendationLineSizing: '',
      ...sections,
    },
    provider: 'GEMINI',
    sourcesUsed: [],
    updatedBy: 'platform',
    updatedAt: '2026-12-13T12:00:00Z',
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function renderPanel() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <UwMemoPanel programmeId="p1" />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('Underwriting notes', () => {
  it('shows the six topic boxes and no separate section drafts', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/uw-memo')) return json(memo());
      return json({});
    });
    renderPanel();
    for (const title of TITLES) {
      expect(await screen.findByLabelText(title)).toBeTruthy();
    }
    expect(screen.queryByText('Section drafts')).toBeNull();
    expect(screen.getByTestId('refresh-notes')).toBeTruthy();
  });

  it('fills a topic from the refresh and leaves an irrelevant topic empty', async () => {
    let reads = 0;
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.includes('/api/ai/notes/refresh') && method === 'POST') {
        return json({
          programmeId: 'p1',
          draftIds: [],
          providerError: '',
          state: 'RUNNING',
          completed: 0,
          total: 2,
        });
      }
      if (url.includes('/api/ai/notes/refresh')) {
        reads += 1;
        if (reads < 2) {
          return json({
            programmeId: 'p1',
            draftIds: [],
            providerError: '',
            state: 'RUNNING',
            completed: 1,
            total: 2,
          });
        }
        return json({
          programmeId: 'p1',
          draftIds: ['d1'],
          providerError: '',
          state: 'DONE',
          completed: 2,
          total: 2,
        });
      }
      if (url.includes('/uw-memo')) {
        return json(memo({ executiveSummary: 'From the submission: Limit USD 40m.' }));
      }
      return json({});
    });
    renderPanel();
    fireEvent.click(await screen.findByTestId('refresh-notes'));
    expect(await screen.findByText('Refreshing… 0/2')).toBeTruthy();
    await waitFor(() => expect(screen.getByLabelText('1. Executive Summary')).toHaveProperty('value', 'From the submission: Limit USD 40m.'));
    expect((screen.getByLabelText('5. Key Terms, Exclusions & Concerns') as HTMLTextAreaElement).value).toBe('');
    expect(screen.queryByText(/Sourced fallback/)).toBeNull();
  });

  it('shows the provider error and keeps a box the user is editing', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.includes('/api/ai/notes/refresh') && method === 'POST') {
        return json({
          programmeId: 'p1',
          draftIds: [],
          providerError: 'HTTP 400: model overloaded [redacted]',
          state: 'DONE',
          completed: 1,
          total: 1,
        });
      }
      if (url.includes('/uw-memo')) {
        return json(memo({ executiveSummary: 'From the submission: Limit USD 40m.' }));
      }
      return json({});
    });
    renderPanel();
    const summary = (await screen.findByLabelText('1. Executive Summary')) as HTMLTextAreaElement;
    fireEvent.change(summary, { target: { value: 'Underwriter wrote this.' } });
    fireEvent.click(screen.getByTestId('refresh-notes'));
    expect((await screen.findByTestId('uw-memo-refresh-error')).textContent).toContain('HTTP 400: model overloaded [redacted]');
    expect((screen.getByLabelText('1. Executive Summary') as HTMLTextAreaElement).value).toBe('Underwriter wrote this.');
    expect(screen.queryByText(/Sourced fallback/)).toBeNull();
  });
});
