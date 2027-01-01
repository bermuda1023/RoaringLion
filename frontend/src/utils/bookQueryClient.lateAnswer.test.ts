import { QueryObserver } from '@tanstack/react-query';
import { describe, expect, it } from 'vitest';
import { BookQueryClient } from './bookQueryClient';

const settle = (ms = 5) => new Promise((resolve) => setTimeout(resolve, ms));

describe('a result still being worked out when a deal is saved', () => {
  it.each(['deal-analytics', 'model-yoy-ep', 'optimizerCandidates', 'exposureDetail'])(
    'does not come back as fresh after the page was left (%s)',
    async (key) => {
      const qc = new BookQueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
      const answers = ['before the save', 'after the save'];
      const queryFn = async () => {
        const answer = answers.shift();
        await settle(30);
        return answer;
      };
      const leave = new QueryObserver(qc, { queryKey: [key, 'deal-1'], queryFn }).subscribe(() => {});
      await settle();
      leave();
      await qc.invalidateQueries({ queryKey: ['contracts'] });
      await settle(50);
      const back = new QueryObserver(qc, { queryKey: [key, 'deal-1'], queryFn });
      const leaveAgain = back.subscribe(() => {});
      await settle(50);
      expect(back.getCurrentResult().data).toBe('after the save');
      leaveAgain();
    },
  );
});
