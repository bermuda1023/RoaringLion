import { QueryClient, type InvalidateOptions, type InvalidateQueryFilters } from '@tanstack/react-query';

/**
 * Results that are worked out from the saved contracts. A page keeps them for minutes, some for as
 * long as the tab is open, so a save that forgets one of them leaves old figures on that page.
 */
export const RESULTS_OF_THE_BOOK = [
  'programmes',
  'portfolio',
  'contractDossier',
  'contractLayers',
  'dagEval',
  'dagEvalModel',
  'nodeYelt',
  'optimizerCandidates',
  'optimizerBaseline',
  'optimizer-tail-view',
  'businessPlan',
  'businessPlanVariance',
] as const;

/** A page that changed the book marks one of these as out of date. */
const THE_BOOK_CHANGED = ['contracts', 'portfolio'];

/**
 * The app's query client. A save that changes the book (a deal, a loss table, the fund settings)
 * marks `['contracts']` or `['portfolio']` as out of date. This client then does the same for
 * everything worked out from the book, so no page has to list it all.
 *
 * Only what is on screen is fetched again. It runs once, after the page's own calls, and joins a
 * fetch those have started, so nothing is asked for twice. Deal Analytics is heavy and the pages
 * that show it choose when to fetch it: it is only marked, and is fetched when it is next opened.
 */
export class BookQueryClient extends QueryClient {
  private marking = false;

  override invalidateQueries<TTaggedQueryKey extends readonly unknown[] = readonly unknown[]>(
    filters?: InvalidateQueryFilters<TTaggedQueryKey>,
    options?: InvalidateOptions,
  ): Promise<void> {
    const done = super.invalidateQueries(filters, options);
    const key = filters?.queryKey;
    if (!this.marking && key?.length === 1 && THE_BOOK_CHANGED.includes(String(key[0]))) {
      this.marking = true;
      queueMicrotask(() => {
        this.marking = false;
        for (const result of RESULTS_OF_THE_BOOK) {
          void super.invalidateQueries({ queryKey: [result] }, { cancelRefetch: false });
        }
        void super.invalidateQueries({ queryKey: ['deal-analytics'], refetchType: 'none' });
      });
    }
    return done;
  }
}
