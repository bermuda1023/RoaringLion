// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AskKrakenWidget } from './AskKrakenWidget';

const PROGRAMME = {
  programmeId: 'prog-farmers-us-27',
  cedentName: 'Farmers Group',
  programmeName: 'US Wind Occ + Agg Tower',
  renewalPeriod: 'J27',
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function renderWidget() {
  return render(<AskKrakenWidget programme={PROGRAMME} pageKey="cms" onOpenSource={() => undefined} />);
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('Ask Kraken widget', () => {
  it('stays a closed launcher and does not fetch until a question is sent', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(json({}));
    renderWidget();
    const launcher = screen.getByRole('button', { name: 'Ask Kraken' });
    expect(launcher.getAttribute('aria-expanded')).toBe('false');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(fetchSpy).not.toHaveBeenCalled();

    fireEvent.click(launcher);
    expect(screen.getByRole('dialog', { name: 'Ask Kraken' })).toBeTruthy();
    expect(document.body.dataset.askOpen).toBeUndefined();
    expect(screen.queryByRole('button', { name: 'Save AI settings' })).toBeNull();
    expect(screen.queryByLabelText('Notes section')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Save instruction' })).toBeNull();
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it('asks about the open programme and shows a data-only answer', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? 'GET').toUpperCase();
      if (url.includes('/api/ai/ask') && method === 'POST') {
        return json({
          programmeId: 'prog-farmers-us-27',
          section: 'LINE_SIZING',
          scope: 'programme',
          question: 'what is our line size for Farmers',
          headline: 'Farmers Group — US Wind Occ + Agg Tower line and portfolio contribution',
          answer: 'Data-only answer. No provider is configured, so these figures come from stored platform records.\nLine size USD 85m.',
          sourcedFallback: true,
          providerUsed: 'DATA_SYNTHESIS',
          modelUsed: 'actuarial-deterministic-v1',
          sources: [
            {
              id: 'contract.limit',
              label: 'Limit',
              detail: 'Farmers Group — US Wind Occ + Agg Tower: USD 85m. Source contract.limit.',
            },
          ],
          comparison: { currentProgrammeId: 'prog-farmers-us-27', comparable: false },
          generatedAt: '2026-12-12T13:00:00+00:00',
          wroteNote: false,
        });
      }
      return json({});
    });

    renderWidget();
    fireEvent.click(screen.getByRole('button', { name: 'Ask Kraken' }));
    fireEvent.change(screen.getByLabelText('Question'), { target: { value: 'what is our line size for Farmers' } });
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }));

    expect(await screen.findByTestId('ask-fallback')).toBeTruthy();
    expect(screen.getByTestId('ask-answer').textContent).toContain('Data-only answer. No provider is configured');
    expect(screen.getByTestId('ask-answer').textContent).toContain('USD 85m');
    expect(screen.getByTestId('ask-source-detail').textContent).toContain('Source contract.limit.');
    await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
    const post = fetchSpy.mock.calls.find((call) => String(call[0]).includes('/api/ai/ask'));
    const body = JSON.parse(String((post?.[1] as RequestInit).body));
    expect(body.question).toBe('what is our line size for Farmers');
    expect(body.contextProgrammeId).toBe('prog-farmers-us-27');
    expect(body.programmeId).toBe('prog-farmers-us-27');
    expect(body.screen).toBe('cms');
    expect(body.section).toBeUndefined();
  });

  it('sends the screen and leaves the programme empty when none is open', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      json({
        programmeId: 'unresolved',
        section: 'EXECUTIVE_SUMMARY',
        scope: 'book',
        question: 'what is on the book',
        headline: 'Ask Kraken',
        answer: 'No programme is open.',
        sourcedFallback: true,
        providerUsed: 'DATA_SYNTHESIS',
        modelUsed: 'actuarial-deterministic-v1',
        sources: [],
        comparison: { currentProgrammeId: 'unresolved', comparable: false },
        generatedAt: '2026-12-12T13:00:00+00:00',
        wroteNote: false,
      }),
    );
    render(
      <AskKrakenWidget programme={null} pageKey="optimizer" screen="optimizer/portfolio" onOpenSource={() => undefined} />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Ask Kraken' }));
    fireEvent.change(screen.getByLabelText('Question'), { target: { value: 'what is on the book' } });
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }));
    await screen.findByTestId('ask-answer');
    const post = fetchSpy.mock.calls.find((call) => String(call[0]).includes('/api/ai/ask'));
    const body = JSON.parse(String((post?.[1] as RequestInit).body));
    expect(body.screen).toBe('optimizer/portfolio');
    expect(body.programmeId).toBeUndefined();
    expect(body.contextProgrammeId).toBeUndefined();
  });
});
