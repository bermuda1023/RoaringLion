import { isOffRiskStatus } from '../utils/optimizerStatuses';

/** A deal's status, coloured like the CMS ledger. Declined, NTU and expired deals read as not on risk. */
export function DealStatusBadge({ status }: { status: string }) {
  if (!status) return null;
  return (
    <span
      className={`badge deal-status status-${status.toLowerCase()}`}
      title={isOffRiskStatus(status) ? `${status}: this deal is not on risk` : undefined}
    >
      {status}
    </span>
  );
}

function isHedgeDirection(direction: string): boolean {
  return direction === 'EXTERNAL_RETRO' || direction === 'INTERNAL_CEDED';
}

/**
 * Status cell for an optimizer row.
 * `proposed` is only the results label for a synthetic cover this point buys.
 * The stored status stays PLANNED, and a bound hedge keeps its HEDGE + status pair.
 */
export function LayerStatusBadge({
  status,
  direction,
  proposed = false,
}: {
  status: string;
  direction: string;
  proposed?: boolean;
}) {
  if (status === 'PLANNED' && isHedgeDirection(direction)) {
    return <span className="badge">{proposed ? 'Proposed hedge' : 'HEDGE CANDIDATE'}</span>;
  }
  if (isHedgeDirection(direction)) {
    return (
      <>
        <span className="badge">HEDGE</span>
        <DealStatusBadge status={status} />
      </>
    );
  }
  return <DealStatusBadge status={status} />;
}
