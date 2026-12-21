import { actorNameHeaders } from '../audit/rememberedName';
import { apiUrl, readableError } from './client';

export type WatchSourceKind = 'EMAIL' | 'FOLDER';
export type WatchSourceStatus = 'DISABLED' | 'IDLE' | 'ERROR' | 'RETRY';
export type LinkAuthority = 'SUGGESTED' | 'CONFIRMED_CHOICE' | 'AMBIGUOUS' | 'UNRESOLVED' | 'DISCARDED';
export type ChangeOutcome =
  | 'CHANGED'
  | 'UNCHANGED'
  | 'DUPLICATE'
  | 'IGNORED_AMBIGUOUS'
  | 'IGNORED_UNRESOLVED'
  | 'IGNORED_DISCARDED'
  | 'PROGRAMME_NOT_FOUND';
export type ChangeItemKind = 'INFORMATIONAL' | 'TERMS_REVIEW' | 'FINANCIAL_REVIEW' | 'MODELLING_TREATMENT' | 'MODEL_INPUT';
export type RerunState = 'REVIEW' | 'FLAGGED' | 'BLOCKED' | 'NOT_APPLICABLE' | 'REFUSED' | 'FAILED' | 'EXECUTED' | 'DUPLICATE';
export type ChangeNoteStatus = 'PENDING_REVIEW' | 'ACCEPTED' | 'DISMISSED';

export interface ProgramWatchSource {
  sourceId: string;
  kind: WatchSourceKind;
  programmeId: string | null;
  enabled: boolean;
  status: WatchSourceStatus;
  lastError: string | null;
  lastTickAt: string | null;
}

export interface ProgramWatchStatus {
  schedulerOptIn: boolean;
  schedulerActive: boolean;
  schedulerIntervalSeconds: number;
  liveMail: boolean;
  credentialsConfigured: boolean;
  inboxAddress: string | null;
  provider: string;
  emailEnabled: boolean;
  syntheticEnabled: boolean;
  sources: ProgramWatchSource[];
  maxMessagesPerTick: number;
  maxDraftsPerTick: number;
}

export interface ProgramWatchTick {
  emailProcessed: number;
  emailFailed: number;
  emailRetried: number;
  foldersScanned: number;
  filesPickedUp: number;
  pendingEvents: number;
  confirmedEvents: number;
  changesAssessed: number;
  filesRejected: number;
  liveMail: boolean;
  busy: boolean;
}

export interface ChangeItem {
  key: string;
  kind: ChangeItemKind;
  label: string;
  current: string;
  incoming: string;
  applied: boolean;
  source: string;
  reason: string;
}

export interface RerunFlag {
  state: RerunState;
  enabled: boolean;
  launched: boolean;
  valid: boolean;
  optIn: boolean;
  refusalCode: string | null;
  reason: string;
  machinery: string | null;
  entryPoint: string | null;
  programmeId: string | null;
  modelInputKeys: string[];
}

export interface ProgramChangeNote {
  noteId: string;
  changeId: string;
  programmeId: string | null;
  status: ChangeNoteStatus;
  category: string;
  body: string;
  linkAuthority: LinkAuthority;
  suggestionVerified: boolean;
  acceptedNoteId: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface ProgramChange {
  changeId: string;
  programmeId: string | null;
  draftId: string;
  outcome: ChangeOutcome;
  linkAuthority: LinkAuthority;
  suggestionVerified: boolean;
  matchStatus: string;
  door: string;
  sourceFilename: string;
  sourceRef: string;
  sourceHash: string;
  sourceFileType: string;
  groupId: string | null;
  contentHash: string;
  detail: string;
  items: ChangeItem[];
  appliedFields: string[];
  termsChanged: boolean;
  jobLaunched: boolean;
  rerun: RerunFlag;
  notes: ProgramChangeNote[];
  createdAt: string;
  updatedAt: string;
}

export type WatchLoad =
  | { available: true; status: ProgramWatchStatus }
  | { available: false; reason: 'missing' }
  | { available: false; reason: 'error'; message: string };

export type ChangeLoad =
  | { available: true; changes: ProgramChange[] }
  | { available: false; reason: 'missing' }
  | { available: false; reason: 'error'; message: string };

export type MutationResult<T> = { ok: true; value: T } | { ok: false; missing: boolean; message: string };

const ITEM_KINDS: ChangeItemKind[] = ['INFORMATIONAL', 'TERMS_REVIEW', 'FINANCIAL_REVIEW', 'MODELLING_TREATMENT', 'MODEL_INPUT'];
const RERUN_STATES: RerunState[] = ['REVIEW', 'FLAGGED', 'BLOCKED', 'NOT_APPLICABLE', 'REFUSED', 'FAILED', 'EXECUTED', 'DUPLICATE'];

/** House curve the existing recipe execute route already uses. */
export const HOUSE_BASE_SIM_SET_ID = 'sim-synth-cat-v1-100k';

export function houseBaseFromCatalog(sets: { simSetId: string; isIndustryCatalog?: boolean }[]): string | null {
  const house = sets.find((set) => set.simSetId === HOUSE_BASE_SIM_SET_ID && set.isIndustryCatalog !== true);
  return house ? HOUSE_BASE_SIM_SET_ID : null;
}
const NOTE_STATUSES: ChangeNoteStatus[] = ['PENDING_REVIEW', 'ACCEPTED', 'DISMISSED'];
const AUTHORITIES: LinkAuthority[] = ['SUGGESTED', 'CONFIRMED_CHOICE', 'AMBIGUOUS', 'UNRESOLVED', 'DISCARDED'];
const OUTCOMES: ChangeOutcome[] = ['CHANGED', 'UNCHANGED', 'DUPLICATE', 'IGNORED_AMBIGUOUS', 'IGNORED_UNRESOLVED', 'IGNORED_DISCARDED', 'PROGRAMME_NOT_FOUND'];

async function requestJson(path: string, init?: RequestInit): Promise<{ status: number; body: unknown; message: string }> {
  let res: Response;
  try {
    res = await fetch(apiUrl(path), {
      ...init,
      headers: actorNameHeaders({
        ...(init?.body !== undefined ? { 'Content-Type': 'application/json' } : {}),
        ...Object.fromEntries(new Headers(init?.headers).entries()),
      }),
    });
  } catch (err) {
    const message = err instanceof Error ? err.message : 'The server could not be reached.';
    return { status: 0, body: null, message };
  }
  const text = await res.text();
  if (!res.ok) return { status: res.status, body: null, message: readableError(res.status, text) };
  if (!text) return { status: res.status, body: null, message: '' };
  try {
    return { status: res.status, body: JSON.parse(text) as unknown, message: '' };
  } catch {
    return { status: res.status, body: null, message: 'The server returned a response that was not JSON.' };
  }
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function asString(value: unknown): string {
  if (typeof value === 'string') return value;
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return '';
}

function asNullableString(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
}

function oneOf<T extends string>(value: unknown, allowed: readonly T[], fallback: T): T {
  return allowed.includes(value as T) ? (value as T) : fallback;
}

function unavailable(status: number, message: string): { available: false; reason: 'missing' } | { available: false; reason: 'error'; message: string } {
  if (status === 404) return { available: false, reason: 'missing' };
  return { available: false, reason: 'error', message: message || 'The server could not complete the request.' };
}

function mutationError(status: number, message: string): MutationResult<never> {
  return { ok: false, missing: status === 404, message: message || 'The server could not complete the request.' };
}

export function readWatchSource(value: unknown): ProgramWatchSource | null {
  const row = asRecord(value);
  if (!row) return null;
  const kind = row.kind === 'FOLDER' ? 'FOLDER' : row.kind === 'EMAIL' ? 'EMAIL' : null;
  if (!kind) return null;
  const status = oneOf(row.status, ['DISABLED', 'IDLE', 'ERROR', 'RETRY'] as const, 'DISABLED');
  return {
    sourceId: asString(row.sourceId) || (kind === 'EMAIL' ? 'email' : 'folder'),
    kind,
    programmeId: asNullableString(row.programmeId),
    enabled: row.enabled === true,
    status,
    lastError: asNullableString(row.lastError),
    lastTickAt: asNullableString(row.lastTickAt),
  };
}

export function readWatchStatus(body: unknown): ProgramWatchStatus {
  const row = asRecord(body) ?? {};
  const sources = Array.isArray(row.sources) ? row.sources.map(readWatchSource).filter((item): item is ProgramWatchSource => item !== null) : [];
  return {
    schedulerOptIn: row.schedulerOptIn === true,
    schedulerActive: row.schedulerActive === true,
    schedulerIntervalSeconds: typeof row.schedulerIntervalSeconds === 'number' ? row.schedulerIntervalSeconds : 0,
    liveMail: row.liveMail === true,
    credentialsConfigured: row.credentialsConfigured === true,
    inboxAddress: asNullableString(row.inboxAddress),
    provider: asString(row.provider) || 'NONE',
    emailEnabled: row.emailEnabled === true,
    syntheticEnabled: row.syntheticEnabled === true,
    sources,
    maxMessagesPerTick: typeof row.maxMessagesPerTick === 'number' ? row.maxMessagesPerTick : 5,
    maxDraftsPerTick: typeof row.maxDraftsPerTick === 'number' ? row.maxDraftsPerTick : 20,
  };
}

export function readWatchTick(body: unknown): ProgramWatchTick {
  const row = asRecord(body) ?? {};
  const num = (key: string) => (typeof row[key] === 'number' ? (row[key] as number) : 0);
  return {
    emailProcessed: num('emailProcessed'),
    emailFailed: num('emailFailed'),
    emailRetried: num('emailRetried'),
    foldersScanned: num('foldersScanned'),
    filesPickedUp: num('filesPickedUp'),
    pendingEvents: num('pendingEvents'),
    confirmedEvents: num('confirmedEvents'),
    changesAssessed: num('changesAssessed'),
    filesRejected: num('filesRejected'),
    liveMail: row.liveMail === true,
    busy: row.busy === true,
  };
}

/** Status line. Missing flags stay off, so a partial payload cannot look like a running scheduler. */
export function watchStatusSentence(status: ProgramWatchStatus): string {
  const interval = status.schedulerActive && status.schedulerIntervalSeconds > 0
    ? `, every ${status.schedulerIntervalSeconds} seconds`
    : '';
  const scheduler = status.schedulerActive ? `The scheduler is on${interval}.` : 'The scheduler is off.';
  const flag = status.schedulerOptIn ? 'The deployment flag is on.' : 'The deployment flag is off.';
  const live = status.liveMail ? 'The next check will poll the configured mailbox.' : 'Live mail is off.';
  const credentials = status.credentialsConfigured
    ? 'Mailbox credentials are on the server. That does not mean a mailbox was opened.'
    : 'No mailbox credentials are configured.';
  return `${scheduler} ${flag} ${live} ${credentials} Saving a watch does not check sources and does not start a model job.`;
}

function readItem(value: unknown): ChangeItem | null {
  const row = asRecord(value);
  if (!row) return null;
  const kind = oneOf(row.kind, ITEM_KINDS, 'INFORMATIONAL');
  return {
    key: asString(row.key),
    kind,
    label: asString(row.label) || asString(row.key) || 'Field',
    current: asString(row.current),
    incoming: asString(row.incoming),
    applied: row.applied === true,
    source: asString(row.source),
    reason: asString(row.reason),
  };
}

function readRerun(value: unknown): RerunFlag {
  const row = asRecord(value) ?? {};
  return {
    state: oneOf(row.state, RERUN_STATES, 'NOT_APPLICABLE'),
    enabled: row.enabled === true,
    launched: row.launched === true,
    valid: row.valid === true,
    optIn: row.optIn === true,
    refusalCode: asNullableString(row.refusalCode),
    reason: asString(row.reason),
    machinery: asNullableString(row.machinery),
    entryPoint: asNullableString(row.entryPoint),
    programmeId: asNullableString(row.programmeId),
    modelInputKeys: Array.isArray(row.modelInputKeys) ? row.modelInputKeys.filter((item): item is string => typeof item === 'string') : [],
  };
}

export function readChangeNote(value: unknown): ProgramChangeNote | null {
  const row = asRecord(value);
  if (!row) return null;
  const noteId = asString(row.noteId);
  if (!noteId) return null;
  return {
    noteId,
    changeId: asString(row.changeId),
    programmeId: asNullableString(row.programmeId),
    status: oneOf(row.status, NOTE_STATUSES, 'PENDING_REVIEW'),
    category: asString(row.category),
    body: asString(row.body),
    linkAuthority: oneOf(row.linkAuthority, AUTHORITIES, 'SUGGESTED'),
    suggestionVerified: row.suggestionVerified === true,
    acceptedNoteId: asNullableString(row.acceptedNoteId),
    createdAt: asString(row.createdAt),
    updatedAt: asString(row.updatedAt),
  };
}

export function readProgramChange(value: unknown): ProgramChange | null {
  const row = asRecord(value);
  if (!row) return null;
  const changeId = asString(row.changeId);
  if (!changeId) return null;
  const notes = Array.isArray(row.notes) ? row.notes.map(readChangeNote).filter((item): item is ProgramChangeNote => item !== null) : [];
  const items = Array.isArray(row.items) ? row.items.map(readItem).filter((item): item is ChangeItem => item !== null) : [];
  return {
    changeId,
    programmeId: asNullableString(row.programmeId),
    draftId: asString(row.draftId),
    outcome: oneOf(row.outcome, OUTCOMES, 'UNCHANGED'),
    linkAuthority: oneOf(row.linkAuthority, AUTHORITIES, 'SUGGESTED'),
    suggestionVerified: row.suggestionVerified === true,
    matchStatus: asString(row.matchStatus),
    door: asString(row.door),
    sourceFilename: asString(row.sourceFilename),
    sourceRef: asString(row.sourceRef),
    sourceHash: asString(row.sourceHash),
    sourceFileType: asString(row.sourceFileType),
    groupId: asNullableString(row.groupId),
    contentHash: asString(row.contentHash),
    detail: asString(row.detail),
    items,
    appliedFields: Array.isArray(row.appliedFields) ? row.appliedFields.filter((item): item is string => typeof item === 'string') : [],
    termsChanged: row.termsChanged === true,
    jobLaunched: row.jobLaunched === true,
    rerun: readRerun(row.rerun),
    notes,
    createdAt: asString(row.createdAt),
    updatedAt: asString(row.updatedAt),
  };
}

export function readProgramChanges(body: unknown): ProgramChange[] {
  const list = Array.isArray(body) ? body : Array.isArray(asRecord(body)?.changes) ? (asRecord(body)?.changes as unknown[]) : [];
  return list.map(readProgramChange).filter((item): item is ProgramChange => item !== null);
}

export function formatCheckedAt(iso: string | null | undefined): string {
  if (!iso) return 'Not recorded';
  const moment = new Date(iso);
  if (Number.isNaN(moment.getTime())) return iso;
  return moment.toLocaleString('en-GB', {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
    timeZone: 'Europe/London',
  });
}

export function folderSource(status: ProgramWatchStatus | null | undefined, programmeId: string): ProgramWatchSource | null {
  if (!programmeId) return null;
  return status?.sources.find((item) => item.kind === 'FOLDER' && item.programmeId === programmeId) ?? null;
}

export function emailSource(status: ProgramWatchStatus | null | undefined): ProgramWatchSource | null {
  return status?.sources.find((item) => item.kind === 'EMAIL') ?? null;
}

/** Review is a person looking at a note or a model input. It is not a flag and not a job. */
export function reviewStanding(change: ProgramChange): string {
  const pending = change.notes.some((note) => note.status === 'PENDING_REVIEW');
  const suggested = change.linkAuthority === 'SUGGESTED' || change.suggestionVerified !== true;
  if (suggested && change.linkAuthority !== 'CONFIRMED_CHOICE') {
    return pending
      ? 'Needs a person. The match is only a suggestion, so this note cannot be added to the programme yet.'
      : 'The match is only a suggestion. Nothing is waiting to be added to the programme.';
  }
  if (change.rerun.state === 'REVIEW') {
    return pending
      ? 'Needs a person to review the model input and the note.'
      : 'Needs a person to review the model input.';
  }
  if (pending) return 'A note is waiting for a person. It is not on the programme yet.';
  if (change.notes.some((note) => note.status === 'ACCEPTED')) return 'The note was added to the programme. Terms were not changed by that step.';
  if (change.notes.some((note) => note.status === 'DISMISSED')) return 'The note was dismissed. The programme was left unchanged.';
  return 'Nothing is waiting for review.';
}

/** A flag marks a later run. It does not start one. */
export function flagStanding(change: ProgramChange): string {
  switch (change.rerun.state) {
    case 'FLAGGED':
      return 'Marked for a later run. This mark does not start a job.';
    case 'REVIEW':
      return 'Not flagged.';
    case 'BLOCKED':
      return 'Cannot be flagged while the match is only a suggestion.';
    default:
      return 'No flag applies.';
  }
}

/** Execution is only a launched job. A flag and a refusal are never execution. */
export function executionStanding(change: ProgramChange): string {
  if (change.jobLaunched || change.rerun.launched) return 'A model job was launched.';
  return 'No job was launched.';
}

const DOOR_LABEL: Record<string, string> = {
  DROP_IN: 'Drop-in',
  EMAIL: 'Email',
  FOLDER: 'Watched folder',
};

/** Newest recorded change first. A missing time sorts after a real one. */
export function newestChanges(changes: ProgramChange[]): ProgramChange[] {
  return [...changes].sort((a, b) => {
    const at = Date.parse(a.createdAt);
    const bt = Date.parse(b.createdAt);
    const aTime = Number.isNaN(at) ? 0 : at;
    const bTime = Number.isNaN(bt) ? 0 : bt;
    if (bTime !== aTime) return bTime - aTime;
    return b.changeId.localeCompare(a.changeId);
  });
}

/** Door and file name. Hashes, ids, and group keys stay out of the summary. */
export function historySource(change: ProgramChange): string {
  const door = DOOR_LABEL[change.door] ?? 'Source not recorded';
  return change.sourceFilename ? `${door}, ${change.sourceFilename}` : door;
}

/** Labels only. Paths, incoming wording, ids, and note text stay in the opened row. */
export function historyWhatChanged(change: ProgramChange): string {
  if (change.outcome === 'DUPLICATE' || change.rerun.state === 'DUPLICATE') return 'Same content already assessed';
  const labels = [
    ...new Set(
      change.items
        .filter((item) => item.key !== 'profile.external_file_path')
        .map((item) => item.label)
        .filter(Boolean),
    ),
  ];
  if (labels.length === 0) {
    if (change.termsChanged) return 'Financial terms';
    if (change.outcome === 'CHANGED') return 'Recorded change';
    return 'No term change';
  }
  const shown = labels.slice(0, 3);
  const extra = labels.length - shown.length;
  return extra > 0 ? `${shown.join(', ')}, and ${extra} more` : shown.join(', ');
}

/** One next step. Review text, refusal codes, and job machinery stay in the opened row. */
export function historyAction(change: ProgramChange): string {
  if (change.jobLaunched || change.rerun.launched) return 'Job launched';
  if (change.rerun.state === 'REFUSED') return 'Refused';
  if (change.rerun.state === 'FAILED') return 'Failed';
  if (change.outcome === 'DUPLICATE' || change.rerun.state === 'DUPLICATE') return 'Already recorded';
  if (change.rerun.state === 'FLAGGED') return 'Flagged for later';
  if (change.linkAuthority === 'SUGGESTED' || change.suggestionVerified !== true) return 'Suggestion only';
  if (change.notes.some((note) => note.status === 'PENDING_REVIEW')) return 'Review the note';
  if (change.rerun.state === 'REVIEW') return 'Review';
  return 'No action';
}

/** Opt-in result, including a refusal. Absent until an opt-in has been recorded. */
export function rerunResult(change: ProgramChange): string | null {
  const code = change.rerun.refusalCode ? `${change.rerun.refusalCode}. ` : '';
  const reason = change.rerun.reason ? `${change.rerun.reason}` : '';
  switch (change.rerun.state) {
    case 'REFUSED':
      return `Refused. ${code}${reason}`.trim();
    case 'FAILED':
      return `Failed. ${code}${reason}`.trim();
    case 'DUPLICATE':
      return `Already recorded. ${code}${reason}`.trim();
    case 'EXECUTED':
      return reason || 'The stored recipe ran on the house base.';
    default:
      return null;
  }
}

export function canFlagRerun(change: ProgramChange): boolean {
  return (
    change.linkAuthority === 'CONFIRMED_CHOICE' &&
    change.suggestionVerified === true &&
    change.rerun.state === 'REVIEW' &&
    change.rerun.valid === true &&
    change.jobLaunched !== true &&
    change.rerun.launched !== true
  );
}

export function canAcceptNote(change: ProgramChange, note: ProgramChangeNote): boolean {
  return (
    note.status === 'PENDING_REVIEW' &&
    change.linkAuthority === 'CONFIRMED_CHOICE' &&
    change.suggestionVerified === true &&
    note.suggestionVerified === true &&
    note.linkAuthority === 'CONFIRMED_CHOICE'
  );
}

export const programMonitoringApi = {
  getStatus: async (): Promise<WatchLoad> => {
    const res = await requestJson('/api/program-watch/status');
    if (res.status !== 200) return unavailable(res.status, res.message);
    return { available: true, status: readWatchStatus(res.body) };
  },

  setEmailEnabled: async (enabled: boolean): Promise<MutationResult<ProgramWatchSource>> => {
    const res = await requestJson('/api/program-watch/sources/email', {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    });
    if (res.status !== 200) return mutationError(res.status, res.message);
    const source = readWatchSource(res.body);
    if (!source) return { ok: false, missing: false, message: 'The server did not return the email watch.' };
    return { ok: true, value: source };
  },

  setFolderEnabled: async (programmeId: string, enabled: boolean): Promise<MutationResult<ProgramWatchSource>> => {
    const res = await requestJson(`/api/program-watch/sources/folders/${encodeURIComponent(programmeId)}`, {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    });
    if (res.status !== 200) return mutationError(res.status, res.message);
    const source = readWatchSource(res.body);
    if (!source) return { ok: false, missing: false, message: 'The server did not return the folder watch.' };
    return { ok: true, value: source };
  },

  tick: async (): Promise<MutationResult<ProgramWatchTick>> => {
    const res = await requestJson('/api/program-watch/tick', { method: 'POST', body: JSON.stringify({}) });
    if (res.status !== 200) return mutationError(res.status, res.message);
    return { ok: true, value: readWatchTick(res.body) };
  },

  listChanges: async (programmeId: string): Promise<ChangeLoad> => {
    const res = await requestJson(`/api/program-changes?programmeId=${encodeURIComponent(programmeId)}`);
    if (res.status !== 200) return unavailable(res.status, res.message);
    return { available: true, changes: readProgramChanges(res.body) };
  },

  optInRerun: async (changeId: string, baseSimSetId: string): Promise<MutationResult<ProgramChange>> => {
    if (baseSimSetId !== HOUSE_BASE_SIM_SET_ID) {
      return { ok: false, missing: false, message: 'The house base is not available, so the run was not sent.' };
    }
    const res = await requestJson(`/api/program-changes/${encodeURIComponent(changeId)}/rerun`, {
      method: 'POST',
      body: JSON.stringify({ optIn: true, baseSimSetId: HOUSE_BASE_SIM_SET_ID }),
    });
    if (res.status !== 200) return mutationError(res.status, res.message);
    const change = readProgramChange(res.body);
    if (!change) return { ok: false, missing: false, message: 'The server did not return the opt-in result.' };
    return { ok: true, value: change };
  },

  flagRerun: async (draftId: string): Promise<MutationResult<ProgramChange>> => {
    const res = await requestJson('/api/program-changes/assess', {
      method: 'POST',
      body: JSON.stringify({ draftId, enableRerun: true }),
    });
    if (res.status !== 200) return mutationError(res.status, res.message);
    const change = readProgramChange(res.body);
    if (!change) return { ok: false, missing: false, message: 'The server did not return the change.' };
    return { ok: true, value: change };
  },

  acceptNote: async (noteId: string): Promise<MutationResult<ProgramChangeNote>> => {
    const res = await requestJson(`/api/program-changes/notes/${encodeURIComponent(noteId)}/accept`, {
      method: 'POST',
      body: JSON.stringify({ author: 'Underwriter' }),
    });
    if (res.status !== 200) return mutationError(res.status, res.message);
    const note = readChangeNote(res.body);
    if (!note) return { ok: false, missing: false, message: 'The server did not return the note.' };
    return { ok: true, value: note };
  },

  dismissNote: async (noteId: string): Promise<MutationResult<ProgramChangeNote>> => {
    const res = await requestJson(`/api/program-changes/notes/${encodeURIComponent(noteId)}/dismiss`, {
      method: 'POST',
      body: JSON.stringify({}),
    });
    if (res.status !== 200) return mutationError(res.status, res.message);
    const note = readChangeNote(res.body);
    if (!note) return { ok: false, missing: false, message: 'The server did not return the note.' };
    return { ok: true, value: note };
  },
};
