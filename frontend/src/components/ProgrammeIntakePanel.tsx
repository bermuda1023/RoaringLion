import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import {
  intakeApi,
  type ContractDocumentStage,
  type FileFolderBucket,
  type SubmissionDraftOut,
} from '../api/intake';
import { ACCEPTED_EXTS } from './SubmissionDropZone';
import { programmeFileRead } from './programmeFileStatus';

const BUCKET_SPECS: {
  key: FileFolderBucket;
  label: string;
  folderName: string;
  hint: string;
  inputTestId: string;
}[] = [
  {
    key: 'SUBMISSION',
    label: 'Submission',
    folderName: 'Submission',
    hint: 'Broker slips, loss exhibits, SOVs, presentations',
    inputTestId: 'submission-file-input',
  },
  {
    key: 'LEGAL_CONTRACT',
    label: 'Legal Contract',
    folderName: 'Legal Contract',
    hint: 'Treaty wording & slips — AI auto-tags Draft, FOT, or Final',
    inputTestId: 'bucket-file-input-LEGAL_CONTRACT',
  },
  {
    key: 'CORRESPONDENCE',
    label: 'Correspondence',
    folderName: 'Correspondence',
    hint: 'Emails, broker threads, underwriting Q&A',
    inputTestId: 'bucket-file-input-CORRESPONDENCE',
  },
  {
    key: 'PRICING',
    label: 'Pricing',
    folderName: 'Pricing',
    hint: 'Actuarial workbooks, YELT/ELT loss files, quote sheets',
    inputTestId: 'bucket-file-input-PRICING',
  },
];

const CONTRACT_STAGES: { key: ContractDocumentStage; label: string }[] = [
  { key: 'DRAFT', label: 'Draft' },
  { key: 'FOT', label: 'FOT' },
  { key: 'FINAL', label: 'Final' },
];

function bucketLabel(bucket: FileFolderBucket | null | undefined): string {
  return BUCKET_SPECS.find((b) => b.key === bucket)?.folderName ?? 'Unfiled';
}

function stageLabel(stage: ContractDocumentStage | null | undefined): string {
  return CONTRACT_STAGES.find((s) => s.key === stage)?.label ?? '';
}

export function ProgrammeIntakePanel({
  programmeId,
  programmeLabel,
  treatyYear,
  watchedFolder,
  onProgrammeUpdated,
}: {
  programmeId: string;
  programmeLabel: string;
  treatyYear?: number | null;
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
  const [movingId, setMovingId] = useState<string | null>(null);
  const [uploadingBucket, setUploadingBucket] = useState<FileFolderBucket | null>(null);
  const [dragOverBucket, setDragOverBucket] = useState<FileFolderBucket | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  // Optional loss-table metadata when dropping YELT/ELT files into Pricing or Submission
  const [showLossOpts, setShowLossOpts] = useState(false);
  const [lossUnit, setLossUnit] = useState('');
  const [numTrials, setNumTrials] = useState('');
  const [catalogId, setCatalogId] = useState('');
  const [vendor, setVendor] = useState('');

  const inputRefs = useRef<Record<string, HTMLInputElement | null>>({});

  useEffect(() => {
    setFolderInput(watchedFolder ?? '');
    setFolderMsg(null);
    setBanner(null);
    setReadingId(null);
    setIgnoringId(null);
    setMovingId(null);
    setUploadingBucket(null);
    setDragOverBucket(null);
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

  const handleBucketUpload = async (bucket: FileFolderBucket, fileList: FileList | File[] | null) => {
    if (!fileList || fileList.length === 0) return;
    setActionError(null);
    setBanner(null);
    setUploadingBucket(bucket);
    try {
      let lastDraft: SubmissionDraftOut | null = null;
      for (const file of Array.from(fileList)) {
        lastDraft = await intakeApi.uploadDropIn(file, programmeId, true, {
          folderBucket: bucket,
          lossUnit: lossUnit || undefined,
          numTrials: numTrials.trim() === '' ? undefined : Number(numTrials),
          eventCatalogId: catalogId.trim() || undefined,
          vendor: vendor.trim() || undefined,
        });
      }
      if (lastDraft) {
        const stageText =
          bucket === 'LEGAL_CONTRACT' && lastDraft.contractStage
            ? ` (${stageLabel(lastDraft.contractStage)}${lastDraft.contractStageSource === 'AI' ? ' · AI' : ''})`
            : '';
        setBanner(
          `Filed ${lastDraft.sourceFilename} into ${bucketLabel(bucket)}${stageText}.`,
        );
      }
      invalidateAll();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'File upload failed.');
    } finally {
      setUploadingBucket(null);
      const ref = inputRefs.current[bucket];
      if (ref) ref.value = '';
    }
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

  const handleUpdateBucket = async (
    draft: SubmissionDraftOut,
    folderBucket: FileFolderBucket,
    contractStage?: ContractDocumentStage | null,
  ) => {
    setActionError(null);
    setMovingId(draft.draftId);
    try {
      const updated = await intakeApi.setFileBucket(draft.draftId, {
        folderBucket,
        contractStage: folderBucket === 'LEGAL_CONTRACT' ? (contractStage ?? undefined) : null,
      });
      const stageText =
        updated.folderBucket === 'LEGAL_CONTRACT' && updated.contractStage
          ? ` / ${stageLabel(updated.contractStage)}`
          : '';
      setBanner(`Filed ${updated.sourceFilename} in ${bucketLabel(updated.folderBucket)}${stageText}.`);
      invalidateAll();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Could not move this file.');
    } finally {
      setMovingId(null);
    }
  };

  // Lazy folders: only create/show sections that actually contain files.
  const folderGroups: {
    key: FileFolderBucket | 'UNFILED';
    label: string;
    files: SubmissionDraftOut[];
  }[] = [
    ...BUCKET_SPECS.map((spec) => ({
      key: spec.key as FileFolderBucket | 'UNFILED',
      label: spec.folderName,
      files: files.filter((f) => f.folderBucket === spec.key),
    })),
    {
      key: 'UNFILED' as const,
      label: 'Unfiled',
      files: files.filter((f) => !f.folderBucket),
    },
  ].filter((g) => g.files.length > 0);

  const rootFolderLabel = `${treatyYear ? `${treatyYear} / ` : ''}${programmeLabel}`;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }} data-testid="programme-files-section">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', flexWrap: 'wrap', gap: 8 }}>
        <div>
          <h2 style={{ margin: '0 0 4px', fontSize: 16 }}>Files</h2>
          <p style={{ margin: 0, fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
            Drop files into a folder bucket below — subfolders are created only when needed and read on the platform for {programmeLabel}.
          </p>
        </div>
        <span className="badge mono" data-testid="programme-folder-root" title="Programme folder root">
          {rootFolderLabel}
        </span>
      </div>

      {/* 2x2 Lazy Folder Dropboxes */}
      <div data-testid="submission-drop-zone">
      <div className="file-buckets-grid" data-testid="file-buckets-grid">
        {BUCKET_SPECS.map((spec) => {
          const isBusy = uploadingBucket === spec.key;
          const isOver = dragOverBucket === spec.key;
          const count = files.filter((f) => f.folderBucket === spec.key).length;
          return (
            <div
              key={spec.key}
              role="region"
              aria-label={`${spec.label} drop zone`}
              data-testid={`bucket-dropzone-${spec.key}`}
              className={`file-bucket-drop${isOver ? ' is-dragover' : ''}${isBusy ? ' is-busy' : ''}`}
              onDragOver={(e) => {
                e.preventDefault();
                setDragOverBucket(spec.key);
              }}
              onDragLeave={() => setDragOverBucket((cur) => (cur === spec.key ? null : cur))}
              onDrop={(e) => {
                e.preventDefault();
                setDragOverBucket(null);
                void handleBucketUpload(spec.key, e.dataTransfer.files);
              }}
              onClick={() => !uploadingBucket && inputRefs.current[spec.key]?.click()}
            >
              <input
                ref={(el) => {
                  inputRefs.current[spec.key] = el;
                }}
                type="file"
                accept={ACCEPTED_EXTS}
                multiple
                data-testid={spec.inputTestId}
                aria-label={`Upload ${spec.label} file`}
                style={{ display: 'none' }}
                onChange={(e) => void handleBucketUpload(spec.key, e.target.files)}
              />
              <div className="file-bucket-drop-head">
                <span className="file-bucket-drop-title">{spec.label}</span>
                {count > 0 ? (
                  <span className="badge" data-testid={`bucket-count-${spec.key}`}>
                    {count} {count === 1 ? 'file' : 'files'}
                  </span>
                ) : (
                  <span className="file-bucket-drop-lazy">Creates folder on drop</span>
                )}
              </div>
              <div className="file-bucket-drop-hint">
                {isBusy ? 'Uploading & reading…' : spec.hint}
              </div>
            </div>
          );
        })}
      </div>
      <div style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)', marginTop: 6 }}>
        The file is attached to this programme and read on the platform.
      </div>
      </div>

      {/* Collapsible optional loss-table upload settings */}
      <div>
        <button
          type="button"
          className="btn btn-ghost"
          style={{ fontSize: 11.5, padding: '2px 8px' }}
          onClick={() => setShowLossOpts((v) => !v)}
          aria-expanded={showLossOpts}
        >
          {showLossOpts ? '▾ Hide' : '▸ Show'} optional YELT/ELT loss-table settings
        </button>
        {showLossOpts && (
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginTop: 8 }}>
            <label style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
              Loss unit
              <select
                aria-label="Loss unit"
                value={lossUnit}
                onChange={(e) => setLossUnit(e.target.value)}
                style={{ marginLeft: 6 }}
              >
                <option value="">Declare or use file header</option>
                <option value="USD_M">Millions ($M)</option>
                <option value="USD_K">Thousands ($K)</option>
                <option value="USD">Dollars</option>
                <option value="USD_B">Billions ($B)</option>
              </select>
            </label>
            <label style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
              YELT trials
              <input
                aria-label="YELT trial count"
                type="number"
                min={1}
                value={numTrials}
                placeholder="Required if sparse"
                onChange={(e) => setNumTrials(e.target.value)}
                style={{ width: 120, marginLeft: 6 }}
              />
            </label>
            <label style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
              Catalogue
              <input
                aria-label="Vendor catalogue id"
                value={catalogId}
                placeholder="RMS / AIR id"
                onChange={(e) => setCatalogId(e.target.value)}
                style={{ width: 120, marginLeft: 6 }}
              />
            </label>
            <label style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
              Vendor
              <select
                aria-label="Vendor"
                value={vendor}
                onChange={(e) => setVendor(e.target.value)}
                style={{ marginLeft: 6 }}
              >
                <option value="">Auto</option>
                <option value="RMS">RMS</option>
                <option value="AIR">AIR</option>
              </select>
            </label>
          </div>
        )}
      </div>

      {/* Files grouped lazily by populated folders */}
      <div className="card" style={{ margin: 0 }}>
        <div className="card-title">
          <span>Files on this programme</span>
          <span className="badge">{files.length}</span>
        </div>
        {uploadingBucket ? (
          <div data-testid="programme-file-reading" style={{ fontSize: 'var(--fs-sm)', marginBottom: 8 }}>
            Reading…
          </div>
        ) : null}
        {draftsQ.isLoading ? (
          <p style={{ margin: 0, fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>Loading files.</p>
        ) : folderGroups.length === 0 && !uploadingBucket ? (
          <p style={{ margin: 0, fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }} data-testid="programme-files-empty">
            No files are on this programme yet. Drop a file into any bucket above to create its folder.
          </p>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }} data-testid="programme-files">
            {folderGroups.map((group) => (
              <div
                key={group.key}
                className="file-folder-group"
                data-testid={`programme-folder-${group.key}`}
              >
                <div className="file-folder-group-header">
                  <strong>{group.label}</strong>
                  <span className="badge">{group.files.length}</span>
                </div>
                <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
                  {group.files.map((file) => {
                    const reading = readingId === file.draftId;
                    const moving = movingId === file.draftId;
                    const read = programmeFileRead(file);
                    const label = reading ? 'Reading' : read.label;
                    const isContract = file.folderBucket === 'LEGAL_CONTRACT';
                    return (
                      <li
                        key={file.draftId}
                        data-testid={`programme-file-${file.draftId}`}
                        className="file-folder-row"
                      >
                        <div style={{ minWidth: 0, flex: '1 1 260px' }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                            <span style={{ fontWeight: 600, fontSize: 'var(--fs-sm)' }}>{file.sourceFilename}</span>
                            {isContract && file.contractStage && (
                              <span
                                className={`badge file-stage-badge is-${file.contractStage.toLowerCase()}`}
                                data-testid={`contract-stage-badge-${file.draftId}`}
                                title={
                                  file.contractStageSource === 'AI'
                                    ? 'Classified by AI — click Draft / FOT / Final to override'
                                    : file.contractStageSource === 'MANUAL'
                                      ? 'Stage set manually'
                                      : 'Auto-detected from document — click Draft / FOT / Final to override'
                                }
                              >
                                {stageLabel(file.contractStage)}
                                {file.contractStageSource === 'AI'
                                  ? ' · AI'
                                  : file.contractStageSource === 'HEURISTIC'
                                    ? ' · Auto'
                                    : ''}
                              </span>
                            )}
                          </div>
                          <div
                            data-testid={`programme-file-status-${file.draftId}`}
                            style={{
                              fontSize: 'var(--fs-xs)',
                              color: read.failed && !reading ? 'var(--negative)' : 'var(--text-muted)',
                            }}
                          >
                            {label}
                            {file.storedRelPath ? ` · ${file.storedRelPath}` : ''}
                            {file.status === 'CONFIRMED' ? ' · On this programme' : ''}
                            {file.ignoredForNotes ? ' · Ignored — left out of AI notes and claims scanning' : ''}
                            {!reading && read.reason ? ` — ${read.reason}` : ''}
                          </div>
                        </div>

                        <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                          {isContract && (
                            <div
                              className="file-stage-pills"
                              role="group"
                              aria-label={`Contract stage for ${file.sourceFilename}`}
                            >
                              {CONTRACT_STAGES.map((st) => (
                                <button
                                  key={st.key}
                                  type="button"
                                  className={`file-stage-pill${file.contractStage === st.key ? ' is-active' : ''}`}
                                  disabled={moving}
                                  data-testid={`stage-btn-${file.draftId}-${st.key}`}
                                  onClick={() => void handleUpdateBucket(file, 'LEGAL_CONTRACT', st.key)}
                                >
                                  {st.label}
                                </button>
                              ))}
                            </div>
                          )}

                          <select
                            aria-label={`Folder for ${file.sourceFilename}`}
                            data-testid={`folder-select-${file.draftId}`}
                            value={file.folderBucket ?? ''}
                            disabled={moving}
                            style={{ fontSize: 11.5, padding: '2px 6px' }}
                            onChange={(e) => {
                              const next = e.target.value as FileFolderBucket;
                              if (next) void handleUpdateBucket(file, next);
                            }}
                          >
                            {!file.folderBucket && <option value="">Move to folder…</option>}
                            {BUCKET_SPECS.map((b) => (
                              <option key={b.key} value={b.key}>
                                {b.folderName}
                              </option>
                            ))}
                          </select>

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
              </div>
            ))}
          </div>
        )}
        {actionError ? (
          <div role="alert" style={{ marginTop: 8, fontSize: 'var(--fs-xs)', color: 'var(--negative)' }}>
            {actionError}
          </div>
        ) : null}
      </div>

      {/* Watched folder (kept compact below files) */}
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
          Relative folder under the configured submissions root. Scanned files are reviewed in Submissions. Files dropped above are attached directly to this programme.
        </div>
        {folderMsg && (
          <div style={{ marginTop: 6, fontSize: 'var(--fs-xs)', color: 'var(--accent-soft)' }}>{folderMsg}</div>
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
    </div>
  );
}
