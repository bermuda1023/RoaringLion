/**
 * Synthetic tour figures. Every displayed return is profit divided by the
 * 1-in-250 tail, and every change is the difference of those derived values.
 * This is not a client book and it is not the kernel.
 */

export type TourScene = 'structuring' | 'portfolio' | 'optimizer';
export type OptimizerAim = 'profit' | 'tail' | 'collateral';

/** Fund accounting and the hedge that changes it. USD millions. */
export const BOOK_INPUTS = {
  inwardsPremium: 80,
  expectedLoss: 28.9,
  grossTvar250: 171,
  hedgePremium: 8.3,
  /** Cap on the loss the hedge takes. It binds from the 1-in-100 and through the tail. */
  tailCap: 31,
  capAttachment: 90,
} as const;

const CURVE_PERIODS = [10, 25, 50, 100, 250, 500] as const;

/** Share of the 1-in-250 tail at each return period. The 250 weight is 1. */
const TAIL_WEIGHT: Record<(typeof CURVE_PERIODS)[number], number> = {
  10: 0.18,
  25: 0.3,
  50: 0.42,
  100: 0.72,
  250: 1,
  500: 1.28,
};

export interface BookSide {
  id: 'gross' | 'net';
  label: string;
  profit: number;
  tvar250: number;
  /** Expected profit / 1-in-250 TVaR. */
  returnOnTail: number;
}

export interface BookResult {
  gross: BookSide;
  net: BookSide;
  hedgePremium: number;
  profitChange: number;
  tailChange: number;
  /** Percentage points, net minus gross. */
  returnLiftPoints: number;
}

export function round1(value: number): number {
  return Math.round(value * 10) / 10;
}

export function returnOnTail(profit: number, tvar250: number): number {
  return tvar250 > 0 ? profit / tvar250 : 0;
}

export function bookResult(): BookResult {
  const grossProfit = BOOK_INPUTS.inwardsPremium - BOOK_INPUTS.expectedLoss;
  const netProfit = grossProfit - BOOK_INPUTS.hedgePremium;
  const netTvar = BOOK_INPUTS.grossTvar250 - BOOK_INPUTS.tailCap;
  const grossReturn = returnOnTail(grossProfit, BOOK_INPUTS.grossTvar250);
  const netReturn = returnOnTail(netProfit, netTvar);
  return {
    gross: { id: 'gross', label: 'Without hedges', profit: grossProfit, tvar250: BOOK_INPUTS.grossTvar250, returnOnTail: grossReturn },
    net: { id: 'net', label: 'With hedges', profit: netProfit, tvar250: netTvar, returnOnTail: netReturn },
    hedgePremium: BOOK_INPUTS.hedgePremium,
    profitChange: netProfit - grossProfit,
    tailChange: netTvar - BOOK_INPUTS.grossTvar250,
    returnLiftPoints: round1(netReturn * 100) - round1(grossReturn * 100),
  };
}

export function grossTail(period: number): number {
  const weight = TAIL_WEIGHT[period as (typeof CURVE_PERIODS)[number]] ?? 1;
  return BOOK_INPUTS.grossTvar250 * weight;
}

/** Hedge recovery at one loss. The cap binds once the loss clears the attachment by the cap. */
export function hedgeRecovery(loss: number): number {
  return Math.min(BOOK_INPUTS.tailCap, Math.max(0, loss - BOOK_INPUTS.capAttachment));
}

export function netTail(period: number): number {
  const gross = grossTail(period);
  return gross - hedgeRecovery(gross);
}

export interface EpDelta {
  returnPeriod: number;
  probability: number;
  oepA: number;
  oepB: number;
  deltaOep: number;
  oepTvarA: number;
  oepTvarB: number;
  deltaOepTvar: number;
  aepA: number;
  aepB: number;
  deltaAep: number;
  aepTvarA: number;
  aepTvarB: number;
  deltaAepTvar: number;
}

/** A is with hedges, B is without. The plotted 1-in-250 AEP TVaR is the tail in the return. */
export function portfolioCurve(): EpDelta[] {
  return CURVE_PERIODS.map((period) => {
    const gross = grossTail(period);
    const net = netTail(period);
    const oepB = gross * 0.74;
    const oepA = net * 0.74;
    const aepB = gross * 0.86;
    const aepA = net * 0.86;
    return {
      returnPeriod: period,
      probability: 1 / period,
      oepA,
      oepB,
      deltaOep: oepA - oepB,
      oepTvarA: net,
      oepTvarB: gross,
      deltaOepTvar: net - gross,
      aepA,
      aepB,
      deltaAep: aepA - aepB,
      aepTvarA: net,
      aepTvarB: gross,
      deltaAepTvar: net - gross,
    };
  });
}

export function portfolioDecision(): string {
  const book = bookResult();
  const from = round1(book.gross.returnOnTail * 100).toFixed(1);
  const to = round1(book.net.returnOnTail * 100).toFixed(1);
  const lift = book.returnLiftPoints.toFixed(1);
  const saved = Math.abs(book.tailChange);
  return `Buy the hedge. Return on the 1-in-250 tail rises ${lift} points, from ${from} percent to ${to} percent, and the tail falls ${saved} million against ${book.hedgePremium.toFixed(1)} million of premium.`;
}

/** Participation in one synthetic layer. Shares are fractions of the limit. */
export const OPTIMIZER_MODEL = {
  limit: 160,
  premiumAtFull: 68,
  expectedLossAtFull: 20,
  lossExponent: 1.15,
  fixedExpense: 1.2,
  tailBase: 16,
  tailLoad: 152,
  tailExponent: 1.3,
  collateralBase: 55,
  collateralLoad: 260,
  collateralExponent: 1.4,
  signedLine: 100,
} as const;

export interface OptimizerPoint {
  line: number;
  share: number;
  premium: number;
  expectedLoss: number;
  profit: number;
  tail: number;
  perTail: number;
  collateral: number;
  collateralReturn: number;
}

export function evaluateLine(line: number): OptimizerPoint {
  const share = line / 100;
  const model = OPTIMIZER_MODEL;
  const premium = model.premiumAtFull * share;
  const expectedLoss = model.expectedLossAtFull * Math.pow(share, model.lossExponent);
  const profit = premium - expectedLoss - model.fixedExpense;
  const tail = model.tailBase + model.tailLoad * Math.pow(share, model.tailExponent);
  const collateral = model.collateralBase + model.collateralLoad * Math.pow(share, model.collateralExponent);
  return {
    line,
    share,
    premium,
    expectedLoss,
    profit,
    tail,
    perTail: returnOnTail(profit, tail),
    collateral,
    collateralReturn: returnOnTail(profit, collateral),
  };
}

export function optimizerGrid(): OptimizerPoint[] {
  const points: OptimizerPoint[] = [];
  for (let line = 8; line <= 100; line += 1) points.push(evaluateLine(line));
  return points;
}

export function peakLine(aim: OptimizerAim, points = optimizerGrid()): OptimizerPoint {
  const score = (point: OptimizerPoint) => {
    if (aim === 'profit') return point.profit;
    if (aim === 'tail') return point.perTail;
    return point.collateralReturn;
  };
  return points.reduce((best, point) => (score(point) > score(best) ? point : best));
}

export const OPTIMIZER_AIMS: readonly { id: OptimizerAim; label: string }[] = [
  { id: 'profit', label: 'Expected profit' },
  { id: 'tail', label: 'Profit per 1-in-250 tail' },
  { id: 'collateral', label: 'Return on collateral' },
];

export function optimizerDecision(aim: OptimizerAim): string {
  const pick = peakLine(aim);
  const signed = OPTIMIZER_MODEL.signedLine;
  return `Recommend ${pick.line} percent of the ${OPTIMIZER_MODEL.limit} million limit. Expected profit ${pick.profit.toFixed(1)} million and 1-in-250 tail ${pick.tail.toFixed(1)} million. The signed line stays ${signed} percent.`;
}
