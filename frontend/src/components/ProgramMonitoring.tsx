import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { api } from '../api/client';
import {
  canAcceptNote,
  canFlagRerun,
  emailSource,
  executionStanding,
  flagStanding,
  folderSource,
  formatCheckedAt,
  historyAction,
  historySource,
  historyWhatChanged,
  houseBaseFromCatalog,
  newestChanges,
  programMonitoringApi,
  rerunResult,
  reviewStanding,
  watchStatusSentence,
  type ChangeItem,
  type ProgramChange,
  type ProgramChangeNote,
  type ProgramWatchSource,
  type ProgramWatchStatus,
} from '../api/programMonitoring';

export interface WatchProgrammeOption {
  programmeId: string;
  cedentName: string;
  programmeName: string;
}

const KIND_LABEL: Record<string, string> = {
  INFORMATIONAL: 'Information',
  TERMS_REVIEW: 'Terms to review',
  FINANCIAL_REVIEW: 'Financial terms to review',
  MODELLING_TREATMENT: 'Modelling decision',
  MODEL_INPUT: 'Model input',
};

const SOURCE_STATUS: Record<string, string> = {
  DISABLED: 'Off',
  IDLE: 'Idle',
  ERROR: 'Error',
  RETRY: 'Waiting to retry',
};

function programmeLabel(option: WatchProgrammeOption): string {
  return `${option.cedentName}, ${option.programmeName}`;
}

function sourceHealthLine(name: string, source: ProgramWatchSource | null, idleDetail: string): string {
  if (!source) return `${name}. ${idleDetail} Last check: Not recorded.`;
  const state = SOURCE_STATUS[source.status] ?? source.status;
  const error = source.lastError ? ` ${source.lastError}` : '';
  return `${name}. ${state}.${error} Last check: ${formatCheckedAt(source.lastTickAt)}.`;
}

function ItemLine({ item }: { item: ChangeItem }) {
  const written = item.applied ? 'Written' : 'Not written';
  if (item.key === 'modellingClarification') {
    return (
      <li>
        {item.label}. {KIND_LABEL[item.kind] ?? item.kind}. {written}. {item.incoming}
        {item.reason ? ` ${item.reason}` : ''}
      </li>
    );
  }
  const movement = item.current || item.incoming ? ` ${item.current || 'empty'} to ${item.incoming || 'empty'}.` : '';
  return (
    <li>
      {item.label}. {KIND_LABEL[item.kind] ?? item.kind}. {written}.{movement}
      {item.reason ? ` ${item.reason}` : ''}
    </li>
  );
}

function ChangeCard({
  change,
  programLabel,
  houseBase,
  onChanged,
}: {
  change: ProgramChange;
  programLabel: string;
  houseBase: string | null;
  onChanged: (change: ProgramChange) => void;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const detailId = `change-detail-${change.changeId}`;
  const sections = change.items.length > 0 ? change.items.map((item) => item.label).join(', ') : 'No sections recorded';
  const modelling = change.items.filter((item) => item.kind === 'MODELLING_TREATMENT' || item.kind === 'MODEL_INPUT');
  const otherItems = change.items.filter((item) => item.kind !== 'MODELLING_TREATMENT' && item.kind !== 'MODEL_INPUT');

  const replaceNote = (note: ProgramChangeNote) => {
    onChanged({ ...change, notes: change.notes.map((item) => (item.noteId === note.noteId ? note : item)) });
  };

  const optIn = async () => {
    if (!houseBase) return;
    setBusy('opt-in');
    setMessage(null);
    try {
      const result = await programMonitoringApi.optInRerun(change.changeId, houseBase);
      if (!result.ok) {
        setMessage(result.message);
        return;
      }
      onChanged(result.value);
      const recorded = rerunResult(result.value);
      setMessage(recorded ?? 'Opt-in recorded.');
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'The opt-in could not be sent.');
    } finally {
      setBusy(null);
    }
  };

  const flag = async () => {
    setBusy('flag');
    setMessage(null);
    try {
      const result = await programMonitoringApi.flagRerun(change.draftId);
      if (!result.ok) {
        setMessage(result.missing ? 'Flagging is not available from the server. No job was started.' : result.message);
        return;
      }
      onChanged(result.value);
      setMessage('Flag recorded. No job was started.');
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'The flag could not be recorded.');
    } finally {
      setBusy(null);
    }
  };

  const accept = async (noteId: string) => {
    setBusy(noteId);
    setMessage(null);
    try {
      const result = await programMonitoringApi.acceptNote(noteId);
      if (!result.ok) {
        setMessage(result.message);
        return;
      }
      replaceNote(result.value);
      setMessage('Note added to the programme. Terms were not changed and no job was started.');
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'The note could not be added.');
    } finally {
      setBusy(null);
    }
  };

  const dismiss = async (noteId: string) => {
    setBusy(noteId);
    setMessage(null);
    try {
      const result = await programMonitoringApi.dismissNote(noteId);
      if (!result.ok) {
        setMessage(result.message);
        return;
      }
      replaceNote(result.value);
      setMessage('Note dismissed. The programme was left unchanged.');
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'The note could not be dismissed.');
    } finally {
      setBusy(null);
    }
  };

  return (
    <li data-testid="program-change">
      <div className="inbox-history-row" data-testid="change-summary">
        <span title={historySource(change)}>{historySource(change)}</span>
        <span title={programLabel}>{programLabel}</span>
        <span title={historyWhatChanged(change)}>{historyWhatChanged(change)}</span>
        <span data-testid="change-action">{historyAction(change)}</span>
        <button
          type="button"
          className="btn btn-ghost"
          aria-expanded={open}
          aria-controls={detailId}
          onClick={() => setOpen((current) => !current)}
        >
          {open ? 'Hide' : 'Details'}
        </button>
      </div>
      {open && (
        <div className="inbox-history-detail" id={detailId}>
      <p>
        {formatCheckedAt(change.createdAt)}. Sections: {sections}.
      </p>
      {change.detail && <p className="inbox-note">{change.detail}</p>}
      {change.groupId && <p className="inbox-note">This file shares an arrival group. The other files stay as they are.</p>}
      <dl className="inbox-standing">
        <div>
          <dt>Review</dt>
          <dd>{reviewStanding(change)}</dd>
        </div>
        <div>
          <dt>Flag</dt>
          <dd data-testid="change-flag">{flagStanding(change)}</dd>
        </div>
        <div>
          <dt>Execution</dt>
          <dd data-testid="change-execution">{executionStanding(change)}</dd>
        </div>
        <div>
          <dt>Result</dt>
          <dd data-testid="rerun-result">{rerunResult(change) ?? 'No opt-in has been sent.'}</dd>
        </div>
      </dl>
      <p className="inbox-note">{change.termsChanged ? 'The server reports that financial terms changed.' : 'Financial terms were not changed.'}</p>
      {change.appliedFields.length > 0 && <p className="inbox-note">Written fields: {change.appliedFields.join(', ')}.</p>}
      {otherItems.length > 0 && (
        <ul className="inbox-scores">
          {otherItems.map((item) => (
            <ItemLine key={`${change.changeId}-${item.key}`} item={item} />
          ))}
        </ul>
      )}
      {modelling.length > 0 && (
        <>
          <p className="inbox-note">Modelling decisions</p>
          <ul className="inbox-scores">
            {modelling.map((item) => (
              <ItemLine key={`${change.changeId}-${item.key}`} item={item} />
            ))}
          </ul>
        </>
      )}
      {change.notes.map((note) => (
        <div key={note.noteId} data-testid="change-note">
          <p className="inbox-note">{note.body}</p>
          {note.status === 'PENDING_REVIEW' && (
            <div className="inbox-watch-row">
              {canAcceptNote(change, note) ? (
                <button type="button" className="btn secondary" disabled={busy !== null} onClick={() => void accept(note.noteId)}>
                  {busy === note.noteId ? 'Adding…' : 'Add note to programme'}
                </button>
              ) : (
                <p className="inbox-note">The note stays in review. A suggestion cannot be added to the programme.</p>
              )}
              <button type="button" className="btn btn-ghost" disabled={busy !== null} onClick={() => void dismiss(note.noteId)}>
                Dismiss note
              </button>
            </div>
          )}
        </div>
      ))}
      {!change.jobLaunched && !change.rerun.launched && (
        <div className="inbox-watch-row">
          <button
            type="button"
            className="btn secondary"
            data-testid="opt-in-rerun"
            disabled={busy !== null || !houseBase}
            onClick={() => void optIn()}
          >
            {busy === 'opt-in' ? 'Sending opt-in…' : 'Opt in with the house base'}
          </button>
          <p className="inbox-note">
            {houseBase
              ? `House base ${houseBase}. The submission file is not the loss curve. A flag does not start this run.`
              : 'The house base is not in the catalog, so this run is not sent.'}
          </p>
        </div>
      )}
      {canFlagRerun(change) && (
        <div className="inbox-watch-row">
          <button type="button" className="btn secondary" data-testid="flag-rerun" disabled={busy !== null} onClick={() => void flag()}>
            {busy === 'flag' ? 'Flagging…' : 'Flag for a later run'}
          </button>
          <p className="inbox-note">Records a flag only.</p>
        </div>
      )}
      {message && <p className="inbox-note">{message}</p>}
        </div>
      )}
    </li>
  );
}

export function ProgramMonitoring({
  programmes,
  contextProgrammeId,
}: {
  programmes: WatchProgrammeOption[];
  contextProgrammeId?: string | null;
}) {
  const qc = useQueryClient();
  const [programmeId, setProgrammeId] = useState(contextProgrammeId ?? '');
  const [emailDraft, setEmailDraft] = useState(false);
  const [emailTouched, setEmailTouched] = useState(false);
  const [folderDraft, setFolderDraft] = useState(false);
  const [folderTouched, setFolderTouched] = useState(false);
  const [saveMsg, setSaveMsg] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const [savingEmail, setSavingEmail] = useState(false);
  const [savingFolder, setSavingFolder] = useState(false);

  useEffect(() => {
    if (!programmeId && contextProgrammeId) setProgrammeId(contextProgrammeId);
  }, [contextProgrammeId, programmeId]);

  const watchQ = useQuery({
    queryKey: ['programWatchStatus'],
    queryFn: () => programMonitoringApi.getStatus(),
    refetchInterval: false,
    refetchOnWindowFocus: false,
  });

  const simSetsQ = useQuery({
    queryKey: ['simSets'],
    queryFn: () => api.listSimSets(),
    refetchInterval: false,
    refetchOnWindowFocus: false,
  });
  const houseBase = houseBaseFromCatalog(simSetsQ.data ?? []);

  const changesQ = useQuery({
    queryKey: ['programChanges', programmeId],
    queryFn: () => programMonitoringApi.listChanges(programmeId),
    enabled: Boolean(programmeId),
    refetchInterval: false,
    refetchOnWindowFocus: false,
  });

  const status: ProgramWatchStatus | null = watchQ.data?.available === true ? watchQ.data.status : null;
  const unavailable = watchQ.data?.available === false && watchQ.data.reason === 'missing';
  const watchError =
    watchQ.isError
      ? watchQ.error instanceof Error
        ? watchQ.error.message
        : 'Program watch could not be loaded.'
      : watchQ.data?.available === false && watchQ.data.reason === 'error'
        ? watchQ.data.message
        : null;
  const serverEmail = status?.emailEnabled === true;
  const serverFolder = folderSource(status, programmeId)?.enabled === true;

  useEffect(() => {
    setEmailDraft(serverEmail);
    setEmailTouched(false);
  }, [serverEmail]);

  useEffect(() => {
    setFolderDraft(serverFolder);
    setFolderTouched(false);
  }, [programmeId, serverFolder]);

  const patchSource = (source: ProgramWatchSource) => {
    qc.setQueryData(['programWatchStatus'], (current: typeof watchQ.data) => {
      if (!current || current.available !== true) return current;
      const sources = current.status.sources.some((item) => item.sourceId === source.sourceId)
        ? current.status.sources.map((item) => (item.sourceId === source.sourceId ? source : item))
        : [...current.status.sources, source];
      return {
        available: true as const,
        status: {
          ...current.status,
          emailEnabled: source.kind === 'EMAIL' ? source.enabled : current.status.emailEnabled,
          sources,
        },
      };
    });
  };

  const saveEmail = async () => {
    setSavingEmail(true);
    setSaveMsg(null);
    try {
      const result = await programMonitoringApi.setEmailEnabled(emailDraft);
      if (!result.ok) {
        setSaveMsg(result.missing ? 'Program watch is not available from the server. Nothing was turned on.' : result.message);
        return;
      }
      patchSource(result.value);
      setEmailTouched(false);
      setSaveMsg(result.value.enabled ? 'Email watch saved. The inbox is not checked until you run a check.' : 'Email watch saved. The shared inbox is off.');
    } catch (err) {
      setSaveMsg(err instanceof Error ? err.message : 'The email watch could not be saved.');
    } finally {
      setSavingEmail(false);
    }
  };

  const saveFolder = async () => {
    if (!programmeId) return;
    setSavingFolder(true);
    setSaveMsg(null);
    try {
      const result = await programMonitoringApi.setFolderEnabled(programmeId, folderDraft);
      if (!result.ok) {
        setSaveMsg(result.missing ? 'Program watch is not available from the server. Nothing was turned on.' : result.message);
        return;
      }
      patchSource(result.value);
      setFolderTouched(false);
      setSaveMsg(
        result.value.enabled
          ? 'Folder watch saved. The folder is not scanned until you run a check, and its path is unchanged.'
          : 'Folder watch saved. This program folder is off.',
      );
    } catch (err) {
      setSaveMsg(err instanceof Error ? err.message : 'The folder watch could not be saved.');
    } finally {
      setSavingFolder(false);
    }
  };

  const checkOnce = async () => {
    setChecking(true);
    setSaveMsg(null);
    try {
      const result = await programMonitoringApi.tick();
      if (!result.ok) {
        setSaveMsg(result.missing ? 'A source check is not available from the server.' : result.message);
        return;
      }
      await qc.invalidateQueries({ queryKey: ['programWatchStatus'] });
      if (result.value.busy) {
        setSaveMsg('A check is already running. No model job was started.');
        return;
      }
      const live = result.value.liveMail ? 'The next check will poll the configured mailbox.' : 'Live mail is off.';
      const rejected = result.value.filesRejected > 0 ? `, ${result.value.filesRejected} files left in place` : '';
      setSaveMsg(
        `Checked once. ${result.value.filesPickedUp} files picked up, ${result.value.foldersScanned} folder programmes scanned, ${result.value.changesAssessed} changes recorded${rejected}. ${live} No model job was started.`,
      );
    } catch (err) {
      setSaveMsg(err instanceof Error ? err.message : 'The source check failed.');
    } finally {
      setChecking(false);
    }
  };

  const replaceChange = (next: ProgramChange) => {
    qc.setQueryData(['programChanges', programmeId], (current: typeof changesQ.data) => {
      if (!current || current.available !== true) return current;
      return { available: true as const, changes: current.changes.map((item) => (item.changeId === next.changeId ? next : item)) };
    });
  };

  const standing = status ? watchStatusSentence(status) : '';
  const selectedProgramme = programmes.find((item) => item.programmeId === programmeId);
  const programLabel = selectedProgramme ? programmeLabel(selectedProgramme) : 'This program';
  const history = changesQ.data?.available === true ? newestChanges(changesQ.data.changes) : [];

  return (
    <section className="inbox-monitor" aria-label="Program watch" data-testid="program-watch">
      <div className="inbox-watch-controls">
      <h2 className="inbox-intake-heading">Program watch</h2>
      <div className="inbox-watch-row">
        <label>
          <input
            type="checkbox"
            data-testid="email-watch-enabled"
            checked={emailDraft}
            disabled={unavailable || savingEmail || watchQ.isLoading}
            onChange={(event) => {
              setEmailDraft(event.target.checked);
              setEmailTouched(true);
              setSaveMsg(null);
            }}
          />
          Watch shared inbox
        </label>
        <button type="button" className="btn secondary" data-testid="save-email-watch" disabled={unavailable || savingEmail || !emailTouched || watchQ.isLoading} onClick={() => void saveEmail()}>
          {savingEmail ? 'Saving…' : 'Save inbox watch'}
        </button>
      </div>
      <div className="inbox-watch-row">
        <label>
          Program
          <select
            aria-label="Program to watch"
            value={programmeId}
            onChange={(event) => {
              setProgrammeId(event.target.value);
              setFolderTouched(false);
              setSaveMsg(null);
            }}
          >
            <option value="">Choose a program</option>
            {contextProgrammeId && !programmes.some((item) => item.programmeId === contextProgrammeId) && (
              <option value={contextProgrammeId}>{contextProgrammeId}</option>
            )}
            {programmes.map((item) => (
              <option key={item.programmeId} value={item.programmeId}>
                {programmeLabel(item)}
              </option>
            ))}
          </select>
        </label>
        <label>
          <input
            type="checkbox"
            data-testid="watch-enabled"
            checked={folderDraft}
            disabled={!programmeId || unavailable || savingFolder || watchQ.isLoading}
            onChange={(event) => {
              setFolderDraft(event.target.checked);
              setFolderTouched(true);
              setSaveMsg(null);
            }}
          />
          Watch this folder
        </label>
        <button type="button" className="btn secondary" data-testid="save-watch" disabled={!programmeId || unavailable || savingFolder || !folderTouched || watchQ.isLoading} onClick={() => void saveFolder()}>
          {savingFolder ? 'Saving…' : 'Save folder watch'}
        </button>
        <button type="button" className="btn btn-ghost" data-testid="check-sources" disabled={unavailable || checking || watchQ.isLoading} onClick={() => void checkOnce()}>
          {checking ? 'Checking…' : 'Check sources once'}
        </button>
      </div>
      <p className="inbox-note" data-testid="watch-state">
        {watchQ.isLoading
          ? 'Loading the saved watch.'
          : unavailable
            ? 'Program watch is not available from the server. Nothing is turned on from this page.'
            : watchError
              ? watchError
              : standing}
      </p>
      {saveMsg && (
        <p className="inbox-note" data-testid="watch-save-msg">
          {saveMsg}
        </p>
      )}
      <ul className="inbox-health" data-testid="source-health">
        {unavailable || watchError ? (
          <li>Source health is not available from the server. Last check: Not recorded.</li>
        ) : (
          <>
            <li>{sourceHealthLine('Email', emailSource(status), 'Not loaded.')}</li>
            <li>
              {programmeId
                ? sourceHealthLine('Watched folder', folderSource(status, programmeId), 'Not turned on.')
                : 'Watched folder. Choose a program to see its folder watch. Last check: Not recorded.'}
            </li>
          </>
        )}
      </ul>
      </div>

      <h2 className="inbox-intake-heading">Program history</h2>
      <div data-testid="program-changes">
        {!programmeId ? (
          <p className="inbox-note">Choose a program to see its history.</p>
        ) : changesQ.isLoading ? (
          <p className="inbox-note">Loading changes.</p>
        ) : changesQ.isError ? (
          <p className="inbox-note">{changesQ.error instanceof Error ? changesQ.error.message : 'Changes could not be loaded.'}</p>
        ) : changesQ.data?.available === false && changesQ.data.reason === 'missing' ? (
          <p className="inbox-note">Change history is not available from the server.</p>
        ) : changesQ.data?.available === false ? (
          <p className="inbox-note">{changesQ.data.message}</p>
        ) : (changesQ.data?.changes.length ?? 0) === 0 ? (
          <p className="inbox-note">No history recorded for this program.</p>
        ) : (
          <>
            <p className="inbox-note">Newest first. Open a row for the review, the flag, and the result. A flag does not start a job.</p>
            <div className="inbox-history-head" aria-hidden="true">
              <span>Source</span>
              <span>Program</span>
              <span>What changed</span>
              <span>Action</span>
              <span />
            </div>
            <ul className="inbox-history" data-testid="program-history">
              {history.map((change) => (
                <ChangeCard
                  key={change.changeId}
                  change={change}
                  programLabel={programLabel}
                  houseBase={houseBase}
                  onChanged={replaceChange}
                />
              ))}
            </ul>
          </>
        )}
      </div>
    </section>
  );
}
