// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { intakeApi, type SubmissionDraftOut } from '../api/intake';
import { ProgrammeIntakePanel } from './ProgrammeIntakePanel';

function fileDraft(
  overrides: { draftId?: string; sourceFilename?: string; warnings?: string[]; ignoredForNotes?: boolean } = {},
): SubmissionDraftOut {
  return {
    draftId: overrides.draftId ?? 'file-1',
    status: 'CONFIRMED',
    sourceFilename: overrides.sourceFilename ?? 'tower.pdf',
    confirmedProgrammeId: 'prog-1',
    targetProgrammeId: 'prog-1',
    ignoredForNotes: overrides.ignoredForNotes ?? false,
    extracted: {
      warnings: overrides.warnings ?? ['Pages 1-2 were not read because the AI call failed: timed out after 120s.'],
    },
  } as SubmissionDraftOut;
}

function renderPanel() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ProgrammeIntakePanel programmeId="prog-1" programmeLabel="Harbor XL" />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('Programme files', () => {
  it('lists a failed read with retry and attaches a dropped file without a submission review', async () => {
    const failed = fileDraft();
    vi.spyOn(intakeApi, 'listDrafts').mockResolvedValue([failed]);
    const reread = vi.spyOn(intakeApi, 'rereadDraft').mockResolvedValue(fileDraft({ warnings: [] }));
    const upload = vi.spyOn(intakeApi, 'uploadDropIn').mockResolvedValue(fileDraft({ draftId: 'file-2', sourceFilename: 'next.pdf' }));

    renderPanel();

    expect(await screen.findByTestId('programme-file-status-file-1')).toBeTruthy();
    expect(screen.getByTestId('programme-file-status-file-1').textContent).toContain('AI read failed');
    expect(screen.getByTestId('programme-file-status-file-1').textContent).toContain('timed out after 120s');
    expect(screen.queryByTestId('submission-review-card')).toBeNull();
    expect(screen.queryByText('Programme supplied')).toBeNull();
    expect(screen.queryByLabelText('Cedent')).toBeNull();
    expect(screen.getByTestId('submission-drop-zone').textContent).toContain(
      'The file is attached to this programme and read on the platform.',
    );
    expect(screen.getByTestId('submission-drop-zone').textContent).not.toContain('until you confirm');

    fireEvent.click(screen.getByTestId('programme-file-retry-file-1'));
    expect(screen.getByTestId('programme-file-status-file-1').textContent).toContain('Reading');
    await waitFor(() => expect(reread).toHaveBeenCalledWith('file-1'));

    const input = screen.getByTestId('submission-file-input');
    const file = new File(['pdf'], 'next.pdf', { type: 'application/pdf' });
    fireEvent.change(input, { target: { files: [file] } });
    await waitFor(() => expect(upload).toHaveBeenCalledTimes(1));
    expect(upload.mock.calls[0][1]).toBe('prog-1');
    expect(upload.mock.calls[0][2]).toBe(true);
    expect(screen.getByTestId('programme-file-ignore-file-1').textContent).toBe('Ignore');
    expect(screen.getByTestId('programme-file-ignore-file-1').getAttribute('title')).toBe(
      'Leave this file out of AI notes and claims scanning',
    );
  });

  it('ignores a file for notes and shows a file that is already ignored', async () => {
    vi.spyOn(intakeApi, 'listDrafts').mockResolvedValue([fileDraft({ ignoredForNotes: true })]);
    const toggle = vi.spyOn(intakeApi, 'setFileIgnored').mockResolvedValue(fileDraft({ ignoredForNotes: false }));

    renderPanel();

    const button = await screen.findByTestId('programme-file-ignore-file-1');
    expect(button.textContent).toBe('Ignored');
    expect(button.getAttribute('title')).toBe('Include this file in AI notes and claims scanning');
    expect(screen.getByTestId('programme-file-status-file-1').textContent).toContain(
      'Ignored — left out of AI notes and claims scanning',
    );
    fireEvent.click(button);
    await waitFor(() => expect(toggle).toHaveBeenCalledWith('file-1', false));
  });
});
