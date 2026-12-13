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

const SUMMARY = [
  '- **Limit:** USD 40m.',
  '',
  '| Layer | ROL |',
  '| --- | --- |',
  '| 1 xs 10 | 12% |',
  '',
  '<script>alert(1)</script>',
].join('\n');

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
  it('shows six formatted topic boxes and an empty state', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/uw-memo')) return json(memo({ executiveSummary: SUMMARY }));
      return json({});
    });
    const { container } = renderPanel();
    for (const title of TITLES) {
      expect(await screen.findByLabelText(title)).toBeTruthy();
    }
    expect(screen.queryByText('Section drafts')).toBeNull();
    expect(screen.getByTestId('refresh-notes')).toBeTruthy();
    expect(screen.getByText('Limit:').tagName).toBe('STRONG');
    expect(screen.getByRole('columnheader', { name: 'Layer' })).toBeTruthy();
    expect(screen.getByRole('cell', { name: '12%' })).toBeTruthy();
    expect(container.querySelector('script')).toBeNull();
    expect(container.innerHTML.toLowerCase()).not.toContain('<script');
    expect(screen.getByText(/<script>alert\(1\)<\/script>/)).toBeTruthy();
    expect(screen.getByTestId('uw-memo-empty-keyTermsConcerns').textContent).toContain('Slip wording');
    expect(screen.getByRole('button', { name: 'Add 5. Key Terms, Exclusions & Concerns' })).toBeTruthy();
  });

  it('fills a topic from the refresh and leaves an irrelevant topic empty', async () => {
    let reads = 0;
    let finished = false;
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
          total: 6,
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
            total: 6,
          });
        }
        finished = true;
        return json({
          programmeId: 'p1',
          draftIds: ['d1'],
          providerError: '',
          state: 'DONE',
          completed: 6,
          total: 6,
        });
      }
      if (url.includes('/uw-memo')) {
        return json(finished ? memo({ executiveSummary: SUMMARY }) : memo());
      }
      return json({});
    });
    const { container } = renderPanel();
    expect(await screen.findByTestId('uw-memo-empty-executiveSummary')).toBeTruthy();
    fireEvent.click(screen.getByTestId('refresh-notes'));
    expect((await screen.findByTestId('refresh-notes')).textContent).toContain('Refreshing notes...');
    expect(screen.getByTestId('refresh-notes').textContent).not.toMatch(/0\/6/);
    expect(screen.getByTestId('refresh-notes').textContent).not.toMatch(/0\/2/);
    expect(container.querySelector('.uw-memo-spinner')).toBeTruthy();
    expect(await screen.findByText('Refreshing notes... 1/6')).toBeTruthy();
    expect(screen.getByTestId('refresh-notes').textContent).not.toMatch(/0\/6/);
    await waitFor(() => expect(screen.getByText('Limit:')).toBeTruthy(), { timeout: 3000 });
    expect(screen.getByRole('cell', { name: '12%' })).toBeTruthy();
    expect(screen.getByTestId('uw-memo-empty-keyTermsConcerns')).toBeTruthy();
    expect(screen.queryByText(/Sourced fallback/)).toBeNull();
    await waitFor(() => expect(screen.getByTestId('refresh-notes').textContent).toBe('Refresh notes'));
  });

  it('edits with the toolbar, saves markdown, and cancel restores the box', async () => {
    const puts: unknown[] = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.includes('/uw-memo') && method === 'PUT') {
        const body = JSON.parse(String(init?.body)) as { sections: { executiveSummary: string } };
        puts.push(body);
        return json(memo({ executiveSummary: body.sections.executiveSummary }));
      }
      if (url.includes('/uw-memo')) return json(memo({ executiveSummary: '- **Limit:** USD 40m.' }));
      return json({});
    });
    renderPanel();
    fireEvent.click(await screen.findByRole('button', { name: 'Edit 1. Executive Summary' }));
    const box = (await screen.findByRole('textbox', { name: '1. Executive Summary markdown' })) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: 'Limit' } });
    const live = screen.getByRole('textbox', { name: '1. Executive Summary markdown' }) as HTMLTextAreaElement;
    live.focus();
    live.setSelectionRange(0, 5);
    expect(live.selectionStart).toBe(0);
    expect(live.selectionEnd).toBe(5);
    fireEvent.click(screen.getByRole('button', { name: 'Bold' }));
    await waitFor(() => expect(box.value).toBe('**Limit**'));
    box.setSelectionRange(box.value.length, box.value.length);
    fireEvent.click(screen.getByRole('button', { name: 'Insert table' }));
    await waitFor(() => expect(box.value).toContain('| --- | --- |'));
    fireEvent.click(screen.getByTestId('uw-memo-save'));
    await waitFor(() => expect(puts).toHaveLength(1));
    const saved = puts[0] as { sections: { executiveSummary: string } };
    expect(saved.sections.executiveSummary).toContain('**Limit**');
    expect(saved.sections.executiveSummary).toContain('| Item | Figure |');
    expect(await screen.findByText('Underwriting memo saved to database.')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Edit 1. Executive Summary' }));
    const again = screen.getByRole('textbox', { name: '1. Executive Summary markdown' }) as HTMLTextAreaElement;
    fireEvent.change(again, { target: { value: 'Discard me' } });
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('textbox', { name: '1. Executive Summary markdown' })).toBeNull();
    expect(screen.getByText('Limit').tagName).toBe('STRONG');
    expect(puts).toHaveLength(1);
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
        return json(memo({ executiveSummary: '- **Limit:** USD 40m.' }));
      }
      return json({});
    });
    renderPanel();
    fireEvent.click(await screen.findByRole('button', { name: 'Edit 1. Executive Summary' }));
    const summary = (await screen.findByRole('textbox', { name: '1. Executive Summary markdown' })) as HTMLTextAreaElement;
    fireEvent.change(summary, { target: { value: 'Underwriter wrote this.' } });
    fireEvent.click(screen.getByTestId('refresh-notes'));
    expect((await screen.findByTestId('uw-memo-refresh-error')).textContent).toContain('HTTP 400: model overloaded [redacted]');
    expect((screen.getByRole('textbox', { name: '1. Executive Summary markdown' }) as HTMLTextAreaElement).value).toBe('Underwriter wrote this.');
    expect(screen.queryByText(/Sourced fallback/)).toBeNull();
    expect(screen.queryByText(/0\/6/)).toBeNull();
  });
});
