import type { SectionKey } from './sections';
import { SECTION_KEYS } from './sections';
import type { NoteDraft } from './types';

export const SUPERSEDED_NOTICE =
  'This draft was superseded by a later run. Nothing was saved. Review this text before accepting.';

export function applyPending(
  displayed: NoteDraft | null,
  pending: NoteDraft | null,
): { displayed: NoteDraft | null; notice: typeof SUPERSEDED_NOTICE | null } {
  if (!pending) return { displayed, notice: null };
  if (!displayed) return { displayed: pending, notice: null };
  if (displayed.draftId === pending.draftId) return { displayed, notice: null };
  return { displayed: pending, notice: SUPERSEDED_NOTICE };
}

export function mergeSectionDrafts(
  previous: Partial<Record<SectionKey, NoteDraft>>,
  pending: NoteDraft[],
): { drafts: Partial<Record<SectionKey, NoteDraft>>; replaced: SectionKey[] } {
  const drafts: Partial<Record<SectionKey, NoteDraft>> = { ...previous };
  const replaced: SectionKey[] = [];
  for (const key of SECTION_KEYS) {
    const item = pending.find((draft) => draft.section === key) ?? null;
    const applied = applyPending(previous[key] ?? null, item);
    if (applied.displayed) drafts[key] = applied.displayed;
    else delete drafts[key];
    if (applied.notice) replaced.push(key);
  }
  return { drafts, replaced };
}

export function acceptWouldSaveDisplayed(
  fresh: Pick<NoteDraft, 'draftId' | 'status' | 'body'>,
  displayed: Pick<NoteDraft, 'draftId' | 'body'>,
): boolean {
  return fresh.draftId === displayed.draftId && fresh.status === 'PENDING_REVIEW' && fresh.body === displayed.body;
}

export function isSupersededError(err: unknown): boolean {
  const message = err instanceof Error ? err.message : String(err ?? '');
  return /superseded/i.test(message);
}
