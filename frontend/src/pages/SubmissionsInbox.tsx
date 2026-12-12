import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import {
  intakeApi,
  type IntakeDraftStatus,
  type SubmissionConfirmResponse,
  type SubmissionDraftOut,
} from '../api/intake';
import { SortableTh } from '../components/SortableTh';
import { SubmissionDropZone } from '../components/SubmissionDropZone';
import { SubmissionReviewCard } from '../components/SubmissionReviewCard';
import { AiAgentBar } from '../components/AiAgentCoPilot';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import '../styles/workbench-scope.css';

const DOOR_BADGE: Record<string, string> = {
  DROP_IN: 'Drop-in',
  EMAIL: 'Email',
  FOLDER: 'Folder',
};

export function SubmissionsInbox({
  onOpenProgramme,
}: {
  onOpenProgramme?: (programmeId: string) => void;
}) {
  const qc = useQueryClient();
  const [statusFilter, setStatusFilter] = useState<IntakeDraftStatus | 'ALL'>('PENDING_REVIEW');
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
    queryKey: ['intakeDrafts', statusFilter],
    queryFn: () => intakeApi.listDrafts(statusFilter === 'ALL' ? undefined : { status: statusFilter }),
  });

  const drafts = sortBy(draftsQ.data ?? [], draftSort, (d, column) => {
    switch (column) {
      case 'file':
        return d.sourceFilename;
      case 'door':
        return DOOR_BADGE[d.door] ?? d.door;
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
  const selectedDraft: SubmissionDraftOut | null =
    drafts.find((d) => d.draftId === selectedDraftId) ?? drafts[0] ?? null;

  const refreshAll = () => {
    qc.invalidateQueries({ queryKey: ['intakeDrafts'] });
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
      setActionMsg(
        `Scanned ${res.scannedProgrammes} watched folder(s): ${res.pickedUpCount} new draft(s) queued, ${res.skippedCount} already processed.`,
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
      <AiAgentBar agentRole="SUBMISSIONS_INTAKE" />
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
        </div>

      {/* Selected Draft Review Panel */}
      {selectedDraft && (
        <SubmissionReviewCard
          draft={selectedDraft}
          onConfirmed={(res: SubmissionConfirmResponse) => {
            setActionMsg(
              res.action === 'CREATED_DRAFT_PROGRAMME'
                ? `Confirmed into CMS: created draft programme "${res.contract.programmeName}" (${res.contract.status}).`
                : `Confirmed into CMS: updated "${res.contract.programmeName}" (status unchanged: ${res.contract.status}).`,
            );
            refreshAll();
          }}
          onDiscarded={(d) => {
            setActionMsg(`Discarded draft "${d.sourceFilename}" — CMS unchanged.`);
            refreshAll();
          }}
        />
      )}

      {/* Draft Queue Table */}
      <div className="card inbox-queue" style={{ margin: 0 }}>
        <div className="card-title" style={{ flexWrap: 'wrap', gap: 10 }}>
          <span>Submissions Draft Queue ({drafts.length})</span>
          <div className="tab-rail" aria-label="Draft status">
            {(['PENDING_REVIEW', 'CONFIRMED', 'DISCARDED', 'ALL'] as const).map((st) => (
              <button
                key={st}
                type="button"
                className={`tab ${statusFilter === st ? 'active' : ''}`}
                aria-pressed={statusFilter === st}
                onClick={() => setStatusFilter(st)}
              >
                {st === 'PENDING_REVIEW' ? 'Pending Review' : st === 'ALL' ? 'All' : st}
              </button>
            ))}
          </div>
        </div>
        {drafts.length === 0 ? (
          <div style={{ color: 'var(--text-muted)', fontSize: 'var(--fs-sm)', padding: '12px 0' }}>
            No submission drafts in this view. Use an intake door below to create one.
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <SortableTh column="file" sort={draftSort} onSort={onDraftSort}>Source File</SortableTh>
                  <SortableTh column="door" sort={draftSort} onSort={onDraftSort}>Door</SortableTh>
                  <SortableTh column="type" sort={draftSort} onSort={onDraftSort}>Type</SortableTh>
                  <SortableTh column="cedent" sort={draftSort} onSort={onDraftSort}>Cedent / Programme</SortableTh>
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
                      {d.simSetId && <div style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>{d.simSetId}</div>}
                    </td>
                    <td>{DOOR_BADGE[d.door] ?? d.door}</td>
                    <td>{d.sourceFileType}</td>
                    <td>
                      <div>{d.extracted.cedentName || '—'}</div>
                      <div style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
                        {d.extracted.programmeName || d.targetProgrammeLabel || 'New draft programme'}
                      </div>
                    </td>
                    <td className="num">{d.extracted.layers.length}</td>
                    <td className="num">{Math.round(d.overallConfidence * 100)}%</td>
                    <td>{d.status}</td>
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
      <section className="inbox-intake" aria-label="Intake">
        <h2 className="inbox-intake-heading">Intake</h2>
      <div className="inbox-intake-grid">
        {/* Door 1: Drop-in */}
        <div className="card" style={{ margin: 0 }}>
          <div className="card-title">
            <span>1. Drop-in Submissions</span>
            <span className="pill">Shared Inbox</span>
          </div>
          <SubmissionDropZone
            compact
            onDraftCreated={(draft) => {
              setStatusFilter('PENDING_REVIEW');
              setSelectedDraftId(draft.draftId);
              setActionMsg(`Queued draft from ${draft.sourceFilename} (${draft.sourceFileType}) — review it above before confirming.`);
              refreshAll();
            }}
          />
        </div>

        {/* Door 2: Email */}
        <div className="card" style={{ margin: 0 }} data-testid="email-door-card">
          <div className="card-title">
            <span>2. Submissions Email</span>
            <span
              className="pill"
              data-testid="email-door-status"
              style={{
                background: email?.connected ? 'var(--positive-bg)' : 'var(--warning-bg)',
                color: email?.connected ? 'var(--positive)' : 'var(--warning)',
                borderColor: 'transparent',
              }}
            >
              {email?.connected ? 'Connected' : 'Not connected'}
            </span>
          </div>
          <div style={{ fontSize: 'var(--fs-sm)', color: 'var(--text-muted)', marginBottom: 10 }}>
            {email?.message ?? 'Checking submissions email inbox status…'}
          </div>
          {email?.inboxAddress && (
            <div style={{ fontSize: 'var(--fs-xs)', marginBottom: 10 }}>
              Configured address: <code>{email.inboxAddress}</code>
            </div>
          )}
          <div style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
            Inbound mail is polled server-side by an operator or scheduled job; new drafts appear in the queue below.
          </div>
        </div>

        {/* Door 3: Watched Folders */}
        <div className="card" style={{ margin: 0 }} data-testid="folder-door-card">
          <div className="card-title">
            <span>3. Watched Programme Folders</span>
            <span className="pill">{folder?.watchedProgrammes.length ?? 0} watched</span>
          </div>
          <div style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)', marginBottom: 8 }}>
            Root: <code>{folder?.rootDir ?? '…'}</code>
          </div>
          {folder && folder.watchedProgrammes.length > 0 ? (
            <div style={{ fontSize: 'var(--fs-xs)', marginBottom: 10 }}>
              {folder.watchedProgrammes.slice(0, 4).map((wp) => (
                <div key={wp.programmeId} style={{ display: 'flex', justifyContent: 'space-between', padding: '2px 0' }}>
                  <span>{wp.programmeName}</span>
                  <code>{wp.watchedFolder} ({wp.pendingFiles} new)</code>
                </div>
              ))}
            </div>
          ) : (
            <div style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)', marginBottom: 10 }}>
              Configure a watched folder on any programme under Contracts → Intake.
            </div>
          )}
          <button
            type="button"
            className="btn secondary"
            disabled={busyFolder}
            onClick={() => void handleScanFolders()}
          >
            {busyFolder ? 'Scanning…' : 'Scan All Folders'}
          </button>
        </div>
      </div>
      </section>

    </div>
  );
}