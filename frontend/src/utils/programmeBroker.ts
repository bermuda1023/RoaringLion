/** Prefer the saved broker, then a legacy placing or closing broker name. */
export function programmeBrokerName(contract: {
  broker?: string | null;
  profile?: {
    placingBroker?: string | null;
    closingBroker?: string | null;
  } | null;
}): string {
  for (const value of [contract.broker, contract.profile?.placingBroker, contract.profile?.closingBroker]) {
    if (typeof value === 'string' && value.trim()) return value.trim();
  }
  return '';
}
