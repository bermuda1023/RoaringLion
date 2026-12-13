import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { intakeApi, type SubmissionConfirmResponse, type SubmissionDraftOut } from '../api/intake';
import { SubmissionDropZone } from './SubmissionDropZone';
import { SubmissionReviewCard } from './SubmissionReviewCard';

export function ProgrammeIntakePanel({
  programmeId,
  programmeLabel,
  watchedFolder,
  onProgrammeUpdated,
}: {
  programmeId: string;
  programmeLabel: string;
  watchedFolder?: string | null;
  onProgrammeUpdated?: () => void;
}) {
  const qc = useQueryClient();
  const [folderInput, setFolderInput] = useState(watchedFolder ?? '');
  const [folderMsg, setFolderMsg] = useState<string | null>(null);
  const [folderBusy, setFolderBusy] = useState(false);
  const [activeDraft, setActiveDraft] = useState<SubmissionDraftOut | null>(null);
  const [banner, setBanner] = useState<string | null>(null);

  useEffect(() => {
    setFolderInput(watchedFolder ?? '');
    setFolderMsg(null);
    setActiveDraft(null);
  }, [programmeId, watchedFolder]);

  const draftsQ = useQuery({
    queryKey: ['intakeDrafts', 'programme', programmeId],
    queryFn: () => intakeApi.listDrafts({ programmeId }),
    enabled: Boolean(programmeId),
  });

  const pendingDrafts = (draftsQ.data ?? []).filter((d) => d.status === 'PENDING_REVIEW');
  const displayedDraft = activeDraft ?? pendingDrafts[0] ?? null;

  const invalidateAll = () => {
    qc.invalidateQueries({ queryKey: ['intakeDrafts'] });
    qc.invalidateQueries({ queryKey: ['intakeStatus'] });
    qc.invalidateQueries({ queryKey: ['contracts'] });
    qc.invalidateQueries({ queryKey: ['programmes'] });
    qc.invalidateQueries({ queryKey: ['contractDossier', programmeId] });
    qc.invalidateQueries({ queryKey: ['health'] });
    onProgrammeUpdated?.();
  };

  const handleSaveFolder = async () => {
    setFolderBusy(true);
    setFolderMsg(null);
    try {
      const updated = await intakeApi.setWatchedFolder(programmeId, folderInput.trim() || null);
      setFolderMsg(
        updated.watchedFolder
          ? `Folder watch saved: ${updated.watchedFolder}`
          : 'Folder watch cleared.',
      );
      invalidateAll();
    } catch (err) {
      setFolderMsg(err instanceof Error ? err.message : 'Failed to save the folder watch.');
    } finally {
      setFolderBusy(false);
    }
  };

  const handleScanFolder = async () => {
    setFolderBusy(true);
    setFolderMsg(null);
    try {
      const res = await intakeApi.scanFolders(programmeId);
      setFolderMsg(
        res.pickedUpCount > 0
          ? `Picked up ${res.pickedUpCount} new file(s) into the draft review queue.`
          : `No new files found (${res.skippedCount} already processed).`,
      );
      if (res.drafts.length > 0) setActiveDraft(res.drafts[0]);
      invalidateAll();
    } catch (err) {
      setFolderMsg(err instanceof Error ? err.message : 'Folder scan failed.');
    } finally {
      setFolderBusy(false);
    }
  };

  const programmeFiles = (draftsQ.data ?? []).filter((draft) => draft.status !== 'DISCARDED');

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }} data-testid="programme-files-section">
      <div>
        <h2 style={{ margin: '0 0 4px', fontSize: 16 }}>Files</h2>
        <p style={{ margin: 0, fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          Upload a file or tell the platform which folder to watch. These files belong to {programmeLabel}.
        </p>
      </div>

      <SubmissionDropZone
        compact
        programmeId={programmeId}
        programmeLabel={programmeLabel}
        onDraftCreated={(draft) => {
          setActiveDraft(draft);
          setBanner(null);
          qc.invalidateQueries({ queryKey: ['intakeDrafts'] });
          qc.invalidateQueries({ queryKey: ['intakeStatus'] });
        }}
      />

      <div className="card" style={{ margin: 0 }} data-testid="folder-watch">
        <div className="card-title">
          <span>Folders to watch</span>
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <input
            type="text"
            aria-label="Folder to watch"
            placeholder="e.g. farmers-2027"
            value={folderInput}
            onChange={(e) => setFolderInput(e.target.value)}
            style={{ minWidth: 220 }}
          />
          <button type="button" className="btn secondary" disabled={folderBusy} onClick={() => void handleSaveFolder()}>
            Save Folder
          </button>
          <button
            type="button"
            className="btn"
            disabled={folderBusy || !folderInput.trim()}
            onClick={() => void handleScanFolder()}
          >
            Scan Folder Now
          </button>
        </div>
        <div style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)', marginTop: 6 }}>
          Relative folder under the configured submissions root. New PDF, Excel, CSV, text, and picture files are queued as drafts for this programme.
        </div>
        {folderMsg && (
          <div style={{ marginTop: 6, fontSize: 'var(--fs-xs)', color: 'var(--accent-soft)' }}>{folderMsg}</div>
        )}
      </div>

      <div className="card" style={{ margin: 0 }}>
        <div className="card-title">
          <span>Files on this programme</span>
        </div>
        {draftsQ.isLoading ? (
          <p style={{ margin: 0, fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>Loading files.</p>
        ) : programmeFiles.length === 0 ? (
          <p style={{ margin: 0, fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }} data-testid="programme-files-empty">
            No files are on this programme yet.
          </p>
        ) : (
          <ul data-testid="programme-files" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
            {programmeFiles.map((file) => (
              <li
                key={file.draftId}
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  gap: 8,
                  alignItems: 'center',
                  padding: '6px 0',
                  borderBottom: '1px solid var(--border)',
                }}
              >
                {file.status === 'PENDING_REVIEW' ? (
                  <button type="button" className="btn btn-ghost" onClick={() => setActiveDraft(file)}>
                    {file.sourceFilename}
                  </button>
                ) : (
                  <span>{file.sourceFilename}</span>
                )}
                <span style={{ color: 'var(--text-muted)', fontSize: 'var(--fs-xs)' }}>
                  {file.sourceFileType} · {file.status === 'CONFIRMED' ? 'On this programme' : 'Pending review'}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>

      {banner && (
        <div
          style={{
            padding: '10px 14px',
            borderRadius: 'var(--radius-sm)',
            background: 'var(--positive-bg)',
            color: 'var(--positive)',
            fontSize: 'var(--fs-sm)',
          }}
        >
          {banner}
        </div>
      )}

      {displayedDraft && (
        <SubmissionReviewCard
          draft={displayedDraft}
          allowCreateProgramme={false}
          lockedProgrammeId={programmeId}
          onConfirmed={(res: SubmissionConfirmResponse) => {
            setBanner(
              res.action === 'CREATED_DRAFT_PROGRAMME'
                ? `Confirmed: created draft programme ${res.contract.programmeName} (${res.contract.status}).`
                : `Confirmed: attached submission to ${res.contract.programmeName} (status remains ${res.contract.status}).`,
            );
            setActiveDraft(null);
            invalidateAll();
          }}
          onDiscarded={() => {
            setBanner('Draft discarded. The programme was not changed.');
            setActiveDraft(null);
            invalidateAll();
          }}
        />
      )}
    </div>
  );
}
