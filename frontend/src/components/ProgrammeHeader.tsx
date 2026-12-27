import { useQuery, useQueryClient } from '@tanstack/react-query';
import { fetchJson, type ContractFull } from '../api/client';
import type { ProgrammeDeal } from '../types/contracts';

interface ProgrammeHeaderProps {
  programme?: ProgrammeDeal | null;
  pageTitle: string;
  pageSubtitle?: string;
  variant?: 'default' | 'ee';
}

function isHedgeDeal(deal: Pick<ProgrammeDeal, 'direction' | 'isHedge'>): boolean {
  return (
    Boolean(deal.isHedge) ||
    deal.direction === 'EXTERNAL_RETRO' ||
    deal.direction === 'INTERNAL_CEDED'
  );
}

function dealTypeLabel(deal: Pick<ProgrammeDeal, 'structure' | 'instrument' | 'isInwardsRetro' | 'direction' | 'isHedge'>): string {
  if (deal.structure === 'ILW' || deal.instrument === 'INDUSTRY_INDEX') return 'ILW';
  if (deal.isInwardsRetro && !isHedgeDeal(deal)) return 'Retro UNL';
  return 'UNL';
}

export function ProgrammeHeader({
  programme,
  pageTitle,
  pageSubtitle,
  variant = 'default',
}: ProgrammeHeaderProps) {
  const qc = useQueryClient();
  const progId = programme?.programmeId ?? '';

  // Read richer contract metadata (uniqueCode, tradingUnit, planningClass, cedentCreditRating)
  // from cached contracts or the shared contractDossier query without extra network noise.
  const cachedContracts = qc.getQueryData<ContractFull[]>(['contracts']);
  const cachedContract = progId
    ? cachedContracts?.find((c) => c.programmeId === progId) ?? null
    : null;

  const dossierQ = useQuery({
    queryKey: ['contractDossier', progId],
    queryFn: () => fetchJson<{ contract?: ContractFull }>(`/api/contracts/${encodeURIComponent(progId)}/dossier`),
    enabled: Boolean(progId) && !cachedContract?.profile,
    staleTime: 60_000,
    retry: false,
  });

  const dossierContract =
    dossierQ.data && typeof dossierQ.data === 'object' && !Array.isArray(dossierQ.data)
      ? dossierQ.data.contract ?? null
      : null;
  const richContract = cachedContract ?? dossierContract;
  const profile = richContract?.profile ?? null;

  const isEe = variant === 'ee';
  const code = profile?.uniqueCode || programme?.programmeId || '';
  const hedge = programme ? isHedgeDeal(programme) : false;
  const typeLabel = programme ? dealTypeLabel(programme) : '';
  const inception = richContract?.inceptionDate ?? programme?.inceptionDate ?? null;
  const expiry = richContract?.expiryDate ?? programme?.expiryDate ?? null;
  const datesLabel =
    inception || expiry
      ? `${inception || '—'} → ${expiry || '—'}`
      : programme?.renewalPeriod || (programme?.treatyYear ? String(programme.treatyYear) : '');

  const classParts = profile
    ? [profile.tradingUnit, profile.planningClass, profile.cedentCreditRating].filter(Boolean)
    : [programme?.structure, programme?.office].filter(Boolean);
  const classLine = classParts.join(' · ');

  return (
    <div
      className={isEe ? 'ee-programme-band' : 'programme-header-band'}
      data-testid="programme-header-band"
    >
      {programme ? (
        <div className="programme-header-row">
          <h1 className="programme-header-title" data-testid="programme-header-name">
            <span>{programme.cedentName}</span>
            <span className="programme-header-sep" aria-hidden="true"> — </span>
            <span className="programme-header-prog">{programme.programmeName}</span>
          </h1>
          <div className="programme-header-badges">
            {code && (
              <span className="programme-header-code mono" data-testid="programme-header-code">
                {code}
              </span>
            )}
            <span className={`badge ${hedge ? 'badge-hedge' : 'badge-long'}`} data-testid="programme-header-direction">
              {hedge ? 'Hedge' : 'Long'}
            </span>
            <span className={`badge ${typeLabel === 'ILW' ? 'badge-ilw' : ''}`} data-testid="programme-header-type">
              {typeLabel}
            </span>
            {programme.status && (
              <span
                className={`badge status-${String(programme.status).toLowerCase()}`}
                data-testid="programme-header-status"
              >
                {programme.status}
              </span>
            )}
            {datesLabel && (
              <span className="badge mono" data-testid="programme-header-dates">
                {datesLabel}
              </span>
            )}
            {classLine && (
              <span className="programme-header-class" data-testid="programme-header-class">
                {classLine}
              </span>
            )}
          </div>
        </div>
      ) : (
        <div className="programme-header-row">
          <div className="programme-header-empty" data-testid="programme-header-empty">
            No programme selected
          </div>
        </div>
      )}

      <div className="programme-header-page">
        <span className="programme-header-page-label" data-testid="programme-header-page-label">
          {pageTitle}
        </span>
        {pageSubtitle && !isEe && (
          <span className="programme-header-page-sub">— {pageSubtitle}</span>
        )}
      </div>
    </div>
  );
}
