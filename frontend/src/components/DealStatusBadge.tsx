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

/** Status cell for an optimizer row: the deal's status, or a marker for the unplaced retro candidate. */
export function LayerStatusBadge({ status, direction }: { status: string; direction: string }) {
  if (status === 'PLANNED' && isHedgeDirection(direction)) {
    return <span className="badge">HEDGE CANDIDATE</span>;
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
