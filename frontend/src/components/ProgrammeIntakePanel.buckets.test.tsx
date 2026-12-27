// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ProgrammeIntakePanel } from './ProgrammeIntakePanel';
import { intakeApi, type SubmissionDraftOut } from '../api/intake';

function makeDraft(overrides: Partial<SubmissionDraftOut> = {}): SubmissionDraftOut {
  return {
    draftId: 'sub-1',
    door: 'DROP_IN',
    status: 'CONFIRMED',
    targetProgrammeId: 'prog-farmers-us-27',
    confirmedProgrammeId: 'prog-farmers-us-27',
    sourceFilename: 'farmers_slip.pdf',
    sourceFileType: 'PDF',
    sourceRef: 'Drop-in: farmers_slip.pdf',
    sourceHash: 'hash1',
    lossFiles: [],
    overallConfidence: 0.9,
    extracted: {
      cedentName: 'Farmers Group',
      programmeName: 'US Wind 2027',
      broker: 'Aon',
      treatyYear: 2027,
      renewalPeriod: 'J27',
      currency: 'USD',
      regionPerils: ['US-FL-WS'],
      perils: ['WS'],
      layers: [],
      lossHistory: [],
      fieldConfidence: {},
      warnings: [],
      rawExcerpt: 'Sample slip text',
    },
    graph: { graphId: 'g1', name: 'g1', version: 1, currency: 'USD', nodes: [], edges: [], contentHash: 'h1' },
    createdAt: '2027-01-01T00:00:00Z',
    updatedAt: '2027-01-01T00:00:00Z',
    ...overrides,
  };
}

function renderPanel() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ProgrammeIntakePanel
        programmeId="prog-farmers-us-27"
        programmeLabel="Farmers Group — US Wind 2027"
        treatyYear={2027}
      />
    </QueryClientProvider>,
  );
}

describe('ProgrammeIntakePanel lazy folder buckets', () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('shows 4 bucket dropboxes and only creates folder groups for buckets that have files', async () => {
    const drafts: SubmissionDraftOut[] = [];
    vi.spyOn(intakeApi, 'listDrafts').mockImplementation(async () => [...drafts]);
    const uploadSpy = vi.spyOn(intakeApi, 'uploadDropIn').mockImplementation(async (file, _progId, _attach, opts) => {
      const created = makeDraft({
        draftId: `sub-${drafts.length + 1}`,
        sourceFilename: file.name,
        folderBucket: opts?.folderBucket ?? null,
        contractStage: opts?.folderBucket === 'LEGAL_CONTRACT' ? 'FOT' : null,
        contractStageSource: opts?.folderBucket === 'LEGAL_CONTRACT' ? 'AI' : null,
        storedRelPath:
          opts?.folderBucket === 'LEGAL_CONTRACT'
            ? `2027/Farmers Group - US Wind 2027/Legal Contract/FOT/${file.name}`
            : `2027/Farmers Group - US Wind 2027/Submission/${file.name}`,
      });
      drafts.push(created);
      return created;
    });

    renderPanel();

    expect(screen.getByTestId('programme-folder-root').textContent).toContain('2027 / Farmers Group — US Wind 2027');
    expect(screen.getByTestId('bucket-dropzone-SUBMISSION')).toBeTruthy();
    expect(screen.getByTestId('bucket-dropzone-LEGAL_CONTRACT')).toBeTruthy();
    expect(screen.getByTestId('bucket-dropzone-CORRESPONDENCE')).toBeTruthy();
    expect(screen.getByTestId('bucket-dropzone-PRICING')).toBeTruthy();

    // No empty folder groups before upload
    expect(await screen.findByTestId('programme-files-empty')).toBeTruthy();
    expect(screen.queryByTestId('programme-folder-SUBMISSION')).toBeNull();
    expect(screen.queryByTestId('programme-folder-LEGAL_CONTRACT')).toBeNull();

    // Drop a file into Submission
    const subInput = screen.getByTestId('submission-file-input');
    const subFile = new File(['slip'], 'farmers_submission.pdf', { type: 'application/pdf' });
    fireEvent.change(subInput, { target: { files: [subFile] } });

    await waitFor(() => expect(screen.getByTestId('programme-folder-SUBMISSION')).toBeTruthy());
    expect(uploadSpy).toHaveBeenCalledWith(
      subFile,
      'prog-farmers-us-27',
      true,
      expect.objectContaining({ folderBucket: 'SUBMISSION' }),
    );
    // Other folders still not created
    expect(screen.queryByTestId('programme-folder-LEGAL_CONTRACT')).toBeNull();
    expect(screen.queryByTestId('programme-folder-CORRESPONDENCE')).toBeNull();
    expect(screen.queryByTestId('programme-folder-PRICING')).toBeNull();

    // Drop a Legal Contract file -> AI tags it FOT
    const contractInput = screen.getByTestId('bucket-file-input-LEGAL_CONTRACT');
    const contractFile = new File(['firm order terms'], 'farmers_fot.pdf', { type: 'application/pdf' });
    fireEvent.change(contractInput, { target: { files: [contractFile] } });

    await waitFor(() => expect(screen.getByTestId('programme-folder-LEGAL_CONTRACT')).toBeTruthy());
    expect(screen.getByTestId('contract-stage-badge-sub-2').textContent).toContain('FOT · AI');
  });

  it('allows overriding Legal Contract stage (Draft/FOT/Final) and moving a file to another folder', async () => {
    const file = makeDraft({
      draftId: 'sub-99',
      sourceFilename: 'treaty_wording.pdf',
      folderBucket: 'LEGAL_CONTRACT',
      contractStage: 'DRAFT',
      contractStageSource: 'AI',
      storedRelPath: '2027/Farmers Group - US Wind 2027/Legal Contract/Draft/treaty_wording.pdf',
    });
    let current = { ...file };
    vi.spyOn(intakeApi, 'listDrafts').mockImplementation(async () => [current]);
    const bucketSpy = vi.spyOn(intakeApi, 'setFileBucket').mockImplementation(async (_id, body) => {
      current = {
        ...current,
        folderBucket: body.folderBucket ?? current.folderBucket,
        contractStage: body.folderBucket === 'LEGAL_CONTRACT' ? (body.contractStage ?? current.contractStage) : null,
        contractStageSource: body.folderBucket === 'LEGAL_CONTRACT' ? 'MANUAL' : null,
      };
      return current;
    });

    renderPanel();

    const folder = await screen.findByTestId('programme-folder-LEGAL_CONTRACT');
    expect(within(folder).getByTestId('contract-stage-badge-sub-99').textContent).toContain('Draft · AI');

    fireEvent.click(screen.getByTestId('stage-btn-sub-99-FINAL'));
    await waitFor(() =>
      expect(bucketSpy).toHaveBeenCalledWith('sub-99', {
        folderBucket: 'LEGAL_CONTRACT',
        contractStage: 'FINAL',
      }),
    );

    fireEvent.change(screen.getByTestId('folder-select-sub-99'), { target: { value: 'PRICING' } });
    await waitFor(() =>
      expect(bucketSpy).toHaveBeenCalledWith('sub-99', {
        folderBucket: 'PRICING',
        contractStage: null,
      }),
    );
  });
});
