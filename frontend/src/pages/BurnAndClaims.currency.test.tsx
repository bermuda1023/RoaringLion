// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { BurnAndClaims } from './BurnAndClaims';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it('asks for the deal’s own region keys and logs a claim in the deal’s currency', async () => {
  const calls: { url: string; method: string; body: any }[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) : undefined;
      calls.push({ url: String(input), method: init?.method ?? 'GET', body });
      return new Response(JSON.stringify([]), { status: 200 });
    }),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <BurnAndClaims
        programme={{
          programmeId: 'prog-gbp',
          cedentName: 'C',
          programmeName: 'Sterling deal',
          currency: 'GBP',
          regionPerils: ['US-AL-WS'],
        } as any}
      />
    </QueryClientProvider>,
  );
  await waitFor(() =>
    expect(calls.some((c) => c.url.endsWith('/api/burn-cost/region-perils?programmeId=prog-gbp'))).toBe(true),
  );
  fireEvent.click(screen.getByRole('button', { name: /Live Claims Ledger/ }));
  const amount = await screen.findByLabelText('Claim ground-up loss');
  expect(amount.getAttribute('placeholder')).toBe('Loss (GBP M)');
  fireEvent.change(screen.getByPlaceholderText('Claim No'), { target: { value: 'C-1' } });
  fireEvent.change(screen.getByPlaceholderText('Event Name'), { target: { value: 'Storm' } });
  fireEvent.change(amount, { target: { value: '40' } });
  fireEvent.click(screen.getByRole('button', { name: '+ Log Claim Advice' }));
  await waitFor(() => {
    const posted = calls.find((c) => c.method === 'POST' && c.url.endsWith('/api/claims'));
    expect(posted?.body).toMatchObject({ groundUpLoss: 40, currency: 'GBP', regionPerilKey: 'US-AL-WS' });
  });
});
