import type { SubmissionDraftOut } from '../api/intake';

export interface ProgrammeFileRead {
  label: 'Read' | 'AI read failed';
  failed: boolean;
  reason: string;
}

/** Read status for a file already stored on a programme. "Reading" is the in-flight UI state. */
export function programmeFileRead(draft: SubmissionDraftOut): ProgrammeFileRead {
  const warnings = draft.extracted?.warnings ?? [];
  const failedLine =
    warnings.find((warning) => /ai call failed/i.test(warning)) ??
    warnings.find((warning) => /were not read|were not filled/i.test(warning));
  if (failedLine) return { label: 'AI read failed', failed: true, reason: failedLine };
  return { label: 'Read', failed: false, reason: '' };
}
