/**
 * Synthetic decisions for the homepage tour.
 * Figures are illustrative. They are not a client book and they are not the kernel.
 */

export type TourScene = 'structuring' | 'portfolio' | 'optimizer';

export type OptimizerAim = 'profit' | 'tail' | 'collateral';

export interface OptimizerRow {
  line: number;
  profit: number;
  tail: number;
  perTail: number;
  collateral: number;
}

export const OPTIMIZER_ROWS: readonly OptimizerRow[] = [
  { line: 20, profit: 14.2, tail: 48, perTail: 0.296, collateral: 9.1 },
  { line: 45, profit: 27.4, tail: 79, perTail: 0.347, collateral: 11.4 },
  { line: 60, profit: 33.1, tail: 102, perTail: 0.325, collateral: 12.6 },
  { line: 100, profit: 46.0, tail: 168, perTail: 0.274, collateral: 10.2 },
];

export const OPTIMIZER_AIMS: readonly { id: OptimizerAim; label: string; pick: number; because: string }[] = [
  {
    id: 'profit',
    label: 'Expected profit',
    pick: 100,
    because: 'Expected profit keeps rising through a full line, so the recommendation matches the signed 100 percent.',
  },
  {
    id: 'tail',
    label: 'Profit per 1-in-250 tail',
    pick: 45,
    because: 'Profit per unit of 1-in-250 tail peaks at 45 percent. The signed line stays 100 percent until you change it.',
  },
  {
    id: 'collateral',
    label: 'Return on collateral',
    pick: 60,
    because: 'Return on trust collateral peaks at 60 percent of the limit. Taking the rest of the line dilutes it.',
  },
];

export interface PortfolioSide {
  id: 'gross' | 'net';
  label: string;
  tvar: number;
  returnOnTail: number;
  profit: number;
}

/** A fictional book. Net is the same book after one synthetic hedge. */
export const PORTFOLIO: readonly PortfolioSide[] = [
  { id: 'gross', label: 'Without hedges', tvar: 171, returnOnTail: 34.8, profit: 51.1 },
  { id: 'net', label: 'With hedges', tvar: 140, returnOnTail: 36.4, profit: 42.8 },
];

export const HEDGE_PREMIUM = 8.3;

export const PORTFOLIO_CURVE: readonly { period: number; gross: number; net: number }[] = [
  { period: 10, gross: 22, net: 22 },
  { period: 25, gross: 41, net: 38 },
  { period: 50, gross: 68, net: 58 },
  { period: 100, gross: 112, net: 96 },
  { period: 250, gross: 171, net: 140 },
  { period: 500, gross: 240, net: 198 },
];

export function portfolioDecision(): string {
  const gross = PORTFOLIO[0];
  const net = PORTFOLIO[1];
  const lift = (net.returnOnTail - gross.returnOnTail).toFixed(1);
  const saved = gross.tvar - net.tvar;
  return `Buy the hedge. Return on 1-in-250 tail rises ${lift} points and the tail falls ${saved} million, against ${HEDGE_PREMIUM.toFixed(1)} million of premium.`;
}
