// @vitest-environment jsdom
import { QueryClientProvider, useQuery } from '@tanstack/react-query';
import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import type { HealthStatus } from '../types/contracts';
import { useBookCountSync } from './bookCountSync';
import { BookQueryClient } from './bookQueryClient';

/** In short steps, because React holds renders back until each step ends. */
const wait = async (ms: number) => {
  for (let left = ms; left > 0; left -= 10) await act(() => new Promise((resolve) => setTimeout(resolve, 10)));
};

/** A server whose optimizer answer is slower than the lists, and a page that shows it. */
function setUp(deals: number) {
  const server = { deals, asked: { programmes: 0, optimizer: 0, health: 0 } };
  const answer = async <T,>(ms: number, value: () => T): Promise<T> => {
    await new Promise((resolve) => setTimeout(resolve, ms));
    return value();
  };
  const list = () => Array.from({ length: server.deals }, (_, i) => i);
  function Page() {
    const programmes = useQuery({ queryKey: ['programmes'], queryFn: () => (server.asked.programmes++, answer(5, list)) });
    const health = useQuery({
      queryKey: ['health'],
      queryFn: () => (server.asked.health++, answer(5, () => ({ programmesLoaded: server.deals }) as HealthStatus)),
    });
    useBookCountSync(programmes, health);
    const optimizer = useQuery({ queryKey: ['optimizerCandidates'], queryFn: () => (server.asked.optimizer++, answer(60, list)) });
    return <div data-testid="page">{optimizer.data ? `${optimizer.data.length} deals` : 'Loading deals…'}</div>;
  }
  const qc = new BookQueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
  qc.setQueryData(['contracts'], list());
  render(<QueryClientProvider client={qc}><Page /></QueryClientProvider>);
  return { qc, server };
}
const shown = () => screen.getByTestId('page').textContent;

describe('deal counts on this tab and on the server', () => {
  afterEach(() => cleanup());

  it('settles after a renewal, although the count read last is the old one', async () => {
    const { qc, server } = setUp(3);
    await wait(20);
    server.deals = 4;
    await act(async () => {
      void qc.invalidateQueries({ queryKey: ['contracts'] });
      void qc.invalidateQueries({ queryKey: ['programmes'] });
    });
    await wait(250);
    expect(shown()).toBe('4 deals');
    expect(server.asked).toEqual({ programmes: 2, optimizer: 2, health: 2 });
    const before = { ...server.asked };
    await wait(150);
    expect(server.asked).toEqual(before);
  });

  it('brings the lists in step once when a deal was added elsewhere', async () => {
    const { qc, server } = setUp(3);
    await wait(100);
    server.deals = 4;
    await act(async () => void qc.invalidateQueries({ queryKey: ['health'] }));
    await wait(250);
    expect(shown()).toBe('4 deals');
    expect(server.asked).toEqual({ programmes: 2, optimizer: 2, health: 2 });
  });
});

describe('saves that follow each other closely', () => {
  afterEach(() => cleanup());

  it('do not keep a slow page loading for ever', async () => {
    const { qc } = setUp(3);
    for (let i = 0; i < 8; i++) {
      await wait(20);
      await act(async () => void qc.invalidateQueries({ queryKey: ['portfolio'] }));
    }
    expect(shown()).toBe('3 deals');
  });
});
