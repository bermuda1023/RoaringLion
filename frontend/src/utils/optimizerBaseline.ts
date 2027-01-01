import type { ConstraintBaselineReadout } from '../types/contracts';
import { fmtNum, fmtPct, moneyIn } from './format';

export function formatBaselineCurrent(ev: ConstraintBaselineReadout, currency?: string): string {
  const { fmtMoneyM } = moneyIn(currency);
  switch (ev.unit) {
    case '$M':
      return fmtMoneyM(ev.currentValue, ev.currentValue >= 100 ? 0 : 1);
    case '%':
      return fmtPct(ev.currentValue, 1);
    case 'x':
      return `${fmtNum(ev.currentValue, 2)}×`;
    case 'ratio':
      return fmtNum(ev.currentValue, 3);
    default:
      return fmtNum(ev.currentValue, 2);
  }
}

export function formatBaselineTarget(ev: ConstraintBaselineReadout, currency?: string): string {
  const { fmtMoneyM } = moneyIn(currency);
  switch (ev.unit) {
    case '$M':
      return fmtMoneyM(ev.targetValue, ev.targetValue >= 100 ? 0 : 1);
    case '%':
      return fmtPct(ev.targetValue, 1);
    case 'x':
      return `${fmtNum(ev.targetValue, 2)}×`;
    case 'ratio':
      return fmtNum(ev.targetValue, 3);
    default:
      return fmtNum(ev.targetValue, 2);
  }
}

/** Headroom (PASS) or breach delta for display beside a constraint input. */
export function baselineHeadroomLabel(ev: ConstraintBaselineReadout, currency?: string): string {
  const { fmtMoneyM } = moneyIn(currency);
  const abs = Math.abs(ev.delta);
  if (ev.status === 'PASS') {
    if (ev.unit === '$M') return `+${fmtMoneyM(abs, 1)} headroom`;
    if (ev.unit === '%') return `+${fmtPct(abs, 1)} headroom`;
    if (ev.unit === 'x') return `+${fmtNum(abs, 2)}× headroom`;
    return `+${fmtNum(abs, 3)} headroom`;
  }
  if (ev.unit === '$M') return `${fmtMoneyM(-abs, 1, { signed: true })} over`;
  if (ev.unit === '%') return `${fmtPct(-abs, 1, { signed: true })} short`;
  if (ev.unit === 'x') return `${fmtNum(-abs, 2)}× short`;
  return `${fmtNum(-abs, 3)} short`;
}

export function indexByKey(evals: ConstraintBaselineReadout[] | undefined): Record<string, ConstraintBaselineReadout> {
  if (!evals?.length) return {};
  return Object.fromEntries(evals.map((e) => [e.key, e]));
}