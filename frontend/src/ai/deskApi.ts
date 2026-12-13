import { fetchJson, postJson, putJson } from '../api/client';
import { completeSectionModes, isSectionKey, type SectionKey, type SectionMode } from './sections';
import type { AiGeneration, AiSettings, AskResponse, NoteDraft, NoteScope } from './types';

function asProvider(value: unknown): AiSettings['provider'] {
  if (value === 'OPENAI' || value === 'ANTHROPIC' || value === 'GEMINI' || value === 'GROK' || value === 'OPENAI_COMPATIBLE') return value;
  return 'AUTO';
}

export function normalizeSettings(raw: Partial<AiSettings> | null | undefined): AiSettings {
  const instructions: Partial<Record<SectionKey, string>> = {};
  const incoming = raw?.sectionInstructions ?? {};
  for (const [key, value] of Object.entries(incoming)) {
    if (!isSectionKey(key) || typeof value !== 'string') continue;
    const trimmed = value.trim();
    if (trimmed) instructions[key] = trimmed;
  }
  return {
    provider: asProvider(raw?.provider),
    model: raw?.model ?? '',
    baseUrl: raw?.baseUrl ?? '',
    hasApiKey: Boolean(raw?.hasApiKey),
    maskedApiKey: raw?.maskedApiKey ?? '',
    automationMode: raw?.automationMode === 'AUTO_PIPELINE' ? 'AUTO_PIPELINE' : 'COPILOT',
    activeResolvedProvider: raw?.activeResolvedProvider ?? 'DATA_SYNTHESIS',
    sectionModes: completeSectionModes(raw?.sectionModes),
    sectionInstructions: instructions,
  };
}

function providerFields(settings: AiSettings, apiKey?: string | null) {
  const body: {
    provider: AiSettings['provider'];
    model: string;
    baseUrl: string;
    automationMode: AiSettings['automationMode'];
    apiKey?: string | null;
  } = {
    provider: settings.provider,
    model: settings.model,
    baseUrl: settings.baseUrl,
    automationMode: settings.automationMode,
  };
  if (apiKey !== undefined) body.apiKey = apiKey;
  return body;
}

export function getAiSettings(): Promise<AiSettings> {
  return fetchJson<Partial<AiSettings>>('/api/ai/settings').then(normalizeSettings);
}

export function saveProviderSettings(
  current: AiSettings,
  draft: { provider: AiSettings['provider']; model: string; baseUrl: string; automationMode: AiSettings['automationMode']; apiKey: string },
): Promise<AiSettings> {
  const next = {
    ...current,
    provider: draft.provider,
    model: draft.model,
    baseUrl: draft.baseUrl,
    automationMode: draft.automationMode,
  };
  const apiKey = draft.apiKey.trim() === '' ? null : draft.apiKey.trim();
  return putJson<Partial<AiSettings>>('/api/ai/settings', providerFields(next, apiKey)).then(normalizeSettings);
}

export function saveSectionModes(current: AiSettings, modes: Record<SectionKey, SectionMode>): Promise<AiSettings> {
  return putJson<Partial<AiSettings>>('/api/ai/settings', {
    ...providerFields(current),
    sectionModes: completeSectionModes(modes),
  }).then(normalizeSettings);
}

export function saveSectionInstructions(
  current: AiSettings,
  instructions: Partial<Record<SectionKey, string>>,
): Promise<AiSettings> {
  return putJson<Partial<AiSettings>>('/api/ai/settings', {
    ...providerFields(current),
    sectionInstructions: instructions,
  }).then(normalizeSettings);
}

export function askKraken(body: {
  programmeId?: string;
  contextProgrammeId?: string | null;
  section?: SectionKey;
  scope?: NoteScope;
  question: string;
}): Promise<AskResponse> {
  const payload: {
    question: string;
    programmeId?: string;
    contextProgrammeId?: string;
    section?: SectionKey;
    scope?: NoteScope;
  } = { question: body.question };
  if (body.programmeId) payload.programmeId = body.programmeId;
  if (body.contextProgrammeId) payload.contextProgrammeId = body.contextProgrammeId;
  if (body.section) payload.section = body.section;
  if (body.scope) payload.scope = body.scope;
  return postJson<AskResponse>('/api/ai/ask', payload);
}

export async function listGenerations(programmeId: string): Promise<AiGeneration[]> {
  const query = new URLSearchParams({ programmeId });
  const raw = await fetchJson<AiGeneration[] | AiGeneration | null>(`/api/ai/generations?${query.toString()}`);
  if (Array.isArray(raw)) return raw;
  return raw ? [raw] : [];
}

export function listDrafts(programmeId: string, status = 'PENDING_REVIEW'): Promise<NoteDraft[]> {
  const query = new URLSearchParams({ programmeId, status });
  return fetchJson<NoteDraft[]>(`/api/ai/drafts?${query.toString()}`);
}

export function getDraft(draftId: string): Promise<NoteDraft> {
  return fetchJson<NoteDraft>(`/api/ai/drafts/${encodeURIComponent(draftId)}`);
}

export function createDraft(body: {
  programmeId: string;
  section: SectionKey;
  scope: NoteScope;
  question: string;
}): Promise<NoteDraft> {
  return postJson<NoteDraft>('/api/ai/drafts', body);
}

export function updateDraft(draftId: string, body: string): Promise<NoteDraft> {
  return fetchJson<NoteDraft>(`/api/ai/drafts/${encodeURIComponent(draftId)}`, {
    method: 'PATCH',
    body: JSON.stringify({ body }),
  });
}

export function acceptDraft(draftId: string, author: string): Promise<NoteDraft> {
  return postJson<NoteDraft>(`/api/ai/drafts/${encodeURIComponent(draftId)}/accept`, { author });
}

export function dismissDraft(draftId: string): Promise<NoteDraft> {
  return postJson<NoteDraft>(`/api/ai/drafts/${encodeURIComponent(draftId)}/dismiss`);
}
