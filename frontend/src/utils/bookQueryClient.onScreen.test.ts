import { QueryObserver } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';
import { BookQueryClient } from './bookQueryClient';

const settle = (ms = 5) => new Promise((resolve) => setTimeout(resolve, ms));

describe('a page on screen that asked before the save was done', () => {
  it.each([
    ['contracts', 'first load'], ['optimizerCandidates', 'first load'], ['deal-analytics', 'first load'],
    ['contracts', 'older figures shown'], ['optimizerCandidates', 'older figures shown'], ['deal-analytics', 'older figures shown'],
  ])('asks once more and ends on the new figures (%s, %s)', async (key, start) => {
    const qc = new BookQueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
    if (start !== 'first load') qc.setQueryData([key, 'deal-1'], 'older');
    const answers = ['before the save', 'after the save', 'asked too often'];
    const queryFn = vi.fn(async () => {
      const answer = answers.shift();
      await settle(30);
      return answer;
    });
    const page = new QueryObserver(qc, { queryKey: [key, 'deal-1'], queryFn, refetchOnMount: 'always' });
    const leave = page.subscribe(() => {});
    await settle(10);
    expect(queryFn).toHaveBeenCalledTimes(1);
    void qc.invalidateQueries({ queryKey: ['contracts'] });
    void qc.invalidateQueries({ queryKey: ['portfolio'] });
    await settle(80);
    expect(page.getCurrentResult()).toMatchObject({ data: 'after the save', fetchStatus: 'idle', status: 'success' });
    expect(queryFn).toHaveBeenCalledTimes(2);
    leave();
  });
});
