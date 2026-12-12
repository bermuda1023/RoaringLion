// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import { intakeApi } from '../api/intake';
import { programMonitoringApi, HOUSE_BASE_SIM_SET_ID, type ProgramChange, type ProgramWatchStatus } from '../api/programMonitoring';
import { ProgramMonitoring } from './ProgramMonitoring';
import { SubmissionsInbox } from '../pages/SubmissionsInbox';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const programmes = [
  { programmeId: 'prog-gulf', cedentName: 'Pelican Bay Assurance', programmeName: 'Gulf 2027' },
];

const idleStatus: ProgramWatchStatus = {
  schedulerOptIn: false,
  schedulerActive: false,
  schedulerIntervalSeconds: 0,
  liveMail: false,
  credentialsConfigured: false,
  syntheticEnabled: false,
  inboxAddress: null,
  provider: 'NONE',
  emailEnabled: false,
  sources: [
    {
      sourceId: 'email',
      kind: 'EMAIL',
      programmeId: null,
      enabled: false,
      status: 'DISABLED',
      lastError: null,
      lastTickAt: null,
    },
  ],
  maxMessagesPerTick: 5,
  maxDraftsPerTick: 20,
};

function mockCatalog(includeHouse = true) {
  vi.spyOn(api, 'listSimSets').mockResolvedValue([
    ...(includeHouse ? [{ simSetId: HOUSE_BASE_SIM_SET_ID, isIndustryCatalog: false }] : []),
    { simSetId: 'ind-synth-cat-v1-100k', isIndustryCatalog: true },
  ] as Awaited<ReturnType<typeof api.listSimSets>>);
}

function renderMonitor(includeHouse = true) {
  mockCatalog(includeHouse);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ProgramMonitoring programmes={programmes} />
    </QueryClientProvider>,
  );
}

function makeChange(overrides: Partial<ProgramChange> = {}): ProgramChange {
  return {
    changeId: 'pch-1',
    programmeId: 'prog-gulf',
    draftId: 'draft-1',
    outcome: 'CHANGED',
    linkAuthority: 'CONFIRMED_CHOICE',
    suggestionVerified: true,
    matchStatus: 'EXPLICIT',
    door: 'EMAIL',
    sourceFilename: 'apex.xlsx',
    sourceRef: 'Email: apex.xlsx',
    sourceHash: 'hash',
    sourceFileType: 'EXCEL',
    groupId: 'grp-1',
    contentHash: 'content',
    detail: 'Confirmed programme choice. Financial terms were not changed.',
    items: [
      {
        key: 'profile.external_file_path',
        kind: 'INFORMATIONAL',
        label: 'External file path',
        current: '',
        incoming: '/tmp/rl-watch/submissions/apex.xlsx',
        applied: false,
        source: 'submission:draft-1',
        reason: 'Path stays out of the summary.',
      },
      {
        key: 'simSetId',
        kind: 'MODEL_INPUT',
        label: 'Loss source',
        current: 'sim-base',
        incoming: 'sim-vendor',
        applied: false,
        source: 'submission.yelt',
        reason: 'The programme loss source is not changed and no job is launched.',
      },
      {
        key: 'inceptionDate',
        kind: 'TERMS_REVIEW',
        label: 'Inception',
        current: '2026-01-01',
        incoming: '2027-01-01',
        applied: false,
        source: 'submission',
        reason: 'Date differs.',
      },
    ],
    appliedFields: [],
    termsChanged: false,
    jobLaunched: false,
    rerun: {
      state: 'REVIEW',
      enabled: false,
      launched: false,
      valid: true,
      optIn: false,
      refusalCode: null,
      reason: 'Review the model input change. No job was launched.',
      machinery: 'app.services.cat_model_recipes.execute_programme_recipe',
      entryPoint: 'execute_programme_recipe',
      programmeId: 'prog-gulf',
      modelInputKeys: ['simSetId'],
    },
    notes: [
      {
        noteId: 'pcn-1',
        changeId: 'pch-1',
        programmeId: 'prog-gulf',
        status: 'PENDING_REVIEW',
        category: 'MODELING',
        body: 'Broker named a second tower.',
        linkAuthority: 'CONFIRMED_CHOICE',
        suggestionVerified: true,
        acceptedNoteId: null,
        createdAt: '2026-12-12T13:00:00Z',
        updatedAt: '2026-12-12T13:00:00Z',
      },
    ],
    createdAt: '2026-12-12T13:00:00Z',
    updatedAt: '2026-12-12T13:00:00Z',
    ...overrides,
  };
}

describe('ProgramMonitoring', () => {
  it('keeps sources off until an explicit save, and a save does not check them', async () => {
    vi.spyOn(programMonitoringApi, 'getStatus').mockResolvedValue({ available: true, status: idleStatus });
    const setEmail = vi.spyOn(programMonitoringApi, 'setEmailEnabled').mockResolvedValue({
      ok: true,
      value: { ...idleStatus.sources[0], enabled: true, status: 'IDLE' },
    });
    const setFolder = vi.spyOn(programMonitoringApi, 'setFolderEnabled').mockResolvedValue({
      ok: true,
      value: {
        sourceId: 'folder:prog-gulf',
        kind: 'FOLDER',
        programmeId: 'prog-gulf',
        enabled: true,
        status: 'IDLE',
        lastError: null,
        lastTickAt: null,
      },
    });
    const tick = vi.spyOn(programMonitoringApi, 'tick');
    vi.spyOn(programMonitoringApi, 'listChanges').mockResolvedValue({ available: true, changes: [] });

    renderMonitor();
    await waitFor(() => expect(screen.getByTestId('watch-state').textContent).toContain('The scheduler is off.'));
    expect(screen.getByTestId('watch-state').textContent).toContain('The deployment flag is off.');
    expect(screen.getByTestId('watch-state').textContent).toContain('Live mail is off.');
    expect(screen.getByTestId('email-watch-enabled')).toHaveProperty('checked', false);
    expect(screen.getByTestId('source-health').textContent).toContain('Last check: Not recorded.');
    expect(setEmail).not.toHaveBeenCalled();
    expect(tick).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId('email-watch-enabled'));
    expect(tick).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('save-email-watch'));
    await waitFor(() => expect(setEmail).toHaveBeenCalledWith(true));
    expect(tick).not.toHaveBeenCalled();
    expect(screen.getByTestId('watch-save-msg').textContent).toContain('not checked');

    fireEvent.change(screen.getByLabelText('Program to watch'), { target: { value: 'prog-gulf' } });
    fireEvent.click(screen.getByTestId('watch-enabled'));
    fireEvent.click(screen.getByTestId('save-watch'));
    await waitFor(() => expect(setFolder).toHaveBeenCalledWith('prog-gulf', true));
    expect(tick).not.toHaveBeenCalled();
    expect(screen.getByTestId('watch-save-msg').textContent).toContain('not scanned');
  });

  it('separates review, a flag, and execution, and does not treat a flag as a launched job', async () => {
    vi.spyOn(programMonitoringApi, 'getStatus').mockResolvedValue({ available: true, status: idleStatus });
    vi.spyOn(programMonitoringApi, 'listChanges').mockResolvedValue({ available: true, changes: [makeChange()] });
    const flag = vi.spyOn(programMonitoringApi, 'flagRerun').mockResolvedValue({
      ok: true,
      value: makeChange({
        rerun: { ...makeChange().rerun, state: 'FLAGGED', enabled: true, launched: false },
      }),
    });
    const accept = vi.spyOn(programMonitoringApi, 'acceptNote').mockResolvedValue({
      ok: true,
      value: { ...makeChange().notes[0], status: 'ACCEPTED' },
    });

    renderMonitor();
    fireEvent.change(screen.getByLabelText('Program to watch'), { target: { value: 'prog-gulf' } });

    const summary = await screen.findByTestId('change-summary');
    expect(summary.textContent).toContain('Email, apex.xlsx');
    expect(summary.textContent).toContain('Pelican Bay Assurance, Gulf 2027');
    expect(summary.textContent).toContain('Loss source, Inception');
    expect(summary.textContent).toContain('Review the note');
    expect(summary.textContent).not.toContain('External file path');
    expect(summary.textContent).not.toContain('/tmp/rl-watch');
    expect(summary.textContent).not.toContain('2027-01-01');
    expect(summary.textContent).not.toContain('sim-base');
    expect(summary.textContent).not.toContain('hash');
    expect(summary.textContent).not.toContain('Broker named');
    expect(screen.queryByTestId('change-flag')).toBeNull();
    expect(screen.getByRole('heading', { name: 'Program history' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Details' }));
    const card = screen.getByTestId('program-change');
    expect(card.textContent).toContain('Needs a person to review the model input and the note.');
    expect(screen.getByTestId('change-flag').textContent).toBe('Not flagged.');
    expect(screen.getByTestId('change-execution').textContent).toBe('No job was launched.');
    expect(card.textContent).toContain('2027-01-01');
    expect(screen.getByTestId('rerun-result').textContent).toBe('No opt-in has been sent.');
    expect(card.textContent).toContain('Modelling decisions');
    expect(card.textContent).toContain('Not written');
    expect(card.textContent).toContain('Financial terms were not changed.');
    expect(card.textContent).not.toMatch(/job (is|was) running/i);

    fireEvent.click(screen.getByTestId('flag-rerun'));
    await waitFor(() => expect(flag).toHaveBeenCalledWith('draft-1'));
    await waitFor(() => expect(screen.getByTestId('change-flag').textContent).toContain('Marked for a later run'));
    expect(screen.getByTestId('change-flag').textContent).toContain('does not start a job');
    expect(screen.getByTestId('change-execution').textContent).toBe('No job was launched.');
    expect(screen.getByTestId('change-flag').textContent).not.toMatch(/launched/i);

    fireEvent.click(screen.getByRole('button', { name: 'Add note to programme' }));
    await waitFor(() => expect(accept).toHaveBeenCalledWith('pcn-1'));
  });

  it('shows the newest change first and leaves older raw values closed', async () => {
    vi.spyOn(programMonitoringApi, 'getStatus').mockResolvedValue({ available: true, status: idleStatus });
    vi.spyOn(programMonitoringApi, 'listChanges').mockResolvedValue({
      available: true,
      changes: [
        makeChange({ changeId: 'pch-old', sourceFilename: 'older.xlsx', createdAt: '2026-12-01T09:00:00Z' }),
        makeChange({
          changeId: 'pch-new',
          sourceFilename: 'newer.csv',
          createdAt: '2026-12-12T15:00:00Z',
          outcome: 'DUPLICATE',
          items: [],
          notes: [],
          rerun: { ...makeChange().rerun, state: 'DUPLICATE', valid: false },
        }),
      ],
    });

    renderMonitor();
    fireEvent.change(screen.getByLabelText('Program to watch'), { target: { value: 'prog-gulf' } });
    const rows = await screen.findAllByTestId('change-summary');
    expect(rows[0].textContent).toContain('Email, newer.csv');
    expect(rows[0].textContent).toContain('Same content already assessed');
    expect(rows[0].textContent).toContain('Already recorded');
    expect(rows[1].textContent).toContain('Email, older.xlsx');
    expect(rows[0].textContent).not.toContain('pch-new');
    expect(screen.queryByText('2027-01-01')).toBeNull();
  });

  it('shows a running scheduler when the server says it is active', async () => {
    vi.spyOn(programMonitoringApi, 'getStatus').mockResolvedValue({
      available: true,
      status: {
        ...idleStatus,
        schedulerOptIn: true,
        schedulerActive: true,
        schedulerIntervalSeconds: 60,
        liveMail: true,
        credentialsConfigured: true,
      },
    });
    vi.spyOn(programMonitoringApi, 'listChanges').mockResolvedValue({ available: true, changes: [] });

    renderMonitor();
    await waitFor(() => expect(screen.getByTestId('watch-state').textContent).toContain('The scheduler is on, every 60 seconds.'));
    expect(screen.getByTestId('watch-state').textContent).toContain('The deployment flag is on.');
    expect(screen.getByTestId('watch-state').textContent).toContain('The next check will poll the configured mailbox.');
    expect(screen.getByTestId('watch-state').textContent).toContain('does not mean a mailbox was opened');
    expect(screen.getByTestId('watch-state').textContent).toContain('does not start a model job');
  });

  it('opts in with the house base and shows a refusal without launching a job', async () => {
    vi.spyOn(programMonitoringApi, 'getStatus').mockResolvedValue({ available: true, status: idleStatus });
    vi.spyOn(programMonitoringApi, 'listChanges').mockResolvedValue({ available: true, changes: [makeChange()] });
    const optIn = vi.spyOn(programMonitoringApi, 'optInRerun').mockResolvedValue({
      ok: true,
      value: makeChange({
        rerun: {
          ...makeChange().rerun,
          state: 'REFUSED',
          optIn: true,
          launched: false,
          refusalCode: 'NOT_APPLIED',
          reason: 'The confirmed submission sim set is not already on the programme.',
        },
      }),
    });

    renderMonitor();
    fireEvent.change(screen.getByLabelText('Program to watch'), { target: { value: 'prog-gulf' } });
    fireEvent.click(await screen.findByRole('button', { name: 'Details' }));
    const button = await screen.findByTestId('opt-in-rerun');
    await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    expect(button.parentElement?.textContent).toContain(HOUSE_BASE_SIM_SET_ID);
    expect(button.parentElement?.textContent).not.toContain('ind-synth-cat-v1-100k');
    fireEvent.click(button);
    await waitFor(() => expect(optIn).toHaveBeenCalledWith('pch-1', HOUSE_BASE_SIM_SET_ID));
    await waitFor(() => expect(screen.getByTestId('rerun-result').textContent).toContain('Refused.'));
    expect(screen.getByTestId('rerun-result').textContent).toContain('NOT_APPLIED');
    expect(screen.getByTestId('change-execution').textContent).toBe('No job was launched.');
    expect(screen.getByTestId('change-flag').textContent).not.toMatch(/launched/i);
  });

  it('does not send an opt-in when the house base is absent from the catalog', async () => {
    vi.spyOn(programMonitoringApi, 'getStatus').mockResolvedValue({ available: true, status: idleStatus });
    vi.spyOn(programMonitoringApi, 'listChanges').mockResolvedValue({ available: true, changes: [makeChange()] });
    const optIn = vi.spyOn(programMonitoringApi, 'optInRerun');

    renderMonitor(false);
    fireEvent.change(screen.getByLabelText('Program to watch'), { target: { value: 'prog-gulf' } });
    fireEvent.click(await screen.findByRole('button', { name: 'Details' }));
    const button = await screen.findByTestId('opt-in-rerun');
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(button.parentElement?.textContent).toContain('not sent');
    fireEvent.click(button);
    expect(optIn).not.toHaveBeenCalled();
  });

  it('keeps a suggested match in review and does not offer to add the note', async () => {
    vi.spyOn(programMonitoringApi, 'getStatus').mockResolvedValue({ available: true, status: idleStatus });
    vi.spyOn(programMonitoringApi, 'listChanges').mockResolvedValue({
      available: true,
      changes: [
        makeChange({
          linkAuthority: 'SUGGESTED',
          suggestionVerified: false,
          rerun: { ...makeChange().rerun, state: 'BLOCKED', valid: false },
          notes: [{ ...makeChange().notes[0], linkAuthority: 'SUGGESTED', suggestionVerified: false }],
        }),
      ],
    });

    renderMonitor();
    fireEvent.change(screen.getByLabelText('Program to watch'), { target: { value: 'prog-gulf' } });
    const summary = await screen.findByTestId('change-summary');
    expect(summary.textContent).toContain('Suggestion only');
    expect(summary.textContent).not.toContain('only a suggestion');
    fireEvent.click(screen.getByRole('button', { name: 'Details' }));
    const card = screen.getByTestId('program-change');
    expect(card.textContent).toContain('only a suggestion');
    expect(screen.getByTestId('change-flag').textContent).toContain('Cannot be flagged');
    expect(screen.getByTestId('change-execution').textContent).toBe('No job was launched.');
    expect(screen.queryByTestId('flag-rerun')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Add note to programme' })).toBeNull();
  });

  it('reports execution only when the server says a job was launched', async () => {
    vi.spyOn(programMonitoringApi, 'getStatus').mockResolvedValue({ available: true, status: idleStatus });
    vi.spyOn(programMonitoringApi, 'listChanges').mockResolvedValue({
      available: true,
      changes: [
        makeChange({
          jobLaunched: true,
          rerun: { ...makeChange().rerun, state: 'FLAGGED', enabled: true, launched: true, valid: true },
        }),
      ],
    });

    renderMonitor();
    fireEvent.change(screen.getByLabelText('Program to watch'), { target: { value: 'prog-gulf' } });
    const summary = await screen.findByTestId('change-summary');
    expect(summary.textContent).toContain('Job launched');
    expect(summary.textContent).not.toContain('A model job was launched.');
    fireEvent.click(screen.getByRole('button', { name: 'Details' }));
    expect(screen.getByTestId('change-flag').textContent).toContain('Marked for a later run');
    expect(screen.getByTestId('change-execution').textContent).toBe('A model job was launched.');
    expect(screen.queryByTestId('flag-rerun')).toBeNull();
  });

  it('does not claim a watch was saved when the server has no watch endpoint', async () => {
    vi.spyOn(programMonitoringApi, 'getStatus').mockResolvedValue({ available: false, reason: 'missing' });
    vi.spyOn(programMonitoringApi, 'listChanges').mockResolvedValue({ available: false, reason: 'missing' });
    const setFolder = vi.spyOn(programMonitoringApi, 'setFolderEnabled');
    const tick = vi.spyOn(programMonitoringApi, 'tick');

    renderMonitor();
    await waitFor(() => expect(screen.getByTestId('watch-state').textContent).toContain('not available from the server'));
    fireEvent.change(screen.getByLabelText('Program to watch'), { target: { value: 'prog-gulf' } });
    await waitFor(() => expect(screen.getByTestId('program-changes').textContent).toContain('not available from the server'));
    expect((screen.getByTestId('save-watch') as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByTestId('check-sources') as HTMLButtonElement).disabled).toBe(true);
    expect(setFolder).not.toHaveBeenCalled();
    expect(tick).not.toHaveBeenCalled();
  });
});

describe('SubmissionsInbox queue grouping', () => {
  it('tells the reviewer to confirm each file in an arrival on its own', async () => {
    mockCatalog();
    vi.spyOn(programMonitoringApi, 'getStatus').mockResolvedValue({ available: false, reason: 'missing' });
    vi.spyOn(intakeApi, 'getStatus').mockResolvedValue({
      email: { connected: false, inboxAddress: null, provider: 'NONE', message: 'Not connected.' },
      folder: { rootDir: '/tmp/submissions_watch', exists: true, watchedProgrammes: [] },
      pendingCount: 1,
      maxUploadMb: 25,
    });
    vi.spyOn(intakeApi, 'listDrafts').mockResolvedValue([
      {
        draftId: 'sub-a',
        door: 'EMAIL',
        status: 'PENDING_REVIEW',
        sourceFilename: 'slip.pdf',
        sourceFileType: 'PDF',
        sourceRef: 'Email',
        sourceHash: 'h',
        lossFiles: [],
        overallConfidence: 0.5,
        extracted: {
          cedentName: 'Pelican',
          programmeName: 'Gulf',
          broker: 'Direct',
          treatyYear: 2027,
          renewalPeriod: 'J27',
          currency: 'USD',
          regionPerils: [],
          perils: [],
          layers: [],
          lossHistory: [],
          fieldConfidence: {},
          warnings: [],
          rawExcerpt: '',
        },
        graph: { graphId: 'g', name: 'g', version: 1, currency: 'USD', nodes: [], edges: [], contentHash: 'c' },
        createdAt: '2026-12-12T00:00:00Z',
        updatedAt: '2026-12-12T00:00:00Z',
        groupId: 'grp-1',
        groupLabel: 'Gulf slip',
        groupSize: 2,
      },
    ]);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <SubmissionsInbox />
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getByText(/Confirm each file on its own/)).toBeTruthy());
    expect(screen.getByText(/Confirm each file on its own/).textContent).not.toContain('confirmed together');
  });
});
