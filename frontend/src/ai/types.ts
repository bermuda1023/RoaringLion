import type { SectionKey, SectionMode } from './sections';

export type AiProviderType = 'AUTO' | 'OPENAI' | 'ANTHROPIC' | 'GEMINI' | 'GROK' | 'MODAL' | 'OPENAI_COMPATIBLE';
export type AutomationMode = 'COPILOT' | 'AUTO_PIPELINE';
export type NoteScope = 'programme' | 'cedent';
export type DraftStatus = 'PENDING_REVIEW' | 'DISMISSED' | 'ACCEPTED' | 'SUPERSEDED';
export type DraftTrigger = 'MANUAL' | 'RENEWAL' | 'FILES';
export type GenerationState = 'RUNNING' | 'READY' | 'FALLBACK' | 'DISCARDED';

export interface AiGeneration {
  generationId: string;
  programmeId: string;
  section: SectionKey;
  trigger: DraftTrigger;
  state: GenerationState;
  draftId: string | null;
  startedAt: string;
  finishedAt: string | null;
}

export interface AiSource {
  id: string;
  label: string;
  detail?: string | null;
}

export interface ComparisonMetric {
  key: string;
  label: string;
  kind: 'MONEY' | 'RATE' | 'COUNT';
  unit: 'M' | 'PCT' | 'COUNT';
  current: number | null;
  prior: number | null;
  currentCurrency?: string | null;
  priorCurrency?: string | null;
  delta: number | null;
  deltaPct: number | null;
  source: string;
  unavailableReason?: string | null;
}

export interface ComparisonLayer {
  layerCode: string;
  label?: string | null;
  match: 'BOTH' | 'CURRENT_ONLY' | 'PRIOR_ONLY';
  metrics: ComparisonMetric[];
}

export interface StateChange {
  state: string;
  currentTivM: number | null;
  priorTivM: number | null;
  deltaTivM: number | null;
  deltaPct: number | null;
  currentCurrency?: string | null;
  priorCurrency?: string | null;
  source: string;
  unavailableReason?: string | null;
}

export interface RenewalComparison {
  currentProgrammeId?: string | null;
  priorProgrammeId?: string | null;
  priorProgrammeName?: string | null;
  priorTreatyYear?: number | null;
  priorStatus?: string | null;
  skippedPriorIds?: string[];
  comparable?: boolean;
  currencyNote?: string | null;
  unavailableReason?: string | null;
  metrics?: ComparisonMetric[];
  layers?: ComparisonLayer[];
  stateChanges?: StateChange[];
  perilExposure?: ComparisonMetric[];
  anchorTotal?: StateChange | null;
  unallocatedTivM?: { current?: number | null; prior?: number | null } | null;
  missingRegionPerils?: { programmeId?: string; regionPeril?: string; tivM?: number | null; reason?: string }[];
  facts?: { key: string; label?: string; value?: string; source?: string }[];
  notComputed?: { key: string; reason: string }[];
  sources?: AiSource[];
}

export interface AiSettings {
  provider: AiProviderType;
  model: string;
  baseUrl: string;
  hasApiKey: boolean;
  maskedApiKey: string;
  automationMode: AutomationMode;
  activeResolvedProvider: string;
  sectionModes: Record<SectionKey, SectionMode>;
  sectionInstructions: Partial<Record<SectionKey, string>>;
  /** True when the deployment has switched AI off. */
  aiDisabled: boolean;
  /** Why no model call will be made with these settings. Empty when calls can go out. */
  unavailableReason: string;
}

export interface AskResponse {
  programmeId: string;
  section: SectionKey;
  scope: NoteScope;
  question: string;
  headline: string;
  answer: string;
  sourcedFallback: boolean;
  instruction?: string | null;
  providerUsed: string;
  modelUsed: string;
  sources: AiSource[];
  comparison: RenewalComparison;
  manifestId?: string | null;
  generatedAt: string;
  wroteNote: boolean;
}

export interface NoteDraft {
  draftId: string;
  programmeId: string;
  priorProgrammeId?: string | null;
  section: SectionKey;
  category: string;
  scope: NoteScope;
  status: DraftStatus;
  body: string;
  sourcedFallback: boolean;
  question: string;
  instruction?: string | null;
  headline: string;
  sources: AiSource[];
  comparison: RenewalComparison;
  provider: string;
  model: string;
  trigger: DraftTrigger;
  idempotencyKey?: string | null;
  supersedesDraftId?: string | null;
  acceptedNoteId?: string | null;
  createdAt: string;
  updatedAt: string;
}
