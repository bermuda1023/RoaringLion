import type { OptimizerObjective } from '../types/contracts';

export interface OptimizerObjectiveOption {
  value: OptimizerObjective;
  /** Full name shown in the objective menu. */
  label: string;
  /** One sentence saying what is maximized and what the denominator is. */
  definition: string;
}

/**
 * Each objective names its numerator and its denominator.
 * Trust collateral for an assumed deal is max(0, limit − premium) × line: the cash
 * left in the trust after premium is credited. A hedge consumes its premium in cash.
 * Return on fund capital is a different ratio: it adds the saved net yield on the whole fund
 * and divides by Fund Capital, so unused cash dilutes it.
 */
export const OPTIMIZER_OBJECTIVES: OptimizerObjectiveOption[] = [
  {
    value: 'MAX_EXPECTED_PROFIT',
    label: 'Maximize expected underwriting profit',
    definition:
      'Largest expected underwriting profit (premium + reinstatement − expected loss), in the book’s currency. This does not divide by the trust collateral that profit uses.',
  },
  {
    value: 'MAX_RETURN_ON_STD_DEV',
    label: 'Sharpe ratio',
    definition:
      'Sharpe ratio: expected underwriting profit ÷ the standard deviation of annual profit. This is the Ret/Std Dev figure already on the results dashboard. It does not subtract a risk-free rate.',
  },
  {
    value: 'MAX_RETURN_ON_COLLATERAL',
    label: 'Maximize return on trust collateral',
    definition:
      'Expected underwriting profit ÷ trust collateral. For each assumed deal the trust holds max(0, limit − premium) × line. Use this when the book is fully collateralized and unused fund cash should not dilute the return.',
  },
  {
    value: 'MAX_RETURN_ON_TVAR_100',
    label: 'Maximize profit ÷ 1-in-100 TVaR',
    definition:
      'Expected underwriting profit ÷ average loss in the worst 1% of years. This is profit per unit of tail loss, not a return on collateral or on fund capital.',
  },
  {
    value: 'MAX_RETURN_ON_TVAR_250',
    label: 'Maximize profit ÷ 1-in-250 TVaR',
    definition:
      'Expected underwriting profit ÷ the 1-in-250 TVaR (average loss in the worst 0.4% of years). This is profit per unit of tail loss, not a return on collateral or on fund capital.',
  },
  {
    value: 'MAX_RETURN_ON_TVAR_1000',
    label: 'Maximize profit ÷ 1-in-1000 TVaR',
    definition:
      'Expected underwriting profit ÷ average loss in the worst 0.1% of years. This is profit per unit of tail loss, not a return on collateral or on fund capital.',
  },
  {
    value: 'MAX_RISK_ADJUSTED_RETURN',
    label: 'Maximize profit − λ × 1-in-250 TVaR',
    definition:
      'Expected underwriting profit minus λ times the 1-in-250 TVaR, both in the book’s currency. λ is the risk penalty below. This is not a percentage return.',
  },
  {
    value: 'MIN_TVAR_250',
    label: 'Minimize 1-in-250 TVaR',
    definition:
      'Smallest 1-in-250 tail loss, in the book’s currency. Profit is not the objective; the other constraints still apply.',
  },
];

export function objectiveDefinition(objective: OptimizerObjective): string {
  return OPTIMIZER_OBJECTIVES.find((o) => o.value === objective)?.definition ?? '';
}

/** Expected underwriting profit as a percent of trust collateral. Zero when no collateral is posted. */
export function returnOnCollateralPct(profitM: number, collateralM: number): number {
  if (!Number.isFinite(profitM) || !Number.isFinite(collateralM) || collateralM <= 1e-6) return 0;
  return (profitM / collateralM) * 100;
}
