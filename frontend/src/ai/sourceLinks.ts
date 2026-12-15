import type { DossierSubTab, TabKey } from '../utils/urlRouting';

export interface SourceDestination {
  tab: TabKey;
  subView: DossierSubTab | null;
  noteId?: string;
}

const PROFILE_SOURCES = new Set([
  'contract.limit',
  'contract.attachment',
  'contract.deposit_premium',
  'contract.rol',
  'contract.written_line',
  'contract.signed_line',
  'contract.brokerage_pct',
  'contract.hours_clause',
  'contract.currency',
  'contract.structure',
  'contract.status',
  'profile.rarc_total_pct',
]);

const LAYER_SOURCES = new Set(['layer.limit', 'layer.attachment', 'layer.deposit_premium', 'layer.rol']);

export function destinationForSource(sourceId: string): SourceDestination | null {
  if (sourceId.startsWith('note:')) {
    const noteId = sourceId.slice('note:'.length).trim();
    return { tab: 'cms', subView: 'notes', noteId: noteId || undefined };
  }
  if (sourceId.startsWith('uw-memo:')) return { tab: 'cms', subView: 'notes' };
  if (sourceId.startsWith('file:')) return { tab: 'cms', subView: 'intake' };
  if (sourceId.startsWith('burn.')) return { tab: 'cms', subView: 'burnclaims' };
  if (sourceId.startsWith('cat.')) return { tab: 'modelsops', subView: null };
  if (PROFILE_SOURCES.has(sourceId)) return { tab: 'cms', subView: 'profile' };
  if (LAYER_SOURCES.has(sourceId) || sourceId.startsWith('layer.')) return { tab: 'cms', subView: 'layers' };
  if (sourceId === 'claims.count' || sourceId.startsWith('claims.')) return { tab: 'cms', subView: 'burnclaims' };
  if (sourceId === 'exposure.anchor_state_aggregate' || sourceId.startsWith('exposure.')) {
    return { tab: 'exposure', subView: null };
  }
  if (sourceId === 'programme_model_recipes.peril_exposure_tiv' || sourceId.startsWith('programme_model_recipes.')) {
    return { tab: 'modelsops', subView: null };
  }
  return null;
}
