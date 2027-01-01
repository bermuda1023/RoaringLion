import {
  QueryClient,
  type InvalidateOptions,
  type InvalidateQueryFilters,
  type QueryClientConfig,
} from '@tanstack/react-query';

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
  'exposureDetail',
  'exposurePortfolio',
  'exposurePortfolioGeo',
  'portfolioSnapshotInfo',
  'inwards-retro-points',
  'retro-market-curves',
  'layerElBlends',
  'layerPerilFits',
  'layerPerilCatEl',
  'pricingBindings',
] as const;

/** Heavy ones: only marked, and fetched when next opened. */
const FETCHED_WHEN_OPENED = ['deal-analytics', 'model-yoy-ep'];

/** A page that changed the book marks one of these as out of date. */
const THE_BOOK_CHANGED = ['contracts', 'portfolio'];

/**
 * The app's query client. A save that changes the book (a deal, a loss table, the fund settings)
 * marks `['contracts']` or `['portfolio']` as out of date. This client then does the same for
 * everything worked out from the book, so no page has to list it all.
 *
 * Only what is on screen is fetched again. It runs once, after the page's own calls, and joins a
 * fetch those have started, so nothing is asked for twice. Deal Analytics and the year-on-year
 * comparison are heavy and the pages that show them choose when to fetch them.
 */
export class BookQueryClient extends QueryClient {
  private marking = false;
  /** Queries whose fetch began in this turn of the event loop, so after the save. */
  private readonly justAsked = new Set<string>();
  /** Queries on screen whose fetch began before the save: ask once more when the answer is in. */
  private readonly askOnceMore = new Set<string>();

  constructor(config?: QueryClientConfig) {
    super(config);
    this.getQueryCache().subscribe((event) => {
      if (event.type !== 'updated') return;
      const { queryHash, queryKey } = event.query;
      if (event.action.type === 'fetch') {
        this.askOnceMore.delete(queryHash);
        this.justAsked.add(queryHash);
        setTimeout(() => this.justAsked.delete(queryHash), 0);
      } else if (event.action.type === 'success' && this.askOnceMore.delete(queryHash)) {
        queueMicrotask(() => void super.invalidateQueries({ queryKey, exact: true }));
      }
    });
  }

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
        this.noteLateAnswers('contracts');
        for (const result of RESULTS_OF_THE_BOOK) this.mark(result);
        for (const result of FETCHED_WHEN_OPENED) this.mark(result, 'none');
      });
    }
    return done;
  }

  private mark(result: string, refetchType?: 'none'): void {
    this.noteLateAnswers(result);
    void super
      .cancelQueries({ queryKey: [result], type: 'inactive' })
      .then(() => super.invalidateQueries({ queryKey: [result], refetchType }, { cancelRefetch: false }));
  }

  /**
   * An answer asked for before the save must not count as fresh. It is not dropped: saves that
   * follow each other closely would then keep a page loading for ever.
   */
  private noteLateAnswers(result: string): void {
    for (const query of this.getQueryCache().findAll({ queryKey: [result], type: 'active', fetchStatus: 'fetching' })) {
      if (!this.justAsked.has(query.queryHash)) this.askOnceMore.add(query.queryHash);
    }
  }
}
