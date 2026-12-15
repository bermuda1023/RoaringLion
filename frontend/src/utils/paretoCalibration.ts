// Payload for Mimic Pareto. Structure filter keys stay on the request so the
// calibrator does not write every zone of the peril.

import type { GraphSpec } from '../types/contracts';
import { evalPerilModelOnLayer, type FittedPerilModel } from './paretoMath';

export type CalibrationMode = 'OEP' | 'LAYER_EL';

export const MIMIC_PARETO_BLEND_PCT = 100;

export function mimicParetoDefaults(): {
  mimicMode: 'PARETO';
  blendWeightPct: number;
  calibrationMode: 'LAYER_EL';
} {
  return {
    mimicMode: 'PARETO',
    blendWeightPct: MIMIC_PARETO_BLEND_PCT,
    calibrationMode: 'LAYER_EL',
  };
}

function paramList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.map((item) => String(item).trim()).filter(Boolean);
}

function filterIsPassAll(params: Record<string, unknown> | undefined): boolean {
  const explicit = paramList(params?.regionPerils);
  const zones = paramList(params?.zones);
  const perils = paramList(params?.perils);
  const matchNone = params?.matchNone === true && explicit.length === 0 && zones.length === 0 && perils.length === 0;
  if (matchNone) return false;
  if (explicit.length === 0 && zones.length === 0 && perils.length === 0) return true;
  return explicit.includes('ALL') && zones.length === 0 && perils.length === 0;
}

/**
 * Explicit region-peril keys on the active structure.
 * Null means there is no closed filter, so the server falls back to the peril's keys.
 * An empty list means the filter keeps nothing.
 */
export function structureRegionPerilKeys(graph: GraphSpec): string[] | null {
  const nodes = new Map(graph.nodes.map((node) => [node.nodeId, node]));
  const incoming = new Map<string, string[]>();
  for (const node of graph.nodes) incoming.set(node.nodeId, []);
  for (const edge of graph.edges) {
    const list = incoming.get(edge.target);
    if (list) list.push(edge.source);
  }
  const layers = graph.nodes.filter((node) => node.nodeType === 'OCC_XL' || node.nodeType === 'AGG_XL');
  if (layers.length === 0) return null;

  const filterParents = (layerId: string) =>
    (incoming.get(layerId) ?? [])
      .map((id) => nodes.get(id))
      .filter((node): node is GraphSpec['nodes'][number] => node?.nodeType === 'REGION_PERIL_FILTER');

  let restricting = false;
  for (const layer of layers) {
    const parents = filterParents(layer.nodeId);
    if (parents.length === 0 || parents.every((parent) => filterIsPassAll(parent.params))) continue;
    restricting = true;
    for (const parent of parents) {
      if (filterIsPassAll(parent.params)) continue;
      const explicit = paramList(parent.params?.regionPerils);
      const zones = paramList(parent.params?.zones);
      const perils = paramList(parent.params?.perils);
      const matchNone = parent.params?.matchNone === true && explicit.length === 0 && zones.length === 0 && perils.length === 0;
      const zoneOrPeril = (zones.length > 0 && !zones.includes('ALL')) || (perils.length > 0 && !perils.includes('ALL'));
      const closed = !matchNone && explicit.length > 0 && !explicit.includes('ALL') && !zoneOrPeril;
      if (!closed && !matchNone) return null;
    }
  }
  if (!restricting) return null;
  if (layers.some((layer) => filterParents(layer.nodeId).length === 0 || filterParents(layer.nodeId).every((parent) => filterIsPassAll(parent.params)))) {
    return null;
  }

  const candidates = new Set<string>();
  for (const layer of layers) {
    for (const parent of filterParents(layer.nodeId)) {
      for (const key of paramList(parent.params?.regionPerils)) {
        if (key !== 'ALL') candidates.add(key.toUpperCase());
      }
    }
  }

  const reaching = new Set<string>();
  for (const key of candidates) {
    for (const layer of layers) {
      let blocked = false;
      for (const parent of filterParents(layer.nodeId)) {
        if (filterIsPassAll(parent.params)) continue;
        const explicit = paramList(parent.params?.regionPerils).map((item) => item.toUpperCase());
        const zones = paramList(parent.params?.zones);
        const perils = paramList(parent.params?.perils);
        const matchNone = parent.params?.matchNone === true && explicit.length === 0 && zones.length === 0 && perils.length === 0;
        if (matchNone || !explicit.includes(key)) {
          blocked = true;
          break;
        }
      }
      if (!blocked) {
        reaching.add(key);
        break;
      }
    }
  }
  return [...reaching].sort();
}

export interface LayerElTarget {
  attachment: number;
  limit: number;
  reinstatements: number | null;
  targetEl: number;
}

function num(value: unknown): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

/** Occurrence and aggregate layers, priced with the saved Pareto model. */
export function layerElCalibrationTargets(graph: GraphSpec, model: FittedPerilModel | null): LayerElTarget[] {
  if (!model) return [];
  const targets: LayerElTarget[] = [];
  for (const node of graph.nodes) {
    if (node.nodeType !== 'OCC_XL' && node.nodeType !== 'AGG_XL') continue;
    const occurrence = node.nodeType === 'OCC_XL';
    const attachment = num(occurrence ? node.params.occAttachment : node.params.aggAttachment);
    const limit = num(occurrence ? node.params.occLimit : node.params.aggLimit);
    if (limit <= 0) continue;
    const reinstRaw = occurrence ? node.params.reinstatements : null;
    const reinstatements = reinstRaw == null || reinstRaw === '' ? null : num(reinstRaw);
    const { paretoEl100 } = evalPerilModelOnLayer(model, attachment, limit, reinstatements);
    if (!Number.isFinite(paretoEl100)) continue;
    targets.push({
      attachment,
      limit,
      reinstatements: reinstatements != null && Number.isFinite(reinstatements) ? reinstatements : null,
      targetEl: paretoEl100,
    });
  }
  return targets;
}

export function buildCalibrateUpliftBody(args: {
  programmeId: string;
  peril: string;
  graph: GraphSpec;
  mimicMode: 'PARETO' | 'BURN' | 'CUSTOM';
  blendWeightPct: number;
  calibrationMode: CalibrationMode;
  model: FittedPerilModel | null;
  targetRpCurve: Array<{ returnPeriod: number; targetLoss: number }>;
  apply: boolean;
  reset: boolean;
}): Record<string, unknown> {
  const blend = args.mimicMode === 'CUSTOM' ? 100 : args.blendWeightPct;
  const structureKeys = structureRegionPerilKeys(args.graph);
  const wantLayer = args.calibrationMode === 'LAYER_EL' && args.mimicMode === 'PARETO' && !args.reset;
  const layers = wantLayer ? layerElCalibrationTargets(args.graph, args.model) : [];
  const mode: CalibrationMode = wantLayer && layers.length > 0 ? 'LAYER_EL' : 'OEP';
  const body: Record<string, unknown> = {
    programmeId: args.programmeId,
    peril: args.peril || 'ALL',
    targetRpCurve: args.reset ? [] : args.targetRpCurve,
    blendWeightPct: blend,
    applyToUpliftSet: args.apply,
    resetToUnadjusted: args.reset,
    calibrationMode: args.reset ? 'OEP' : mode,
    calibrationSource: args.mimicMode === 'PARETO' && !args.reset ? 'PARETO' : 'MANUAL',
  };
  if (structureKeys !== null) body.regionPerilKeys = structureKeys;
  if (mode === 'LAYER_EL' && args.model) {
    body.annualFrequencyLambda = args.model.annualFrequencyLambda;
    body.thresholdM = args.model.thresholdM;
    body.layers = layers;
  }
  return body;
}
