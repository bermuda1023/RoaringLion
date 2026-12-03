/**
 * Keys that would pin the open account, book, fund, or page in the browser.
 * The desk must not read or write them. A reload takes its programme from the API.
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

/** Programme to show for this page load. A session click wins; otherwise the API's first row. */
export function programmeIdFromServer<T extends { programmeId: string }>(
  programmes: readonly T[] | undefined,
  sessionChoice: string | null,
): string {
  if (!programmes || programmes.length === 0) return '';
  if (sessionChoice && programmes.some((programme) => programme.programmeId === sessionChoice)) {
    return sessionChoice;
  }
  return programmes[0].programmeId;
}
