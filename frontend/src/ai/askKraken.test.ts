import { describe, expect, it } from 'vitest';
import { draftsToLoad, finishedGenerations, nextGenerationPollDelay } from './generations';
import { acceptWouldSaveDisplayed, applyPending } from './reviewQueue';
import { completeSectionModes } from './sections';
import { destinationForSource } from './sourceLinks';
import { formatMeasuredValue, formatMillion, formatRateChange, formatRateLevel, formatServerDeltaPct } from './formatComparison';
import type { AiGeneration, NoteDraft } from './types';

function generation(overrides: Partial<AiGeneration> & Pick<AiGeneration, 'generationId' | 'state'>): AiGeneration {
  return {
    programmeId: 'prog-new',
    section: 'EXPOSURE_TIV',
    trigger: 'RENEWAL',
    draftId: null,
    startedAt: '2026-12-12T13:00:00+00:00',
    finishedAt: null,
    ...overrides,
  };
}

function draft(overrides: Partial<NoteDraft> & Pick<NoteDraft, 'draftId' | 'body'>): NoteDraft {
  return {
    programmeId: 'prog-new',
    section: 'EXPOSURE_TIV',
    category: 'MODELING',
    scope: 'programme',
    status: 'PENDING_REVIEW',
    sourcedFallback: false,
    question: '',
    headline: 'Exposure',
    sources: [],
    comparison: {},
    provider: 'GEMINI',
    model: 'gemini-2.5-flash',
    trigger: 'RENEWAL',
    acceptedNoteId: null,
    createdAt: '2026-12-12T13:00:00+00:00',
    updatedAt: '2026-12-12T13:00:00+00:00',
    ...overrides,
  };
}

describe('generation polling', () => {
  it('stops after the bounded number of attempts', () => {
    expect(nextGenerationPollDelay(0)).toBe(2000);
    expect(nextGenerationPollDelay(11)).toBe(10000);
    expect(nextGenerationPollDelay(12)).toBeNull();
  });

  it('treats a finished generation as a draft-list refresh and does not invent a discarded draft', () => {
    const running = generation({ generationId: 'aig-1', state: 'RUNNING' });
    const ready = generation({ generationId: 'aig-1', state: 'READY', draftId: 'aid-new' });
    const discarded = generation({ generationId: 'aig-2', state: 'DISCARDED' });
    expect(finishedGenerations([running], [ready]).map((row) => row.generationId)).toEqual(['aig-1']);
    expect(draftsToLoad(finishedGenerations([running], [ready]))).toEqual(['aid-new']);
    expect(draftsToLoad(finishedGenerations([], [discarded]))).toEqual([]);
    expect(finishedGenerations([ready], [ready])).toEqual([]);
  });
});

describe('draft review', () => {
  it('keeps the displayed body when the same draft id is refreshed', () => {
    const shown = draft({ draftId: 'aid-1', body: 'Version the reviewer is reading.' });
    const polled = draft({ draftId: 'aid-1', body: 'A different body that must not replace the review.' });
    expect(applyPending(shown, polled).displayed?.body).toBe('Version the reviewer is reading.');
    expect(applyPending(shown, polled).notice).toBeNull();
  });

  it('refuses to accept a superseded draft or a body that is not on screen', () => {
    const shown = draft({ draftId: 'aid-old', body: 'Shown text' });
    expect(acceptWouldSaveDisplayed({ ...shown, status: 'SUPERSEDED' }, shown)).toBe(false);
    expect(acceptWouldSaveDisplayed({ ...shown, body: 'Other text' }, shown)).toBe(false);
    expect(acceptWouldSaveDisplayed(shown, shown)).toBe(true);
    const next = draft({ draftId: 'aid-new', body: 'Latest text' });
    expect(applyPending(shown, next).notice).toMatch(/Nothing was saved/);
    expect(applyPending(shown, next).displayed?.draftId).toBe('aid-new');
  });
});

describe('settings and sources', () => {
  it('fills every section mode and links sources to the desk view that holds them', () => {
    expect(completeSectionModes({ EXPOSURE_TIV: 'DRAFT_ON_RENEWAL' }).LINE_SIZING).toBe('OFF');
    expect(completeSectionModes({ EXPOSURE_TIV: 'DRAFT_ON_RENEWAL' }).EXPOSURE_TIV).toBe('ON_NEW_FILES');
    expect(completeSectionModes({ EXPOSURE_TIV: 'MANUAL' }).EXPOSURE_TIV).toBe('ON_NEW_FILES');
    expect(completeSectionModes({ EXPOSURE_TIV: 'ON_NEW_FILES' }).EXPOSURE_TIV).toBe('ON_NEW_FILES');
    expect(destinationForSource('contract.limit')?.subView).toBe('profile');
    expect(destinationForSource('layer.rol')?.subView).toBe('layers');
    expect(destinationForSource('claims.count')?.subView).toBe('burnclaims');
    expect(destinationForSource('exposure.anchor_state_aggregate')?.tab).toBe('exposure');
    expect(destinationForSource('programme_model_recipes.peril_exposure_tiv')?.tab).toBe('modelsops');
    expect(destinationForSource('note:note-9')?.noteId).toBe('note-9');
    expect(destinationForSource('uw-memo:prog:executive_summary')?.subView).toBe('notes');
    expect(destinationForSource('file:sub-1')?.subView).toBe('intake');
    expect(destinationForSource('burn.as-if')?.subView).toBe('burnclaims');
    expect(destinationForSource('cat.summary:prog')?.tab).toBe('modelsops');
    expect(formatServerDeltaPct(9.1364)).toBe('+9.1364%');
    expect(formatServerDeltaPct(null)).toBe('not available');
    expect(formatMillion(50, 'USD')).toBe('USD 50m');
    expect(formatRateLevel(18)).toBe('18%');
    expect(formatRateChange(-2)).toBe('-2 percentage points');
    expect(formatMeasuredValue(50, 'MONEY', 'M', 'USD')).toBe('USD 50m');
  });
});
