import { describe, expect, it } from 'vitest';
import type { SubmissionDraftOut } from '../api/intake';
import { programmeFileRead } from './programmeFileStatus';

function draft(warnings: string[]): SubmissionDraftOut {
  return { extracted: { warnings } } as SubmissionDraftOut;
}

describe('programme file read status', () => {
  it('names a failed picture read and a clean read', () => {
    const failed = programmeFileRead(
      draft(['Pages 1-2 were not read because the AI call failed: HTTP 400.']),
    );
    expect(failed).toEqual({
      label: 'AI read failed',
      failed: true,
      reason: 'Pages 1-2 were not read because the AI call failed: HTTP 400.',
    });
    expect(programmeFileRead(draft(['The file is stored and the unread fields were not filled.']))).toMatchObject({
      label: 'AI read failed',
      failed: true,
    });
    expect(programmeFileRead(draft([]))).toEqual({ label: 'Read', failed: false, reason: '' });
  });
});
