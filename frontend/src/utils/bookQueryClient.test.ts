import { QueryObserver } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';
import { BookQueryClient, RESULTS_OF_THE_BOOK } from './bookQueryClient';

const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
const stale = (qc: BookQueryClient, key: unknown[]) => qc.getQueryState(key)?.isInvalidated;

describe('a saved deal', () => {
  it.each(['contracts', 'portfolio'])('marks every stored result of the book as out of date (%s)', async (changed) => {
    const qc = new BookQueryClient();
    const keys = [...RESULTS_OF_THE_BOOK, 'deal-analytics'].map((k) => [k, 'deal-1', { view: 'ADJUSTED' }]);
    for (const key of [...keys, ['contracts'], ['exposureHurricanes', 1900]]) qc.setQueryData(key, 'old');
    await qc.invalidateQueries({ queryKey: [changed] });
    await settle();
    for (const key of keys) expect(stale(qc, key), String(key[0])).toBe(true);
    expect(stale(qc, ['exposureHurricanes', 1900])).toBe(false);
  });

  it('leaves the results alone when something else changes', async () => {
    const qc = new BookQueryClient();
    qc.setQueryData(['optimizerCandidates'], 'old');
    await qc.invalidateQueries({ queryKey: ['simSets'] });
    await settle();
    expect(stale(qc, ['optimizerCandidates'])).toBe(false);
  });

  it('fetches what is on screen once, also when the page asks for it too, and never Deal Analytics', async () => {
    const qc = new BookQueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
    const portfolio = vi.fn(async () => { await settle(); return 'new'; });
    const baseline = vi.fn(async () => 'new');
    const analytics = vi.fn(async () => 'new');
    const stop = ([['portfolio', portfolio], ['optimizerBaseline', baseline], ['deal-analytics', analytics]] as const).map(
      ([key, queryFn]) => {
        qc.setQueryData([key], 'old');
        return new QueryObserver(qc, { queryKey: [key], queryFn }).subscribe(() => {});
      },
    );
    void qc.invalidateQueries({ queryKey: ['contracts'] });
    void qc.invalidateQueries({ queryKey: ['portfolio'] });
    await settle();
    await settle();
    expect(portfolio).toHaveBeenCalledTimes(1);
    expect(baseline).toHaveBeenCalledTimes(1);
    expect(analytics).not.toHaveBeenCalled();
    expect(stale(qc, ['deal-analytics'])).toBe(true);
    expect(qc.getQueryData(['portfolio'])).toBe('new');
    stop.forEach((off) => off());
  });
});
