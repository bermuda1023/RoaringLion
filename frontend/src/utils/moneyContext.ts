import { createContext, useContext } from 'react';
import { moneyIn, type MoneyFormat } from './format';

/**
 * Currency of the book shown on a page with many nested tables and charts. The page sets it once
 * from the API response. Without a provider amounts keep the dollar sign.
 */
export const BookCurrency = createContext<string | undefined>(undefined);

export function useBookMoney(): MoneyFormat {
  return moneyIn(useContext(BookCurrency));
}
