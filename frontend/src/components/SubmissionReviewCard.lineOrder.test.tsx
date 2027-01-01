// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { intakeApi, type SubmissionDraftOut } from '../api/intake';
import { SubmissionReviewCard } from './SubmissionReviewCard';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it('shows each line of an unsigned layer and edits them one by one', async () => {
  const layer = {
    layerCode: 'L1', name: 'Layer 1', layerType: 'OCC_XL', limit: 25, attachment: 50, depositPremium: 4.5, rol: 0.18,
    writtenLine: 0.4, signedLine: null, estimatedSignedLine: null, reinstatements: 1, confidence: 0.9,
  };
  const draft = {
    draftId: 'sub-1', door: 'DROP_IN', status: 'PENDING_REVIEW', sourceFilename: 'a.txt', sourceFileType: 'TXT', sourceRef: 'a',
    sourceHash: 'h', lossFiles: [], overallConfidence: 0.9,
    extracted: {
      cedentName: 'Line Re', programmeName: 'Cat XL', broker: '', treatyYear: 2027, renewalPeriod: 'J27', currency: 'USD',
      regionPerils: ['US-FL-WS'], perils: ['WS'], layers: [layer], lossHistory: [], fieldConfidence: {}, warnings: [], rawExcerpt: '',
    },
    graph: { graphId: 'g', name: 'g', version: 1, currency: 'USD', nodes: [], edges: [], contentHash: 'h' },
  } as unknown as SubmissionDraftOut;
  const confirm = vi.spyOn(intakeApi, 'confirmDraft').mockResolvedValue({ draft, contract: {} } as never);
  render(<SubmissionReviewCard draft={draft} onConfirmed={vi.fn()} onDiscarded={vi.fn()} />);

  const box = (name: string) => screen.getByLabelText(`${name} for L1`) as HTMLInputElement;
  expect([box('Written line').value, box('Estimated signed line').value, box('Signed line').value]).toEqual(['40', '', '']);
  fireEvent.change(box('Signed line'), { target: { value: '30' } });
  fireEvent.change(box('Signed line'), { target: { value: '' } });
  fireEvent.change(box('Estimated signed line'), { target: { value: '12.5' } });
  fireEvent.click(screen.getByTestId('confirm-draft-btn'));
  await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
  expect(confirm.mock.calls[0][1]?.extracted?.layers[0]).toMatchObject({ writtenLine: 0.4, estimatedSignedLine: 0.125, signedLine: null });
});
