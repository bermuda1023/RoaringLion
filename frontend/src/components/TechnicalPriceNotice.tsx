export const UNSET_TECHNICAL_NOTE =
  'Target return, fronting and tax, operating expense, and margin are not set. This is not a full technical price.';

export const SETTINGS_SECTION_KEY = 'kraken-settings-section';

export interface TechnicalAssumptionUse {
  targetReturnOnCapital: number;
  brokeragePct: number;
  frontingAndTaxPct: number;
  operatingExpensePct: number;
  marginPct: number;
  brokerageSource: 'deal' | 'central' | 'request';
  saved: boolean;
}

export interface TechnicalComponents {
  expectedLoss?: number;
  allocatedCapital?: number;
  capitalCharge?: number;
  lessExpectedRip?: number;
  expensesAndMargin?: number;
}

export function technicalAdequacyColor(pct: number | null | undefined, unset: boolean): string {
  if (pct == null) return 'var(--text-faint)';
  if (unset) return 'var(--text-muted)';
  return pct >= 100 ? 'var(--positive)' : 'var(--warning)';
}

export function openFundSettings(): void {
  try {
    sessionStorage.setItem(SETTINGS_SECTION_KEY, 'fund');
  } catch {
    // A private window can refuse storage. The settings page still opens on Directory.
  }
  window.dispatchEvent(new CustomEvent('kraken-open-settings'));
}

function pct(fraction: number): string {
  return `${(fraction * 100).toFixed(2)}%`;
}

export function TechnicalPriceNotice({
  unset,
  note,
  assumptions,
  components,
  money,
}: {
  unset: boolean;
  note?: string | null;
  assumptions?: TechnicalAssumptionUse | null;
  components?: TechnicalComponents | null;
  money: (value: number) => string;
}) {
  const rates = assumptions;
  return (
    <div data-testid="technical-price-note">
      {unset ? (
        <p>
          {note || UNSET_TECHNICAL_NOTE}{' '}
          <button type="button" className="btn btn-ghost" onClick={openFundSettings}>
            Settings
          </button>
        </p>
      ) : null}
      {rates ? (
        <p>
          Target return {pct(rates.targetReturnOnCapital)}. Brokerage {pct(rates.brokeragePct)}
          {rates.brokerageSource === 'deal' ? ' from this deal' : rates.brokerageSource === 'central' ? ' from Settings' : ''}.
          Fronting and tax {pct(rates.frontingAndTaxPct)}. Operating expense {pct(rates.operatingExpensePct)}. Margin{' '}
          {pct(rates.marginPct)}.
        </p>
      ) : null}
      {components ? (
        <p>
          Expected loss {components.expectedLoss == null ? '—' : money(components.expectedLoss)}. Capital charge{' '}
          {components.capitalCharge == null ? '—' : money(components.capitalCharge)}. Expenses and margin{' '}
          {components.expensesAndMargin == null ? '—' : money(components.expensesAndMargin)}. Reinstatement credit{' '}
          {components.lessExpectedRip == null ? '—' : money(components.lessExpectedRip)}.
        </p>
      ) : null}
    </div>
  );
}
