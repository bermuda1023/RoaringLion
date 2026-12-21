import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { intakeApi, type SubmissionDraftOut } from '../api/intake';
import { SubmissionDropZone } from './SubmissionDropZone';
import { programmeFileRead } from './programmeFileStatus';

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
  const [banner, setBanner] = useState<string | null>(null);
  const [readingId, setReadingId] = useState<string | null>(null);
  const [ignoringId, setIgnoringId] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  useEffect(() => {
    setFolderInput(watchedFolder ?? '');
    setFolderMsg(null);
    setBanner(null);
    setReadingId(null);
    setIgnoringId(null);
    setUploading(false);
    setActionError(null);
  }, [programmeId, watchedFolder]);

  const draftsQ = useQuery({
    queryKey: ['intakeDrafts', 'programme', programmeId],
    queryFn: () => intakeApi.listDrafts({ programmeId }),
    enabled: Boolean(programmeId),
  });

  const files = (draftsQ.data ?? []).filter((draft) => draft.status !== 'DISCARDED');

  const invalidateAll = () => {
    qc.invalidateQueries({ queryKey: ['intakeDrafts'] });
    qc.invalidateQueries({ queryKey: ['intakeStatus'] });
    qc.invalidateQueries({ queryKey: ['contracts'] });
    qc.invalidateQueries({ queryKey: ['programmes'] });
    qc.invalidateQueries({ queryKey: ['contractDossier', programmeId] });
    qc.invalidateQueries({ queryKey: ['ai-drafts', programmeId] });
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
          ? `Picked up ${res.pickedUpCount} new file(s). Review them in Submissions.`
          : `No new files found (${res.skippedCount} already processed).`,
      );
      invalidateAll();
    } catch (err) {
      setFolderMsg(err instanceof Error ? err.message : 'Folder scan failed.');
    } finally {
      setFolderBusy(false);
    }
  };

  const handleIgnore = async (draft: SubmissionDraftOut) => {
    setActionError(null);
    setIgnoringId(draft.draftId);
    try {
      await intakeApi.setFileIgnored(draft.draftId, !draft.ignoredForNotes);
      invalidateAll();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Could not update this file.');
    } finally {
      setIgnoringId(null);
    }
  };

  const handleRetry = async (draft: SubmissionDraftOut) => {
    setActionError(null);
    setReadingId(draft.draftId);
    try {
      await intakeApi.rereadDraft(draft.draftId);
      setBanner(`Re-read ${draft.sourceFilename}.`);
      invalidateAll();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Could not read the file again.');
    } finally {
      setReadingId(null);
    }
  };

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
        attachToProgramme
        programmeId={programmeId}
        programmeLabel={programmeLabel}
        onBusyChange={(busy) => {
          setUploading(busy);
          if (busy) setBanner(null);
        }}
        onDraftCreated={(draft) => {
          setBanner(`Attached ${draft.sourceFilename}.`);
          setActionError(null);
          invalidateAll();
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
          Relative folder under the configured submissions root. Scanned files are reviewed in Submissions. Files dropped here are attached to this programme.
        </div>
        {folderMsg && (
          <div style={{ marginTop: 6, fontSize: 'var(--fs-xs)', color: 'var(--accent-soft)' }}>{folderMsg}</div>
        )}
      </div>

      <div className="card" style={{ margin: 0 }}>
        <div className="card-title">
          <span>Files on this programme</span>
        </div>
        {uploading ? (
          <div data-testid="programme-file-reading" style={{ fontSize: 'var(--fs-sm)', marginBottom: 8 }}>
            Reading…
          </div>
        ) : null}
        {draftsQ.isLoading ? (
          <p style={{ margin: 0, fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>Loading files.</p>
        ) : files.length === 0 && !uploading ? (
          <p style={{ margin: 0, fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }} data-testid="programme-files-empty">
            No files are on this programme yet.
          </p>
        ) : (
          <ul data-testid="programme-files" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
            {files.map((file) => {
              const reading = readingId === file.draftId;
              const read = programmeFileRead(file);
              const label = reading ? 'Reading' : read.label;
              return (
                <li
                  key={file.draftId}
                  data-testid={`programme-file-${file.draftId}`}
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    gap: 12,
                    alignItems: 'flex-start',
                    flexWrap: 'wrap',
                    padding: '6px 0',
                    borderBottom: '1px solid var(--border)',
                  }}
                >
                  <div>
                    <div style={{ fontWeight: 600, fontSize: 'var(--fs-sm)' }}>{file.sourceFilename}</div>
                    <div
                      data-testid={`programme-file-status-${file.draftId}`}
                      style={{ fontSize: 'var(--fs-xs)', color: read.failed && !reading ? 'var(--negative)' : 'var(--text-muted)' }}
                    >
                      {label}
                      {file.status === 'CONFIRMED' ? ' · On this programme' : ''}
                      {file.ignoredForNotes ? ' · Ignored — left out of AI notes and claims scanning' : ''}
                      {!reading && read.reason ? ` — ${read.reason}` : ''}
                    </div>
                  </div>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                    <button
                      type="button"
                      className="btn secondary"
                      data-testid={`programme-file-ignore-${file.draftId}`}
                      aria-pressed={Boolean(file.ignoredForNotes)}
                      title={
                        file.ignoredForNotes
                          ? 'Include this file in AI notes and claims scanning'
                          : 'Leave this file out of AI notes and claims scanning'
                      }
                      disabled={ignoringId === file.draftId}
                      onClick={() => void handleIgnore(file)}
                    >
                      {file.ignoredForNotes ? 'Ignored' : 'Ignore'}
                    </button>
                    {read.failed ? (
                      <button
                        type="button"
                        className="btn secondary"
                        data-testid={`programme-file-retry-${file.draftId}`}
                        disabled={reading}
                        onClick={() => void handleRetry(file)}
                      >
                        {reading ? 'Reading…' : 'Retry read'}
                      </button>
                    ) : null}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
        {actionError ? (
          <div role="alert" style={{ marginTop: 8, fontSize: 'var(--fs-xs)', color: 'var(--negative)' }}>
            {actionError}
          </div>
        ) : null}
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
    </div>
  );
}
