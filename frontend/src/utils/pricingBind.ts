// Pricing Output connections. One pricing output binds one layer.
// Mirrors backend/app/services/pricing_bind.py — keep the two in sync.
//
// A Pricing Output accepts a single incoming edge. Disconnect that edge the
// same way as any other edge, then connect a different graph layer. contractId
// and layerNodeId stay on the CMS layer. A CMS identity already bound elsewhere
// is refused.

import type { GraphEdgeSpec, GraphSpec } from '../types/contracts';

export const PRICING_ALREADY_LINKED =
  'This Pricing Output is already linked to a layer. Disconnect it before connecting another. One pricing output binds one layer.';

export const PRICING_ALREADY_BOUND =
  'This Pricing Output is already bound and cannot be used for another layer.';

export type ConnectResult = { graph: GraphSpec } | { error: string };

function claim(params: Record<string, unknown>): string | null {
  const cid = typeof params.contractId === 'string' ? params.contractId.trim() : '';
  const lid =
    typeof params.layerNodeId === 'string' && params.layerNodeId.trim()
      ? params.layerNodeId.trim()
      : typeof params.layerId === 'string'
        ? params.layerId.trim()
        : '';
  return cid && lid ? `${cid}::${lid}` : null;
}

const LAYER_NODE_TYPE_SET = new Set([
  'OCC_XL',
  'AGG_XL',
  'QUOTA_SHARE',
  'AGG_QUOTA_SHARE',
  'SURPLUS_SHARE',
  'CASCADING_TOWER',
  'ILW_OPTION',
]);

export interface UnlinkedLayerInfo {
  nodeId: string;
  layerCode: string;
  label: string;
}

/**
 * Mirrors backend `validate_layers_have_pricing_outputs_for_bind`.
 * Returns layers on `programmeId` that lack a linked PRICING_OUTPUT node with an incoming edge.
 */
export function unlinkedLayersForBind(
  programmeId: string,
  graph: GraphSpec | null | undefined,
  allContracts?: readonly { programmeId: string; graph?: GraphSpec | null }[],
): UnlinkedLayerInfo[] {
  if (!graph) return [];
  const layerNodes = graph.nodes.filter((n) => LAYER_NODE_TYPE_SET.has(n.nodeType));
  if (layerNodes.length === 0) return [];
  const linked = new Set<string>();
  const byId = new Map(graph.nodes.map((n) => [n.nodeId, n]));
  for (const px of graph.nodes) {
    if (px.nodeType !== 'PRICING_OUTPUT') continue;
    const inEdges = graph.edges.filter((e) => e.target === px.nodeId && byId.has(e.source));
    if (inEdges.length === 0) continue;
    const cid = typeof px.params.contractId === 'string' ? px.params.contractId.trim() : '';
    const lid =
      typeof px.params.layerNodeId === 'string' && px.params.layerNodeId.trim()
        ? px.params.layerNodeId.trim()
        : typeof px.params.layerId === 'string'
          ? px.params.layerId.trim()
          : '';
    if (cid === programmeId && lid) {
      linked.add(lid);
    } else if (!cid && px.params.unlinked !== true) {
      for (const e of inEdges) {
        const src = byId.get(e.source);
        if (src && LAYER_NODE_TYPE_SET.has(src.nodeType)) {
          linked.add(e.source);
        }
      }
    }
  }

  for (const other of allContracts ?? []) {
    if (other.programmeId === programmeId || !other.graph) continue;
    const otherIds = new Set(other.graph.nodes.map((n) => n.nodeId));
    for (const px of other.graph.nodes) {
      if (px.nodeType !== 'PRICING_OUTPUT') continue;
      const cid = typeof px.params.contractId === 'string' ? px.params.contractId.trim() : '';
      const lid =
        typeof px.params.layerNodeId === 'string' && px.params.layerNodeId.trim()
          ? px.params.layerNodeId.trim()
          : typeof px.params.layerId === 'string'
            ? px.params.layerId.trim()
            : '';
      if (cid !== programmeId || !lid) continue;
      if (other.graph.edges.some((e) => e.target === px.nodeId && otherIds.has(e.source))) {
        linked.add(lid);
      }
    }
  }

  return layerNodes
    .filter((n) => !linked.has(n.nodeId))
    .map((n) => ({
      nodeId: n.nodeId,
      layerCode: typeof n.params.layerCode === 'string' ? n.params.layerCode.trim() : '',
      label: n.label,
    }));
}

/** Why binding is blocked, or null when the programme can be bound. */
export function bindBlockMessage(
  programmeId: string,
  graph: GraphSpec | null | undefined,
  allContracts?: readonly { programmeId: string; graph?: GraphSpec | null }[],
  audience: 'ledger' | 'studio' = 'ledger',
): string | null {
  const layerCount = (graph?.nodes ?? []).filter((n) => LAYER_NODE_TYPE_SET.has(n.nodeType)).length;
  if (layerCount === 0) {
    return 'Cannot bind: add at least one layer before binding.';
  }
  const missing = unlinkedLayersForBind(programmeId, graph, allContracts);
  if (missing.length === 0) return null;
  const names = missing.map((m) => m.layerCode || m.label).join(', ');
  if (audience === 'studio') {
    return `Cannot bind: link a Pricing Output node to ${names} first.`;
  }
  return `Cannot bind: link a Pricing Output node to ${names} in Structuring Studio first.`;
}

export function removeEdge(graph: GraphSpec, edgeId: string): GraphSpec {
  if (!graph.edges.some((e) => e.edgeId === edgeId)) return graph;
  return { ...graph, edges: graph.edges.filter((e) => e.edgeId !== edgeId) };
}

export function connectNodes(
  graph: GraphSpec,
  programmeId: string,
  source: string,
  target: string,
  edgeId: string,
  claimedElsewhere?: Set<string>,
): ConnectResult {
  void programmeId;
  if (!source || !target || source === target) return { graph };
  const src = graph.nodes.find((n) => n.nodeId === source);
  const dst = graph.nodes.find((n) => n.nodeId === target);
  if (!src || !dst) return { error: 'That connection does not match a node on this graph' };
  if (graph.edges.some((e) => e.source === source && e.target === target)) return { graph };
  if (dst.nodeType === 'PRICING_OUTPUT' && graph.edges.some((e) => e.target === target)) {
    return { error: PRICING_ALREADY_LINKED };
  }

  if (dst.nodeType === 'PRICING_OUTPUT') {
    const key = claim(dst.params);
    if (key && claimedElsewhere?.has(key)) return { error: PRICING_ALREADY_BOUND };
  }

  const edge: GraphEdgeSpec = { edgeId, source, target, sign: 1, weight: 1 };
  return { graph: { ...graph, nodes: graph.nodes, edges: [...graph.edges, edge] } };
}
