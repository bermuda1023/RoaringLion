// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { intakeApi, type SubmissionDraftOut } from '../api/intake';
import { SubmissionsInbox } from './SubmissionsInbox';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function makeDraft(): SubmissionDraftOut {
  return {
    draftId: 'sub-rollout-001',
    door: 'DROP_IN',
    status: 'PENDING_REVIEW',
    targetProgrammeId: null,
    targetProgrammeLabel: null,
    confirmedProgrammeId: null,
    sourceFilename: 'pelican_slip.pdf',
    sourceFileType: 'PDF',
    sourceRef: 'Drop-in: pelican_slip.pdf',
    sourceHash: 'abc123',
    simSetId: null,
    simSetName: null,
    lossFiles: [],
    overallConfidence: 0.89,
    extracted: {
      cedentName: 'Pelican Bay Assurance',
      programmeName: 'Gulf Coast Cat XL 2027',
      broker: 'Aon Reinsurance',
      inceptionDate: '2027-01-01',
      expiryDate: '2027-12-31',
      treatyYear: 2027,
      renewalPeriod: 'J27',
      currency: 'USD',
      regionPerils: ['US-FL-WS'],
      perils: ['WS'],
      layers: [],
      lossHistory: [],
      fieldConfidence: {},
      warnings: [],
      rawExcerpt: '',
    },
    graph: {
      graphId: 'grp-sub-rollout-001',
      name: 'Pelican',
      version: 1,
      currency: 'USD',
      nodes: [],
      edges: [],
      contentHash: 'hash-rollout',
    },
    createdAt: '2026-12-01T00:00:00Z',
    updatedAt: '2026-12-01T00:00:00Z',
  } as SubmissionDraftOut;
}

describe('submission inbox workbench rollout', () => {
  it('puts the draft to act on ahead of intake and uses the shared navy scope', async () => {
    vi.spyOn(intakeApi, 'getStatus').mockResolvedValue({
      email: {
        connected: false,
        inboxAddress: null,
        provider: 'NONE',
        message: 'Submissions email inbox is not connected.',
      },
      folder: { rootDir: '/tmp/submissions_watch', exists: true, watchedProgrammes: [] },
      pendingCount: 1,
      maxUploadMb: 25,
    });
    vi.spyOn(intakeApi, 'listDrafts').mockResolvedValue([makeDraft()]);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <SubmissionsInbox />
      </QueryClientProvider>,
    );

    const work = await screen.findByRole('region', { name: 'Work to act on' });
    await screen.findByText('pelican_slip.pdf');
    const intake = screen.getByRole('region', { name: 'Sources' });
    expect(work.compareDocumentPosition(intake) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(work.textContent).toContain('Work to act on');
    expect(work.textContent).toContain('1 pending review');
    expect(work.contains(screen.getByTestId('submission-review-card'))).toBe(true);
    const statusCells = screen.getAllByText('Pending review');
    expect(statusCells.some((el) => el.tagName === 'TD')).toBe(true);

    const confirm = screen.getByTestId('confirm-draft-btn');
    expect(confirm.className).toBe('btn');
    expect(work.contains(confirm)).toBe(true);
    confirm.focus();
    expect(document.activeElement).toBe(confirm);

    const root = screen.getByTestId('submissions-inbox');
    expect(root.className).toContain('wb-scope');

    const selected = screen.getByText('pelican_slip.pdf').closest('tr');
    expect(selected?.className).toContain('is-selected');
  });
});
