/**
 * Keys that would pin the open account, book, fund, or page in the browser.
 * The desk must not read or write them. A reload starts with no programme selected.
 */
export const ACCOUNT_SELECTION_KEY = 'kraken-selected-account';
export const BOOK_SELECTION_KEY = 'kraken-selected-book';
export const FUND_SELECTION_KEY = 'kraken-selected-fund';
export const LAST_PAGE_KEY = 'kraken-last-page';

export const DESK_SELECTION_KEYS = [
  ACCOUNT_SELECTION_KEY,
  BOOK_SELECTION_KEY,
  FUND_SELECTION_KEY,
  LAST_PAGE_KEY,
] as const;

/** The programme clicked this visit, if that id is still in the API list. Otherwise none. */
export function openProgrammeId<T extends { programmeId: string }>(
  programmes: readonly T[] | undefined,
  sessionChoice: string | null,
): string {
  if (!sessionChoice || !programmes?.some((programme) => programme.programmeId === sessionChoice)) return '';
  return sessionChoice;
}
