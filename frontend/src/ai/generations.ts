import type { SectionKey } from './sections';
import type { AiGeneration, GenerationState } from './types';

/** Delays between generation polls while any row is RUNNING. The sequence is the bound. */
export const GENERATION_POLL_DELAYS_MS = [2000, 2000, 3000, 5000, 8000, 10000] as const;

export const GENERATION_POLL_MAX_ATTEMPTS = 12;

export function nextGenerationPollDelay(attempt: number, delays: readonly number[] = GENERATION_POLL_DELAYS_MS): number | null {
  if (attempt >= GENERATION_POLL_MAX_ATTEMPTS) return null;
  if (attempt < 0) return delays[0] ?? null;
  return delays[Math.min(attempt, delays.length - 1)] ?? null;
}

export function hasRunningGeneration(rows: readonly AiGeneration[]): boolean {
  return rows.some((row) => row.state === 'RUNNING');
}

export function generationForSection(rows: readonly AiGeneration[], section: SectionKey): AiGeneration | null {
  return rows.find((row) => row.section === section) ?? null;
}

/** Rows that left RUNNING, or that are already finished on the first look. */
export function finishedGenerations(previous: readonly AiGeneration[], next: readonly AiGeneration[]): AiGeneration[] {
  const prior = new Map(previous.map((row) => [row.generationId, row.state]));
  return next.filter((row) => {
    if (row.state === 'RUNNING') return false;
    const before = prior.get(row.generationId);
    return before === undefined || before === 'RUNNING';
  });
}

export function draftsToLoad(finished: readonly AiGeneration[]): string[] {
  const ids: string[] = [];
  for (const row of finished) {
    if ((row.state === 'READY' || row.state === 'FALLBACK') && row.draftId) ids.push(row.draftId);
  }
  return ids;
}

export function isTerminalGeneration(state: GenerationState): boolean {
  return state === 'READY' || state === 'FALLBACK' || state === 'DISCARDED';
}
