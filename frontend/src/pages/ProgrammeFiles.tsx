import { useQuery, useQueryClient } from '@tanstack/react-query';
import { fetchJson, type ContractFull } from '../api/client';
import { ProgrammeIntakePanel } from '../components/ProgrammeIntakePanel';
import { ProgrammeSearchChooser } from '../components/ProgrammeSearchChooser';
import type { ProgrammeDeal } from '../types/contracts';

export function ProgrammeFiles({
  programme,
  programmes,
  isLoading,
  onSelectProgramme,
  onClearProgramme,
}: {
  programme: ProgrammeDeal | null;
  programmes: ProgrammeDeal[];
  isLoading?: boolean;
  onSelectProgramme: (id: string) => void;
  onClearProgramme: () => void;
}) {
  const qc = useQueryClient();
  const programmeId = programme?.programmeId ?? '';

  const cachedContracts = qc.getQueryData<ContractFull[]>(['contracts']);
  const cachedContract = programmeId
    ? cachedContracts?.find((c) => c.programmeId === programmeId) ?? null
    : null;

  const dossierQ = useQuery({
    queryKey: ['contractDossier', programmeId],
    queryFn: () => fetchJson<{ contract?: ContractFull }>(`/api/contracts/${encodeURIComponent(programmeId)}/dossier`),
    enabled: Boolean(programmeId),
    staleTime: 60_000,
    retry: false,
  });

  if (!programme) {
    return (
      <ProgrammeSearchChooser
        programmes={programmes}
        isLoading={isLoading}
        onSelect={onSelectProgramme}
      />
    );
  }

  const watchedFolder =
    dossierQ.data?.contract?.watchedFolder ?? cachedContract?.watchedFolder ?? null;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }} data-testid="programme-files-page">
      <div className="page-actions">
        <button type="button" className="btn btn-ghost" onClick={onClearProgramme}>
          Switch Programme
        </button>
      </div>
      <div className="card">
        <ProgrammeIntakePanel
          programmeId={programme.programmeId}
          programmeLabel={`${programme.cedentName} — ${programme.programmeName}`}
          treatyYear={programme.treatyYear}
          watchedFolder={watchedFolder}
          onProgrammeUpdated={() => {
            qc.invalidateQueries({ queryKey: ['contractDossier', programme.programmeId] });
            qc.invalidateQueries({ queryKey: ['contracts'] });
          }}
        />
      </div>
    </div>
  );
}
