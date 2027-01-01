// Smart node labels: `<name> — <terms>`, where terms are generated from the node's parameters.
// Mirrors backend/app/services/node_labels.py; keep the two in sync.
// Params used: `autoLabel` (false = fully custom label, never rewritten) and `labelName` (user-edited name part).

export const LABEL_SEP = ' — ';
export const LABEL_META_KEYS = ['autoLabel', 'labelName'];
export const LAYER_META_KEYS = ['layerCode', 'status'];
export const OUTPUT_LINK_KEYS = ['view', 'contractId', 'layerNodeId', 'linkedLabel', 'unlinked'];
export const LAYER_NODE_TYPES = [
  'OCC_XL',
  'AGG_XL',
  'QUOTA_SHARE',
  'AGG_QUOTA_SHARE',
  'SURPLUS_SHARE',
  'CASCADING_TOWER',
  'ILW_OPTION',
];

export function nextLayerCode(existingCodes: (string | null | undefined)[]): string {
  const used = new Set(existingCodes.map((c) => (c ?? '').trim().toLowerCase()).filter(Boolean));
  let maxNum = 0;
  for (const code of used) {
    const m = /^l(\d+)$/i.exec(code);
    if (m) maxNum = Math.max(maxNum, Number(m[1]));
  }
  let n = maxNum + 1;
  while (used.has(`l${n}`)) n += 1;
  return `L${n}`;
}

type Params = Record<string, unknown>;

function num(v: unknown): number | null {
  if (typeof v === 'boolean' || v == null || v === '' || v === '-') return null;
  const f = Number(v);
  return Number.isFinite(f) ? f : null;
}

function round2(v: number): number {
  const r = Math.floor(Math.abs(v) * 100 + 0.5) / 100;
  return v < 0 ? -r : r;
}

function trim(v: number): string {
  const s = round2(v).toFixed(2).replace(/\.?0+$/, '');
  return s === '-0' || s === '' ? '0' : s;
}

const amt = (v: number) => (Math.abs(v) >= 1000 ? `${trim(v / 1000)}bn` : `${trim(v)}m`);
const pct = (r: number) => `${trim(r * 100)}%`;

function ordinal(n: number): string {
  const i = Math.round(n);
  const suf = i % 100 >= 10 && i % 100 <= 20 ? 'th' : ({ 1: 'st', 2: 'nd', 3: 'rd' } as Record<number, string>)[i % 10] ?? 'th';
  return `${i}${suf}`;
}

function shareSuffix(p: Params): string {
  const placed = num(p.placedShare);
  if (placed === 0) return ' · not signed';
  return placed != null && Math.abs(placed - 1) > 1e-9 ? ` · ${pct(placed)} share` : '';
}

const list = (v: unknown): string[] => (Array.isArray(v) ? v.map(String).filter((x) => x !== 'ALL') : []);

export function nodeTerms(nodeType: string, params: Params | undefined): string | null {
  const p = params ?? {};
  switch (nodeType) {
    case 'OCC_XL': {
      const lim = num(p.occLimit);
      const att = num(p.occAttachment);
      if (lim == null || att == null) return null;
      let s = `${amt(lim)} xs ${amt(att)}`;
      const reinst = num(p.reinstatements);
      if (reinst != null) {
        const rip = num(p.ripRate);
        s += ` (${trim(reinst)}@${pct(rip ?? 1)})`;
      }
      return s + shareSuffix(p);
    }
    case 'AGG_XL': {
      const lim = num(p.aggLimit);
      const att = num(p.aggAttachment);
      if (lim == null || att == null) return null;
      let s = `${amt(lim)} xs ${amt(att)}`;
      const cap = num(p.perEventCap);
      if (cap != null) s += ` · ${amt(cap)} event cap`;
      return s + shareSuffix(p);
    }
    case 'QUOTA_SHARE':
    case 'AGG_QUOTA_SHARE': {
      const ces = num(p.cessionShare);
      if (ces == null) return null;
      let s = `${pct(ces)} ceded`;
      const ev = num(p.eventCap);
      const agg = num(p.aggCap);
      if (ev != null) s += ` · ${amt(ev)} event cap`;
      if (agg != null) s += ` · ${amt(agg)} agg cap`;
      return s + shareSuffix(p);
    }
    case 'SURPLUS_SHARE': {
      const lines = num(p.numLines);
      const ret = num(p.retentionLine);
      if (lines == null || ret == null) return null;
      return `${trim(lines)} lines × ${amt(ret)}` + shareSuffix(p);
    }
    case 'ILW_OPTION': {
      const lim = num(p.limit);
      const trig = num(p.trigger);
      if (lim == null || trig == null) return null;
      const trigType = String(p.triggerType ?? 'BINARY').toUpperCase();
      const typeSuffix =
        trigType === 'PRO_RATA'
          ? ' · Pro-Rata'
          : trigType === 'AGGREGATE'
            ? ' · Agg'
            : trigType === 'SECOND_EVENT'
              ? ' · 2nd Event'
              : '';
      return `${amt(lim)} @ ${trim(trig)}bn industry${typeSuffix}` + shareSuffix(p);
    }
    case 'INDUSTRY_INDEX_SOURCE': {
      const simId = typeof p.simSetId === 'string' ? p.simSetId.trim() : '';
      return simId ? `Industry Loss Run · ${simId}` : 'Industry Loss Run';
    }
    case 'PORTFOLIO_ROLLUP': {
      const asOf = typeof p.asOfDate === 'string' ? p.asOfDate.trim() : '';
      return asOf ? `UNL Portfolio Snapshot · ${asOf}` : 'UNL Portfolio Snapshot';
    }
    case 'CASCADING_TOWER': {
      const layers = (Array.isArray(p.layers) ? p.layers : []).filter((l) => l && typeof l === 'object') as Params[];
      const lims = layers.map((l) => num(l.occLimit));
      const atts = layers.map((l) => num(l.occAttachment));
      if (!layers.length || lims.some((x) => x == null) || atts.some((x) => x == null)) return null;
      const total = (lims as number[]).reduce((a, b) => a + b, 0);
      return `${layers.length} layer${layers.length !== 1 ? 's' : ''} · ${amt(total)} xs ${amt(Math.min(...(atts as number[])))}`;
    }
    case 'REGION_PERIL_FILTER': {
      const parts = [list(p.zones).join('/'), list(p.perils).join('/'), list(p.regionPerils).join(', ')].filter(Boolean);
      if (parts.length) return parts.join(' · ');
      return p.matchNone === true ? 'Matches nothing' : 'All zones & perils';
    }
    case 'EVENT_ORDER_FILTER': {
      const lo = num(p.minOrder);
      if (lo == null) return null;
      const hi = num(p.maxOrder);
      let s =
        hi == null
          ? `${ordinal(lo)}+ events`
          : Math.trunc(hi) === Math.trunc(lo)
            ? `${ordinal(lo)} event`
            : `${ordinal(lo)}–${ordinal(hi)} events`;
      const thr = num(p.minLossThreshold);
      if (thr) s += ` ≥ ${amt(thr)}`;
      return s;
    }
    case 'DATE_WINDOW_FILTER': {
      const a = num(p.startDay);
      const b = num(p.endDay);
      if (a == null || b == null) return null;
      return `Day ${trim(a)}–${trim(b)}`;
    }
    case 'LOSS_SIZE_FILTER': {
      const lo = num(p.minLoss);
      const hi = num(p.maxLoss);
      if (hi != null) return `${amt(lo ?? 0)}–${amt(hi)}`;
      return lo ? `≥ ${amt(lo)}` : 'All loss sizes';
    }
    case 'UPLIFT': {
      const f = num(p.factor);
      if (f == null) return null;
      let s = `×${round2(f).toFixed(2)}`;
      const add = num(p.additiveLoad);
      if (add) s += ` ${add > 0 ? '+' : '−'} ${amt(Math.abs(add))}`;
      return s;
    }
    case 'FX_CONVERSION': {
      // Blank ends mean the loss table's currency and the programme's currency.
      const from = typeof p.fromCurrency === 'string' ? p.fromCurrency.trim().toUpperCase() : '';
      const to = typeof p.toCurrency === 'string' ? p.toCurrency.trim().toUpperCase() : '';
      const rate = num(p.fxRate);
      const ends = `${from || 'Loss table'} → ${to || 'programme currency'}`;
      return rate == null ? `${ends} · plan rate` : `${ends} @ ${trim(rate)}`;
    }
    case 'YELT_OUTPUT':
      return p.view === 'ADJUSTED' ? 'Adjusted' : p.view === 'UNADJUSTED' ? 'Unadjusted' : null;
    case 'PRICING_OUTPUT':
      return p.contractId && typeof p.linkedLabel === 'string' && p.linkedLabel ? p.linkedLabel : null;
    default:
      return null;
  }
}

export function nameFromLabel(label: string): string {
  const l = (label ?? '').trim();
  const idx = l.indexOf(LABEL_SEP);
  if (idx >= 0) return l.slice(0, idx).trim();
  return l.replace(/\s*\([^()]*\)\s*$/, '').trim() || l;
}

export interface StructureTerms {
  limitM: number | null;
  attachmentM: number | null;
  reinstatements: number | null;
  reinstatementPct: number | null;
}

const STRUCTURE_AMOUNT = String.raw`(\d+(?:\.\d+)?)(m|bn)`;
const STRUCTURE_XS = new RegExp(`${STRUCTURE_AMOUNT}\\s+xs\\s+${STRUCTURE_AMOUNT}`, 'i');
const STRUCTURE_REINSTATEMENTS = /\((\d+(?:\.\d+)?)@(\d+(?:\.\d+)?)%\)/;

function amountToMillions(amount: string, unit: string): number {
  const value = Number(amount);
  return unit.toLowerCase() === 'bn' ? value * 1000 : value;
}

/**
 * Industry trigger in billions written in the structure terms after the label separator.
 * A figure in the layer name is not a trigger.
 */
export function industryTriggerBnFromLabel(label: string): number | null {
  const raw = (label ?? '').trim();
  const sep = raw.indexOf(LABEL_SEP);
  if (sep < 0) return null;
  const terms = raw.slice(sep + LABEL_SEP.length);
  const industry = /(\d+(?:\.\d+)?)\s*bn\s+industry/i.exec(terms);
  if (industry) return Number(industry[1]);
  if (!/\bILW\b/i.test(terms)) return null;
  const dollar = /\$(\d+(?:\.\d+)?)\s*b\b/i.exec(terms);
  return dollar ? Number(dollar[1]) : null;
}

/** Limit, retention, and reinstatements written into a layer label by `nodeTerms`. */
export function structureFromLabel(label: string): StructureTerms {
  const raw = (label ?? '').trim();
  const sep = raw.indexOf(LABEL_SEP);
  const terms = sep >= 0 ? raw.slice(sep + LABEL_SEP.length) : raw;
  const xs = STRUCTURE_XS.exec(terms);
  const reinst = STRUCTURE_REINSTATEMENTS.exec(terms);
  return {
    limitM: xs ? amountToMillions(xs[1], xs[2]) : null,
    attachmentM: xs ? amountToMillions(xs[3], xs[4]) : null,
    reinstatements: reinst ? Number(reinst[1]) : null,
    reinstatementPct: reinst ? Number(reinst[2]) : null,
  };
}

/** Structure name with the limit / retention / reinstatement sentence removed. */
export function structureNameFromLabel(label: string): string {
  const raw = (label ?? '').trim();
  const sep = raw.indexOf(LABEL_SEP);
  if (sep >= 0) return raw.slice(0, sep).trim();
  return raw
    .replace(STRUCTURE_XS, ' ')
    .replace(STRUCTURE_REINSTATEMENTS, ' ')
    .replace(/·/g, ' ')
    .replace(/\d+(?:\.\d+)?(?:m|bn)\s+event cap/gi, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

/** "1@100%" when the label carries a reinstatement, otherwise nothing. */
export function formatReinstatements(terms: StructureTerms): string | null {
  if (terms.reinstatements == null) return null;
  const count = trim(terms.reinstatements);
  const pct = trim(terms.reinstatementPct ?? 100);
  return `${count}@${pct}%`;
}

export function labelName(params: Params | undefined, label: string): string {
  const stored = params?.labelName;
  return typeof stored === 'string' ? stored.trim() : nameFromLabel(label);
}

export function composeLabel(name: string, terms: string | null): string {
  const n = (name ?? '').trim();
  if (!terms) return n;
  return n ? `${n}${LABEL_SEP}${terms}` : terms;
}

/** Structure or peril text worth a second line. A repeat of the name is not. */
export function distinctTermsLine(name: string, terms: string | null | undefined): string | null {
  const n = (name ?? '').trim();
  const t = (terms ?? '').replace(/\s+/g, ' ').trim();
  if (!t || t === n || n.includes(t)) return null;
  return t;
}

export const isAutoLabel = (params: Params | undefined) => params?.autoLabel !== false;

/** The label a node should carry given its params; custom or term-less nodes keep their label. */
// Output nodes only carry terms once configured; dropping the configuration drops the terms suffix.
const OPTIONAL_TERM_TYPES = ['YELT_OUTPUT', 'PRICING_OUTPUT'];

export function smartLabel(nodeType: string, params: Params | undefined, label: string): string {
  if (!isAutoLabel(params)) return label;
  const terms = nodeTerms(nodeType, params);
  if (terms == null) {
    if (OPTIONAL_TERM_TYPES.includes(nodeType) && label.includes(LABEL_SEP)) return labelName(params, label) || label;
    return label;
  }
  return composeLabel(labelName(params, label), terms);
}
