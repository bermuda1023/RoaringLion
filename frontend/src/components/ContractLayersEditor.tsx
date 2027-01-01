import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Fragment, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { apiUrl, fetchJson } from '../api/client';
import { SortableTh } from './SortableTh';
import { fmtNum, fmtPct, fmtRatioPct, moneyIn } from '../utils/format';
import {
  layerShare,
  layerStatusCountsInDealTotal,
  placedShare,
  usesSignedLineOnly,
  writtenShare,
  type ShareDeal,
  type ShareNode,
} from '../utils/ourShare';
import {
  LAYER_COLUMN_BY_ID,
  SHARE_COLUMN_IDS,
  SHARE_STACK_WIDTH,
  clampColumnWidth,
  fetchLayerColumnPrefs,
  isDefaultLayerColumnPrefs,
  loadLayerColumnPrefs,
  moveColumn,
  moveShareBlock,
  placeShareBlock,
  reorderColumns,
  resetLayerColumnPrefs,
  saveLayerColumnPrefs,
  shareLayoutForWidth,
  shownLayerColumns,
  type LayerColumnId,
  type LayerColumnPrefs,
  type ShownLayerColumn,
} from '../utils/layerColumns';
import {
  computeLayerLossRatio,
  computeTotalLossRatio,
  computeWeightedRarc,
  type LayerLossRatioInput,
} from '../utils/layerRollup';
import { composeLabel, distinctTermsLine, nodeTerms } from '../utils/nodeLabels';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import {
  TechnicalPriceNotice,
  technicalAdequacyColor,
  type TechnicalAssumptionUse,
  type TechnicalComponents,
} from './TechnicalPriceNotice';

export interface ContractLayer {
  nodeId: string;
  layerId?: string;
  programmeId?: string;
  layerCode: string;
  label: string;
  nodeType: string;
  limit: number | null;
  attachment: number | null;
  depositPremium: number;
  rol: number | null;
  reinstatements: number | null;
  ripRate: number | null;
  writtenLine: number;
  estimatedSignedLine?: number | null;
  signedLine: number | null;
  ourLimit: number | null;
  ourPremium: number;
  /** The line this row is at: signed, else estimated, else written. */
  ourShare?: number | null;
  brokeragePct: number;
  ourNetPremium: number;
  rarcPct: number | null;
  expectedLoss?: number | null;
  expectedRip?: number | null;
  expectedProfit?: number | null;
  lossRatio?: number | null;
  technicalPrice?: number | null;
  rateAdequacyPct?: number | null;
  technicalAssumptions?: TechnicalAssumptionUse | null;
  technicalComponents?: TechnicalComponents | null;
  technicalAssumptionsUnset?: boolean;
  technicalPriceNote?: string | null;
  marginPct?: number | null;
  editable: string[];
  name: string;
  terms: string | null;
  autoLabel: boolean;
  status?: string;
  bindBlockReason?: string | null;
  noLossData?: boolean;
  hasLinkedPricingOutput?: boolean;
  linkedPricingNodeId?: string | null;
  linkedPricingLabel?: string | null;
  linkedFeederNodeId?: string | null;
  linkedFeederLabel?: string | null;
}

type Field =
  | 'layerCode'
  | 'label'
  | 'limit'
  | 'attachment'
  | 'depositPremium'
  | 'rol'
  | 'rarcPct'
  | 'reinstatements'
  | 'ripRate'
  | 'brokeragePct'
  | 'writtenLine'
  | 'estimatedSignedLine'
  | 'signedLine';
type Draft = Record<string, Partial<Record<Field, string>>>;

const TYPE_LABEL: Record<string, string> = {
  OCC_XL: 'Occurrence XL',
  AGG_XL: 'Aggregate XL',
  QUOTA_SHARE: 'Quota Share',
  AGG_QUOTA_SHARE: 'Agg Quota Share',
  SURPLUS_SHARE: 'Surplus Share',
  CASCADING_TOWER: 'Cascading Tower',
  ILW_OPTION: 'ILW',
};

const TYPE_SHORT: Record<string, string> = {
  OCC_XL: 'Occ',
  AGG_XL: 'Agg',
  QUOTA_SHARE: 'QS',
  AGG_QUOTA_SHARE: 'AQS',
  SURPLUS_SHARE: 'SS',
  CASCADING_TOWER: 'Casc',
  ILW_OPTION: 'ILW',
};

// Fields stored as 0..1 ratios on the backend and edited as 0..100% in the UI.
// Note: rarcPct is stored directly in percentage points (e.g. 6.1 = +6.1%).
const PCT_FIELDS: Field[] = ['rol', 'ripRate', 'brokeragePct', 'writtenLine', 'estimatedSignedLine', 'signedLine'];

function initialText(layer: ContractLayer, field: Field): string {
  const v = layer[field as keyof ContractLayer] as number | string | null | undefined;
  if (field === 'layerCode') return layer.layerCode ?? '';
  if (field === 'label') return layer.autoLabel ? layer.name : layer.label;
  if (v == null) return '';
  if (PCT_FIELDS.includes(field)) return String(Number(((v as number) * 100).toFixed(4)));
  return String(Number((v as number).toFixed(6)));
}

interface NewLayerDraft {
  layerCode: string;
  name: string;
  layerType: 'OCC_XL' | 'AGG_XL' | 'ILW_OPTION';
  limit: string;
  attachment: string;
  depositPremium: string;
  reinstatements: string;
  brokeragePct: string;
  writtenLine: string;
  estimatedSignedLine: string;
  signedLine: string;
  rarcPct: string;
}

function blankLayer(): NewLayerDraft {
  return {
    layerCode: '',
    name: '',
    layerType: 'OCC_XL',
    limit: '',
    attachment: '',
    depositPremium: '',
    reinstatements: '',
    brokeragePct: '',
    writtenLine: '',
    estimatedSignedLine: '',
    signedLine: '',
    rarcPct: '',
  };
}

const SHARE_STACK_HEADER = {
  label: 'Our share',
  title: 'Our limit, our gross premium, and our net premium after brokerage',
  numeric: false,
};

function ShareStack({
  limit,
  gross,
  net,
  currency,
}: {
  limit: number | null;
  gross: number | null;
  net: number | null;
  currency: string;
}) {
  const { fmtMoneyM } = moneyIn(currency);
  const rows = [
    ['limit', 'Lim', 'Our limit', limit],
    ['gross', 'Gross', 'Our gross premium', gross],
    ['net', 'Net', 'Our net premium', net],
  ] as const;
  return (
    <div className="share-stack">
      {rows.map(([key, label, title, value]) => (
        <div key={key} className="share-stack-row">
          <span className="share-k">{label}</span>
          <span className="share-v" title={title}>{value == null ? '—' : fmtMoneyM(value, 1)}</span>
        </div>
      ))}
    </div>
  );
}

function LineMetrics({
  labelled,
  items,
}: {
  labelled: boolean;
  items: Array<{ key: string; label: string; control: ReactNode; title?: string }>;
}) {
  return (
    <div className={`line-metrics${labelled ? '' : ' is-total'}`}>
      {items.map((item) => (
        <div key={item.key} className="line-metric" title={item.title}>
          <span className="line-metric-k">{item.label}</span>
          <div className="line-metric-v">{item.control}</div>
        </div>
      ))}
    </div>
  );
}

function parseNum(text: string | undefined): number | null {
  if (text == null || text.trim() === '') return null;
  const n = Number(text);
  return Number.isFinite(n) ? n : null;
}

export function ContractLayersEditor({
  programmeId,
  currency,
  dealStatus,
  dealSignedLine,
  dealEstimatedLine,
  onSaved,
  onOpenStudio,
}: {
  programmeId: string;
  currency: string;
  dealStatus?: string | null;
  /** The deal's signed and estimated lines: a layer with none of its own follows them. */
  dealSignedLine?: number | null;
  dealEstimatedLine?: number | null;
  onSaved: () => void;
  onOpenStudio?: () => void;
}) {
  const { fmtMoneyM, unitM, mark } = moneyIn(currency);
  const qc = useQueryClient();
  const [draft, setDraft] = useState<Draft>({});
  const [savedMsg, setSavedMsg] = useState<string | null>(null);
  const [newLayer, setNewLayer] = useState<NewLayerDraft | null>(null);
  const [openRows, setOpenRows] = useState<Record<string, boolean>>({});
  const [layerSort, setLayerSort] = useState<TableSort | null>(null);
  const onLayerSort = (column: string) => setLayerSort((current) => toggleSort(current, column));
  const [colPrefs, setColPrefs] = useState<LayerColumnPrefs>(() => loadLayerColumnPrefs());
  useEffect(() => {
    let active = true;
    void fetchLayerColumnPrefs().then((saved) => {
      if (active) setColPrefs(saved);
    });
    return () => {
      active = false;
    };
  }, []);
  const [dragColId, setDragColId] = useState<string | null>(null);
  const [dragOverColId, setDragOverColId] = useState<string | null>(null);
  const resizeStateRef = useRef<{ id: LayerColumnId; startX: number; startW: number; shareStack: boolean } | null>(null);
  const tableWrapRef = useRef<HTMLDivElement | null>(null);
  const [tableWidth, setTableWidth] = useState(0);

  const updateColPrefs = (updater: (prev: LayerColumnPrefs) => LayerColumnPrefs) => {
    setColPrefs((prev) => {
      const next = updater(prev);
      saveLayerColumnPrefs(next);
      return next;
    });
  };

  useEffect(() => {
    const onMouseMove = (e: MouseEvent) => {
      const st = resizeStateRef.current;
      if (!st) return;
      const delta = e.clientX - st.startX;
      const nextWidth = st.shareStack
        ? Math.round(Math.min(220, Math.max(96, st.startW + delta)))
        : clampColumnWidth(st.id, st.startW + delta);
      updateColPrefs((prev) => {
        const widths = { ...prev.widths, [st.id]: nextWidth };
        if (st.shareStack) {
          delete widths.ourGross;
          delete widths.ourNet;
        }
        return { ...prev, widths };
      });
    };
    const onMouseUp = () => {
      resizeStateRef.current = null;
    };
    window.addEventListener('mousemove', onMouseMove);
    window.addEventListener('mouseup', onMouseUp);
    return () => {
      window.removeEventListener('mousemove', onMouseMove);
      window.removeEventListener('mouseup', onMouseUp);
    };
  }, []);

  const hasCustomColumns = !isDefaultLayerColumnPrefs(colPrefs);
  const hasCustomWidths = Object.keys(colPrefs.widths).length > 0;
  const shareLayout = shareLayoutForWidth(tableWidth);
  const shownCols = shownLayerColumns(colPrefs.order, shareLayout);
  const colWidth = (id: LayerColumnId) => colPrefs.widths[id] ?? LAYER_COLUMN_BY_ID[id].defaultWidth;
  const shownWidth = (col: ShownLayerColumn) =>
    col.kind === 'shareStack' ? (colPrefs.widths.ourLimit ?? SHARE_STACK_WIDTH) : colWidth(col.id);
  const totalCustomWidth = 28 + 32 + shownCols.reduce((sum, col) => sum + shownWidth(col), 0);

  const layersQ = useQuery({
    queryKey: ['contractLayers', programmeId],
    queryFn: () => fetchJson<ContractLayer[]>(`/api/contracts/${programmeId}/layers`),
  });
  const programmeQ = useQuery({
    queryKey: ['programmes', programmeId, 'version'],
    queryFn: () => fetchJson<ShareDeal & { version?: number; brokeragePct?: number; contractBrokeragePct?: number | null }>(`/api/programmes/${programmeId}`),
  });
  const programmeVersion = programmeQ.data?.version;

  const blendsQ = useQuery({
    queryKey: ['layerElBlends', programmeId],
    queryFn: async () => {
      try {
        const res = await fetchJson<
          Array<{
            layerId: string;
            catModelWeight: number;
            histBurnWeight: number;
            paretoWeight: number;
            histBurnElM?: number | null;
            paretoElM?: number | null;
          }>
        >(`/api/programmes/${encodeURIComponent(programmeId)}/el-blends`);
        return Array.isArray(res) ? res : [];
      } catch {
        return [];
      }
    },
    staleTime: 30_000,
  });
  const blendByLayer = new Map((blendsQ.data ?? []).map((b) => [b.layerId, b]));

  useEffect(() => {
    setDraft({});
    setSavedMsg(null);
    setNewLayer(null);
  }, [programmeId]);

  const repricedByRol = (layer: ContractLayer) => draft[layer.nodeId]?.rol !== undefined;
  const text = (layer: ContractLayer, field: Field) => {
    if (field === 'depositPremium' && repricedByRol(layer)) return String(Number(live(layer).premium.toFixed(4)));
    return draft[layer.nodeId]?.[field] ?? initialText(layer, field);
  };
  const setField = (nodeId: string, field: Field, value: string) => {
    setSavedMsg(null);
    setDraft((d) => {
      const next = { ...d[nodeId], [field]: value };
      if (field === 'rol') delete next.depositPremium;
      if (field === 'depositPremium') delete next.rol;
      return { ...d, [nodeId]: next };
    });
  };

  const layers = layersQ.data ?? [];
  const typed = (layer: ContractLayer, f: Field, fallback: number | null) => {
    const t = draft[layer.nodeId]?.[f];
    return t === undefined ? fallback : parseNum(t);
  };
  const typedLimit = (layer: ContractLayer) =>
    layer.editable.includes('limit') ? typed(layer, 'limit', layer.limit) : layer.limit;
  const typedLine = (layer: ContractLayer, f: 'writtenLine' | 'estimatedSignedLine' | 'signedLine') => {
    const saved = layer[f];
    const v = typed(layer, f, saved == null ? null : saved * 100);
    return v == null ? null : v / 100;
  };
  // Match backend selective rollup: when explicit Pricing Output links exist, only linked layers roll up.
  const hasLinkedLayers = layers.some((layer) => Boolean(layer.linkedPricingNodeId));
  const inDealTotal = (layer: ContractLayer) =>
    (!hasLinkedLayers || Boolean(layer.linkedPricingNodeId)) && layerStatusCountsInDealTotal(dealStatus, layer.status);

  // The deal as typed. One layer's line can depend on whether another layer is signed.
  const lineTyped = layers.some((layer) =>
    (['limit', 'writtenLine', 'estimatedSignedLine', 'signedLine'] as const).some((f) => draft[layer.nodeId]?.[f] !== undefined),
  );
  const shareNode = (layer: ContractLayer): ShareNode => {
    // A row shows the contract line for a layer with no line of its own. Keep that layer without one.
    const saved = programmeQ.data?.graph?.nodes?.find((node) => node.nodeId === layer.nodeId);
    const savedParams = saved?.params ?? {};
    const params: Record<string, unknown> = {
      estimatedSignedLine: typedLine(layer, 'estimatedSignedLine'),
    };
    const signedDrafted = draft[layer.nodeId]?.signedLine !== undefined;
    if (signedDrafted) {
      params.placedShare = typedLine(layer, 'signedLine');
    } else if (!(saved && placedShare(saved) == null && !('placedShare' in savedParams))) {
      params.placedShare = saved && placedShare(saved) == null ? null : typedLine(layer, 'signedLine');
    }
    const writtenDrafted = draft[layer.nodeId]?.writtenLine !== undefined;
    if (writtenDrafted) {
      params.writtenLine = typedLine(layer, 'writtenLine') ?? 0;
    } else if (!(saved && writtenShare(saved) == null)) {
      params.writtenLine = typedLine(layer, 'writtenLine') ?? 0;
    }
    return {
      nodeType: layer.nodeType || 'OCC_XL',
      params,
    };
  };
  const counted = layers.filter(inDealTotal);
  const countedLimit = counted.reduce((sum, layer) => sum + (typedLimit(layer) ?? 0), 0);
  const typedDeal: ShareDeal = {
    status: dealStatus,
    signedLine:
      lineTyped && countedLimit > 0
        ? counted.reduce((sum, layer) => sum + (typedLimit(layer) ?? 0) * (typedLine(layer, 'signedLine') ?? 0), 0) / countedLimit
        : dealSignedLine,
    estimatedSignedLine: dealEstimatedLine,
    contractSignedLine: programmeQ.data?.contractSignedLine,
    contractSignedLineSet: programmeQ.data?.contractSignedLineSet,
    contractWrittenLine: programmeQ.data?.contractWrittenLine,
    graph: { nodes: layers.map(shareNode) },
  };

  const live = (layer: ContractLayer) => {
    const num = (f: Field, fallback: number | null) => typed(layer, f, fallback);
    const limit = typedLimit(layer);
    const rolDraft = draft[layer.nodeId]?.rol;
    const premium =
      rolDraft !== undefined && limit != null
        ? ((parseNum(rolDraft) ?? 0) / 100) * limit
        : layer.editable.includes('depositPremium')
          ? num('depositPremium', layer.depositPremium) ?? 0
          : layer.depositPremium;
    const pct = (f: Field, base: number | null) => {
      const v = num(f, base == null ? null : base * 100);
      return v == null ? null : v / 100;
    };
    const brokerage =
      pct('brokeragePct', layer.brokeragePct) ??
      (programmeQ.data?.contractBrokeragePct ?? programmeQ.data?.brokeragePct ?? 0);
    const rarcPct = num('rarcPct', layer.rarcPct);
    const written = typedLine(layer, 'writtenLine');
    const signed = typedLine(layer, 'signedLine');
    const estimated = typedLine(layer, 'estimatedSignedLine');
    const reinst = num('reinstatements', layer.reinstatements);
    const ripPct = num('ripRate', layer.ripRate == null ? null : layer.ripRate * 100);
    const att = num('attachment', layer.attachment);
    const liveParams: Record<string, Record<string, unknown>> = {
      OCC_XL: { occLimit: limit, occAttachment: att, reinstatements: reinst, ripRate: ripPct == null ? null : ripPct / 100, placedShare: signed },
      AGG_XL: { aggLimit: limit, aggAttachment: att, placedShare: signed },
      ILW_OPTION: { limit, trigger: att, placedShare: signed },
    };
    const terms = liveParams[layer.nodeType] ? nodeTerms(layer.nodeType, liveParams[layer.nodeType]) ?? layer.terms : layer.terms;
    const rol = limit ? premium / limit : null;
    const savedLine = layer.ourShare ?? layer.signedLine ?? 0;
    const line = lineTyped || layer.ourShare == null ? layerShare(typedDeal, shareNode(layer)).share : layer.ourShare;
    const ourPremium = line != null ? premium * line : null;
    const lossRatioInput: LayerLossRatioInput = {
      savedExpectedLoss: layer.expectedLoss,
      savedExpectedRip: layer.expectedRip,
      savedLossRatio: layer.lossRatio,
      savedDepositPremium: layer.depositPremium,
      savedSignedLine: savedLine,
      liveDepositPremium: premium,
      liveSignedLine: line,
    };
    const lossRatio = computeLayerLossRatio(lossRatioInput);
    const expectedLoss =
      layer.expectedLoss != null && savedLine > 0 && line != null
        ? (layer.expectedLoss / savedLine) * line
        : layer.expectedLoss ?? null;
    const technicalPrice =
      layer.technicalPrice != null && savedLine > 0 && line != null
        ? (layer.technicalPrice / savedLine) * line
        : layer.technicalPrice ?? null;
    return {
      terms,
      limit,
      premium,
      written,
      signed,
      estimated,
      brokerage,
      rarcPct,
      rol,
      lossRatio,
      lossRatioInput,
      expectedLoss,
      technicalPrice,
      ourLimit: limit != null && line != null ? limit * line : null,
      ourPremium,
      ourNet: ourPremium != null ? ourPremium * (1 - brokerage) : null,
    };
  };

  useLayoutEffect(() => {
    const el = tableWrapRef.current;
    if (!el) return;
    const measure = () => setTableWidth(el.clientWidth);
    measure();
    const observer = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(measure) : null;
    observer?.observe(el);
    window.addEventListener('resize', measure);
    return () => {
      observer?.disconnect();
      window.removeEventListener('resize', measure);
    };
  }, [layers.length]);
  const dirtyIds = Object.keys(draft).filter((id) => Object.keys(draft[id] ?? {}).length > 0);

  const problems: string[] = [];
  const seenLayerCodes = new Map<string, string>();
  for (const layer of layers) {
    const code = (draft[layer.nodeId]?.layerCode ?? layer.layerCode ?? '').trim();
    if (!code) {
      problems.push(`${layer.label}: Layer ID is required`);
    } else {
      const key = code.toLowerCase();
      if (seenLayerCodes.has(key)) {
        problems.push(`Duplicate Layer ID "${code}" within this programme`);
      } else {
        seenLayerCodes.set(key, code);
      }
    }
    const l = live(layer);
    for (const [name, v, required] of [
      ['Written line', l.written, true],
      ['Signed line', l.signed, usesSignedLineOnly(dealStatus)],
    ] as const) {
      if (v == null) {
        if (required) problems.push(`${layer.label}: ${name} is required`);
      } else if (v < 0 || v > 1) {
        problems.push(`${layer.label}: ${name} must be between 0% and 100%`);
      }
    }
    if (l.brokerage < 0 || l.brokerage > 0.9) problems.push(`${layer.label}: brokerage must be between 0% and 90%`);
    if (l.rol != null && (l.rol < 0 || l.rol > 5)) problems.push(`${layer.label}: ROL must be between 0% and 500%`);
    if (l.rarcPct != null && (l.rarcPct < -100 || l.rarcPct > 500))
      problems.push(`${layer.label}: Rate change must be between -100% and 500%`);
    if (layer.editable.includes('limit') && (l.limit == null || l.limit <= 0)) problems.push(`${layer.label}: limit must be greater than 0`);
  }
  const warnings: string[] = [];
  for (const layer of layers) {
    const l = live(layer);
    if (l.written != null && l.signed != null && l.signed > l.written + 1e-9) warnings.push(`${layer.label}: signed line is above written line`);
  }

  const liveLayers = layers.map((layer) => ({ layer, live: live(layer) }));
  const sortedLiveLayers = sortBy(liveLayers, layerSort, ({ layer, live: l }, column) => {
    switch (column) {
      case 'detail':
        return Boolean(openRows[layer.nodeId]);
      case 'layerCode':
        return (draft[layer.nodeId]?.layerCode ?? layer.layerCode ?? '').trim();
      case 'label':
        return draft[layer.nodeId]?.label ?? layer.label;
      case 'type':
        return TYPE_SHORT[layer.nodeType] ?? layer.nodeType;
      case 'xs':
        return l.limit;
      case 'price':
        return l.premium;
      case 'lines':
        return l.written;
      case 'rarc':
        return l.rarcPct;
      case 'lr':
        return l.lossRatio;
      case 'el':
        return l.expectedLoss;
      case 'ours':
      case 'ourLimit':
        return l.ourLimit;
      case 'ourGross':
        return l.ourPremium;
      case 'ourNet':
        return l.ourNet;
      case 'actions':
        return null;
      default:
        return null;
    }
  });
  const rollupLayers = liveLayers.filter(({ layer }) => inDealTotal(layer));
  const totals = rollupLayers.reduce(
    (acc, { live: l }) => {
      acc.limit += l.limit ?? 0;
      acc.premium += l.premium;
      acc.ourLimit += l.ourLimit ?? 0;
      acc.ourPremium += l.ourPremium ?? 0;
      acc.ourNet += l.ourNet ?? 0;
      acc.brokerage += l.premium * l.brokerage;
      acc.written += (l.limit ?? 0) * (l.written ?? 0);
      acc.signed += (l.limit ?? 0) * (l.signed ?? 0);
      if (l.estimated != null) {
        acc.estimated += (l.limit ?? 0) * l.estimated;
        acc.estimatedBase += l.limit ?? 0;
      }
      return acc;
    },
    { limit: 0, premium: 0, ourLimit: 0, ourPremium: 0, ourNet: 0, brokerage: 0, written: 0, signed: 0, estimated: 0, estimatedBase: 0 },
  );
  const totalEstimated =
    totals.estimatedBase > 0 ? fmtNum((totals.estimated / totals.estimatedBase) * 100, 0) : '—';
  const weightedRarc = computeWeightedRarc(
    rollupLayers.map(({ live: l }) => ({
      limit: l.limit,
      signedLine: l.signed,
      writtenLine: l.written,
      rarcPct: l.rarcPct,
    })),
  );
  const totalLossRatio = computeTotalLossRatio(rollupLayers.map(({ live: l }) => l.lossRatioInput));

  const saveMut = useMutation({
    mutationFn: () => {
      const payload = dirtyIds.map((nodeId) => {
        const d = draft[nodeId] ?? {};
        const out: Record<string, unknown> = { nodeId };
        if (d.layerCode !== undefined) out.layerCode = d.layerCode;
        if (d.label !== undefined) out.label = d.label;
        for (const f of ['limit', 'attachment', 'depositPremium', 'reinstatements', 'rarcPct'] as const) {
          if (d[f] !== undefined) out[f] = parseNum(d[f]);
        }
        for (const f of PCT_FIELDS) {
          if (d[f] !== undefined) {
            const n = parseNum(d[f]);
            out[f] = n == null ? null : n / 100;
          }
        }
        return out;
      });
      return fetchJson<ContractLayer[]>(`/api/contracts/${programmeId}/layers`, {
        method: 'PUT',
        body: JSON.stringify({ layers: payload, expectedVersion: programmeVersion }),
      });
    },
    onSuccess: (updated) => {
      qc.setQueryData(['contractLayers', programmeId], updated);
      qc.invalidateQueries({ queryKey: ['graphTemplates'] });
      setDraft({});
      setSavedMsg('Layers saved. Pricing, Structuring Studio suggestions, portfolio and optimizer now use the updated terms and lines.');
      onSaved();
    },
  });

  const newLayerProblems: string[] = [];
  if (newLayer) {
    const nlCode = newLayer.layerCode.trim();
    if (!nlCode) newLayerProblems.push('Layer ID is required');
    else if (seenLayerCodes.has(nlCode.toLowerCase())) newLayerProblems.push(`Layer ID "${nlCode}" already exists on this programme`);
    const lim = parseNum(newLayer.limit);
    const att = parseNum(newLayer.attachment);
    const w = parseNum(newLayer.writtenLine);
    const est = parseNum(newLayer.estimatedSignedLine);
    const sg = parseNum(newLayer.signedLine);
    const nr = parseNum(newLayer.rarcPct);
    if (lim == null || lim <= 0) newLayerProblems.push('limit must be greater than 0');
    if (att == null || att < 0) newLayerProblems.push('attachment must be 0 or more');
    if ((parseNum(newLayer.depositPremium) ?? 0) < 0) newLayerProblems.push('premium must be 0 or more');
    const reinst = parseNum(newLayer.reinstatements);
    if (newLayer.layerType === 'OCC_XL' && (reinst == null || reinst < 0)) newLayerProblems.push('reinstatements must be 0 or more');
    const b = parseNum(newLayer.brokeragePct);
    if (b != null && (b < 0 || b > 90)) newLayerProblems.push('brokerage must be 0–90%');
    if (est != null && (est < 0 || est > 100)) newLayerProblems.push('estimated signed line must be 0–100%');
    if (nr != null && (nr < -100 || nr > 500)) newLayerProblems.push('Rate change must be between -100% and 500%');
    if (w == null || w < 0 || w > 100) newLayerProblems.push('written line must be 0–100%');
    if (sg == null) {
      if (usesSignedLineOnly(dealStatus)) newLayerProblems.push('signed line must be 0–100%');
    } else if (sg < 0 || sg > 100) {
      newLayerProblems.push('signed line must be 0–100%');
    }
  }

  const addMut = useMutation({
    mutationFn: (nl: NewLayerDraft) => {
      const parsedRarc = parseNum(nl.rarcPct);
      return fetchJson<ContractLayer[]>(`/api/contracts/${programmeId}/layers${programmeVersion == null ? '' : `?expectedVersion=${programmeVersion}`}`, {
        method: 'POST',
        body: JSON.stringify({
          layerCode: nl.layerCode.trim() || undefined,
          name: nl.name.trim() || undefined,
          layerType: nl.layerType,
          limit: parseNum(nl.limit),
          attachment: parseNum(nl.attachment),
          depositPremium: parseNum(nl.depositPremium) ?? 0,
          reinstatements: nl.layerType === 'OCC_XL' ? parseNum(nl.reinstatements) : undefined,
          brokeragePct: parseNum(nl.brokeragePct) == null ? undefined : (parseNum(nl.brokeragePct) ?? 0) / 100,
          writtenLine: (parseNum(nl.writtenLine) ?? 0) / 100,
          estimatedSignedLine: parseNum(nl.estimatedSignedLine) == null ? undefined : (parseNum(nl.estimatedSignedLine) ?? 0) / 100,
          signedLine: parseNum(nl.signedLine) == null ? null : (parseNum(nl.signedLine) ?? 0) / 100,
          rarcPct: parsedRarc ?? undefined,
        }),
      });
    },
    onSuccess: (updated) => {
      qc.setQueryData(['contractLayers', programmeId], updated);
      qc.invalidateQueries({ queryKey: ['graphTemplates'] });
      const added = updated[updated.length - 1];
      setNewLayer(null);
      setSavedMsg(
        `Added ${added?.layerCode ? `${added.layerCode} · ` : ''}${added?.label ?? 'layer'}. It is wired into the structure and listed as a CMS suggestion in Structuring Studio.`,
      );
      onSaved();
    },
  });

  const removeMut = useMutation({
    mutationFn: (nodeId: string) =>
      fetchJson<ContractLayer[]>(
        `/api/contracts/${programmeId}/layers/${encodeURIComponent(nodeId)}${programmeVersion == null ? '' : `?expectedVersion=${programmeVersion}`}`,
        { method: 'DELETE' },
      ),
    onSuccess: (updated, nodeId) => {
      qc.setQueryData(['contractLayers', programmeId], updated);
      qc.invalidateQueries({ queryKey: ['graphTemplates'] });
      setDraft(({ [nodeId]: _removed, ...rest }) => rest);
      setSavedMsg('Layer removed. Programme totals and lines updated.');
      onSaved();
    },
  });

  const nlField = (key: keyof NewLayerDraft, opts: { width?: number; step?: string; placeholder?: string } = {}) =>
    newLayer && (
      <input
        type={key === 'name' || key === 'layerCode' ? 'text' : 'number'}
        step={opts.step ?? 'any'}
        placeholder={opts.placeholder}
        value={newLayer[key]}
        onChange={(e) => setNewLayer({ ...newLayer, [key]: e.target.value })}
        className={`cell-input changed${key === 'layerCode' ? ' mono' : ''}${key === 'name' ? ' layer-name-input' : ''}`}
        style={{ textAlign: key === 'name' || key === 'layerCode' ? 'left' : 'right' }}
      />
    );

  const cell = (
    layer: ContractLayer,
    field: Field,
    opts: { width?: number; step?: string; suffix?: string; ariaLabel?: string; placeholder?: string; title?: string } = {},
  ) => {
    const canEdit = layer.editable.includes(field) || (field === 'estimatedSignedLine' && layer.editable.includes('signedLine'));
    if (!canEdit) {
      const v = initialText(layer, field);
      return (
        <span style={{ color: 'var(--text-faint)' }} title={opts.title}>
          {v === '' ? '—' : opts.suffix ? `${v}${opts.suffix}` : v}
        </span>
      );
    }
    const changed = draft[layer.nodeId]?.[field] !== undefined || (field === 'depositPremium' && repricedByRol(layer));
    const isText = field === 'label' || field === 'layerCode';
    return (
      <input
        type={isText ? 'text' : 'number'}
        step={opts.step ?? 'any'}
        aria-label={opts.ariaLabel}
        placeholder={opts.placeholder}
        title={opts.title}
        value={text(layer, field)}
        onChange={(e) => setField(layer.nodeId, field, e.target.value)}
        className={`cell-input ${changed ? 'changed' : ''}${field === 'layerCode' ? ' mono' : ''}${field === 'label' ? ' layer-name-input' : ''}`}
        style={{ textAlign: isText ? 'left' : 'right' }}
      />
    );
  };

  const pricedElLayers = rollupLayers.filter(({ layer, live }) => !layer.noLossData && live.expectedLoss != null);
  const hasAnyEl = pricedElLayers.length > 0;
  const totalEl = pricedElLayers.reduce((s, { live }) => s + (live.expectedLoss ?? 0), 0);
  const missingLoss = rollupLayers.some(({ layer }) => layer.noLossData);
  const totalTechPrice = rollupLayers.reduce((s, { live }) => s + (live.technicalPrice ?? 0), 0);
  const totalAdequacy =
    totalTechPrice > 1e-6 && totals.ourPremium > 0 ? (totals.ourPremium / totalTechPrice) * 100 : null;
  const technicalUnset = rollupLayers.some((row) => row.layer.technicalPrice != null && row.layer.technicalAssumptionsUnset);
  const colSpanAll = shownCols.length + 2;

  if (layersQ.isError) return <div className="error-banner">{String((layersQ.error as Error).message)}</div>;
  if (!layersQ.data) return <div style={{ color: 'var(--text-muted)', padding: 12 }}>Loading layers…</div>;

  return (
    <div className="panel">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginBottom: 10 }}>
        <div>
          <div className="panel-title" style={{ marginBottom: 2 }}>
            Layer Terms &amp; Lines
          </div>
          <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            Limits, attachments and premiums are {unitM} at 100%. Drag column headers to reorder or drag edges to resize. Our limit, gross and net = 100% × our line: the signed line{usesSignedLineOnly(dealStatus) ? '' : ', else the estimated signed line, else the written line'} ({currency}).
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          {onOpenStudio && (
            <button type="button" className="btn" onClick={onOpenStudio}>
              Open in DAG Studio
            </button>
          )}
          <a
            className="btn btn-ghost"
            style={{ textDecoration: 'none' }}
            href={apiUrl(`/api/exports/programme-tearsheet/${encodeURIComponent(programmeId)}`)}
            target="_blank"
            rel="noreferrer"
          >
            Deal Tear-Sheet (PDF)
          </a>
          <a
            className="btn btn-ghost"
            style={{ textDecoration: 'none' }}
            href={apiUrl(`/api/exports/programme-tearsheet/${encodeURIComponent(programmeId)}/excel`)}
            download
            title="Download formula-driven Excel Deal Tear-Sheet (.xlsx)"
          >
            Tear-Sheet (Excel)
          </a>
          {hasCustomColumns && (
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => setColPrefs(resetLayerColumnPrefs())}
              title="Reset column order and widths to default"
            >
              Reset columns
            </button>
          )}
          <button
            className="btn btn-ghost"
            onClick={() => setNewLayer((nl) => (nl ? null : blankLayer()))}
            disabled={addMut.isPending}
          >
            {newLayer ? 'Cancel new layer' : '+ Add layer'}
          </button>
          {dirtyIds.length > 0 && (
            <button className="btn btn-ghost" onClick={() => setDraft({})} disabled={saveMut.isPending}>
              Discard changes
            </button>
          )}
          <button
            className="btn"
            onClick={() => saveMut.mutate()}
            disabled={dirtyIds.length === 0 || problems.length > 0 || saveMut.isPending}
          >
            {saveMut.isPending ? 'Saving…' : dirtyIds.length > 0 ? `Save ${dirtyIds.length} layer${dirtyIds.length > 1 ? 's' : ''}` : 'Saved'}
          </button>
        </div>
      </div>

      {saveMut.isError && <div className="error-banner">{String((saveMut.error as Error).message)}</div>}
      {(addMut.error || removeMut.error) && (
        <div className="error-banner">{String(((addMut.error ?? removeMut.error) as Error).message)}</div>
      )}
      {problems.length > 0 && <div className="error-banner">{problems.join(' · ')}</div>}
      {warnings.length > 0 && <div className="warning-banner">{warnings.join(' · ')}</div>}
      {newLayer &&
        [newLayer.layerCode, newLayer.name, newLayer.limit, newLayer.attachment, newLayer.depositPremium, newLayer.reinstatements, newLayer.brokeragePct, newLayer.writtenLine, newLayer.estimatedSignedLine, newLayer.signedLine, newLayer.rarcPct].some((v) => v.trim() !== '') &&
        newLayerProblems.length > 0 && (
        <div className="warning-banner">New layer: {newLayerProblems.join(' · ')}</div>
      )}
      {savedMsg && <div className="success-banner">{savedMsg}</div>}

      {layers.length > 0 && (
        <div className="layer-summary-grid" data-testid="layer-summary-totals">
          <div>
            <div style={{ color: 'var(--text-muted)' }}>Layers</div>
            <div style={{ fontWeight: 700, fontSize: 13 }}>{layers.length}</div>
          </div>
          <div>
            <div style={{ color: 'var(--text-muted)' }}>100% Limit</div>
            <div style={{ fontWeight: 700, fontSize: 13 }}>{fmtMoneyM(totals.limit, 1)}</div>
          </div>
          <div>
            <div style={{ color: 'var(--text-muted)' }}>100% Deposit</div>
            <div style={{ fontWeight: 700, fontSize: 13 }}>{fmtMoneyM(totals.premium, 2)}</div>
          </div>
          <div>
            <div style={{ color: 'var(--text-muted)' }}>Our Limit</div>
            <div style={{ fontWeight: 700, fontSize: 13 }}>{fmtMoneyM(totals.ourLimit, 2)}</div>
          </div>
          <div>
            <div style={{ color: 'var(--text-muted)' }}>Our Net Prem</div>
            <div style={{ fontWeight: 700, fontSize: 13 }}>{fmtMoneyM(totals.ourNet, 2)}</div>
          </div>
          <div>
            <div style={{ color: 'var(--text-muted)' }}>Blended / Mod LR</div>
            <div style={{ fontWeight: 700, fontSize: 13, color: 'var(--accent)' }}>
              {totalLossRatio == null ? '—' : `LR ${fmtRatioPct(totalLossRatio, 1)}`}
            </div>
          </div>
          {rollupLayers.length < liveLayers.length && (
            <div style={{ gridColumn: '1 / -1', fontSize: 12, color: 'var(--text-muted)' }}>
              {dealStatus === 'BOUND' || dealStatus === 'BOUND_FOR_OPS'
                ? 'These figures count bound layers. The others stay in the table.'
                : 'These figures leave out declined, NTU, and expired layers. They stay in the table.'}
            </div>
          )}
        </div>
      )}

      {layers.length === 0 && !newLayer ? (
        <div className="empty-cell">This programme has no layers yet. Use “+ Add layer” or add financial-terms nodes in the Structuring Studio.</div>
      ) : (
        <div
          ref={tableWrapRef}
          className={`table-wrap layer-terms ${shareLayout === 'columns' ? 'share-columns' : 'share-stack-mode'}${hasCustomWidths ? ' has-custom-widths' : ''}`}
        >
          <table style={hasCustomWidths ? { width: `${totalCustomWidth}px`, minWidth: '100%' } : undefined}>
            <colgroup>
              <col className="col-toggle" />
              {shownCols.map((col) => {
                if (col.kind === 'shareStack') {
                  const customW = colPrefs.widths.ourLimit;
                  return (
                    <col
                      key="shareStack"
                      className="col-ours"
                      style={customW != null ? { width: `${Math.max(customW, 96)}px` } : undefined}
                    />
                  );
                }
                const customW = colPrefs.widths[col.id];
                return (
                  <col
                    key={col.id}
                    className={`col-${col.id}`}
                    style={customW != null ? { width: `${customW}px` } : undefined}
                  />
                );
              })}
              <col className="col-act" />
            </colgroup>
            <thead>
              <tr>
                <SortableTh column="detail" sort={layerSort} onSort={onLayerSort}>{''}</SortableTh>
                {shownCols.map((col, idx) => {
                  const shareStack = col.kind === 'shareStack';
                  const colId = shareStack ? 'ours' : col.id;
                  const def = shareStack ? SHARE_STACK_HEADER : LAYER_COLUMN_BY_ID[col.id];
                  const isDragOver = dragOverColId === colId && dragColId !== colId;
                  const sortColumn = shareStack ? 'ours' : col.id;
                  return (
                    <th
                      key={colId}
                      data-col-id={colId}
                      draggable
                      className={`${def.numeric ? 'num ' : ''}layer-col-th${isDragOver ? ' th-drag-over' : ''}`}
                      title={`${def.title} (drag to reorder, drag right edge to resize)`}
                      aria-sort={layerSort?.column === sortColumn ? (layerSort.dir === 'asc' ? 'ascending' : 'descending') : 'none'}
                      onDragStart={(e) => {
                        setDragColId(colId);
                        e.dataTransfer.effectAllowed = 'move';
                        try {
                          e.dataTransfer.setData('text/plain', colId);
                        } catch {
                          // jsdom fallback
                        }
                      }}
                      onDragOver={(e) => {
                        e.preventDefault();
                        if (dragColId && dragColId !== colId) setDragOverColId(colId);
                      }}
                      onDragLeave={() => {
                        if (dragOverColId === colId) setDragOverColId(null);
                      }}
                      onDrop={(e) => {
                        e.preventDefault();
                        const from = dragColId ?? e.dataTransfer?.getData('text/plain') ?? '';
                        updateColPrefs((prev) => {
                          if (!from || from === colId) return prev;
                          if (from === 'ours') {
                            const before = colId === 'ours' ? null : (colId as LayerColumnId);
                            return { ...prev, order: placeShareBlock(prev.order, before) };
                          }
                          if (colId === 'ours' && from in LAYER_COLUMN_BY_ID) {
                            const without = prev.order.filter((id) => id !== from);
                            const at = without.findIndex((id) => (SHARE_COLUMN_IDS as readonly string[]).includes(id));
                            const next = [...without];
                            next.splice(at < 0 ? next.length : at, 0, from as LayerColumnId);
                            return { ...prev, order: next };
                          }
                          if (from in LAYER_COLUMN_BY_ID && colId in LAYER_COLUMN_BY_ID) {
                            return { ...prev, order: reorderColumns(prev.order, from as LayerColumnId, colId as LayerColumnId) };
                          }
                          return prev;
                        });
                        setDragColId(null);
                        setDragOverColId(null);
                      }}
                      onDragEnd={() => {
                        setDragColId(null);
                        setDragOverColId(null);
                      }}
                    >
                      <div className="layer-th-inner">
                        <button
                          type="button"
                          className={`th-sort${def.numeric ? ' num' : ''}`}
                          onMouseDown={(e) => e.stopPropagation()}
                          onClick={(e) => {
                            e.stopPropagation();
                            onLayerSort(sortColumn);
                          }}
                        >
                          <span className="layer-th-label">{def.label}</span>
                          {layerSort?.column === sortColumn && (
                            <span className="th-sort-mark" aria-hidden="true">
                              {layerSort.dir === 'asc' ? '▲' : '▼'}
                            </span>
                          )}
                        </button>
                        <span className="col-move-controls">
                          <button
                            type="button"
                            className="col-move-btn"
                            aria-label={`Move ${def.label} column left`}
                            title={`Move ${def.label} left`}
                            disabled={idx === 0}
                            onClick={(e) => {
                              e.stopPropagation();
                              updateColPrefs((prev) => ({
                                ...prev,
                                order: shareStack ? moveShareBlock(prev.order, -1) : moveColumn(prev.order, col.id, -1),
                              }));
                            }}
                          >
                            ‹
                          </button>
                          <button
                            type="button"
                            className="col-move-btn"
                            aria-label={`Move ${def.label} column right`}
                            title={`Move ${def.label} right`}
                            disabled={idx === shownCols.length - 1}
                            onClick={(e) => {
                              e.stopPropagation();
                              updateColPrefs((prev) => ({
                                ...prev,
                                order: shareStack ? moveShareBlock(prev.order, 1) : moveColumn(prev.order, col.id, 1),
                              }));
                            }}
                          >
                            ›
                          </button>
                        </span>
                      </div>
                      <span
                        role="separator"
                        aria-orientation="vertical"
                        aria-label={`Resize ${def.label} column`}
                        title="Drag to resize column (double-click to reset)"
                        className="col-resize-handle"
                        onMouseDown={(e) => {
                          e.preventDefault();
                          e.stopPropagation();
                          const thEl = e.currentTarget.parentElement;
                          const fallback = shareStack ? shownWidth({ kind: 'shareStack' }) : colWidth(col.id);
                          const measured = thEl ? thEl.getBoundingClientRect().width : fallback;
                          resizeStateRef.current = {
                            id: shareStack ? 'ourLimit' : col.id,
                            startX: e.clientX,
                            startW: measured > 0 ? measured : fallback,
                            shareStack,
                          };
                        }}
                        onDoubleClick={(e) => {
                          e.stopPropagation();
                          updateColPrefs((prev) => {
                            const nextW = { ...prev.widths };
                            if (shareStack) {
                              for (const id of SHARE_COLUMN_IDS) delete nextW[id];
                            } else {
                              delete nextW[col.id];
                            }
                            return { ...prev, widths: nextW };
                          });
                        }}
                      />
                    </th>
                  );
                })}
                <SortableTh column="actions" sort={layerSort} onSort={onLayerSort}>{''}</SortableTh>
              </tr>
            </thead>
            <tbody>
              {sortedLiveLayers.map(({ layer, live: l }) => {
                const open = Boolean(openRows[layer.nodeId]);
                const nameText = text(layer, 'label');
                const unsigned = l.signed == null && !usesSignedLineOnly(dealStatus) ? ' · not signed' : '';
                const fullLabel = (l.terms ? composeLabel(nameText, l.terms) : nameText) + unsigned;
                const termsLine = distinctTermsLine(nameText, l.terms);
                const linkTitle = layer.linkedPricingLabel
                  ? layer.linkedFeederLabel
                    ? `1:1 linked Pricing Output: ${layer.linkedPricingLabel} · Feeder: ${layer.linkedFeederLabel}`
                    : `1:1 linked Pricing Output: ${layer.linkedPricingLabel}`
                  : 'No pricing output linked — cannot bind until linked in Structuring Studio';

                const renderDataCell = (col: ShownLayerColumn) => {
                  if (col.kind === 'shareStack') {
                    return (
                      <td key="shareStack" className="share-cell">
                        <ShareStack currency={currency} limit={l.ourLimit} gross={l.ourPremium} net={l.ourNet} />
                      </td>
                    );
                  }
                  const colId = col.id;
                  switch (colId) {
                    case 'layerCode':
                      return (
                        <td key={colId} title={`Layer ID: ${layer.layerId || layer.nodeId}`}>
                          {cell(layer, 'layerCode', { title: `Layer ID: ${layer.layerId || layer.nodeId}` })}
                        </td>
                      );
                    case 'label':
                      return (
                        <td key={colId} className="layer-name-cell" title={fullLabel || layer.label}>
                          {cell(layer, 'label', { title: fullLabel || layer.label })}
                          <select
                            className="layer-status-select"
                            aria-label={`Status for ${layer.layerCode || layer.label}`}
                            title={layer.status || 'QUOTED'}
                            value={layer.status || 'QUOTED'}
                            disabled={layer.status === 'BOUND' || layer.status === 'BOUND_FOR_OPS'}
                            onChange={(e) => {
                              void fetchJson(`/api/contracts/${programmeId}/layers`, {
                                method: 'PUT',
                                body: JSON.stringify({
                                  expectedVersion: programmeVersion,
                                  layers: [{ nodeId: layer.nodeId, status: e.target.value }],
                                }),
                              })
                                .then((updated) => {
                                  qc.setQueryData(['contractLayers', programmeId], updated);
                                  onSaved();
                                })
                                .catch((err: unknown) => {
                                  setSavedMsg(err instanceof Error ? err.message : String(err));
                                });
                            }}
                            style={{ display: 'block', marginTop: 4, fontSize: 11 }}
                          >
                            {['SUBMISSION', 'INDICATIVE', 'QUOTED', 'AUTHORIZED', 'FIRM_ORDER', 'DECLINED', 'NTU', 'EXPIRED', 'PLANNED', 'BOUND', 'BOUND_FOR_OPS'].map((st) => (
                              <option key={st} value={st} disabled={st === 'BOUND' || st === 'BOUND_FOR_OPS'}>
                                {st}
                              </option>
                            ))}
                          </select>
                          {layer.bindBlockReason && layer.status !== 'BOUND' && (
                            <div style={{ fontSize: 10, color: 'var(--text-muted)', marginTop: 2 }}>{layer.bindBlockReason}</div>
                          )}
                          {layer.noLossData && (
                            <div style={{ fontSize: 10, color: 'var(--warning)', marginTop: 2 }}>
                              No loss data — expected loss is unknown, not zero.
                            </div>
                          )}
                          {termsLine && (
                            <div className="layer-terms-line" title={termsLine}>
                              {termsLine}
                            </div>
                          )}
                        </td>
                      );
                    case 'type':
                      return (
                        <td key={colId} title={TYPE_LABEL[layer.nodeType] ?? layer.nodeType}>
                          {TYPE_SHORT[layer.nodeType] ?? layer.nodeType}
                        </td>
                      );
                    case 'xs':
                      return (
                        <td key={colId}>
                          <div className="layer-cluster">
                            {cell(layer, 'limit', { step: '1' })}
                            <span className="sep">xs</span>
                            {cell(layer, 'attachment', { step: '1' })}
                          </div>
                        </td>
                      );
                    case 'price':
                      return (
                        <td key={colId}>
                          <div className="layer-cluster">
                            {cell(layer, 'depositPremium', { step: '0.1' })}
                            {layer.editable.includes('rol') ? (
                              <input
                                type="number"
                                step="0.25"
                                aria-label={`ROL for ${layer.label}`}
                                value={draft[layer.nodeId]?.rol ?? (l.rol == null ? '' : String(Number((l.rol * 100).toFixed(2))))}
                                onChange={(e) => setField(layer.nodeId, 'rol', e.target.value)}
                                className={`cell-input ${draft[layer.nodeId]?.rol !== undefined ? 'changed' : ''}`}
                                style={{ textAlign: 'right' }}
                                title="Edit ROL to reprice the layer; premium follows"
                              />
                            ) : (
                              <span>{l.rol == null ? '—' : fmtRatioPct(l.rol, 1)}</span>
                            )}
                          </div>
                        </td>
                      );
                    case 'lines':
                      return (
                        <td key={colId} className="lines-cell">
                          <LineMetrics
                            labelled
                            items={[
                              { key: 'writ', label: 'Writ %', control: cell(layer, 'writtenLine', { step: '0.5', ariaLabel: `Written line for ${layer.label}` }) },
                              {
                                key: 'est',
                                label: 'Est %',
                                title: 'Estimated signed line (%) before final signing',
                                control: cell(layer, 'estimatedSignedLine', {
                                  step: '0.5',
                                  ariaLabel: `Estimated signed line for ${layer.label}`,
                                  placeholder: '—',
                                  title: 'Estimated signed line (%) before final signing',
                                }),
                              },
                              { key: 'sign', label: 'Sign %', control: cell(layer, 'signedLine', { step: '0.5', ariaLabel: `Signed line for ${layer.label}` }) },
                              { key: 'brok', label: 'Brok %', control: cell(layer, 'brokeragePct', { step: '0.5', ariaLabel: `Brokerage for ${layer.label}` }) },
                            ]}
                          />
                        </td>
                      );
                    case 'rarc':
                      return (
                        <td key={colId} className="num">
                          {cell(layer, 'rarcPct', { step: '0.1', ariaLabel: `Rate change for ${layer.label}`, placeholder: '—' })}
                        </td>
                      );
                    case 'lr': {
                      const b = blendByLayer.get(layer.nodeId);
                      const extraModels = (b as { extraModels?: Array<{ catModelWeight?: number; catModelElM?: number | null; catModelEl100M?: number | null; unadjustedWeight?: number; unadjustedElM?: number | null; unadjustedEl100M?: number | null }> } | undefined)?.extraModels ?? [];
                      const unadjW = (b as { unadjustedWeight?: number } | undefined)?.unadjustedWeight ?? 0;
                      const unadjEl = (b as { unadjustedElM?: number | null; unadjustedEl100M?: number | null } | undefined)?.unadjustedElM ?? (b as { unadjustedEl100M?: number | null } | undefined)?.unadjustedEl100M ?? 0;
                      const hasExtraW = extraModels.some((em) => (em.catModelWeight ?? 0) > 1e-4 || (em.unadjustedWeight ?? 0) > 1e-4);
                      const hasBlend =
                        b != null && (b.histBurnWeight > 1e-4 || b.paretoWeight > 1e-4 || unadjW > 1e-4 || hasExtraW);
                      let blendedLr: number | null = null;
                      if (hasBlend && l.premium > 1e-6 && !layer.noLossData && l.expectedLoss != null) {
                        const savedLine = layer.ourShare ?? layer.signedLine ?? 0;
                        const activeLine =
                          lineTyped || layer.ourShare == null
                            ? layerShare(typedDeal, shareNode(layer)).share
                            : layer.ourShare;
                        const el100 =
                          activeLine != null && activeLine > 1e-6
                            ? l.expectedLoss / activeLine
                            : l.expectedLoss;
                        const rip100 =
                          layer.expectedRip != null && savedLine > 1e-6
                            ? layer.expectedRip / savedLine
                            : (layer.expectedRip ?? 0);
                        const extraEl100 = extraModels.reduce(
                          (sum, em) =>
                            sum +
                            (em.catModelWeight ?? 0) * (em.catModelEl100M ?? em.catModelElM ?? 0) +
                            (em.unadjustedWeight ?? 0) * (em.unadjustedEl100M ?? em.unadjustedElM ?? 0),
                          0,
                        );
                        const blendedEl100 =
                          unadjW * (unadjEl ?? 0) +
                          b.catModelWeight * el100 +
                          b.histBurnWeight * (b.histBurnElM ?? 0) +
                          b.paretoWeight * (b.paretoElM ?? 0) +
                          extraEl100;
                        blendedLr = blendedEl100 / (l.premium + rip100);
                      }
                      return (
                        <td
                          key={colId}
                          className="num"
                          title="Loss ratio: adjusted expected loss divided by deposit premium plus expected reinstatement premium"
                          style={{ color: l.lossRatio == null ? 'var(--text-faint)' : 'var(--text)', fontWeight: 600 }}
                        >
                          <div>{layer.noLossData ? 'unknown' : l.lossRatio == null ? '—' : fmtRatioPct(l.lossRatio, 1)}</div>
                          {blendedLr != null && (
                            <div
                              style={{ fontSize: 10, color: 'var(--accent)', fontWeight: 500 }}
                              title={`Blended LR (${Math.round(b!.catModelWeight * 100)}% Cat / ${Math.round(b!.histBurnWeight * 100)}% Burn / ${Math.round(b!.paretoWeight * 100)}% Pareto)`}
                            >
                              Blend {fmtRatioPct(blendedLr, 1)}
                            </div>
                          )}
                        </td>
                      );
                    }
                    case 'el':
                      return (
                        <td key={colId} className="num ours" title={layer.noLossData ? 'No loss file. Expected loss is unknown, not zero.' : linkTitle}>
                          <span style={{ color: layer.noLossData || l.expectedLoss == null ? 'var(--text-faint)' : 'var(--accent)', fontWeight: 600 }}>
                            {layer.noLossData ? 'unknown' : l.expectedLoss == null ? '—' : fmtMoneyM(l.expectedLoss, 2)}
                          </span>
                          <span
                            style={{ color: technicalAdequacyColor(layer.rateAdequacyPct, Boolean(layer.technicalAssumptionsUnset)) }}
                            title={
                              layer.technicalAssumptionsUnset
                                ? layer.technicalPriceNote || 'This is not a full technical price'
                                : layer.rateAdequacyPct != null
                                  ? `Rate adequacy ${layer.rateAdequacyPct.toFixed(1)}% · Tech price ${layer.technicalPrice != null ? fmtMoneyM(layer.technicalPrice, 2) : '—'}`
                                  : 'Rate adequacy unavailable'
                            }
                          >
                            {layer.rateAdequacyPct == null ? '—' : `${layer.rateAdequacyPct.toFixed(0)}%`}
                          </span>
                        </td>
                      );
                    case 'ourLimit':
                      return (
                        <td key={colId} className="num share-cell" title="Our limit">
                          {l.ourLimit == null ? '—' : fmtMoneyM(l.ourLimit, 1)}
                        </td>
                      );
                    case 'ourGross':
                      return (
                        <td key={colId} className="num share-cell" title="Our gross premium">
                          {l.ourPremium == null ? '—' : fmtMoneyM(l.ourPremium, 1)}
                        </td>
                      );
                    case 'ourNet':
                      return (
                        <td key={colId} className="num share-cell" title="Our net premium">
                          {l.ourNet == null ? '—' : fmtMoneyM(l.ourNet, 1)}
                        </td>
                      );
                  }
                };

                return (
                  <Fragment key={layer.nodeId}>
                    <tr>
                      <td>
                        <button
                          type="button"
                          className="icon-btn"
                          aria-expanded={open}
                          aria-label={`${open ? 'Hide' : 'Show'} detail for ${layer.label}`}
                          title="Expected loss, loss ratio, reinstatements, and the pricing link"
                          onClick={() => setOpenRows((rows) => ({ ...rows, [layer.nodeId]: !rows[layer.nodeId] }))}
                        >
                          {open ? '▾' : '▸'}
                        </button>
                      </td>
                      {shownCols.map(renderDataCell)}
                      <td>
                        <button
                          className="icon-btn"
                          title={layers.length > 1 ? `Remove ${layer.label}` : 'A programme needs at least one layer'}
                          aria-label={`Remove ${layer.label}`}
                          disabled={layers.length <= 1 || removeMut.isPending}
                          onClick={() => {
                            if (window.confirm(`Remove ${layer.label} from this programme? Its pricing output is removed too.`)) {
                              removeMut.mutate(layer.nodeId);
                            }
                          }}
                        >
                          ×
                        </button>
                      </td>
                    </tr>
                    {open && (
                      <tr className="layer-detail">
                        <td colSpan={colSpanAll}>
                          <div className="layer-detail-grid">
                            <div>
                              <span>Unique Layer ID</span>
                              <b className="mono">{layer.layerId || layer.nodeId}</b>
                            </div>
                            <div>
                              <span>Loss ratio (Total / Upfront)</span>
                              <b>
                                {layer.noLossData
                                  ? 'unknown'
                                  : l.lossRatio == null
                                    ? '—'
                                    : (() => {
                                        const upfrontLr =
                                          l.expectedLoss != null && l.ourPremium != null && l.ourPremium > 1e-6
                                            ? l.expectedLoss / l.ourPremium
                                            : null;
                                        return upfrontLr != null && Math.abs(upfrontLr - l.lossRatio) > 5e-4
                                          ? `${fmtRatioPct(l.lossRatio, 1)} / ${fmtRatioPct(upfrontLr, 1)}`
                                          : fmtRatioPct(l.lossRatio, 1);
                                      })()}
                              </b>
                            </div>
                            <div>
                              <span>Modelled EL (Adj)</span>
                              <b style={{ color: layer.noLossData || l.expectedLoss == null ? 'var(--text-faint)' : 'var(--accent)' }}>
                                {layer.noLossData ? 'unknown' : l.expectedLoss == null ? '—' : fmtMoneyM(l.expectedLoss, 3)}
                              </b>
                            </div>
                            <div>
                              <span>Tech Price / Adequacy</span>
                              <b style={{ color: technicalAdequacyColor(layer.rateAdequacyPct, Boolean(layer.technicalAssumptionsUnset)) }}>
                                {layer.technicalPrice == null ? '—' : fmtMoneyM(layer.technicalPrice, 2)}
                                {layer.rateAdequacyPct != null ? ` (${layer.rateAdequacyPct.toFixed(1)}%)` : ''}
                              </b>
                              {layer.technicalPrice != null ? (
                                <TechnicalPriceNotice
                                  unset={Boolean(layer.technicalAssumptionsUnset)}
                                  note={layer.technicalPriceNote}
                                  assumptions={layer.technicalAssumptions}
                                  components={layer.technicalComponents}
                                  money={(value) => fmtMoneyM(value, 2)}
                                />
                              ) : null}
                            </div>
                            <div>
                              <span>Expected Profit / Margin</span>
                              <b>
                                {layer.expectedProfit == null ? '—' : fmtMoneyM(layer.expectedProfit, 2)}
                                {layer.marginPct != null ? ` (${fmtPct(layer.marginPct, 1, { signed: true })})` : ''}
                              </b>
                            </div>
                            <label>
                              Reinstatements
                              {cell(layer, 'reinstatements', { step: '1' })}
                            </label>
                            <label>
                              RIP %
                              {cell(layer, 'ripRate', { step: '5' })}
                            </label>
                            <div title={linkTitle}>
                              <span>Pricing output</span>
                              <b>{layer.linkedPricingLabel || 'Not linked (bind blocked)'}</b>
                              {layer.linkedFeederLabel ? <b>Feeder {layer.linkedFeederLabel}</b> : null}
                            </div>
                            <div>
                              <span>Full label</span>
                              <b>{fullLabel}</b>
                            </div>
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
              {newLayer && (() => {
                const lim = parseNum(newLayer.limit);
                const prem = parseNum(newLayer.depositPremium) ?? 0;
                const sg = parseNum(newLayer.signedLine);
                const att = parseNum(newLayer.attachment);
                const terms =
                  lim != null && att != null
                    ? nodeTerms(newLayer.layerType, {
                        ...(newLayer.layerType === 'OCC_XL'
                          ? { occLimit: lim, occAttachment: att, reinstatements: parseNum(newLayer.reinstatements), ripRate: 1 }
                          : { aggLimit: lim, aggAttachment: att }),
                        ...(sg == null ? {} : { placedShare: sg / 100 }),
                      })
                    : null;
                const brokerage = parseNum(newLayer.brokeragePct);
                const est = parseNum(newLayer.estimatedSignedLine);
                const writ = parseNum(newLayer.writtenLine);
                const line =
                  sg == null && est == null && writ == null
                    ? null
                    : layerShare(typedDeal, {
                        params: {
                          placedShare: sg == null ? null : sg / 100,
                          estimatedSignedLine: est == null ? null : est / 100,
                          writtenLine: writ == null ? null : writ / 100,
                        },
                      }).share;
                const newOurLimit = lim != null && line != null ? lim * line : null;
                const newOurGross = line != null ? prem * line : null;
                const net = newOurGross != null && brokerage != null ? newOurGross * (1 - brokerage / 100) : null;
                const newTermsLine = distinctTermsLine(newLayer.name.trim(), terms);

                const renderNewCell = (col: ShownLayerColumn) => {
                  if (col.kind === 'shareStack') {
                    return (
                      <td key="shareStack" className="share-cell">
                        <ShareStack currency={currency} limit={newOurLimit} gross={newOurGross} net={net} />
                      </td>
                    );
                  }
                  const colId = col.id;
                  switch (colId) {
                    case 'layerCode':
                      return <td key={colId}>{nlField('layerCode', { placeholder: 'L1' })}</td>;
                    case 'label':
                      return (
                        <td key={colId} className="layer-name-cell">
                          {nlField('name', { placeholder: 'Name' })}
                          {newTermsLine && (
                            <div className="layer-terms-line" title={newTermsLine}>
                              {newTermsLine}
                            </div>
                          )}
                        </td>
                      );
                    case 'type':
                      return (
                        <td key={colId}>
                          <select
                            aria-label="New layer type"
                            value={newLayer.layerType}
                            onChange={(e) => setNewLayer({ ...newLayer, layerType: e.target.value as NewLayerDraft['layerType'] })}
                            className="cell-input changed"
                          >
                            <option value="OCC_XL">Occ</option>
                            <option value="AGG_XL">Agg</option>
                            <option value="ILW_OPTION">ILW</option>
                          </select>
                        </td>
                      );
                    case 'xs':
                      return (
                        <td key={colId}>
                          <div className="layer-cluster">
                            {nlField('limit', { step: '1' })}
                            <span className="sep">xs</span>
                            {nlField('attachment', { step: '1' })}
                          </div>
                        </td>
                      );
                    case 'price':
                      return (
                        <td key={colId}>
                          <div className="layer-cluster">
                            {nlField('depositPremium', { step: '0.1', placeholder: '0' })}
                            <span title="ROL from premium and limit">{lim ? fmtRatioPct(prem / lim, 1) : '—'}</span>
                          </div>
                        </td>
                      );
                    case 'lines':
                      return (
                        <td key={colId} className="lines-cell">
                          <LineMetrics
                            labelled
                            items={[
                              { key: 'writ', label: 'Writ %', control: nlField('writtenLine', { step: '0.5' }) },
                              { key: 'est', label: 'Est %', control: nlField('estimatedSignedLine', { step: '0.5', placeholder: '—' }) },
                              { key: 'sign', label: 'Sign %', control: nlField('signedLine', { step: '0.5' }) },
                              { key: 'brok', label: 'Brok %', control: nlField('brokeragePct', { step: '0.5' }) },
                            ]}
                          />
                        </td>
                      );
                    case 'rarc':
                      return <td key={colId} className="num">{nlField('rarcPct', { step: '0.1', placeholder: '0' })}</td>;
                    case 'lr':
                    case 'el':
                      return <td key={colId} className="num" style={{ color: 'var(--text-faint)' }}>—</td>;
                    case 'ourLimit':
                      return <td key={colId} className="num share-cell" title="Our limit">{newOurLimit == null ? '—' : fmtMoneyM(newOurLimit, 1)}</td>;
                    case 'ourGross':
                      return <td key={colId} className="num share-cell" title="Our gross premium">{newOurGross == null ? '—' : fmtMoneyM(newOurGross, 1)}</td>;
                    case 'ourNet':
                      return <td key={colId} className="num share-cell" title="Our net premium">{net == null ? '—' : fmtMoneyM(net, 1)}</td>;
                  }
                };

                return (
                  <Fragment key="new-layer">
                    <tr className="new-layer-row">
                      <td />
                      {shownCols.map(renderNewCell)}
                      <td>
                        <button
                          className="btn"
                          onClick={() => addMut.mutate(newLayer)}
                          disabled={newLayerProblems.length > 0 || addMut.isPending}
                          title={newLayerProblems.join(' · ') || 'Add layer'}
                        >
                          {addMut.isPending ? '…' : 'Add'}
                        </button>
                      </td>
                    </tr>
                    <tr className="layer-detail">
                      <td colSpan={colSpanAll}>
                        <div className="layer-detail-grid">
                          <label>
                            Reinstatements
                            {newLayer.layerType === 'OCC_XL' ? nlField('reinstatements', { step: '1' }) : <b>—</b>}
                          </label>
                          <div>
                            <span>RIP %</span>
                            <b>{newLayer.layerType === 'OCC_XL' ? '100%' : '—'}</b>
                          </div>
                          <div>
                            <span>Loss ratio</span>
                            <b>Computed after add</b>
                          </div>
                        </div>
                      </td>
                    </tr>
                  </Fragment>
                );
              })()}
              <tr className="total-row">
                <td />
                {shownCols.map((col) => {
                  if (col.kind === 'shareStack') {
                    return (
                      <td key="shareStack" className="share-cell">
                        <ShareStack currency={currency} limit={totals.ourLimit} gross={totals.ourPremium} net={totals.ourNet} />
                      </td>
                    );
                  }
                  const colId = col.id;
                  switch (colId) {
                    case 'layerCode':
                      return <td key={colId} />;
                    case 'label':
                      return <td key={colId}>Total</td>;
                    case 'type':
                      return <td key={colId} />;
                    case 'xs':
                      return <td key={colId} title="Total limit">{fmtMoneyM(totals.limit, 1)}</td>;
                    case 'price':
                      return (
                        <td key={colId} title="Total premium, and rate on line weighted by limit">
                          {fmtMoneyM(totals.premium, 1)}
                          <div className="layer-terms-line">
                            {totals.limit ? fmtRatioPct(totals.premium / totals.limit, 1) : '—'}
                          </div>
                        </td>
                      );
                    case 'lines':
                      return (
                        <td key={colId} className="lines-cell" title="Written and estimated lines weighted by limit where set. Signed line weighted by limit. Brokerage weighted by premium.">
                          <LineMetrics
                            labelled={false}
                            items={[
                              { key: 'writ', label: 'Writ %', control: <span data-testid="total-writ-line">{totals.limit ? fmtNum((totals.written / totals.limit) * 100, 0) : '—'}</span> },
                              { key: 'est', label: 'Est %', control: <span data-testid="total-est-line">{totalEstimated}</span> },
                              { key: 'sign', label: 'Sign %', control: <span data-testid="total-sign-line">{totals.limit ? fmtNum((totals.signed / totals.limit) * 100, 0) : '—'}</span> },
                              { key: 'brok', label: 'Brok %', control: <span data-testid="total-brok-line">{totals.premium ? fmtNum((totals.brokerage / totals.premium) * 100, 0) : '—'}</span> },
                            ]}
                          />
                        </td>
                      );
                    case 'rarc':
                      return (
                        <td
                          key={colId}
                          className="num"
                          title="Rate change weighted by limit × signed line"
                          style={{
                            color: weightedRarc == null ? 'var(--text-faint)' : weightedRarc >= 0 ? 'var(--positive)' : 'var(--negative)',
                            fontWeight: 600,
                          }}
                        >
                          {weightedRarc == null ? '—' : fmtPct(weightedRarc, 1, { signed: true })}
                        </td>
                      );
                    case 'lr':
                      return (
                        <td
                          key={colId}
                          className="num"
                          title="Loss ratio: total adjusted expected loss divided by our deposit premium plus expected reinstatement premium"
                          style={{ fontWeight: 600 }}
                        >
                          {totalLossRatio == null ? '—' : fmtRatioPct(totalLossRatio, 1)}
                        </td>
                      );
                    case 'el':
                      return (
                        <td
                          key={colId}
                          className="num ours"
                          title={missingLoss ? 'No loss file. Expected loss is unknown, not zero.' : 'Total adjusted expected loss and rate adequacy from the linked pricing'}
                        >
                          <span style={{ color: hasAnyEl ? 'var(--accent)' : 'var(--text-faint)', fontWeight: 600 }}>
                            {!hasAnyEl && missingLoss ? 'unknown' : hasAnyEl ? fmtMoneyM(totalEl, 2) : '—'}
                          </span>
                          <span style={{ color: technicalAdequacyColor(totalAdequacy, technicalUnset) }}>
                            {totalAdequacy == null ? '—' : `${totalAdequacy.toFixed(0)}%`}
                          </span>
                        </td>
                      );
                    case 'ourLimit':
                      return <td key={colId} className="num share-cell" title="Our limit">{fmtMoneyM(totals.ourLimit, 1)}</td>;
                    case 'ourGross':
                      return <td key={colId} className="num share-cell" title="Our gross premium">{fmtMoneyM(totals.ourPremium, 1)}</td>;
                    case 'ourNet':
                      return <td key={colId} className="num share-cell" title="Our net premium">{fmtMoneyM(totals.ourNet, 1)}</td>;
                  }
                })}
                <td />
              </tr>
            </tbody>
          </table>
        </div>
      )}
      <p className="layer-roll-note">
        Totals add up the layers. Written and signed lines give more weight to bigger limits. Estimated line does too when it is filled in, and stays blank in the total when every layer leaves it empty. Brokerage gives more weight to bigger premiums. Rate change gives more weight to the limit we sign (limit × signed line). Expected loss, loss ratio, and adequacy come from the linked pricing. Saving stores a new version of this programme.
      </p>
    </div>
  );
}
