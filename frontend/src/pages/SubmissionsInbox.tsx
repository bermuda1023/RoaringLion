import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import {
  intakeApi,
  type IntakeDoor,
  type IntakeDraftStatus,
  type SubmissionConfirmResponse,
  type SubmissionDraftOut,
} from '../api/intake';
import { SortableTh } from '../components/SortableTh';
import { ProgramMonitoring, type WatchProgrammeOption } from '../components/ProgramMonitoring';
import { SubmissionDropZone } from '../components/SubmissionDropZone';
import { SubmissionReviewCard } from '../components/SubmissionReviewCard';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import '../styles/workbench-scope.css';

const SOURCE_LABEL: Record<string, string> = {
  DROP_IN: 'Drop-in',
  EMAIL: 'Email',
  FOLDER: 'Watched folder',
};

const STATUS_LABEL: Record<string, string> = {
  PENDING_REVIEW: 'Pending review',
  CONFIRMED: 'Confirmed',
  DISCARDED: 'Discarded',
};

function matchQueueLabel(draft: SubmissionDraftOut): string {
  switch (draft.matchStatus) {
    case 'EXPLICIT':
      return 'Programme supplied';
    case 'MATCHED':
      return 'Matched';
    case 'AMBIGUOUS':
      return 'Choose a programme';
    case 'UNMATCHED':
      return 'Unmatched';
    default:
      return draft.targetProgrammeId ? 'Programme chosen' : 'No match recorded';
  }
}

export function SubmissionsInbox({
  contextProgramme,
  programmes = [],
  onOpenProgramme,
  onOpenInPrograms,
}: {
  contextProgramme?: { programmeId: string; cedentName: string; programmeName: string } | null;
  programmes?: WatchProgrammeOption[];
  onOpenProgramme?: (programmeId: string) => void;
  onOpenInPrograms?: (programmeId: string) => void;
}) {
  const qc = useQueryClient();
  const [statusFilter, setStatusFilter] = useState<IntakeDraftStatus | 'ALL'>('PENDING_REVIEW');
  const [sourceFilter, setSourceFilter] = useState<IntakeDoor | 'ALL'>('ALL');
  const [selectedDraftId, setSelectedDraftId] = useState<string | null>(null);
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  const [busyFolder, setBusyFolder] = useState(false);
  const [draftSort, setDraftSort] = useState<TableSort | null>(null);
  const onDraftSort = (column: string) => setDraftSort((current) => toggleSort(current, column));

  const statusQ = useQuery({
    queryKey: ['intakeStatus'],
    queryFn: intakeApi.getStatus,
  });

  const draftsQ = useQuery({
    queryKey: ['intakeDrafts', statusFilter, sourceFilter],
    queryFn: () =>
      intakeApi.listDrafts({
        ...(statusFilter === 'ALL' ? {} : { status: statusFilter }),
        ...(sourceFilter === 'ALL' ? {} : { door: sourceFilter }),
      }),
  });

  const drafts = sortBy(draftsQ.data ?? [], draftSort, (d, column) => {
    switch (column) {
      case 'file':
        return d.sourceFilename;
      case 'source':
        return SOURCE_LABEL[d.door] ?? d.door;
      case 'match':
        return matchQueueLabel(d);
      case 'type':
        return d.sourceFileType;
      case 'cedent':
        return `${d.extracted.cedentName || ''} ${d.extracted.programmeName || d.targetProgrammeLabel || 'New draft programme'}`;
      case 'layers':
        return d.extracted.layers.length;
      case 'confidence':
        return Math.round(d.overallConfidence * 100);
      case 'status':
        return d.status;
      case 'action':
        return d.confirmedProgrammeId && onOpenProgramme ? 'Open in Studio' : 'Review';
      default:
        return null;
    }
  });
  const inList = selectedDraftId ? drafts.find((d) => d.draftId === selectedDraftId) ?? null : null;
  const anchor = inList ?? drafts[0] ?? null;
  const detailId = !inList && selectedDraftId ? selectedDraftId : null;
  const detailQ = useQuery({
    queryKey: ['intakeDraft', detailId],
    queryFn: () => intakeApi.getDraft(detailId!),
    enabled: Boolean(detailId),
  });
  const selectedDraft = inList ?? detailQ.data ?? anchor;
  const groupId = selectedDraft?.groupId && (selectedDraft.groupSize ?? 1) > 1 ? selectedDraft.groupId : null;
  const groupQ = useQuery({
    queryKey: ['intakeGroup', groupId],
    queryFn: () => intakeApi.listDrafts({ groupId: groupId! }),
    enabled: Boolean(groupId),
  });

  const refreshAll = () => {
    qc.invalidateQueries({ queryKey: ['intakeDrafts'] });
    qc.invalidateQueries({ queryKey: ['intakeDraft'] });
    qc.invalidateQueries({ queryKey: ['intakeGroup'] });
    qc.invalidateQueries({ queryKey: ['intakeStatus'] });
    qc.invalidateQueries({ queryKey: ['contracts'] });
    qc.invalidateQueries({ queryKey: ['programmes'] });
    qc.invalidateQueries({ queryKey: ['health'] });
  };

  const handleScanFolders = async () => {
    setBusyFolder(true);
    setActionMsg(null);
    try {
      const res = await intakeApi.scanFolders();
      const reused = res.drafts.filter((draft) => draft.reusedExisting).length;
      const fresh = res.pickedUpCount - reused;
      setActionMsg(
        reused > 0
          ? `Scanned ${res.scannedProgrammes} watched folders. ${fresh} new drafts queued, ${reused} already in the queue, ${res.skippedCount} already processed.`
          : `Scanned ${res.scannedProgrammes} watched folders. ${res.pickedUpCount} new drafts queued, ${res.skippedCount} already processed.`,
      );
      if (res.drafts.length > 0) {
        setStatusFilter('PENDING_REVIEW');
        setSelectedDraftId(res.drafts[0].draftId);
      }
      refreshAll();
    } catch (err) {
      setActionMsg(err instanceof Error ? err.message : 'Folder scan failed.');
    } finally {
      setBusyFolder(false);
    }
  };

  const email = statusQ.data?.email;
  const folder = statusQ.data?.folder;

  const pendingLabel =
    statusFilter === 'PENDING_REVIEW'
      ? `${drafts.length} pending review`
      : `${drafts.length} in this view`;

  return (
    <div className="wb-scope inbox-work" data-testid="submissions-inbox">
      {actionMsg && (
        <div
          role="status"
          data-testid="intake-status-banner"
          style={{
            padding: '10px 14px',
            borderRadius: 'var(--radius-sm)',
            background: 'var(--surface-2)',
            border: '1px solid var(--border-strong)',
            fontSize: 'var(--fs-sm)',
          }}
        >
          {actionMsg}
        </div>
      )}

      <section className="inbox-work-lead" aria-label="Work to act on">
        <div className="inbox-work-heading">
          <h2>{statusFilter === 'PENDING_REVIEW' ? 'Work to act on' : 'Submission queue'}</h2>
          <p>{pendingLabel}</p>
          {contextProgramme && (
            <p>
              Programme in context: {contextProgramme.cedentName}, {contextProgramme.programmeName}.{' '}
              {onOpenInPrograms && (
                <button type="button" className="btn btn-ghost" onClick={() => onOpenInPrograms(contextProgramme.programmeId)}>
                  Open in Programs
                </button>
              )}
            </p>
          )}
        </div>

      {selectedDraft && (
        <SubmissionReviewCard
          draft={selectedDraft}
          groupDrafts={groupQ.data}
          groupError={groupQ.isError ? 'The other files in this arrival could not be loaded.' : null}
          onSelectDraft={setSelectedDraftId}
          onConfirmed={(res: SubmissionConfirmResponse) => {
            setActionMsg(
              res.action === 'CREATED_DRAFT_PROGRAMME'
                ? `Confirmed into Programs: created "${res.contract.programmeName}" (${res.contract.status}).`
                : `Confirmed into Programs: updated "${res.contract.programmeName}" (status unchanged: ${res.contract.status}).`,
            );
            refreshAll();
          }}
          onDiscarded={(d) => {
            setActionMsg(`Discarded "${d.sourceFilename}". The programme ledger was not changed.`);
            refreshAll();
          }}
        />
      )}

      {/* Draft Queue Table */}
      <div className="card inbox-queue" style={{ margin: 0 }}>
        <div className="card-title" style={{ flexWrap: 'wrap', gap: 10 }}>
          <span>Queue ({drafts.length})</span>
          <label className="inbox-note" style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            Source
            <select aria-label="Source" value={sourceFilter} onChange={(e) => setSourceFilter(e.target.value as IntakeDoor | 'ALL')}>
              <option value="ALL">All sources</option>
              <option value="DROP_IN">Drop-in</option>
              <option value="EMAIL">Email</option>
              <option value="FOLDER">Watched folder</option>
            </select>
          </label>
          <div className="tab-rail" aria-label="Draft status">
            {(['PENDING_REVIEW', 'CONFIRMED', 'DISCARDED', 'ALL'] as const).map((st) => (
              <button
                key={st}
                type="button"
                className={`tab ${statusFilter === st ? 'active' : ''}`}
                aria-pressed={statusFilter === st}
                onClick={() => setStatusFilter(st)}
              >
                {STATUS_LABEL[st] ?? 'All'}
              </button>
            ))}
          </div>
        </div>
        {draftsQ.isError ? (
          <div style={{ color: 'var(--negative)', fontSize: 'var(--fs-sm)', padding: '12px 0' }}>
            {draftsQ.error instanceof Error ? draftsQ.error.message : 'The draft queue could not be loaded.'}
          </div>
        ) : drafts.length === 0 ? (
          <div style={{ color: 'var(--text-muted)', fontSize: 'var(--fs-sm)', padding: '12px 0' }}>
            No drafts in this view. Add a file under Sources.
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <SortableTh column="file" sort={draftSort} onSort={onDraftSort}>File</SortableTh>
                  <SortableTh column="source" sort={draftSort} onSort={onDraftSort}>Source</SortableTh>
                  <SortableTh column="type" sort={draftSort} onSort={onDraftSort}>Type</SortableTh>
                  <SortableTh column="cedent" sort={draftSort} onSort={onDraftSort}>Cedent / Programme</SortableTh>
                  <SortableTh column="match" sort={draftSort} onSort={onDraftSort}>Match</SortableTh>
                  <SortableTh column="layers" sort={draftSort} onSort={onDraftSort} className="num">Layers</SortableTh>
                  <SortableTh column="confidence" sort={draftSort} onSort={onDraftSort} className="num">Confidence</SortableTh>
                  <SortableTh column="status" sort={draftSort} onSort={onDraftSort}>Status</SortableTh>
                  <SortableTh column="action" sort={draftSort} onSort={onDraftSort}>Action</SortableTh>
                </tr>
              </thead>
              <tbody>
                {drafts.map((d) => (
                  <tr
                    key={d.draftId}
                    onClick={() => setSelectedDraftId(d.draftId)}
                    className={selectedDraft?.draftId === d.draftId ? 'is-selected' : undefined}
                    aria-current={selectedDraft?.draftId === d.draftId ? 'true' : undefined}
                    style={{ cursor: 'pointer' }}
                  >
                    <td>
                      <div style={{ fontWeight: 600 }}>{d.sourceFilename}</div>
                      {(d.groupSize ?? 1) > 1 && (
                        <div style={{ fontSize: 'var(--fs-sm)', color: 'var(--text-muted)' }}>
                          {d.groupSize} files arrived together{d.groupLabel ? ` from ${d.groupLabel}` : ''}. Confirm each file on its own.
                        </div>
                      )}
                      {d.simSetId && <div style={{ fontSize: 'var(--fs-sm)', color: 'var(--text-muted)' }}>{d.simSetId}</div>}
                    </td>
                    <td>{SOURCE_LABEL[d.door] ?? d.door}</td>
                    <td>{d.sourceFileType}</td>
                    <td>
                      <div>{d.extracted.cedentName || '—'}</div>
                      <div style={{ fontSize: 'var(--fs-sm)', color: 'var(--text-muted)' }}>
                        {d.extracted.programmeName || d.targetProgrammeLabel || 'New programme'}
                      </div>
                    </td>
                    <td>{matchQueueLabel(d)}</td>
                    <td className="num">{d.extracted.layers.length}</td>
                    <td className="num">{Math.round(d.overallConfidence * 100)}%</td>
                    <td>{STATUS_LABEL[d.status] ?? d.status}</td>
                    <td>
                      {d.confirmedProgrammeId && onOpenProgramme ? (
                        <button
                          type="button"
                          className="btn secondary"
                          onClick={(e) => {
                            e.stopPropagation();
                            onOpenProgramme(d.confirmedProgrammeId!);
                          }}
                        >
                          Open in Studio
                        </button>
                      ) : (
                        <button
                          type="button"
                          className="btn secondary"
                          onClick={(e) => {
                            e.stopPropagation();
                            setSelectedDraftId(d.draftId);
                          }}
                        >
                          Review
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
      </section>
      <ProgramMonitoring programmes={programmes} contextProgrammeId={contextProgramme?.programmeId} />
      <section className="inbox-intake" aria-label="Sources">
        <h2 className="inbox-intake-heading">Sources</h2>
        <div className="inbox-sources-grid">
          <div className="inbox-source">
            <h3>Drop-in</h3>
            <p>Add a PDF, spreadsheet, or loss file. Each new file is its own arrival.</p>
            <SubmissionDropZone
              compact
              onBusyChange={(busy) => {
                if (busy) setActionMsg(null);
              }}
              onDraftCreated={(draft) => {
                setStatusFilter('PENDING_REVIEW');
                setSourceFilter('ALL');
                setSelectedDraftId(draft.draftId);
                setActionMsg(
                  draft.reusedExisting
                    ? `${draft.sourceFilename} is already in the queue. Its match and terms were left unchanged.`
                    : `Queued ${draft.sourceFilename} (${draft.sourceFileType}). Review the match before confirming.`,
                );
                refreshAll();
              }}
            />
          </div>

          <div className="inbox-source" data-testid="email-source">
            <h3>Email</h3>
            <p data-testid="email-door-status">
              {statusQ.isError ? 'Status unavailable' : email ? (email.connected ? 'Connected' : 'Not connected') : 'Checking email'}
            </p>
            <p>
              {statusQ.isError
                ? statusQ.error instanceof Error
                  ? statusQ.error.message
                  : 'The email source status could not be loaded.'
                : email?.message ?? 'Checking the email source.'}
            </p>
            {email?.inboxAddress && (
              <p>
                Address: <code>{email.inboxAddress}</code>
              </p>
            )}
            {email?.provider && email.provider !== 'NONE' && <p>Provider: {email.provider}</p>}
            {email && !email.connected && email.provider === 'NONE' && (
              <p>No mailbox is configured. New email drafts will not appear until it is.</p>
            )}
          </div>

          <div className="inbox-source" data-testid="folder-source">
            <h3>Watched folder</h3>
            {!folder ? (
              <p>Checking watched folders.</p>
            ) : (
              <>
                <p>
                  {folder.exists ? 'Root' : 'The watched-folder root is not on the server'}: <code>{folder.rootDir}</code>
                </p>
                {folder.watchedProgrammes.length > 0 ? (
                  <ul className="inbox-scores">
                    {folder.watchedProgrammes.map((wp) => (
                      <li key={wp.programmeId}>
                        {wp.programmeName}: {wp.watchedFolder}
                        {wp.resolvedExists ? '' : ', folder not found'}
                        {`, ${wp.pendingFiles} new files`}
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p>No programme has a watched folder yet. Set one in Programs, on the Files tab.</p>
                )}
              </>
            )}
            <button
              type="button"
              className="btn secondary"
              disabled={busyFolder}
              onClick={() => void handleScanFolders()}
              style={{ marginTop: 8 }}
            >
              {busyFolder ? 'Scanning…' : 'Scan watched folders'}
            </button>
          </div>
        </div>
      </section>

    </div>
  );
}