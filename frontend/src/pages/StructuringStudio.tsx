import {
  Background,
  Controls,
  Position,
  ReactFlow,
  type Connection,
  type Edge,
  type Node,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { Fragment, useEffect, useMemo, useRef, useState } from 'react';
import { api, apiUrl, fetchJson } from '../api/client';
import { CMS_LAYER_DRAG_TYPE, CmsSuggestionCard } from '../components/CmsSuggestionCard';
import { DealAnalytics } from '../components/DealAnalytics';
import { ModelYoyComparison } from '../components/ModelYoyComparison';
import { ReviewStatRows, type ReviewModelColumn } from '../components/ReviewStatRows';
import { SortableTh } from '../components/SortableTh';
import { ProgrammeSearchChooser } from '../components/ProgrammeSearchChooser';
import { RelatedProgrammeSelect } from '../components/RelatedProgrammeSelect';
import { PricingOutputPanel, YeltOutputPanel } from '../components/OutputNodePanels';
import {
  LossSourceRunsModal,
  findOverlappingSameVendorRuns,
  type DealModelRunOption,
  type FinancialPerspectiveChoice,
} from '../components/LossSourceRunsModal';
import { PortfolioScopeModal } from '../components/PortfolioScopeModal';
import { StudioPerilBlendPanel } from '../components/StudioPerilBlendPanel';
import type { BlendModelViewColumn } from '../components/LayerElBlendMatrix';
import { weightKey } from '../utils/experienceBlend';
import { UpliftTable } from '../components/UpliftTable';
import type { GraphNodeSpec, GraphSpec, GraphTemplate, ProgrammeDeal } from '../types/contracts';
import { applyCmsLayerSuggestion, claimedPricingLinks, SUGGESTED_FROM_PARAM } from '../utils/cmsLayerSuggestion';
import { nodeAccent } from '../utils/nodeAccent';
import { connectNodes, removeEdge } from '../utils/pricingBind';
import { filterChoices, filterSelectionAfterRemove, offeredFilterChoices, programmeLossFiles, selectionOutsideSource, type FilterRegionTaxonomy, type LossFileRef } from '../utils/filterOptions';
import { upliftRowsFromSource, upliftRulesFromRows, type UpliftDraftRow } from '../utils/upliftRows';
import { fmtNum, fmtRatioPct, moneyIn, NODE_PARAM_META } from '../utils/format';
import { canvasLossIsUnknown } from '../utils/layerRollup';
import { layersLeftOutOfDealTotal, ourShareTitle, programmeOurAmount } from '../utils/ourShare';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import { filterStudioRows, type StudioNodeScope } from '../utils/studioNodeRows';
import { cleanGraphForSave } from '../utils/graphSerialize';
import {
  hiddenScopeParam,
  readScope,
  scopeParams,
  summarizeScope,
  type PortfolioScopeState,
} from '../utils/portfolioScope';
import '../styles/workbench-scope.css';
import { attachedPricingOutputs, CMS_LAYER_PRICE_KEYS, layerPremiumViaPricing } from '../utils/pricingFacts';
import {
  isAutoLabel,
  LABEL_META_KEYS,
  labelName,
  LAYER_META_KEYS,
  LAYER_NODE_TYPES,
  nameFromLabel,
  nextLayerCode,
  nodeTerms,
  OUTPUT_LINK_KEYS,
  smartLabel,
} from '../utils/nodeLabels';

function withParams(n: GraphNodeSpec, params: Record<string, unknown>): GraphNodeSpec {
  return { ...n, params, label: smartLabel(n.nodeType, params, n.label) };
}

/** True when the draft would evaluate the same as the saved graph, ignoring layout and the given params on one node. */
function evaluatesLikeSaved(draft: GraphSpec, saved: GraphSpec, nodeId: string, ignoreKeys: string[]): boolean {
  const norm = (g: GraphSpec) =>
    JSON.stringify({
      nodes: g.nodes.map((n) =>
        n.nodeId === nodeId
          ? { id: n.nodeId, t: n.nodeType, p: Object.fromEntries(Object.entries(n.params).filter(([k]) => !ignoreKeys.includes(k) && !LABEL_META_KEYS.includes(k))) }
          : { id: n.nodeId, t: n.nodeType, p: n.params },
      ),
      edges: g.edges.map((e) => [e.source, e.target, e.sign, e.weight]),
    });
  return saved.nodes.some((n) => n.nodeId === nodeId) && norm(draft) === norm(saved);
}

function nodeStyle(nodeType: string, selected: boolean): React.CSSProperties {
  const accent = nodeAccent(nodeType);
  const edgeColor = selected ? 'var(--wb-navy, #0c2340)' : 'var(--border)';
  return {
    borderRadius: 8,
    padding: '8px 12px',
    fontSize: 11,
    fontWeight: 500,
    fontFamily: "var(--font, 'IBM Plex Sans', system-ui, sans-serif)",
    color: 'var(--text)',
    background: 'var(--surface)',
    borderTop: `1px solid ${edgeColor}`,
    borderRight: `1px solid ${edgeColor}`,
    borderBottom: `1px solid ${edgeColor}`,
    borderLeft: `3px solid ${accent}`,
    boxShadow: selected ? '0 0 0 2px var(--wb-navy, #0c2340)' : 'none',
    minWidth: 185,
    textAlign: 'left',
  };
}

function DealTotalFigures({ programme }: { programme: ProgrammeDeal }) {
  const { fmtMoneyM } = moneyIn(programme.currency);
  const ours = programmeOurAmount(programme);
  const leftOut = layersLeftOutOfDealTotal(programme);
  const bound = programme.status === 'BOUND' || programme.status === 'BOUND_FOR_OPS';
  return (
    <div data-testid="studio-deal-totals" style={{ margin: '0 0 10px', fontSize: 12, color: 'var(--text-muted)' }}>
      <span title={ourShareTitle(ours, 'limit', programme.currency)}>
        {bound ? 'Bound total' : 'Deal total'} {fmtMoneyM(ours.limit100, 2)} limit
        {' · '}
        {fmtMoneyM(ours.premium100, 2)} premium
        {' · our share '}
        {fmtMoneyM(ours.ourLimit, 1)} / {fmtMoneyM(ours.ourPremium, 2)}
      </span>
      {leftOut.length > 0 && (
        <div data-testid="layers-outside-deal-total">
          {bound ? 'Not in the bound total' : 'Not in the deal total'}
          {': '}
          {leftOut
            .map((row) => `${row.label} · ${row.statusLabel} · 100% ${fmtMoneyM(row.limit100, 2)} / ${fmtMoneyM(row.premium100, 2)}`)
            .join('; ')}
        </div>
      )}
    </div>
  );
}

export function StructuringStudio({
  selectedProg,
  allProgrammes,
  onSelectProgramme,
}: {
  selectedProg: ProgrammeDeal;
  allProgrammes?: readonly ProgrammeDeal[];
  onSelectProgramme: (id: string) => void;
  onOpenExposure?: (id: string) => void;
}) {
  const { fmtMoneyM, unitM } = moneyIn(selectedProg.currency);
  // An industry index stays in its own currency (US dollars), whatever the deal is in.
  const industryMoneyB = moneyIn().fmtMoneyB;
  const qc = useQueryClient();
  const [draftGraph, setDraftGraph] = useState<GraphSpec>(selectedProg.graph);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [nodeScope, setNodeScope] = useState<StudioNodeScope>('layers');
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);
  const [upliftRows, setUpliftRows] = useState<UpliftDraftRow[]>([]);
  const [upliftRowsByVendor, setUpliftRowsByVendor] = useState<Record<string, UpliftDraftRow[]>>({});
  const [splitUpliftByModel, setSplitUpliftByModel] = useState(false);
  const [activeUpliftVendor, setActiveUpliftVendor] = useState<string>('');
  const [upliftDirty, setUpliftDirty] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [connectNotice, setConnectNotice] = useState<string | null>(null);
  const [graphSavePending, setGraphSavePending] = useState(0);
  const [graphSaveError, setGraphSaveError] = useState<Error | null>(null);
  const [repricingActive, setRepricingActive] = useState(false);
  const [boundUnlocked, setBoundUnlocked] = useState(false);
  const [confirmUnlockOpen, setConfirmUnlockOpen] = useState(false);
  const [statSort, setStatSort] = useState<TableSort | null>(null);
  const [statsOpen, setStatsOpen] = useState(false);
  const onStatSort = (column: string) => setStatSort((current) => toggleSort(current, column));
  const draftRef = useRef(draftGraph);
  const dirtyRef = useRef(dirty);
  const seenProgrammeId = useRef(selectedProg.programmeId);
  const activeProgrammeRef = useRef(selectedProg.programmeId);
  const flightRef = useRef<{ running: boolean }>({ running: false });
  const pendingByProgramme = useRef(new Map<string, { graph: GraphSpec; generation: number }>());
  const saveGeneration = useRef(0);
  const versionRef = useRef(selectedProg.version ?? 1);
  draftRef.current = draftGraph;
  dirtyRef.current = dirty;
  activeProgrammeRef.current = selectedProg.programmeId;
  if (selectedProg.version != null) versionRef.current = Math.max(versionRef.current, selectedProg.version);

  useEffect(() => {
    setSelectedNodeId(null);
    setSelectedEdgeId(null);
    setConnectNotice(null);
    setScopeOpen(false);
    setScopeLookup(null);
  }, [selectedProg.programmeId]);

  useEffect(() => {
    const switched = seenProgrammeId.current !== selectedProg.programmeId;
    seenProgrammeId.current = selectedProg.programmeId;
    // A delete save's refetch must not wipe edits made while that save was in flight.
    // Switching programmes still loads that programme's graph, including a save that finished while it was off screen.
    if (!switched && dirtyRef.current) return;
    draftRef.current = selectedProg.graph;
    dirtyRef.current = false;
    setDraftGraph(selectedProg.graph);
    setSelectedNodeId((id) => (id && selectedProg.graph.nodes.some((n) => n.nodeId === id) ? id : null));
    setSelectedEdgeId((id) => (id && selectedProg.graph.edges.some((e) => e.edgeId === id) ? id : null));
    setDirty(false);
  }, [selectedProg.programmeId, selectedProg.graph.version]);

  const simSetsQ = useQuery({ queryKey: ['simSets'], queryFn: () => api.listSimSets() });
  const regionTaxQ = useQuery({
    queryKey: ['region-taxonomy'],
    queryFn: async () => {
      try {
        return await fetchJson<FilterRegionTaxonomy>('/api/settings/region-taxonomy');
      } catch {
        return null;
      }
    },
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });
  const modelRunsQ = useQuery({
    queryKey: ['modelRuns'],
    queryFn: () =>
      fetchJson<
        {
          jobId: string;
          vendor: string;
          engine?: string;
          modelVersion: string;
          programmeId: string;
          edmDatabaseName: string;
          portfolioId?: string | null;
          perils?: string[];
          status: string;
          simSetId?: string | null;
          settingsSummary?: string[];
          rpxFilename?: string | null;
          hasExposure?: boolean;
          isShadow?: boolean;
        }[]
      >('/api/model-runs'),
  });
  const [lossSourceModalOpen, setLossSourceModalOpen] = useState(false);
  const bindingsQ = useQuery({ queryKey: ['pricingBindings'], queryFn: () => api.listPricingBindings() });
  const [scopeOpen, setScopeOpen] = useState(false);
  const [scopeLookup, setScopeLookup] = useState<Pick<
    PortfolioScopeState,
    'bookSource' | 'plannedPortfolioId' | 'asOfDate'
  > | null>(null);
  const rollupNode = draftGraph.nodes.find(
    (node) => node.nodeId === selectedNodeId && node.nodeType === 'PORTFOLIO_ROLLUP',
  );
  const rollupScope = rollupNode
    ? readScope(rollupNode.params, selectedProg.portfolioSnapshotDate ?? '2027-01-01')
    : null;
  const activeLookup = scopeLookup ?? rollupScope;
  const snapshotInfoQ = useQuery({
    queryKey: [
      'portfolioSnapshotInfo',
      activeLookup?.asOfDate ?? null,
      activeLookup?.bookSource ?? null,
      activeLookup?.plannedPortfolioId ?? null,
      selectedProg.programmeId,
    ],
    queryFn: () =>
      api.getPortfolioSnapshotInfo({
        asOfDate: activeLookup?.bookSource === 'PLANNED' ? null : activeLookup?.asOfDate,
        plannedPortfolioId: activeLookup?.bookSource === 'PLANNED' ? activeLookup.plannedPortfolioId : null,
        excludeContractId: selectedProg.programmeId,
      }),
    enabled: activeLookup !== null,
  });
  const plansQ = useQuery({
    queryKey: ['businessPlans'],
    queryFn: () => api.listBusinessPlans(),
    enabled: rollupNode != null,
  });

  const isHedgeProg =
    Boolean(selectedProg.isHedge) ||
    selectedProg.direction === 'EXTERNAL_RETRO' ||
    selectedProg.direction === 'INTERNAL_CEDED';
  const isIlwProg = selectedProg.structure === 'ILW' || selectedProg.instrument === 'INDUSTRY_INDEX';
  const isUnlRetroProg = isHedgeProg && !isIlwProg;

  const templatesQ = useQuery({
    queryKey: ['graphTemplates', selectedProg.programmeId, selectedProg.graph.version],
    queryFn: () => api.listGraphTemplates(selectedProg.programmeId),
  });

  // Build the canonical list of all finished/running model runs available for this deal (shared by modal & specs)
  const allDealRuns = useMemo<DealModelRunOption[]>(() => {
    const seenKeys = new Set<string>();
    const runs: DealModelRunOption[] = [];

    for (const j of modelRunsQ.data ?? []) {
      if (j.programmeId !== selectedProg.programmeId) continue;
      if (j.isShadow || String(j.simSetId || '').startsWith('sim-shadow-')) continue;
      const key = j.jobId;
      seenKeys.add(key);
      if (j.simSetId) seenKeys.add(j.simSetId);
      const v = String(j.vendor || 'RMS').toUpperCase();
      runs.push({
        runKey: key,
        jobId: j.jobId,
        vendor: v,
        engineLabel:
          j.engine === 'AIR_TOUCHSTONE_RE'
            ? 'AIR Touchstone Re'
            : v === 'AIR'
              ? 'AIR Touchstone'
              : v,
        modelVersion: j.modelVersion || '',
        edmDatabaseName: j.edmDatabaseName || j.simSetId || j.jobId,
        portfolioName: j.portfolioId || j.edmDatabaseName || '',
        perils: j.perils && j.perils.length > 0 ? j.perils : [],
        settingsSummary: j.settingsSummary ?? [],
        rpxFilename: j.rpxFilename || null,
        status: j.status || 'completed',
        simSetId: j.simSetId || null,
        hasExposure: j.hasExposure ?? true,
      });
    }

    for (const mv of selectedProg.modelViews ?? []) {
      const sid = mv.nativeSimSetId || mv.bookSimSetId;
      if (!sid || sid.startsWith('sim-vmerge-') || seenKeys.has(sid)) continue;
      seenKeys.add(sid);
      const v = String(mv.vendor || 'RMS').toUpperCase();
      runs.push({
        runKey: `mv-${v}-${sid}`,
        jobId: sid,
        vendor: v,
        engineLabel: v === 'AIR' ? 'AIR Touchstone' : v,
        modelVersion: mv.sourceFormat || 'YELT',
        edmDatabaseName: `${v} Result View`,
        portfolioName: `${v} Result View`,
        perils: mv.regionPerils ?? [],
        settingsSummary: [],
        rpxFilename: null,
        status: 'completed',
        simSetId: sid,
        hasExposure: true,
      });
    }

    if (
      selectedProg.simSetId &&
      !selectedProg.simSetId.startsWith('sim-vmerge-') &&
      !seenKeys.has(selectedProg.simSetId)
    ) {
      const matchSet = (simSetsQ.data ?? []).find((s) => s.simSetId === selectedProg.simSetId);
      const catHint = `${matchSet?.eventCatalogId ?? ''} ${matchSet?.name ?? ''}`.toUpperCase();
      const v = catHint.includes('AIR') || catHint.includes('TOUCHSTONE') ? 'AIR' : catHint.includes('KCC') ? 'KCC' : 'RMS';
      runs.push({
        runKey: `sim-${selectedProg.simSetId}`,
        jobId: selectedProg.simSetId,
        vendor: v,
        engineLabel: v === 'AIR' ? 'AIR Touchstone' : v,
        modelVersion: matchSet?.eventCatalogId || 'YELT',
        edmDatabaseName: matchSet?.name || selectedProg.simSetId,
        portfolioName: matchSet?.name || selectedProg.simSetId,
        perils: matchSet?.regionPerils ?? [],
        settingsSummary: [],
        rpxFilename: null,
        status: 'completed',
        simSetId: selectedProg.simSetId,
        hasExposure: true,
      });
    }

    return runs;
  }, [modelRunsQ.data, selectedProg.programmeId, selectedProg.modelViews, selectedProg.simSetId, simSetsQ.data]);

  // Firm-wide Primary Portfolio Rollup Model ('RMS' or 'AIR') from Settings
  const catConnQ = useQuery({
    queryKey: ['cat-model-connections'],
    queryFn: async () => {
      try {
        return await fetchJson<{ primaryRollupVendor?: 'RMS' | 'AIR' }>('/api/settings/cat-model-connections');
      } catch {
        return { primaryRollupVendor: 'RMS' as const };
      }
    },
    staleTime: 5 * 60_000,
    refetchOnWindowFocus: false,
  });
  const preferredRollupVendor = catConnQ.data?.primaryRollupVendor === 'AIR' ? 'AIR' : 'RMS';

  // Single source of truth for active model views: STRICTLY driven by what is ticked on LOSS_SOURCE node(s) in draftGraph,
  // ordered with the firm-wide Primary Portfolio Rollup Model first whenever multiple vendors are ticked.
  const studioModelSpecs = useMemo(() => {
    const runsByVendor = new Map<string, string[]>();
    const vendorOrder: string[] = [];
    const addRun = (vendorRaw: string | null | undefined, simSetId: string | null | undefined, runKey?: string) => {
      const v = String(vendorRaw || '').trim().toUpperCase();
      if (!v) return;
      if (!runsByVendor.has(v)) {
        runsByVendor.set(v, []);
        vendorOrder.push(v);
      }
      const key = String(runKey || simSetId || '').trim();
      if (key && !runsByVendor.get(v)!.includes(key)) {
        runsByVendor.get(v)!.push(key);
      }
    };
    const firstSimByVendor = new Map<string, string>();
    const rememberSim = (vendorRaw: string | null | undefined, simSetId: string | null | undefined) => {
      const v = String(vendorRaw || '').trim().toUpperCase();
      const sid = String(simSetId || '').trim();
      if (v && sid && !firstSimByVendor.has(v)) firstSimByVendor.set(v, sid);
    };

    const lossNodes = draftGraph.nodes.filter((n) => n.nodeType === 'LOSS_SOURCE');
    const explicitJobIds = new Set<string>();
    let hasExplicitSelection = false;
    for (const ln of lossNodes) {
      if (Array.isArray(ln.params.selectedJobIds)) {
        hasExplicitSelection = true;
        for (const id of ln.params.selectedJobIds) {
          if (id) explicitJobIds.add(String(id));
        }
      } else if (typeof ln.params.lossRunId === 'string' && ln.params.lossRunId.trim()) {
        hasExplicitSelection = true;
        explicitJobIds.add(ln.params.lossRunId.trim());
      } else if (typeof ln.params.simSetId === 'string' && ln.params.simSetId.trim()) {
        hasExplicitSelection = true;
        explicitJobIds.add(ln.params.simSetId.trim());
      }
    }

    if (hasExplicitSelection) {
      for (const r of allDealRuns) {
        if (String(r.status || '').toLowerCase() !== 'completed' || !r.simSetId) continue;
        if (explicitJobIds.has(r.runKey) || explicitJobIds.has(r.jobId) || explicitJobIds.has(r.simSetId)) {
          addRun(r.vendor, r.simSetId, r.runKey);
          rememberSim(r.vendor, r.simSetId);
        }
      }
      if (vendorOrder.length === 0 && explicitJobIds.size > 0) {
        for (const ln of lossNodes) {
          const sid = typeof ln.params.simSetId === 'string' ? ln.params.simSetId.trim() : '';
          const v = typeof ln.params.vendor === 'string' && ln.params.vendor.trim() ? ln.params.vendor.trim() : 'RMS';
          if (sid) {
            addRun(v, sid, sid);
            rememberSim(v, sid);
          }
        }
      }
    } else {
      const defaultRun = selectedProg.simSetId
        ? allDealRuns.find((r) => r.simSetId === selectedProg.simSetId)
        : null;
      if (defaultRun) {
        addRun(defaultRun.vendor, defaultRun.simSetId, defaultRun.runKey);
        rememberSim(defaultRun.vendor, defaultRun.simSetId);
      } else {
        const primaryVendor = selectedProg.activeModelView || 'RMS';
        addRun(primaryVendor, selectedProg.simSetId, selectedProg.simSetId || '');
        rememberSim(primaryVendor, selectedProg.simSetId);
      }
    }

    const orderedVendors: string[] = [];
    if (runsByVendor.has(preferredRollupVendor)) {
      orderedVendors.push(preferredRollupVendor);
    }
    for (const v of vendorOrder) {
      if (!orderedVendors.includes(v)) orderedVendors.push(v);
    }

    return orderedVendors.map((v) => {
      const runKeys = runsByVendor.get(v) ?? [];
      // When 2+ runs are ticked for the same vendor, omit single `simSetId` override so the backend
      // resolves the peril-masked additive vendor merge across all ticked runs for `v`.
      const simSetId = runKeys.length <= 1 ? (firstSimByVendor.get(v) ?? null) : null;
      return {
        id: v,
        label: v,
        simSetId,
        runSig: runKeys.join('+'),
      };
    });
  }, [draftGraph.nodes, allDealRuns, selectedProg.simSetId, selectedProg.activeModelView, preferredRollupVendor]);

  const hasExplicitLossSource = useMemo(
    () => draftGraph.nodes.some((n) => n.nodeType === 'LOSS_SOURCE' && Array.isArray(n.params.selectedJobIds)),
    [draftGraph.nodes],
  );
  const lossSourceReady = !hasExplicitLossSource || !modelRunsQ.isPending;

  const lossSourceParamsSig = (g: GraphSpec) =>
    JSON.stringify(
      g.nodes
        .filter((n) => n.nodeType === 'LOSS_SOURCE')
        .map((n) => ({
          id: n.nodeId,
          sel: n.params.selectedJobIds,
          sids: n.params.selectedSimSetIds,
          sid: n.params.simSetId,
          v: n.params.vendor,
          perils: n.params.selectedPerils,
          files: n.params.lossFiles,
          grp: n.params.groupingByRun,
        })),
    );
  const draftSourceSig = useMemo(() => lossSourceParamsSig(draftGraph), [draftGraph]);
  const savedSourceSig = useMemo(() => lossSourceParamsSig(selectedProg.graph), [selectedProg.graph]);
  const draftLossSourceChanged = draftSourceSig !== savedSourceSig;
  const draftEvalGraph = useMemo(
    () => (draftLossSourceChanged ? cleanGraphForSave(draftGraph) : undefined),
    [draftLossSourceChanged, draftGraph],
  );

  const primarySimSetId = studioModelSpecs[0]?.simSetId ?? undefined;
  // Uplift thresholds and the model curve are amounts in the loss table's currency. A table that
  // states none is read as the deal's.
  const lossTableCurrency = (() => {
    const stated = (simSetsQ.data ?? []).find((s) => s.simSetId === (primarySimSetId ?? selectedProg.simSetId))?.currency;
    return stated && stated !== 'XXX' ? stated : selectedProg.currency;
  })();
  const primaryVendor = studioModelSpecs[0]?.label ?? undefined;
  const primaryRunSig = studioModelSpecs[0]?.runSig ?? '';
  const isMultiVendorSelection = hasExplicitLossSource && studioModelSpecs.length > 1;
  const dagEvalQ = useQuery({
    queryKey: [
      'dagEval',
      selectedProg.programmeId,
      isMultiVendorSelection ? '__composite__' : (primarySimSetId ?? ''),
      isMultiVendorSelection ? preferredRollupVendor : (primaryVendor ?? ''),
      primaryRunSig,
      draftLossSourceChanged ? draftSourceSig : '',
      selectedProg.graph.version,
      selectedProg.upliftSet.version,
    ],
    queryFn: () =>
      api.evaluateProgramme(
        selectedProg.programmeId,
        hasExplicitLossSource ? undefined : primarySimSetId,
        hasExplicitLossSource ? (isMultiVendorSelection ? undefined : primaryVendor) : primaryVendor,
        draftEvalGraph,
      ),
    enabled: lossSourceReady,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });

  // Pure primary-vendor evaluation when multiple vendors are ticked so Review Statistics' primary
  // vendor column shows pure primary-vendor losses even when `dagEvalQ` bridges disjoint secondary perils.
  const primaryPureEvalQ = useQuery({
    queryKey: [
      'dagEvalModel',
      selectedProg.programmeId,
      primaryVendor ?? '',
      primarySimSetId ?? '',
      primaryRunSig,
      draftLossSourceChanged ? draftSourceSig : '',
      selectedProg.graph.version,
      selectedProg.upliftSet.version,
    ],
    queryFn: () =>
      api.evaluateProgramme(
        selectedProg.programmeId,
        primarySimSetId,
        primaryVendor,
        draftEvalGraph,
      ),
    enabled: lossSourceReady && isMultiVendorSelection && Boolean(primaryVendor),
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });

  const extraModelSpecs = useMemo(() => studioModelSpecs.slice(1), [studioModelSpecs]);
  const extraModelEvalQs = useQueries({
    queries: extraModelSpecs.map((spec) => ({
      queryKey: [
        'dagEvalModel',
        selectedProg.programmeId,
        spec.id,
        spec.simSetId,
        spec.runSig,
        draftLossSourceChanged ? draftSourceSig : '',
        selectedProg.graph.version,
        selectedProg.upliftSet.version,
      ],
      queryFn: () =>
        api.evaluateProgramme(selectedProg.programmeId, spec.simSetId ?? undefined, spec.label, draftEvalGraph),
      enabled: lossSourceReady && Boolean(spec.simSetId || spec.runSig),
      staleTime: Infinity,
      refetchOnWindowFocus: false,
    })),
  });

  const extraModelPerilElQs = useQueries({
    queries: extraModelSpecs.map((spec) => ({
      queryKey: [
        'layerPerilCatEl',
        selectedProg.programmeId,
        spec.simSetId ?? '',
        spec.label,
        spec.runSig,
        draftLossSourceChanged ? draftSourceSig : '',
        selectedProg.graph.version,
        selectedProg.upliftSet.version,
      ],
      queryFn: async () => {
        try {
          const qs = new URLSearchParams();
          if (spec.simSetId) qs.set('simSetId', spec.simSetId);
          if (spec.label) qs.set('vendor', spec.label);
          const suffix = qs.toString() ? `?${qs.toString()}` : '';
          const res = await fetchJson<
            Array<{
              layerId: string;
              totalCatEl100M: number;
              byPeril: Record<string, number>;
              unadjustedTotal100M?: number;
              unadjustedByPeril?: Record<string, number>;
              modelledPerils?: string[];
              byRegionPeril?: Record<string, number>;
              unadjustedByRegionPeril?: Record<string, number>;
              modelledRegionPerils?: string[];
            }>
          >(
            `/api/programmes/${encodeURIComponent(selectedProg.programmeId)}/layer-peril-el${suffix}`,
            draftEvalGraph !== undefined
              ? { method: 'POST', body: JSON.stringify({ graph: draftEvalGraph }) }
              : undefined,
          );
          return Array.isArray(res) ? res : [];
        } catch {
          return [];
        }
      },
      enabled: lossSourceReady && Boolean(spec.simSetId || spec.runSig),
      staleTime: Infinity,
      refetchOnWindowFocus: false,
    })),
  });

  // Build unified model columns for Review Statistics AND Experience Mix from real Rust DAG evaluations
  const { reviewModelCols, blendModelViews } = useMemo(() => {
    const revCols: ReviewModelColumn[] = [];
    const mixCols: BlendModelViewColumn[] = [];

    studioModelSpecs.forEach((spec, idx) => {
      if (idx === 0) {
        if (isMultiVendorSelection && primaryPureEvalQ.data) {
          const puNodes = primaryPureEvalQ.data.views?.UNADJUSTED ?? [];
          const paNodes = primaryPureEvalQ.data.views?.ADJUSTED ?? [];
          const puMap = Object.fromEntries(puNodes.map((n) => [n.nodeId, n]));
          const paMap = Object.fromEntries(paNodes.map((n) => [n.nodeId, n]));
          const pByNodeId: NonNullable<ReviewModelColumn['byNodeId']> = {};
          for (const nid of new Set([...Object.keys(puMap), ...Object.keys(paMap)])) {
            pByNodeId[nid] = {
              elU: puMap[nid]?.el ?? null,
              elA: paMap[nid]?.el ?? null,
              contributionsU: puMap[nid]?.contributions,
              contributionsA: paMap[nid]?.contributions,
            };
          }
          revCols.push({ id: spec.id, label: spec.label, active: true, byNodeId: pByNodeId });
        } else {
          revCols.push({ id: spec.id, label: spec.label, active: true });
        }
        mixCols.push({ id: spec.id, label: spec.label, active: true });
        return;
      }
      const q = extraModelEvalQs[idx - 1];
      const perilQ = extraModelPerilElQs[idx - 1];
      const evalData = q?.data;
      const uNodes = evalData?.views?.UNADJUSTED ?? [];
      const aNodes = evalData?.views?.ADJUSTED ?? [];
      const uMap = Object.fromEntries(uNodes.map((n) => [n.nodeId, n]));
      const aMap = Object.fromEntries(aNodes.map((n) => [n.nodeId, n]));

      const shareByNodeId = new Map<string, number>();
      for (const dn of draftGraph.nodes) {
        const raw = Number(dn.params?.placedShare);
        const eff = Number.isFinite(raw) && raw > 1e-6 ? (raw > 1 + 1e-6 ? raw / 100 : raw) : 1;
        shareByNodeId.set(dn.nodeId, eff);
      }

      const byNodeId: NonNullable<ReviewModelColumn['byNodeId']> = {};
      const elByLayerPeril: NonNullable<BlendModelViewColumn['elByLayerPeril']> = {};
      for (const nid of new Set([...Object.keys(uMap), ...Object.keys(aMap)])) {
        const uNode = uMap[nid];
        const aNode = aMap[nid];
        byNodeId[nid] = {
          elU: uNode?.el ?? null,
          elA: aNode?.el ?? null,
          contributionsU: uNode?.contributions,
          contributionsA: aNode?.contributions,
        };
        const nodeShare = shareByNodeId.get(nid) ?? 1;
        const pUnadj: Record<string, number> = {};
        const pAdj: Record<string, number> = {};
        const rpUnadj: Record<string, number> = {};
        const rpAdj: Record<string, number> = {};
        for (const c of uNode?.contributions ?? []) {
          const rk = String(c.regionPeril || '').trim().toUpperCase();
          if (rk) rpUnadj[rk] = (rpUnadj[rk] ?? 0) + (c.el ?? 0) / nodeShare;
          const p = rk.split('-').pop()?.toUpperCase();
          if (p) pUnadj[p] = (pUnadj[p] ?? 0) + (c.el ?? 0) / nodeShare;
        }
        for (const c of aNode?.contributions ?? []) {
          const rk = String(c.regionPeril || '').trim().toUpperCase();
          if (rk) rpAdj[rk] = (rpAdj[rk] ?? 0) + (c.el ?? 0) / nodeShare;
          const p = rk.split('-').pop()?.toUpperCase();
          if (p) pAdj[p] = (pAdj[p] ?? 0) + (c.el ?? 0) / nodeShare;
        }
        const allPerils = new Set([...Object.keys(pUnadj), ...Object.keys(pAdj)]);
        for (const p of allPerils) {
          elByLayerPeril[weightKey(nid, p)] = {
            unadj: pUnadj[p] ?? null,
            adj: pAdj[p] ?? null,
          };
        }
        for (const rk of new Set([...Object.keys(rpUnadj), ...Object.keys(rpAdj)])) {
          elByLayerPeril[weightKey(nid, rk)] = {
            unadj: rpUnadj[rk] ?? null,
            adj: rpAdj[rk] ?? null,
          };
        }
      }

      // Override with exact event-level 100%-basis `/layer-peril-el` rows (using `_priced_placed_share`).
      // Only perils actually modelled by this vendor (`row.modelledPerils`) get numeric ELs (including true modelled $0.00m);
      // perils not modelled by this vendor stay omitted (`null` -> '—' in Experience Mix).
      if ((perilQ?.data?.length ?? 0) > 0) {
        for (const k of Object.keys(elByLayerPeril)) {
          delete elByLayerPeril[k];
        }
        for (const row of perilQ?.data ?? []) {
          const explicitModelled = Array.isArray(row.modelledPerils) && row.modelledPerils.length > 0;
          const allP = explicitModelled
            ? new Set(row.modelledPerils!.map((p) => p.toUpperCase()))
            : new Set([...Object.keys(row.byPeril ?? {}), ...Object.keys(row.unadjustedByPeril ?? {})]);
          for (const p of allP) {
            const pCode = p.toUpperCase();
            elByLayerPeril[weightKey(row.layerId, pCode)] = {
              unadj: row.unadjustedByPeril?.[pCode] ?? 0,
              adj: row.byPeril?.[pCode] ?? 0,
            };
          }
          const explicitRp = Array.isArray(row.modelledRegionPerils) && row.modelledRegionPerils.length > 0;
          const allRp = explicitRp
            ? new Set(row.modelledRegionPerils!.map((r) => r.toUpperCase()))
            : new Set([
                ...Object.keys(row.byRegionPeril ?? {}),
                ...Object.keys(row.unadjustedByRegionPeril ?? {}),
              ]);
          for (const rp of allRp) {
            const rpCode = rp.toUpperCase();
            elByLayerPeril[weightKey(row.layerId, rpCode)] = {
              unadj: row.unadjustedByRegionPeril?.[rpCode] ?? 0,
              adj: row.byRegionPeril?.[rpCode] ?? 0,
            };
          }
        }
      }

      revCols.push({ id: spec.id, label: spec.label, active: true, byNodeId });
      mixCols.push({ id: spec.id, label: spec.label, active: true, elByLayerPeril });
    });

    if (revCols.length === 1) {
      const second = revCols[0].id === 'AIR' ? 'RMS' : 'AIR';
      revCols.push({ id: `${second}-placeholder`, label: `${second} (not loaded)`, active: false });
      mixCols.push({ id: `${second}-placeholder`, label: `${second} (not loaded)`, active: false });
    }

    return { reviewModelCols: revCols, blendModelViews: mixCols };
  }, [studioModelSpecs, isMultiVendorSelection, primaryPureEvalQ.data, extraModelEvalQs, extraModelPerilElQs, draftGraph.nodes]);

  const [pendingHeavyRefresh, setPendingHeavyRefresh] = useState(false);
  const dagCoreSettled =
    (!lossSourceReady || (!dagEvalQ.isFetching && (!dagEvalQ.isStale || dagEvalQ.isError))) &&
    !primaryPureEvalQ.isFetching &&
    !extraModelEvalQs.some((q) => q.isFetching);

  useEffect(() => {
    if (!pendingHeavyRefresh || !dagCoreSettled) return;
    setPendingHeavyRefresh(false);
    qc.refetchQueries({ queryKey: ['deal-analytics', selectedProg.programmeId], type: 'active' });
    qc.refetchQueries({ queryKey: ['model-yoy-ep', selectedProg.programmeId], type: 'active' });
  }, [pendingHeavyRefresh, dagCoreSettled, qc, selectedProg.programmeId]);

  const refreshAfterGraphSave = () => {
    // Stage 1: fast deal-local DAG, layer losses, and review stats run first without
    // competing for backend heavy_eval() behind whole-book Deal Analytics.
    qc.invalidateQueries({ queryKey: ['programmes'] });
    qc.invalidateQueries({ queryKey: ['contracts'] });
    qc.invalidateQueries({ queryKey: ['contractDossier'] });
    qc.invalidateQueries({ queryKey: ['dagEval'] });
    qc.invalidateQueries({ queryKey: ['dagEvalModel'] });
    qc.invalidateQueries({ queryKey: ['layerPerilCatEl'] });
    qc.invalidateQueries({ queryKey: ['layerPerilFits'] });
    qc.invalidateQueries({ queryKey: ['layerElBlends'] });
    qc.invalidateQueries({ queryKey: ['portfolio'] });
    qc.invalidateQueries({ queryKey: ['staleness'] });
    qc.invalidateQueries({ queryKey: ['contractLayers'] });
    qc.invalidateQueries({ queryKey: ['graphTemplates'] });
    qc.invalidateQueries({ queryKey: ['exposureDetail'] });
    qc.invalidateQueries({ queryKey: ['structuringBreadcrumbs'] });
    qc.invalidateQueries({ queryKey: ['exposureCompareSources'] });
    qc.invalidateQueries({ queryKey: ['exposurePortfolio'] });
    // Stage 2: mark whole-book Deal Analytics & YoY EP stale now, then refetch as soon as DAG settles.
    qc.invalidateQueries({ queryKey: ['deal-analytics'], refetchType: 'none' });
    qc.invalidateQueries({ queryKey: ['model-yoy-ep'], refetchType: 'none' });
    setPendingHeavyRefresh(true);
  };

  const graphSnapshot = (graph: GraphSpec) => JSON.stringify({ nodes: graph.nodes, edges: graph.edges });

  const rememberSavedGraph = (programmeId: string, graph: GraphSpec) => {
    qc.setQueryData<ProgrammeDeal[]>(['programmes'], (current) => {
      if (!current) return current;
      return current.map((prog) => (prog.programmeId === programmeId ? { ...prog, graph } : prog));
    });
  };

  const drainSaves = () => {
    const next = pendingByProgramme.current.entries().next();
    if (next.done) {
      flightRef.current.running = false;
      setGraphSavePending(0);
      return;
    }
    const [programmeId, pending] = next.value;
    pendingByProgramme.current.delete(programmeId);
    flightRef.current.running = true;
    setGraphSavePending(1);
    setGraphSaveError(null);
    void api
      .updateGraph(programmeId, cleanGraphForSave(pending.graph), versionRef.current)
      .then((saved) => {
        const superseded = pendingByProgramme.current.has(programmeId);
        const serverGraph = saved?.graph;
        const onScreen =
          programmeId === activeProgrammeRef.current &&
          !superseded &&
          serverGraph != null &&
          graphSnapshot(draftRef.current) === graphSnapshot(pending.graph);
        if (onScreen) {
          draftRef.current = serverGraph;
          dirtyRef.current = false;
        }
        if (saved?.version != null) versionRef.current = saved.version;
        if (!superseded && serverGraph) rememberSavedGraph(programmeId, serverGraph);
        if (onScreen) {
          setDraftGraph(serverGraph);
          setDirty(false);
        }
        if (!superseded) refreshAfterGraphSave();
        drainSaves();
      })
      .catch((err: unknown) => {
        if (programmeId === activeProgrammeRef.current && !pendingByProgramme.current.has(programmeId)) {
          setGraphSaveError(err instanceof Error ? err : new Error(String(err)));
        }
        drainSaves();
      });
  };

  const syncLossSourceFiles = (graph: GraphSpec): GraphSpec => {
    if (allDealRuns.length === 0) return graph;
    let changed = false;
    const nextNodes = graph.nodes.map((n) => {
      if (n.nodeType !== 'LOSS_SOURCE' || !Array.isArray(n.params.selectedJobIds)) return n;
      const selKeys = new Set(n.params.selectedJobIds.map((x) => String(x)).filter(Boolean));
      const ticked = allDealRuns.filter(
        (r) =>
          String(r.status || '').toLowerCase() === 'completed' &&
          Boolean(r.simSetId) &&
          (selKeys.has(r.runKey) || selKeys.has(r.jobId) || (r.simSetId ? selKeys.has(r.simSetId) : false)),
      );
      if (selKeys.size > 0 && ticked.length === 0) return n;
      const syncedFiles: LossFileRef[] = [];
      const seenRp = new Set<string>();
      const perilList = new Set<string>();
      let hasAllPerilsRun = false;
      for (const r of ticked) {
        const rpArr = (r.perils ?? []).map((p) => String(p || '').trim().toUpperCase()).filter(Boolean);
        if (rpArr.length === 0 || rpArr.includes('ALL')) {
          hasAllPerilsRun = true;
        }
        for (const pu of rpArr) {
          if (pu && pu !== 'ALL') perilList.add(pu);
        }
        for (const f of filesForTickedRun(r)) {
          const rp = f.regionPeril || `${f.region}-${f.peril}`;
          if (!seenRp.has(rp)) {
            seenRp.add(rp);
            syncedFiles.push(f);
          }
        }
      }
      changed = true;
      return withParams(n, {
        ...n.params,
        selectedSimSetIds: ticked.map((r) => r.simSetId).filter(Boolean),
        selectedPerils: hasAllPerilsRun ? [] : Array.from(perilList),
        lossFiles: syncedFiles,
      });
    });
    return changed ? { ...graph, nodes: nextNodes } : graph;
  };

  const persistGraph = (graph: GraphSpec) => {
    const synced = syncLossSourceFiles(graph);
    if (synced !== graph && graph === draftRef.current) {
      draftRef.current = synced;
      setDraftGraph(synced);
    }
    const programmeId = activeProgrammeRef.current;
    saveGeneration.current += 1;
    pendingByProgramme.current.set(programmeId, { graph: synced, generation: saveGeneration.current });
    if (flightRef.current.running) return;
    drainSaves();
  };

  const simFiles = useMemo(
    () => Object.fromEntries((simSetsQ.data ?? []).map((set) => [set.simSetId, set.lossFiles ?? []])),
    [simSetsQ.data],
  );

  const filesForTickedRun = (run: DealModelRunOption): LossFileRef[] => {
    const raw = run.simSetId ? (simFiles[run.simSetId] ?? []) : [];
    const runPerils = (run.perils ?? [])
      .map((p) => String(p || '').trim().toUpperCase())
      .filter((p) => p && p !== 'ALL');
    const normPeril = (p: string) => (p === 'SCS' ? 'CS' : p);
    const perilSet = new Set(runPerils.map(normPeril));
    const filtered =
      perilSet.size === 0
        ? raw
        : raw.filter((f) => {
            const rp = String(f.regionPeril || `${f.region}-${f.peril}`).toUpperCase();
            const fp = normPeril(String(f.peril || '').toUpperCase());
            return perilSet.has(rp) || perilSet.has(fp);
          });
    return filtered.map((f) => ({ ...f, vendor: run.vendor }));
  };

  const sourceFiles = useMemo(() => {
    const lossNodes = draftGraph.nodes.filter((n) => n.nodeType === 'LOSS_SOURCE');
    const hasExplicitSelection = lossNodes.some((n) => Array.isArray(n.params.selectedJobIds));
    if (!hasExplicitSelection) {
      return programmeLossFiles(draftGraph, simFiles, selectedProg.simSetId);
    }
    const selectedKeys = new Set<string>();
    for (const ln of lossNodes) {
      if (Array.isArray(ln.params.selectedJobIds)) {
        for (const id of ln.params.selectedJobIds) {
          if (id) selectedKeys.add(String(id));
        }
      }
    }
    if (selectedKeys.size === 0) return [];
    const tickedRuns = allDealRuns.filter(
      (r) =>
        String(r.status || '').toLowerCase() === 'completed' &&
        Boolean(r.simSetId) &&
        (selectedKeys.has(r.runKey) || selectedKeys.has(r.jobId) || (r.simSetId ? selectedKeys.has(r.simSetId) : false)),
    );
    if (tickedRuns.length > 0) {
      const merged: LossFileRef[] = [];
      const seen = new Set<string>();
      for (const r of tickedRuns) {
        for (const f of filesForTickedRun(r)) {
          const key = f.regionPeril || `${f.region}-${f.peril}`;
          if (!seen.has(key)) {
            seen.add(key);
            merged.push(f);
          }
        }
      }
      return merged;
    }
    return programmeLossFiles(draftGraph, simFiles, selectedProg.simSetId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draftGraph, simFiles, allDealRuns, selectedProg.simSetId]);

  const activeModelVendors = useMemo(
    () => studioModelSpecs.map((s) => s.label),
    [studioModelSpecs],
  );
  const activeVendorsKey = activeModelVendors.join('|');

  const sourcePairKey = sourceFiles
    .map((file) => file.regionPeril || `${file.region}-${file.peril}`)
    .sort()
    .join('|');

  useEffect(() => {
    const shared = upliftRowsFromSource(sourceFiles, selectedProg.upliftSet.rules);
    setUpliftRows(shared);
    const byVendor: Record<string, UpliftDraftRow[]> = {};
    for (const v of activeModelVendors) {
      byVendor[v] = upliftRowsFromSource(sourceFiles, selectedProg.upliftSet.rules, { modelVendor: v });
    }
    setUpliftRowsByVendor(byVendor);
    const hasSavedPerModel =
      activeModelVendors.length > 1 &&
      selectedProg.upliftSet.rules.some((r) => Boolean(r.modelVendor));
    setSplitUpliftByModel(hasSavedPerModel);
    setActiveUpliftVendor((prev) =>
      prev && activeModelVendors.includes(prev) ? prev : (activeModelVendors[0] ?? ''),
    );
    setUpliftDirty(false);
    // sourcePairKey is the stable identity of the loss-source pairs. Dragging a node must not reset an edit.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedProg.programmeId, selectedProg.upliftSet.version, sourcePairKey, activeVendorsKey]);

  const upliftMut = useMutation({
    mutationFn: async () => {
      const rulesToSave =
        splitUpliftByModel && activeModelVendors.length > 1
          ? activeModelVendors.flatMap((v) =>
              upliftRulesFromRows(
                (upliftRowsByVendor[v] ?? upliftRows).map((r) => ({ ...r, modelVendor: v })),
              ),
            )
          : upliftRulesFromRows(upliftRows.map((r) => ({ ...r, modelVendor: null })));
      await api.updateUplifts(selectedProg.programmeId, rulesToSave, versionRef.current);
    },
    onSuccess: () => {
      setUpliftDirty(false);
      qc.invalidateQueries({ queryKey: ['programmes'] });
      qc.invalidateQueries({ queryKey: ['contracts'] });
      qc.invalidateQueries({ queryKey: ['contractDossier'] });
      qc.invalidateQueries({ queryKey: ['dagEval'] });
      qc.invalidateQueries({ queryKey: ['dagEvalModel'] });
      qc.invalidateQueries({ queryKey: ['contractLayers'] });
      qc.invalidateQueries({ queryKey: ['layerPerilCatEl'] });
      qc.invalidateQueries({ queryKey: ['portfolio'] });
      qc.invalidateQueries({ queryKey: ['staleness'] });
      qc.invalidateQueries({ queryKey: ['exposureDetail'] });
      qc.invalidateQueries({ queryKey: ['structuringBreadcrumbs'] });
      qc.invalidateQueries({ queryKey: ['deal-analytics'], refetchType: 'none' });
      qc.invalidateQueries({ queryKey: ['model-yoy-ep'], refetchType: 'none' });
      setPendingHeavyRefresh(true);
    },
  });


  const unadjNodes = dagEvalQ.data?.views?.UNADJUSTED ?? [];
  const adjNodes = dagEvalQ.data?.views?.ADJUSTED ?? [];
  const unadjById = Object.fromEntries(unadjNodes.map((m) => [m.nodeId, m]));
  const adjById = Object.fromEntries(adjNodes.map((m) => [m.nodeId, m]));

  const rfNodes: Node[] = draftGraph.nodes.map((n) => {
    const u = unadjById[n.nodeId];
    const a = adjById[n.nodeId];
    const isSource =
      n.nodeType === 'LOSS_SOURCE' ||
      n.nodeType === 'INDUSTRY_INDEX_SOURCE' ||
      n.nodeType === 'PORTFOLIO_ROLLUP';
    const isOutput = n.nodeType === 'PRICING_OUTPUT' || n.nodeType === 'YELT_OUTPUT' || n.nodeType === 'EP_OUTPUT';
    const layerCode =
      LAYER_NODE_TYPES.includes(n.nodeType) && typeof n.params.layerCode === 'string' && n.params.layerCode.trim()
        ? n.params.layerCode.trim()
        : null;
    let pricingBadge: { text: string; linked: boolean } | null = null;
    if (n.nodeType === 'PRICING_OUTPUT') {
      const cid = typeof n.params.contractId === 'string' ? n.params.contractId.trim() : '';
      if (cid) {
        const linked = typeof n.params.linkedLabel === 'string' ? n.params.linkedLabel.trim() : '';
        pricingBadge = { text: linked ? `CMS · ${linked}` : 'CMS · Linked', linked: true };
      } else {
        pricingBadge = { text: 'Canvas only', linked: false };
      }
    }
    return {
      id: n.nodeId,
      type: isSource ? 'input' : isOutput ? 'output' : 'default',
      sourcePosition: Position.Right,
      targetPosition: Position.Left,
      position: n.position,
      style: nodeStyle(n.nodeType, n.nodeId === selectedNodeId),
      data: {
        label: (
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              {layerCode && <span className="layer-code-pill">{layerCode}</span>}
              {pricingBadge && (
                <span className={`canvas-link-pill ${pricingBadge.linked ? 'linked' : 'unlinked'}`}>
                  {pricingBadge.text}
                </span>
              )}
              <span>{n.label}</span>
            </div>
            {u && a && (
              <div style={{ fontSize: 10, opacity: 0.9, marginTop: 3, fontWeight: 400 }}>
                {canvasLossIsUnknown(draftGraph, n.nodeId, n.nodeType, selectedProg.simSetId)
                  ? 'Unadj: unknown | Adj: unknown'
                  : n.nodeType === 'INDUSTRY_INDEX_SOURCE'
                    ? `Unadj: ${industryMoneyB(u.el)} | Adj: ${industryMoneyB(a.el)}`
                    : `Unadj: ${fmtMoneyM(u.el)} | Adj: ${fmtMoneyM(a.el)}`}
              </div>
            )}
          </div>
        ),
      },
    };
  });

  const rfEdges: Edge[] = draftGraph.edges.map((e) => ({
    id: e.edgeId,
    source: e.source,
    target: e.target,
    label: e.sign < 0 ? `−${e.weight}` : e.weight !== 1 ? `×${e.weight}` : undefined,
    labelStyle: { fill: 'var(--text-strong)', fontSize: 10 },
    labelBgStyle: { fill: 'var(--surface-3)' },
    style: {
      stroke: e.edgeId === selectedEdgeId ? 'var(--accent)' : e.sign < 0 ? 'var(--warning)' : 'var(--text-muted)',
      strokeWidth: e.edgeId === selectedEdgeId ? 3 : 2,
      strokeDasharray: e.sign < 0 ? '6 4' : undefined,
    },
  }));

  const claimedElsewhere = (() => {
    const mine = claimedPricingLinks([draftGraph]);
    const keys = new Set<string>();
    for (const binding of bindingsQ.data ?? []) {
      const key = `${binding.contractId}::${binding.layerNodeId}`;
      if (!mine.has(key)) keys.add(key);
    }
    return keys;
  })();

  const onConnect = (conn: Connection) => {
    if (!conn.source || !conn.target) return;
    const result = connectNodes(
      draftGraph,
      selectedProg.programmeId,
      conn.source,
      conn.target,
      `e-${Date.now()}`,
      claimedElsewhere,
    );
    if ('error' in result) {
      setConnectNotice(result.error);
      return;
    }
    if (result.graph !== draftGraph) {
      setDraftGraph(result.graph);
      setDirty(true);
    }
    setConnectNotice(null);
  };

  const addTemplateNode = (tpl: {
    label: string;
    nodeType: string;
    layerCode?: string;
    layerNodeId?: string;
    params: Record<string, unknown>;
  }) => {
    const params = structuredClone(tpl.params);
    let nodeId = `n-${Date.now().toString(36)}`;
    if (LAYER_NODE_TYPES.includes(tpl.nodeType)) {
      const existingCodes = draftGraph.nodes
        .filter((n) => LAYER_NODE_TYPES.includes(n.nodeType))
        .map((n) => (typeof n.params.layerCode === 'string' ? n.params.layerCode : ''));
      const candidate = String(tpl.layerCode ?? params.layerCode ?? '').trim();
      const usedLower = new Set(existingCodes.map((c) => c.trim().toLowerCase()).filter(Boolean));
      params.layerCode = candidate && !usedLower.has(candidate.toLowerCase()) ? candidate : nextLayerCode(existingCodes);
      if (tpl.layerNodeId && !draftGraph.nodes.some((n) => n.nodeId === tpl.layerNodeId)) {
        nodeId = tpl.layerNodeId;
      }
    }
    if (tpl.nodeType === 'PRICING_OUTPUT' && !params.contractId) {
      params.unlinked = true;
    }
    const newNode: GraphNodeSpec = {
      nodeId,
      nodeType: tpl.nodeType,
      label: smartLabel(tpl.nodeType, params, tpl.label),
      params,
      // Blank-canvas scatter box. CMS layers do not use this; see applyCmsLayerSuggestion.
      position: { x: 420 + Math.round(Math.random() * 140), y: 80 + Math.round(Math.random() * 180) },
    };
    setDraftGraph((g) => ({ ...g, nodes: [...g.nodes, newNode] }));
    setSelectedNodeId(newNode.nodeId);
    setSelectedEdgeId(null);
    setDirty(true);
  };

  const placeTemplate = (tpl: GraphTemplate) => {
    if (tpl.pricingBound) {
      setConnectNotice('This Pricing Output is already bound and cannot be used for another layer.');
      return;
    }
    if (
      tpl.source === 'CMS' &&
      (tpl.pricingOutput || tpl.templateId.startsWith('cms-prior-')) &&
      LAYER_NODE_TYPES.includes(tpl.nodeType)
    ) {
      let placed;
      try {
        placed = applyCmsLayerSuggestion(draftGraph, tpl, { claimedElsewhere });
      } catch (err) {
        setConnectNotice(err instanceof Error ? err.message : 'This Pricing Output is already bound and cannot be used for another layer.');
        return;
      }
      if (placed.changed) {
        setDraftGraph(placed.graph);
        setDirty(true);
      }
      setSelectedNodeId(placed.selectedNodeId);
      setSelectedEdgeId(null);
      return;
    }
    addTemplateNode(tpl);
  };

  const selectedNode = draftGraph.nodes.find((n) => n.nodeId === selectedNodeId) ?? null;
  const selectedEdge = draftGraph.edges.find((e) => e.edgeId === selectedEdgeId) ?? null;

  const updateSelectedNodeParam = (key: string, val: unknown) => {
    if (!selectedNode) return;
    setDraftGraph((g) => ({
      ...g,
      nodes: g.nodes.map((n) =>
        n.nodeId === selectedNode.nodeId ? withParams(n, { ...n.params, [key]: val }) : n,
      ),
    }));
    setDirty(true);
  };

  const updateSelectedNode = (fn: (n: GraphNodeSpec) => GraphNodeSpec) => {
    if (!selectedNode) return;
    setDraftGraph((g) => ({ ...g, nodes: g.nodes.map((n) => (n.nodeId === selectedNode.nodeId ? fn(n) : n)) }));
    setDirty(true);
  };

  const deleteSelectedNode = () => {
    if (!selectedNode) return;
    const removedId = selectedNode.nodeId;
    const next: GraphSpec = {
      ...draftGraph,
      nodes: draftGraph.nodes.filter((n) => n.nodeId !== removedId),
      edges: draftGraph.edges.filter((e) => e.source !== removedId && e.target !== removedId),
    };
    draftRef.current = next;
    dirtyRef.current = true;
    setDraftGraph(next);
    setSelectedNodeId(null);
    setDirty(true);
    // Persist immediately. A refresh reloads the saved graph, so a local-only delete comes back.
    persistGraph(next);
  };

  const statRows = unadjNodes.flatMap((u, idx) => {
    const a = adjById[u.nodeId] ?? adjNodes[idx];
    if (!a) return [];
    const deltaPct = u.el > 0 ? ((a.el - u.el) / u.el) * 100 : 0;
    const tvar250 = a.epPoints.find((p) => Math.abs(p.returnPeriod - 250) < 0.1)?.tvar ?? 0;
    const graphNode = draftGraph.nodes.find((n) => n.nodeId === u.nodeId);
    const layerCode =
      graphNode && LAYER_NODE_TYPES.includes(graphNode.nodeType) && typeof graphNode.params.layerCode === 'string'
        ? graphNode.params.layerCode.trim()
        : '';
    return [{ u, a, deltaPct, tvar250, layerCode }];
  });
  const sortedStatRows = filterStudioRows(sortBy(statRows, statSort, (row, column) => {
    switch (column) {
      case 'node':
        return `${row.layerCode} ${row.u.nodeLabel}`.trim();
      case 'type':
        return row.u.nodeType;
      case 'elU':
        return row.u.el;
      case 'elA':
        return row.a.el;
      case 'delta':
        return row.deltaPct;
      case 'sd':
        return row.a.sd;
      case 'rip':
        return row.a.expectedRip;
      case 'tvar':
        return row.tvar250;
      case 'elr':
        return row.a.elr;
      default:
        return null;
    }
  }), nodeScope);

  const isBoundDeal =
    selectedProg.status === 'BOUND' ||
    draftGraph.nodes.some(
      (n) => LAYER_NODE_TYPES.includes(n.nodeType) && String(n.params?.status ?? '').toUpperCase() === 'BOUND',
    );
  const boundLocked = isBoundDeal && !boundUnlocked;

  useEffect(() => {
    setBoundUnlocked(false);
    setConfirmUnlockOpen(false);
  }, [selectedProg.programmeId]);

  const statsLoading =
    graphSavePending > 0 ||
    dagEvalQ.isFetching ||
    primaryPureEvalQ.isFetching ||
    extraModelEvalQs.some((q) => q.isFetching);
  const buttonBusy = graphSavePending > 0 || (repricingActive && statsLoading);

  useEffect(() => {
    if (repricingActive && !statsLoading) {
      setRepricingActive(false);
    }
  }, [repricingActive, statsLoading]);

  return (
    <div className="wb-scope studio-work" data-testid="structuring-studio">
      <div className="card">
        {!selectedProg.simSetId && !isIlwProg && !isUnlRetroProg && (
          <div data-testid="no-yelt-uploaded" style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 8 }}>
            No YELT uploaded for this programme. Cat curves stay at zero until a loss file is attached.
          </div>
        )}
        <div className="card-title" style={{ flexDirection: 'column', alignItems: 'stretch', gap: 10 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              Calculation Graph <span className="badge">v{selectedProg.graph.version}</span>
              <span className={`badge ${isHedgeProg ? 'badge-hedge' : 'badge-long'}`}>
                {isHedgeProg ? 'Hedge' : 'Long'}
              </span>
              {isIlwProg && <span className="badge badge-ilw">ILW · Industry Loss Run</span>}
              {isUnlRetroProg && (
                <span className="badge badge-hedge">
                  UNL Retro · Snapshot {selectedProg.portfolioSnapshotDate ?? '2027-01-01'}
                </span>
              )}
              {dirty && <span style={{ color: 'var(--warning)', marginLeft: 4 }}>Unsaved changes</span>}
            </span>
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
              {statsLoading && !buttonBusy && (
                <span className="studio-calc-pill" role="status" aria-live="polite">
                  <span className="studio-calc-spinner" aria-hidden="true" />
                  Calculating…
                </span>
              )}
              <a
                className="studio-tearsheet-link"
                href={apiUrl(`/api/exports/programme-tearsheet/${selectedProg.programmeId}`)}
                target="_blank"
                rel="noreferrer"
                title="Open full underwriting Deal Tear-Sheet (printable PDF)"
              >
                Deal Tear-Sheet ↗
              </a>
              <a
                className="studio-tearsheet-link"
                href={apiUrl(`/api/exports/programme-tearsheet/${selectedProg.programmeId}/excel`)}
                download
                title="Download formula-driven Excel Deal Tear-Sheet (.xlsx)"
              >
                Excel (.xlsx) ↓
              </a>
            </div>
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            {allProgrammes && allProgrammes.length > 1 && (
              <ProgrammeSearchChooser compact programmes={allProgrammes} onSelect={onSelectProgramme} />
            )}
            <RelatedProgrammeSelect
              programmeId={selectedProg.programmeId}
              current={{
                programmeId: selectedProg.programmeId,
                cedentName: selectedProg.cedentName,
                programmeName: selectedProg.programmeName,
                treatyYear: selectedProg.treatyYear,
                renewalPeriod: selectedProg.renewalPeriod,
                status: selectedProg.status,
              }}
              onChange={onSelectProgramme}
            />
            <button
              className="btn"
              onClick={() => {
                if (boundLocked) return;
                setRepricingActive(true);
                persistGraph(draftRef.current);
              }}
              disabled={buttonBusy || boundLocked}
              title={boundLocked ? 'Unlock this bound programme above to save changes' : undefined}
              style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}
            >
              {buttonBusy ? (
                <>
                  <span className="uw-memo-spinner" aria-hidden="true" />
                  Calculating…
                </>
              ) : (
                'Save & Re-Price DAG'
              )}
            </button>
            {(graphSaveError || upliftMut.error) && (
              <div
                className="error-banner"
                role="alert"
                ref={(node) => node?.scrollIntoView({ block: 'nearest' })}
                style={{ flexBasis: '100%', margin: '4px 0 0' }}
              >
                {String(graphSaveError?.message ?? (upliftMut.error as Error).message)}
              </div>
            )}
          </div>
        </div>

        {isBoundDeal && (
          <div
            data-testid="bound-deal-guard-banner"
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              flexWrap: 'wrap',
              gap: 10,
              padding: '8px 12px',
              marginBottom: 8,
              borderRadius: 6,
              fontSize: 12,
              background: boundLocked ? 'rgba(217, 119, 6, 0.10)' : 'rgba(220, 38, 38, 0.08)',
              border: boundLocked ? '1px solid rgba(217, 119, 6, 0.35)' : '1px solid rgba(220, 38, 38, 0.35)',
              color: boundLocked ? '#92400e' : '#991b1b',
            }}
          >
            <span>
              <strong>{boundLocked ? 'Bound programme (Locked)' : 'Bound programme unlocked for editing'}:</strong>{' '}
              {boundLocked
                ? 'This deal is part of the live in-force portfolio. Saving graph, uplift, or weighting edits is locked until explicitly unlocked.'
                : 'Any saved changes will immediately update live portfolio rollups, capital, and Deal Analytics.'}
            </span>
            <div style={{ display: 'inline-flex', gap: 6, alignItems: 'center' }}>
              {boundLocked ? (
                confirmUnlockOpen ? (
                  <>
                    <span style={{ fontSize: 11.5, fontWeight: 600 }}>Modify live bound deal?</span>
                    <button
                      type="button"
                      className="btn btn-sm btn-danger"
                      data-testid="confirm-unlock-bound-deal"
                      onClick={() => {
                        setBoundUnlocked(true);
                        setConfirmUnlockOpen(false);
                      }}
                    >
                      Yes, unlock for editing
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-ghost"
                      onClick={() => setConfirmUnlockOpen(false)}
                    >
                      Cancel
                    </button>
                  </>
                ) : (
                  <button
                    type="button"
                    className="btn btn-sm btn-ghost"
                    data-testid="unlock-bound-deal-btn"
                    onClick={() => setConfirmUnlockOpen(true)}
                  >
                    Unlock bound deal…
                  </button>
                )
              ) : (
                <button
                  type="button"
                  className="btn btn-sm btn-ghost"
                  data-testid="relock-bound-deal-btn"
                  onClick={() => {
                    setBoundUnlocked(false);
                    setConfirmUnlockOpen(false);
                  }}
                >
                  Re-lock
                </button>
              )}
            </div>
          </div>
        )}
        {dagEvalQ.error && (
          <div className="error-banner" role="alert">
            {String((dagEvalQ.error as Error).message)}
          </div>
        )}
        {connectNotice && <div className="warning-banner">{connectNotice}</div>}
        <DealTotalFigures programme={selectedProg} />

        <div className={`studio-layout${selectedNode || selectedEdge ? ' has-inspector' : ''}`}>
          {(selectedNode || selectedEdge) && (
          <div className="studio-panel panel" data-testid="node-inspector">
            <div style={{ fontWeight: 600, fontSize: 12, marginBottom: 8, color: 'var(--text-muted)' }}>
              Properties
            </div>
            {selectedNode ? (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {selectedNode.nodeType !== 'PRICING_OUTPUT' && (
                <div style={{ fontSize: 10, color: 'var(--text-faint)', fontFamily: 'var(--mono)', display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  <span>ID: {selectedNode.nodeId} ({selectedNode.nodeType})</span>
                  {LAYER_NODE_TYPES.includes(selectedNode.nodeType) && (
                    <input
                      readOnly
                      tabIndex={-1}
                      aria-label="Layer code"
                      placeholder="e.g. L1"
                      value={typeof selectedNode.params.layerCode === 'string' ? selectedNode.params.layerCode : ''}
                      onChange={(e) => updateSelectedNodeParam('layerCode', e.target.value)}
                      style={{
                        width: 44,
                        padding: '1px 6px',
                        fontSize: 10.5,
                        fontWeight: 600,
                        fontFamily: 'var(--mono)',
                        background: 'var(--surface-sunken)',
                        color: 'var(--text)',
                        border: '1px solid var(--border)',
                        borderRadius: 4,
                        cursor: 'default',
                      }}
                    />
                  )}
                </div>
                )}
                {selectedNode.nodeType !== 'PRICING_OUTPUT' && (() => {
                  const terms = nodeTerms(selectedNode.nodeType, selectedNode.params);
                  const auto = isAutoLabel(selectedNode.params);
                  if (terms == null) {
                    return (
                      <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        Label
                        <input
                          value={selectedNode.label}
                          onChange={(e) => updateSelectedNode((n) => ({ ...n, label: e.target.value }))}
                          style={{ width: '100%', marginTop: 3 }}
                        />
                      </label>
                    );
                  }
                  return (
                    <div className="label-editor">
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                        <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>{auto ? 'Name' : 'Custom label'}</span>
                        <label className="toggle" title="When on, the label updates automatically as terms change">
                          <input
                            type="checkbox"
                            checked={auto}
                            onChange={(e) =>
                              updateSelectedNode((n) => {
                                const params = { ...n.params };
                                if (e.target.checked) {
                                  delete params.autoLabel;
                                  params.labelName = nameFromLabel(n.label);
                                } else {
                                  params.autoLabel = false;
                                }
                                return withParams(n, params);
                              })
                            }
                          />
                          <span>Auto terms</span>
                        </label>
                      </div>
                      {auto ? (
                        <>
                          <input
                            aria-label="Layer name"
                            value={labelName(selectedNode.params, selectedNode.label)}
                            placeholder="e.g. 1st Cat XL"
                            onChange={(e) => updateSelectedNode((n) => withParams(n, { ...n.params, labelName: e.target.value }))}
                            style={{ width: '100%', marginTop: 3 }}
                          />
                          <div className="label-terms" title="Generated from the node's terms">
                            <span>Terms</span>
                            {terms}
                          </div>
                        </>
                      ) : (
                        <>
                          <input
                            aria-label="Custom label"
                            value={selectedNode.label}
                            onChange={(e) => updateSelectedNode((n) => ({ ...n, label: e.target.value }))}
                            style={{ width: '100%', marginTop: 3 }}
                          />
                          <div className="label-terms muted">Auto terms off — label will not change with parameters.</div>
                        </>
                      )}
                    </div>
                  );
                })()}
                {selectedNode.nodeType === 'LOSS_SOURCE' && (() => {
                  const dealRuns = allDealRuns;

                  const rawSelected = selectedNode.params.selectedJobIds;
                  const selectedIds: string[] = Array.isArray(rawSelected)
                    ? rawSelected.map((x) => String(x))
                    : selectedNode.params.lossRunId
                      ? [String(selectedNode.params.lossRunId)]
                      : selectedNode.params.simSetId
                        ? dealRuns.filter((r) => r.simSetId === String(selectedNode.params.simSetId)).map((r) => r.runKey)
                        : selectedProg.simSetId
                          ? dealRuns.filter((r) => r.simSetId === selectedProg.simSetId).map((r) => r.runKey)
                          : [];
                  const selectedSet = new Set(selectedIds);
                  const selectedRuns = dealRuns.filter(
                    (r) =>
                      String(r.status || '').toLowerCase() === 'completed' &&
                      (selectedSet.has(r.runKey) || (r.simSetId ? selectedSet.has(r.simSetId) : false)),
                  );
                  const finishedRuns = dealRuns.filter(
                    (r) => String(r.status || '').toLowerCase() === 'completed' && Boolean(r.simSetId),
                  );
                  const runningRuns = dealRuns.filter((r) => {
                    const st = String(r.status || '').toLowerCase();
                    return st === 'running' || st === 'queued';
                  });

                  const rawPersp = selectedNode.params.perspectiveByRun;
                  const perspectiveByRun: Record<string, FinancialPerspectiveChoice> =
                    rawPersp && typeof rawPersp === 'object' && !Array.isArray(rawPersp)
                      ? (rawPersp as Record<string, FinancialPerspectiveChoice>)
                      : {};
                  const rawGroup = selectedNode.params.groupingByRun;
                  const groupingByRun: Record<string, string> =
                    rawGroup && typeof rawGroup === 'object' && !Array.isArray(rawGroup)
                      ? (rawGroup as Record<string, string>)
                      : {};
                  const activeGroupings = Array.from(
                    new Set(
                      selectedRuns
                        .flatMap((r) => String(groupingByRun[r.runKey] ?? '').split(/[,;|]/))
                        .map((s) => s.trim())
                        .filter(Boolean),
                    ),
                  );
                  const overlapWarnings = findOverlappingSameVendorRuns(selectedRuns);
                  const bridgedPerilNotes = (() => {
                    if (selectedRuns.length < 2) return [] as string[];
                    const normP = (raw: string) => {
                      const p = raw.trim().toUpperCase().split('-').pop() || '';
                      if (p === 'SCS') return 'CS';
                      if (p === 'FR') return 'WF';
                      return p === 'ALL' ? '' : p;
                    };
                    const vendorsPresent = Array.from(
                      new Set(selectedRuns.map((r) => String(r.vendor || 'RMS').trim().toUpperCase())),
                    );
                    if (vendorsPresent.length < 2) return [] as string[];
                    const primV = vendorsPresent.includes(preferredRollupVendor)
                      ? preferredRollupVendor
                      : vendorsPresent[0];
                    const primRuns = selectedRuns.filter((r) => String(r.vendor || 'RMS').trim().toUpperCase() === primV);
                    const primHasAll = primRuns.some(
                      (r) => !r.perils?.length || r.perils.some((p) => String(p || '').trim().toUpperCase() === 'ALL'),
                    );
                    if (primHasAll) return [] as string[];
                    const covered = new Set<string>(
                      primRuns.flatMap((r) => (r.perils ?? []).map((p) => normP(String(p || '')))).filter(Boolean),
                    );
                    const notes: string[] = [];
                    for (const v of vendorsPresent) {
                      if (v === primV) continue;
                      const secRuns = selectedRuns.filter((r) => String(r.vendor || 'RMS').trim().toUpperCase() === v);
                      const secPerils = Array.from(
                        new Set(
                          secRuns
                            .flatMap((r) =>
                              !r.perils?.length || r.perils.some((p) => String(p || '').trim().toUpperCase() === 'ALL')
                                ? ['ALL']
                                : r.perils.map((p) => normP(String(p || ''))),
                            )
                            .filter(Boolean),
                        ),
                      );
                      const missing = secPerils.filter((p) => p === 'ALL' || !covered.has(p));
                      if (missing.length > 0) {
                        for (const mp of missing) covered.add(mp);
                        notes.push(`${missing.join('/')} (${v} → ${primV} 100k clock)`);
                      }
                    }
                    return notes;
                  })();
                  const primaryRun = selectedRuns[0] ?? null;
                  const primaryPersp: FinancialPerspectiveChoice =
                    (primaryRun && perspectiveByRun[primaryRun.runKey]) ||
                    (selectedNode.params.financialPerspective as FinancialPerspectiveChoice) ||
                    'NetOfPreCATLoss';

                  return (
                    <div
                      data-testid="loss-source-runs-panel"
                      style={{
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 6,
                        padding: 8,
                        background: 'var(--surface)',
                        border: '1px solid var(--border-strong)',
                        borderRadius: 6,
                      }}
                    >
                      <div style={{ fontSize: 11, fontWeight: 600, color: 'var(--info-soft)' }}>
                        Model Result Runs
                      </div>

                      <div style={{ fontSize: 10.5, color: 'var(--text-muted)', lineHeight: 1.45 }}>
                        <div>
                          <strong style={{ color: 'var(--text)' }}>{selectedRuns.length}</strong> of{' '}
                          <strong style={{ color: 'var(--text)' }}>{finishedRuns.length}</strong> finished run
                          {finishedRuns.length === 1 ? '' : 's'} selected
                          {runningRuns.length > 0 && (
                            <>
                              {' · '}
                              <strong style={{ color: 'var(--warning)' }}>
                                {runningRuns.length} running
                              </strong>
                            </>
                          )}
                        </div>
                        {primaryRun && (
                          <>
                            <div>
                              Portfolio:{' '}
                              <strong style={{ color: 'var(--text)' }}>
                                {primaryRun.portfolioName || primaryRun.edmDatabaseName}
                              </strong>
                            </div>
                            <div>
                              Perspective:{' '}
                              <strong style={{ color: 'var(--text)' }}>{primaryPersp}</strong>
                            </div>
                            {primaryRun.rpxFilename && (
                              <div>
                                Underlying RPX:{' '}
                                <strong style={{ color: 'var(--teal)' }}>{primaryRun.rpxFilename}</strong>
                              </div>
                            )}
                            {activeGroupings.length > 0 && (
                              <div>
                                Groupings:{' '}
                                <strong style={{ color: 'var(--text)' }}>{activeGroupings.join(', ')}</strong>
                              </div>
                            )}
                            {overlapWarnings.length > 0 && (
                              <div
                                role="alert"
                                style={{
                                  marginTop: 4,
                                  padding: '5px 7px',
                                  borderRadius: 4,
                                  background: 'rgba(217, 119, 6, 0.12)',
                                  border: '1px solid var(--warning, #d97706)',
                                  color: 'var(--text)',
                                  fontSize: 10,
                                }}
                              >
                                <strong style={{ color: 'var(--warning, #d97706)' }}>! Duplicate runs summed:</strong>{' '}
                                {overlapWarnings.join('; ')}
                              </div>
                            )}
                            {bridgedPerilNotes.length > 0 && (
                              <div
                                data-testid="loss-source-bridged-perils"
                                style={{
                                  marginTop: 4,
                                  padding: '5px 7px',
                                  borderRadius: 4,
                                  background: 'rgba(13, 148, 136, 0.10)',
                                  border: '1px solid var(--teal)',
                                  color: 'var(--text)',
                                  fontSize: 10,
                                }}
                              >
                                <strong style={{ color: 'var(--teal)' }}>Copula peril bridge:</strong>{' '}
                                {bridgedPerilNotes.join('; ')}
                              </div>
                            )}
                          </>
                        )}
                      </div>

                      <button
                        type="button"
                        className="btn secondary"
                        data-testid="loss-source-configure-runs"
                        onClick={() => setLossSourceModalOpen(true)}
                      >
                        Select Model Runs…
                      </button>

                      <LossSourceRunsModal
                        open={lossSourceModalOpen}
                        programmeLabel={`${selectedProg.cedentName} — ${selectedProg.programmeName}`}
                        runs={dealRuns}
                        initialSelectedKeys={selectedRuns.map((r) => r.runKey)}
                        initialPerspectiveByRun={perspectiveByRun}
                        initialGroupingByRun={groupingByRun}
                        onClose={() => setLossSourceModalOpen(false)}
                        onApply={({ selectedRunKeys, perspectiveByRun: nextPersp, groupingByRun: nextGroup }) => {
                          const chosen = dealRuns.filter(
                            (r) =>
                              String(r.status || '').toLowerCase() === 'completed' &&
                              Boolean(r.simSetId) &&
                              selectedRunKeys.includes(r.runKey),
                          );
                          const primary = chosen[0] ?? null;
                          const chosenPerspective =
                            (primary && nextPersp[primary.runKey]) || 'NetOfPreCATLoss';
                          const chosenFiles: LossFileRef[] = [];
                          const seenRp = new Set<string>();
                          for (const r of chosen) {
                            for (const f of filesForTickedRun(r)) {
                              const rp = f.regionPeril || `${f.region}-${f.peril}`;
                              if (!seenRp.has(rp)) {
                                seenRp.add(rp);
                                chosenFiles.push(f);
                              }
                            }
                          }
                          const hasAllPerilsChosen = chosen.some((r) => {
                            const rpArr = (r.perils ?? []).map((p) => String(p || '').trim().toUpperCase()).filter(Boolean);
                            return rpArr.length === 0 || rpArr.includes('ALL');
                          });
                          const chosenPerils = hasAllPerilsChosen
                            ? []
                            : Array.from(
                                new Set(
                                  chosen
                                    .flatMap((r) => r.perils ?? [])
                                    .map((p) => String(p || '').trim().toUpperCase())
                                    .filter((p) => p && p !== 'ALL'),
                                ),
                              );
                          updateSelectedNode((n) => {
                            const updated = withParams(n, {
                              ...n.params,
                              selectedJobIds: chosen.map((r) => r.runKey),
                              selectedSimSetIds: chosen.map((r) => r.simSetId).filter(Boolean),
                              selectedPerils: chosenPerils,
                              perspectiveByRun: nextPersp,
                              groupingByRun: nextGroup,
                              financialPerspective: chosenPerspective,
                              simSetId: primary?.simSetId ?? '',
                              lossRunId: primary?.jobId ?? '',
                              vendor: primary?.vendor ?? '',
                              edmDatabaseName: primary?.edmDatabaseName ?? '',
                              portfolioId: primary?.portfolioName ?? '',
                              rpxFilename: primary?.rpxFilename ?? '',
                              lossFiles: chosenFiles,
                            });
                            const isDefaultLabel =
                              !n.label ||
                              n.label === 'Loss Source' ||
                              n.label.startsWith('Loss Source (');
                            if (!isDefaultLabel) return updated;
                            const dbLabels = Array.from(
                              new Set(chosen.map((r) => r.edmDatabaseName).filter(Boolean)),
                            );
                            return {
                              ...updated,
                              label: dbLabels.length ? `Loss Source (${dbLabels.join(' + ')})` : 'Loss Source',
                            };
                          });
                        }}
                      />
                    </div>
                  );
                })()}
                {selectedNode.nodeType === 'INDUSTRY_INDEX_SOURCE' && (() => {
                  const indSets = (simSetsQ.data ?? []).filter((s) => s.isIndustryCatalog);
                  const curSimId = String(selectedNode.params.simSetId ?? 'ind-synth-cat-v1-100k');
                  const curSet = indSets.find((s) => s.simSetId === curSimId);
                  return (
                    <div
                      data-testid="industry-source-panel"
                      style={{
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 6,
                        padding: 8,
                        background: 'var(--surface)',
                        border: '1px solid var(--border-strong)',
                        borderRadius: 6,
                      }}
                    >
                      <div style={{ fontSize: 11, fontWeight: 600, color: 'var(--accent-soft)' }}>
                        Industry Loss Run (Auto-Wired)
                      </div>
                      <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        Industry Catalogue
                        <select
                          value={curSimId}
                          onChange={(e) => {
                            const nextId = e.target.value;
                            const chosen = indSets.find((s) => s.simSetId === nextId);
                            updateSelectedNode((n) =>
                              withParams(n, {
                                ...n.params,
                                simSetId: nextId,
                                sourceKind: 'INDUSTRY_LOSS_RUN',
                                lossFiles: chosen?.lossFiles ?? n.params.lossFiles,
                              }),
                            );
                          }}
                          style={{ width: '100%', marginTop: 3 }}
                        >
                          {indSets.length > 0 ? (
                            indSets.map((s) => (
                              <option key={s.simSetId} value={s.simSetId}>
                                {s.name}
                              </option>
                            ))
                          ) : (
                            <option value={curSimId}>{curSimId}</option>
                          )}
                        </select>
                      </label>
                      <div style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                        Available perils for downstream filters:{' '}
                        <strong style={{ color: 'var(--text)' }}>
                          {(curSet?.regionPerils ?? []).join(', ') || 'All industry region-perils'}
                        </strong>
                      </div>
                    </div>
                  );
                })()}
                {selectedNode.nodeType === 'PORTFOLIO_ROLLUP' && rollupScope && (() => {
                  const snap = snapshotInfoQ.data;
                  const plans = plansQ.data ?? [];
                  const summary = snap ? summarizeScope(snap.programmes, rollupScope) : null;
                  const knownPlan = plans.some((plan) => plan.planId === rollupScope.plannedPortfolioId);
                  return (
                    <div
                      data-testid="portfolio-snapshot-panel"
                      style={{
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 6,
                        padding: 8,
                        background: 'var(--surface)',
                        border: '1px solid var(--border-strong)',
                        borderRadius: 6,
                      }}
                    >
                      <div style={{ fontSize: 11, fontWeight: 600, color: 'var(--info-soft)' }}>
                        Portfolio snapshot
                      </div>
                      <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        Target book
                        <select
                          data-testid="portfolio-target-book"
                          value={rollupScope.bookSource === 'PLANNED' ? rollupScope.plannedPortfolioId ?? '' : ''}
                          onChange={(event) => {
                            const value = event.target.value;
                            updateSelectedNode((node) => {
                              const current = readScope(node.params, selectedProg.portfolioSnapshotDate ?? '2027-01-01');
                              const params = scopeParams(node.params, {
                                ...current,
                                bookSource: value ? 'PLANNED' : 'CURRENT',
                                plannedPortfolioId: value || null,
                              });
                              delete params.lossFiles;
                              return withParams(node, params);
                            });
                          }}
                          style={{ width: '100%', marginTop: 3 }}
                        >
                          <option value="">Current book</option>
                          {rollupScope.plannedPortfolioId && !knownPlan && (
                            <option value={rollupScope.plannedPortfolioId}>{snap?.planName || rollupScope.plannedPortfolioId}</option>
                          )}
                          {plans.map((plan) => (
                            <option key={plan.planId} value={plan.planId}>
                              {plan.name}
                            </option>
                          ))}
                        </select>
                      </label>
                      {rollupScope.bookSource === 'CURRENT' && (
                        <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                          Snapshot as-of date
                          <input
                            type="date"
                            value={rollupScope.asOfDate}
                            onChange={(event) =>
                              updateSelectedNode((node) => {
                                const params = scopeParams(node.params, { ...rollupScope, asOfDate: event.target.value });
                                delete params.lossFiles;
                                return withParams(node, params);
                              })
                            }
                            style={{ width: '100%', marginTop: 3 }}
                          />
                        </label>
                      )}
                      <div style={{ fontSize: 10.5, color: 'var(--text-muted)', lineHeight: 1.4 }}>
                        {snap?.planStatus === 'missing' && (
                          <div>Saved plan is no longer available.</div>
                        )}
                        {summary ? (
                          <>
                            <div>
                              <strong style={{ color: 'var(--text)' }}>{summary.includedProgrammes}</strong> programmes
                              {' · '}
                              <strong style={{ color: 'var(--text)' }}>{summary.includedLayers}</strong>
                              {summary.layerTotal > 0 ? `/${summary.layerTotal}` : ''} layers
                            </div>
                            <div>
                              {summary.overrides} override{summary.overrides === 1 ? '' : 's'}
                            </div>
                            <div>
                              Perils:{' '}
                              <strong style={{ color: 'var(--text)' }}>{summary.perils.join(', ') || 'None'}</strong>
                            </div>
                          </>
                        ) : (
                          <div>{snapshotInfoQ.isError ? 'Scope could not be loaded.' : 'Loading scope…'}</div>
                        )}
                      </div>
                      <button
                        type="button"
                        className="btn secondary"
                        data-testid="portfolio-scope-configure"
                        onClick={() => setScopeOpen(true)}
                      >
                        Configure Scope…
                      </button>
                      <PortfolioScopeModal
                        currencyOf={(id) => allProgrammes?.find((p) => p.programmeId === id)?.currency}
                        open={scopeOpen}
                        programmes={snap?.programmes ?? []}
                        plans={plans}
                        initial={rollupScope}
                        planStatus={snap?.planStatus}
                        planName={snap?.planName}
                        loading={snapshotInfoQ.isFetching}
                        onLookup={setScopeLookup}
                        onClose={() => {
                          setScopeOpen(false);
                          setScopeLookup(null);
                        }}
                        onApply={(next) => {
                          updateSelectedNode((node) => {
                            const params = scopeParams(node.params, next);
                            delete params.lossFiles;
                            return withParams(node, params);
                          });
                          setScopeOpen(false);
                          setScopeLookup(null);
                        }}
                      />
                    </div>
                  );
                })()}
                {selectedNode.nodeType === 'ILW_OPTION' && (
                  <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    ILW Trigger Type
                    <select
                      value={String(selectedNode.params.triggerType ?? 'BINARY')}
                      onChange={(e) => updateSelectedNodeParam('triggerType', e.target.value)}
                      style={{ width: '100%', marginTop: 3 }}
                    >
                      <option value="BINARY">Binary (Full Limit @ Trigger)</option>
                      <option value="PRO_RATA">Pro-Rata (Trigger → Exhaustion)</option>
                      <option value="AGGREGATE">Aggregate Industry Loss</option>
                      <option value="SECOND_EVENT">Second Event</option>
                    </select>
                  </label>
                )}
                {selectedNode.nodeType === 'YELT_OUTPUT' && (
                  <YeltOutputPanel
                    node={selectedNode}
                    programmeId={selectedProg.programmeId}
                    saved={evaluatesLikeSaved(draftGraph, selectedProg.graph, selectedNode.nodeId, ['view'])}
                    versionKey={`${selectedProg.graph.version}-${selectedProg.upliftSet.version}`}
                    onParams={(params) => updateSelectedNode((n) => withParams(n, params))}
                    currency={selectedProg.currency}
                  />
                )}
                {selectedNode.nodeType === 'PRICING_OUTPUT' && (
                  <PricingOutputPanel
                    node={selectedNode}
                    graph={draftGraph}
                    adjusted={adjById[selectedNode.nodeId]}
                    unadjusted={unadjById[selectedNode.nodeId]}
                    allProgrammes={allProgrammes}
                    onParams={(params) => updateSelectedNode((n) => withParams(n, params))}
                  />
                )}
                {selectedNode.nodeType === 'REGION_PERIL_FILTER' && (() => {
                  const selZones: string[] = Array.isArray(selectedNode.params.zones) ? (selectedNode.params.zones as string[]) : [];
                  const selPerils: string[] = Array.isArray(selectedNode.params.perils) ? (selectedNode.params.perils as string[]) : [];
                  const selRps: string[] = Array.isArray(selectedNode.params.regionPerils)
                    ? (selectedNode.params.regionPerils as string[])
                    : [];
                  const selGroupings: string[] = Array.isArray(selectedNode.params.customGroupings)
                    ? (selectedNode.params.customGroupings as string[])
                    : [];

                  // Collect any Custom Groupings defined on upstream LOSS_SOURCE nodes
                  const availableGroupings = (() => {
                    const found = new Set<string>(selGroupings);
                    const visited = new Set<string>();
                    const stack = [selectedNode.nodeId];
                    while (stack.length > 0) {
                      const cur = stack.pop()!;
                      if (visited.has(cur)) continue;
                      visited.add(cur);
                      const node = draftGraph.nodes.find((n) => n.nodeId === cur);
                      if (node?.nodeType === 'LOSS_SOURCE') {
                        const rawG = node.params.groupingByRun;
                        const rawSel = Array.isArray(node.params.selectedJobIds)
                          ? new Set((node.params.selectedJobIds as unknown[]).map(String))
                          : null;
                        if (rawG && typeof rawG === 'object' && !Array.isArray(rawG)) {
                          const seenUpper = new Set(Array.from(found).map((x) => x.toUpperCase()));
                          for (const [runKey, label] of Object.entries(rawG as Record<string, unknown>)) {
                            if (rawSel && rawSel.size > 0 && !rawSel.has(runKey)) continue;
                            for (const part of String(label ?? '').split(/[,;|]/)) {
                              const clean = part.trim();
                              if (clean && !seenUpper.has(clean.toUpperCase())) {
                                seenUpper.add(clean.toUpperCase());
                                found.add(clean);
                              }
                            }
                          }
                        }
                      }
                      for (const edge of draftGraph.edges) {
                        if (edge.target === cur && !visited.has(edge.source)) {
                          stack.push(edge.source);
                        }
                      }
                    }
                    return Array.from(found).sort((a, b) => a.localeCompare(b));
                  })();

                  const choices = filterChoices(
                    draftGraph,
                    selectedNode.nodeId,
                    simFiles,
                    selectedProg.simSetId,
                    regionTaxQ.data,
                  );
                  const selectedFilter = { zones: selZones, perils: selPerils, regionPerils: selRps };
                  const offered = offeredFilterChoices(choices, selectedFilter);
                  const outside = selectionOutsideSource(choices, selectedFilter);
                  const zoneOptions = offered.zones;
                  const perilOptions = offered.perils;
                  const regionOptions = offered.regionPerils;

                  const matchNone =
                    selectedNode.params.matchNone === true &&
                    selZones.length === 0 &&
                    selPerils.length === 0 &&
                    selRps.length === 0 &&
                    selGroupings.length === 0;
                  const writeFilter = (next: {
                    zones?: string[];
                    perils?: string[];
                    regionPerils?: string[];
                    customGroupings?: string[];
                    matchNone?: boolean;
                  }) => {
                    updateSelectedNode((n) =>
                      withParams(n, {
                        ...n.params,
                        ...next,
                        matchNone: next.matchNone === true,
                      }),
                    );
                  };
                  const toggle = (
                    key: 'zones' | 'perils' | 'regionPerils' | 'customGroupings',
                    current: string[],
                    item: string,
                  ) => {
                    const next = current.includes(item) ? current.filter((x) => x !== item) : [...current, item];
                    writeFilter({ [key]: next, matchNone: false });
                  };

                  const chipStyle = (active: boolean): React.CSSProperties => ({
                    fontSize: 10,
                    padding: '3px 7px',
                    borderRadius: 4,
                    cursor: 'pointer',
                    border: active ? '1px solid var(--accent)' : '1px solid var(--border-strong)',
                    background: active ? 'var(--accent-bg)' : 'var(--surface)',
                    color: active ? 'var(--accent-soft)' : 'var(--text-muted)',
                    fontWeight: active ? 600 : 400,
                  });

                  return (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginTop: 4 }}>
                      <div>
                        <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 10, color: 'var(--text-muted)', marginBottom: 4 }}>
                          <span>ZONES (OR)</span>
                          {selZones.length > 0 && (
                            <button
                              style={{ background: 'none', border: 'none', color: 'var(--accent)', fontSize: 10, cursor: 'pointer', padding: 0 }}
                              onClick={() => writeFilter({ zones: [], matchNone: false })}
                            >
                              Clear
                            </button>
                          )}
                        </div>
                        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                          {zoneOptions.map((z) => (
                            <button key={z} type="button" data-testid={`filter-zone-${z}`} style={chipStyle(selZones.includes(z))} onClick={() => toggle('zones', selZones, z)}>
                              {z}
                            </button>
                          ))}
                        </div>
                      </div>

                      <div>
                        <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 10, color: 'var(--text-muted)', marginBottom: 4 }}>
                          <span>PERILS (AND/OR)</span>
                          {selPerils.length > 0 && (
                            <button
                              style={{ background: 'none', border: 'none', color: 'var(--accent)', fontSize: 10, cursor: 'pointer', padding: 0 }}
                              onClick={() => writeFilter({ perils: [], matchNone: false })}
                            >
                              Clear
                            </button>
                          )}
                        </div>
                        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                          {perilOptions.map((p) => (
                            <button key={p.code} type="button" data-testid={`filter-peril-${p.code}`} style={chipStyle(selPerils.includes(p.code))} onClick={() => toggle('perils', selPerils, p.code)}>
                              {p.label}
                            </button>
                          ))}
                        </div>
                      </div>

                      {availableGroupings.length > 0 && (
                        <div data-testid="filter-custom-groupings">
                          <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 10, color: 'var(--text-muted)', marginBottom: 4 }}>
                            <span>CUSTOM GROUPINGS</span>
                            {selGroupings.length > 0 && (
                              <button
                                style={{ background: 'none', border: 'none', color: 'var(--accent)', fontSize: 10, cursor: 'pointer', padding: 0 }}
                                onClick={() => writeFilter({ customGroupings: [], matchNone: false })}
                              >
                                Clear
                              </button>
                            )}
                          </div>
                          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                            {availableGroupings.map((g) => (
                              <button
                                key={g}
                                type="button"
                                data-testid={`filter-grouping-${g}`}
                                style={chipStyle(selGroupings.includes(g))}
                                onClick={() => toggle('customGroupings', selGroupings, g)}
                              >
                                {g}
                              </button>
                            ))}
                          </div>
                        </div>
                      )}

                      <div>
                        <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 10, color: 'var(--text-muted)', marginBottom: 4 }}>
                          <span>SPECIFIC ZONE-PERILS</span>
                          {selRps.length > 0 && (
                            <button
                              style={{ background: 'none', border: 'none', color: 'var(--accent)', fontSize: 10, cursor: 'pointer', padding: 0 }}
                              onClick={() => writeFilter({ regionPerils: [], matchNone: false })}
                            >
                              Clear
                            </button>
                          )}
                        </div>
                        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                          {regionOptions.map((rp) => (
                            <button key={rp} type="button" data-testid={`filter-pair-${rp}`} style={chipStyle(selRps.includes(rp))} onClick={() => toggle('regionPerils', selRps, rp)}>
                              {rp}
                            </button>
                          ))}
                        </div>
                      </div>

                      {outside.length > 0 && (
                        <div style={{ fontSize: 10, color: 'var(--negative)' }}>
                          Not on this loss source: {outside.join(', ')}. A filter cannot select that pair.
                          <button
                            type="button"
                            style={{ marginLeft: 6, background: 'none', border: 'none', color: 'var(--accent)', fontSize: 10, cursor: 'pointer', padding: 0 }}
                            onClick={() => {
                              const kept = filterSelectionAfterRemove(choices, selectedFilter);
                              writeFilter({
                                zones: kept.zones,
                                perils: kept.perils,
                                regionPerils: kept.regionPerils,
                                matchNone: kept.matchNone === true,
                              });
                            }}
                          >
                            Remove
                          </button>
                        </div>
                      )}

                      {choices.zones.length === 0 && choices.perils.length === 0 && choices.regionPerils.length === 0 && (
                        <div style={{ fontSize: 10, color: 'var(--text-muted)' }}>
                          Connect a loss source that has loss files. This filter only offers the regions and perils on those files.
                        </div>
                      )}
                      <div style={{ fontSize: 10, color: 'var(--text-muted)', background: 'transparent', border: '1px solid var(--border)', borderRadius: 4, padding: '5px 7px' }}>
                        {matchNone
                          ? 'Filter: matches nothing'
                          : selZones.length === 0 && selPerils.length === 0 && selRps.length === 0 && selGroupings.length === 0
                          ? 'Filter: All zones & perils (unfiltered)'
                          : `Active: ${[
                              selZones.length ? `Zones[${selZones.join(', ')}]` : '',
                              selPerils.length ? `Perils[${selPerils.join(', ')}]` : '',
                              selRps.length ? `Exact[${selRps.join(', ')}]` : '',
                              selGroupings.length ? `Groups[${selGroupings.join(', ')}]` : '',
                            ]
                              .filter(Boolean)
                              .join(' · ')}`}
                      </div>
                      <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        Model vendor
                        <select
                          aria-label="Peril model vendor"
                          data-testid="peril-model-vendor"
                          value={typeof selectedNode.params.modelVendor === 'string' ? selectedNode.params.modelVendor : ''}
                          onChange={(e) =>
                            updateSelectedNode((n) =>
                              withParams(n, { ...n.params, modelVendor: e.target.value || undefined }),
                            )
                          }
                        >
                          <option value="">Programme view</option>
                          <option value="RMS">RMS</option>
                          <option value="AIR">AIR</option>
                        </select>
                      </label>
                    </div>
                  );
                })()}

                {LAYER_NODE_TYPES.includes(selectedNode.nodeType) && (() => {
                  const premium = layerPremiumViaPricing(draftGraph, selectedNode.nodeId);
                  const outputs = attachedPricingOutputs(draftGraph, selectedNode.nodeId);
                  return (
                    <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                      Commercial terms (via Pricing Output{outputs.length > 1 ? 's' : ''})
                      <div style={{ marginTop: 3, color: 'var(--text)' }}>
                        {outputs.length > 1
                          ? `${outputs.length} Pricing Outputs attached (${outputs.map((o) => o.label).join(', ')})`
                          : premium?.amount == null
                            ? 'No pricing output attached — attach a Pricing Output node for premium, lines & brokerage'
                            : fmtMoneyM(premium.amount, 2)}
                      </div>
                      <div style={{ marginTop: 8, display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                        <span>Status:</span>
                        <span className="badge" style={{ fontSize: 10.5 }}>
                          {String(selectedNode.params.status || 'QUOTED')}
                        </span>
                        <span style={{ fontSize: 10, color: 'var(--text-faint)' }}>(managed in Programs)</span>
                      </div>
                    </div>
                  );
                })()}

                {Object.entries(selectedNode.params)
                  .filter(
                    ([k, v]) =>
                      !LABEL_META_KEYS.includes(k) &&
                      !LAYER_META_KEYS.includes(k) &&
                      !OUTPUT_LINK_KEYS.includes(k) &&
                      !['sourceKind', 'asOfDate', 'triggerType', SUGGESTED_FROM_PARAM].includes(k) &&
                      !hiddenScopeParam(k) &&
                      !(selectedNode.nodeType === 'INDUSTRY_INDEX_SOURCE' && k === 'simSetId') &&
                      !(selectedNode.nodeType === 'PORTFOLIO_ROLLUP' && k === 'simSetId') &&
                      !(selectedNode.nodeType === 'LOSS_SOURCE' && ['simSetId', 'lossRunId', 'edmDatabaseName', 'portfolioId', 'vendor', 'modelVersion', 'rpxFilename', 'financialPerspective'].includes(k)) &&
                      !(LAYER_NODE_TYPES.includes(selectedNode.nodeType) && (CMS_LAYER_PRICE_KEYS.has(k) || k === 'status')) &&
                      (typeof v === 'number' || typeof v === 'string'),
                  )
                  .map(([k, v]) => {
                    const meta = NODE_PARAM_META[k];
                    const isRatioPct = Boolean(meta?.isRatioPct);
                    const isNumeric =
                      Boolean(meta) ||
                      typeof v === 'number' ||
                      v === '' ||
                      v === '-' ||
                      (typeof v === 'string' && v.trim() !== '' && !Number.isNaN(Number(v)) && /^-?\d*\.?\d*$/.test(v.trim()));

                    // Display ratio-based percentages (placedShare, ripRate, cessionShare) in 0..100%
                    const displayValue =
                      isRatioPct && typeof v === 'number'
                        ? String(Number((v * 100).toFixed(4)))
                        : String(v);

                    const numericVal =
                      typeof v === 'number'
                        ? v
                        : typeof v === 'string' && v.trim() !== '' && !Number.isNaN(Number(v))
                          ? Number(v)
                          : null;

                    const formattedHint =
                      numericVal == null
                        ? null
                        : meta?.unit === '$M'
                          ? fmtMoneyM(numericVal, 2)
                          : meta?.unit === '$B'
                            ? industryMoneyB(numericVal, 2)
                            : meta?.unit === '%'
                              ? fmtRatioPct(numericVal, 1)
                              : meta?.unit === '×'
                                ? `${fmtNum(numericVal, 2)}×`
                                : fmtNum(numericVal, numericVal % 1 === 0 ? 0 : 2);

                    return (
                      <label key={k} style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 6 }}>
                          <span>
                            {meta?.label ?? k}
                            {meta?.unit ? ` (${meta.unit === '$M' ? unitM : meta.unit})` : ''}
                          </span>
                          {formattedHint && (
                            <span style={{ fontSize: 10, color: 'var(--accent)', fontVariantNumeric: 'tabular-nums' }}>
                              {formattedHint}
                            </span>
                          )}
                        </div>
                        <input
                          type={isNumeric ? 'number' : 'text'}
                          step="any"
                          placeholder={meta?.placeholder ?? (isNumeric ? 'Enter value' : '')}
                          value={displayValue}
                          onChange={(e) => {
                            if (!isNumeric) {
                              updateSelectedNodeParam(k, e.target.value);
                              return;
                            }
                            const raw = e.target.value;
                            if (raw === '' || raw === '-') {
                              updateSelectedNodeParam(k, raw);
                              return;
                            }
                            const num = Number(raw);
                            updateSelectedNodeParam(k, isRatioPct ? num / 100 : num);
                          }}
                          style={{ width: '100%', marginTop: 3 }}
                        />
                      </label>
                    );
                  })}
                <button
                  className="btn btn-danger"
                  style={{ marginTop: 6 }}
                  disabled={boundLocked}
                  title={boundLocked ? 'Unlock this bound programme to delete nodes' : undefined}
                  onClick={() => {
                    if (!boundLocked) deleteSelectedNode();
                  }}
                >
                  Delete Node
                </button>
                {LAYER_NODE_TYPES.includes(selectedNode.nodeType) && (
                  <div style={{ fontSize: 10.5, color: 'var(--text-muted)' }}>
                    Deleting a layer node immediately removes it from Programs (Layer Terms &amp; Lines) and Suggested Layers.
                  </div>
                )}
              </div>
            ) : selectedEdge ? (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                  Edge: {selectedEdge.source} → {selectedEdge.target}
                </div>
                <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                  Flow Polarity
                  <select
                    value={selectedEdge.sign}
                    onChange={(e) => {
                      const sign = Number(e.target.value);
                      setDraftGraph((g) => ({
                        ...g,
                        edges: g.edges.map((ed) => (ed.edgeId === selectedEdge.edgeId ? { ...ed, sign } : ed)),
                      }));
                      setDirty(true);
                    }}
                    style={{ width: '100%', marginTop: 3 }}
                  >
                    <option value={1}>+1 Solid (Additive)</option>
                    <option value={-1}>−1 Dashed (Subtractive / Inuring)</option>
                  </select>
                </label>
                <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                  Edge Weight / Load
                  <input
                    type="number"
                    step="0.05"
                    value={selectedEdge.weight}
                    onChange={(e) => {
                      const weight = Number(e.target.value);
                      setDraftGraph((g) => ({
                        ...g,
                        edges: g.edges.map((ed) => (ed.edgeId === selectedEdge.edgeId ? { ...ed, weight } : ed)),
                      }));
                      setDirty(true);
                    }}
                    style={{ width: '100%', marginTop: 3 }}
                  />
                </label>
                <button
                  className="btn btn-danger"
                  onClick={() => {
                    setDraftGraph((g) => removeEdge(g, selectedEdge.edgeId));
                    setSelectedEdgeId(null);
                    setConnectNotice(null);
                    setDirty(true);
                  }}
                >
                  Delete Edge
                </button>
              </div>
            ) : null}
          </div>
          )}

          {/* Center React Flow Canvas */}
          <div
            className="studio-canvas"
            onDragOverCapture={(event) => {
              const types = Array.from(event.dataTransfer.types);
              if (types.includes(CMS_LAYER_DRAG_TYPE) || types.includes('text/plain')) {
                event.preventDefault();
                event.dataTransfer.dropEffect = 'copy';
              }
            }}
            onDropCapture={(event) => {
              const id =
                event.dataTransfer.getData(CMS_LAYER_DRAG_TYPE) || event.dataTransfer.getData('text/plain');
              const tpl = (templatesQ.data ?? []).find((item) => item.templateId === id);
              if (!tpl) return;
              event.preventDefault();
              placeTemplate(tpl);
            }}
          >
            <ReactFlow
              key={selectedProg.programmeId}
              nodes={rfNodes}
              edges={rfEdges}
              onConnect={onConnect}
              onPaneClick={() => {
                setSelectedNodeId(null);
                setSelectedEdgeId(null);
              }}
              onNodeClick={(_, node) => {
                setSelectedNodeId(node.id);
                setSelectedEdgeId(null);
              }}
              onEdgeClick={(_, edge) => {
                setSelectedEdgeId(edge.id);
                setSelectedNodeId(null);
              }}
              onNodeDragStop={(_, node) => {
                setDraftGraph((g) => ({
                  ...g,
                  nodes: g.nodes.map((n) => (n.nodeId === node.id ? { ...n, position: node.position } : n)),
                }));
                setDirty(true);
              }}
              fitView
              fitViewOptions={{ padding: 0.12 }}
              proOptions={{ hideAttribution: true }}
            >
              <Background color="#2a4156" gap={22} />
              <Controls />
            </ReactFlow>
          </div>

          {/* Right Rail: CMS Suggestions & Blank-Canvas Node Palette */}
          <div className="panel studio-palette">
            <div style={{ fontWeight: 600, fontSize: 12, marginBottom: 8, color: 'var(--text-muted)' }}>
              Suggested from CMS
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginBottom: 12 }}>
              {(templatesQ.data ?? [])
                .filter((tpl) => tpl.source === 'CMS')
                .map((tpl) => {
                  const onCanvas =
                    tpl.placement === 'NEW_COPY'
                      ? draftGraph.nodes.some((n) => n.params[SUGGESTED_FROM_PARAM] === tpl.templateId)
                      : tpl.pricingOutput
                        ? Boolean(tpl.layerNodeId && draftGraph.nodes.some((n) => n.nodeId === tpl.layerNodeId))
                        : false;
                  return (
                    <CmsSuggestionCard
                      key={tpl.templateId}
                      template={tpl}
                      onCanvas={onCanvas}
                      onPlace={placeTemplate}
                    />
                  );
                })}
            </div>

            <div style={{ fontWeight: 600, fontSize: 12, marginBottom: 8, color: 'var(--text-muted)' }}>
              Blank Canvas Nodes
            </div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              {(templatesQ.data ?? [])
                .filter((tpl) => tpl.source === 'BLANK')
                .map((tpl) => (
                  <button key={tpl.templateId} className="palette-item" data-node-type={tpl.nodeType} onClick={() => placeTemplate(tpl)}>
                    <span className="palette-cat">{tpl.category}</span>
                    <span className="palette-label">{tpl.label}</span>
                  </button>
                ))}
            </div>
          </div>
        </div>
      </div>

      <UpliftTable
        currency={lossTableCurrency}
        rows={
          splitUpliftByModel && activeModelVendors.length > 1
            ? (upliftRowsByVendor[activeUpliftVendor || activeModelVendors[0]] ?? upliftRows)
            : upliftRows
        }
        onChange={(update) => {
          if (splitUpliftByModel && activeModelVendors.length > 1) {
            const v = activeUpliftVendor || activeModelVendors[0];
            setUpliftRowsByVendor((prev) => ({
              ...prev,
              [v]: update(prev[v] ?? upliftRows).map((r) => ({ ...r, modelVendor: v })),
            }));
          } else {
            setUpliftRows(update);
          }
          setUpliftDirty(true);
        }}
        onSave={() => upliftMut.mutate()}
        saving={upliftMut.isPending}
        dirty={upliftDirty}
        error={upliftMut.error instanceof Error ? upliftMut.error.message : null}
        modelVendors={activeModelVendors}
        splitByModel={splitUpliftByModel}
        onSplitByModelChange={(nextSplit) => {
          if (nextSplit) {
            const seeded: Record<string, UpliftDraftRow[]> = {};
            for (const v of activeModelVendors) {
              seeded[v] = (upliftRowsByVendor[v]?.length ? upliftRowsByVendor[v] : upliftRows).map((r) => ({
                ...r,
                modelVendor: v,
              }));
            }
            setUpliftRowsByVendor(seeded);
            setActiveUpliftVendor((prev) =>
              prev && activeModelVendors.includes(prev) ? prev : (activeModelVendors[0] ?? ''),
            );
          } else {
            const currentVendor = activeUpliftVendor || activeModelVendors[0];
            const base = upliftRowsByVendor[currentVendor] ?? upliftRows;
            setUpliftRows(base.map((r) => ({ ...r, modelVendor: null })));
          }
          setSplitUpliftByModel(nextSplit);
          setUpliftDirty(true);
        }}
        activeVendor={activeUpliftVendor || activeModelVendors[0]}
        onActiveVendorChange={(v) => setActiveUpliftVendor(v)}
        locked={boundLocked}
      />

      <div className={`card review-stats${statsOpen ? ' is-open' : ''}`} data-testid="review-statistics">
        <div className="uplift-summary">
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <button
              type="button"
              className="uplift-toggle"
              aria-expanded={statsOpen}
              onClick={() => setStatsOpen((open) => !open)}
            >
              Review Statistics · Unadjusted vs Adjusted ({selectedProg.currency} M)
            </button>
            <span
              className="badge"
              style={{ fontSize: 10.5, fontWeight: 500 }}
              title="Layer rows display at their configured Placed Share (e.g. 50% share). Experience Mix below displays on a 100% Market Basis."
            >
              Placed Share Basis
            </span>
            {statsLoading && (
              <span className="studio-calc-pill" role="status" aria-live="polite" data-testid="review-stats-calculating">
                <span className="studio-calc-spinner" aria-hidden="true" />
                Calculating statistics…
              </span>
            )}
          </span>
          {statsOpen ? (
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
            <label style={{ color: 'var(--text-muted)', fontSize: 11 }}>
              Show
              <select
                aria-label="Node types in the review table"
                data-testid="node-row-scope"
                value={nodeScope}
                onChange={(e) => setNodeScope(e.target.value as StudioNodeScope)}
                style={{ marginLeft: 6 }}
              >
                <option value="layers">Layers</option>
                <option value="sources-filters-outputs">Sources, filters, and outputs</option>
                <option value="all">All nodes</option>
              </select>
            </label>
            <span style={{ color: 'var(--text-muted)', fontSize: 11 }}>
              {statsLoading
                ? 'Evaluating DAG…'
                : `Rust Kernel: ${dagEvalQ.data?.computeMs ?? '—'} ms · Cache: ${dagEvalQ.data?.cacheHits ?? 0} hits / ${dagEvalQ.data?.cacheMisses ?? 0} misses`}
            </span>
          </span>
          ) : null}
        </div>
        {statsOpen ? (
        <div className="table-wrap" style={{ opacity: statsLoading ? 0.55 : 1, transition: 'opacity 0.15s ease' }}><table className="dense-table">
          <thead>
            <tr>
              <SortableTh column="node" sort={statSort} onSort={onStatSort} rowSpan={2} style={{ verticalAlign: 'bottom', minWidth: 240 }}>Node</SortableTh>
              <SortableTh column="type" sort={statSort} onSort={onStatSort} rowSpan={2} style={{ verticalAlign: 'bottom' }}>Type</SortableTh>
              {reviewModelCols.map((mc) => (
                <th
                  key={mc.id}
                  colSpan={2}
                  style={{
                    textAlign: 'center',
                    borderBottom: '1px solid var(--border-strong)',
                    borderLeft: '1px solid var(--border)',
                    opacity: mc.active ? 1 : 0.5,
                    color: mc.active ? 'var(--text)' : 'var(--text-muted)',
                  }}
                >
                  {mc.label}
                </th>
              ))}
            </tr>
            <tr>
              {reviewModelCols.map((mc, idx) => (
                idx === 0 ? (
                  <Fragment key={mc.id}>
                    <SortableTh column="elU" sort={statSort} onSort={onStatSort} className="num" title={`${mc.label} Unadjusted expected loss`} style={{ borderLeft: '1px solid var(--border)' }}>EL U</SortableTh>
                    <SortableTh column="elA" sort={statSort} onSort={onStatSort} className="num" title={`${mc.label} Adjusted expected loss`}>EL A</SortableTh>
                  </Fragment>
                ) : (
                  <Fragment key={mc.id}>
                    <th className="num" style={{ borderLeft: '1px solid var(--border)', opacity: mc.active ? 1 : 0.5 }} title={`${mc.label} Unadjusted expected loss`}>EL U</th>
                    <th className="num" style={{ opacity: mc.active ? 1 : 0.5 }} title={`${mc.label} Adjusted expected loss`}>EL A</th>
                  </Fragment>
                )
              ))}
            </tr>
          </thead>
          <tbody>
            <ReviewStatRows
              rows={sortedStatRows}
              selectedNodeId={selectedNodeId}
              onSelect={setSelectedNodeId}
              modelColumns={reviewModelCols}
              emptyMessage={
                nodeScope === 'layers'
                  ? 'No layers on this graph. Sources, filters, and outputs are in the list above.'
                  : 'Nothing in this list.'
              }
            />
          </tbody>
        </table></div>
        ) : null}
      </div>
      <StudioPerilBlendPanel
        programme={selectedProg}
        lossCurrency={lossTableCurrency}
        draftGraph={draftGraph}
        adjById={adjById}
        defaultOpen={false}
        dagSettled={
          !dagEvalQ.isFetching &&
          !primaryPureEvalQ.isFetching &&
          !extraModelEvalQs.some((q) => q.isFetching) &&
          !extraModelPerilElQs.some((q) => q.isFetching)
        }
        modelViews={blendModelViews}
        simSetId={primarySimSetId}
        vendor={primaryVendor}
        runSig={primaryRunSig}
        draftEvalGraph={draftEvalGraph}
        draftSourceSig={draftLossSourceChanged ? draftSourceSig : ''}
        graphDirty={dirty}
        locked={boundLocked}
      />
      <DealAnalytics
        programmeId={selectedProg.programmeId}
        selectedNodeId={selectedNodeId}
        defaultOpen={false}
        dagSettled={dagCoreSettled}
        queued={pendingHeavyRefresh}
      />
      <ModelYoyComparison programmeId={selectedProg.programmeId} />
    </div>
  );
}
