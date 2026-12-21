import { useEffect, useId, useState, type ReactNode } from 'react';
import { Background, Handle, Position, ReactFlow, ReactFlowProvider, useReactFlow, type Edge, type Node, type NodeProps } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { ParetoFrontierChart, type FrontierExplorerPoint, type PortfolioMetricsSnapshot } from '../components/OptimizerCharts';
import { PortfolioCompareEpChart } from '../components/PortfolioEpChart';
import { nodeAccent } from '../utils/nodeAccent';
import { PERILS, formatMillions, formatPercent, quoteLayer, severityFactor } from './syntheticBook';
import { useMediaQuery } from './useMedia';
import {
  OPTIMIZER_AIMS,
  OPTIMIZER_MODEL,
  BOOK_INPUTS,
  bookResult,
  evaluateLine,
  round1,
  optimizerDecision,
  optimizerGrid,
  peakLine,
  portfolioCurve,
  portfolioDecision,
  type OptimizerAim,
  type OptimizerPoint,
  type TourScene,
} from './tourDecisions';

const SCENES: readonly { id: TourScene; label: string }[] = [
  { id: 'structuring', label: 'Structuring' },
  { id: 'portfolio', label: 'Portfolio' },
  { id: 'optimizer', label: 'Optimizer' },
];

const WIND = PERILS[0];

function money(value: number): string {
  return `${formatMillions(value)} million`;
}

function useZoom(key: string, reduced: boolean): boolean {
  const [zoomed, setZoomed] = useState(false);
  useEffect(() => {
    if (reduced) {
      setZoomed(false);
      return undefined;
    }
    setZoomed(false);
    const timer = window.setTimeout(() => setZoomed(true), 850);
    return () => window.clearTimeout(timer);
  }, [key, reduced]);
  return zoomed;
}

export function PlatformTour({ reduced }: { reduced: boolean }) {
  const [scene, setScene] = useState<TourScene>('structuring');
  const [paused, setPaused] = useState(reduced);
  const [view, setView] = useState<'UNADJUSTED' | 'ADJUSTED'>('ADJUSTED');
  const [book, setBook] = useState<'gross' | 'net'>('net');
  const [aim, setAim] = useState<OptimizerAim>('tail');
  const baseId = useId();

  useEffect(() => {
    const applyHash = () => {
      const hash = window.location.hash.replace('#', '');
      const next = SCENES.find((item) => item.id === hash.replace('tour-', ''));
      if (next) {
        setScene(next.id);
        setPaused(true);
      }
    };
    applyHash();
    window.addEventListener('hashchange', applyHash);
    return () => window.removeEventListener('hashchange', applyHash);
  }, []);

  useEffect(() => {
    if (reduced || paused) return undefined;
    const timer = window.setInterval(() => {
      setScene((current) => {
        const index = SCENES.findIndex((item) => item.id === current);
        return SCENES[(index + 1) % SCENES.length].id;
      });
    }, 8000);
    return () => window.clearInterval(timer);
  }, [paused, reduced]);

  const structuring = <StructuringStage view={view} onView={setView} reduced={reduced} />;
  const portfolio = <PortfolioStage book={book} onBook={setBook} reduced={reduced} />;
  const optimizer = <OptimizerStage aim={aim} onAim={setAim} reduced={reduced} />;
  const active = scene === 'structuring' ? structuring : scene === 'portfolio' ? portfolio : optimizer;

  if (reduced) {
    return (
      <div className="tour tour-stack">
        <section id="tour-structuring" className="tour-block">{structuring}</section>
        <section id="tour-portfolio" className="tour-block">{portfolio}</section>
        <section id="tour-optimizer" className="tour-block">{optimizer}</section>
      </div>
    );
  }

  return (
    <section
      className="tour"
      id="tour"
      aria-label="Platform tour"
      onPointerEnter={() => setPaused(true)}
      onFocusCapture={() => setPaused(true)}
    >
      <div className="tour-tabs" role="tablist" aria-label="Decisions">
        {SCENES.map((item) => {
          const selected = scene === item.id;
          return (
            <button
              key={item.id}
              id={`tour-${item.id}`}
              type="button"
              role="tab"
              aria-selected={selected}
              aria-controls={`${baseId}-panel`}
              className={selected ? 'is-selected' : undefined}
              onClick={() => {
                setPaused(true);
                setScene(item.id);
              }}
            >
              {item.label}
            </button>
          );
        })}
      </div>
      <div id={`${baseId}-panel`} role="tabpanel" aria-labelledby={`tour-${scene}`} className="tour-panel" data-scene={scene} key={scene}>
        {active}
      </div>
    </section>
  );
}

function Bench({
  section,
  title,
  decision,
  children,
}: {
  section: string;
  title: string;
  decision: string;
  children: ReactNode;
}) {
  return (
    <div className="bench">
      <aside className="bench-side" aria-hidden="true">
        <div className="bench-mark">K</div>
        <p>Underwriting</p>
        <p className={section === 'Structuring' ? 'is-here' : undefined}>Structuring Studio</p>
        <p className={section === 'Portfolio' ? 'is-here' : undefined}>Portfolio Returns</p>
        <p className={section === 'Optimizer' ? 'is-here' : undefined}>Optimizer</p>
      </aside>
      <div className="bench-main">
        <h2>{title}</h2>
        <p className="decision" role="status">{decision}</p>
        {children}
      </div>
    </div>
  );
}

function nodeChrome(nodeType: string, selected: boolean, quiet: boolean): React.CSSProperties {
  const accent = nodeAccent(nodeType);
  const edge = selected ? '#0c2340' : 'var(--border-strong)';
  return {
    borderRadius: 8,
    padding: '8px 12px',
    fontSize: 15,
    fontWeight: selected ? 600 : 500,
    fontFamily: '"IBM Plex Sans", system-ui, sans-serif',
    color: 'var(--text)',
    background: selected ? '#d9e6f5' : 'var(--surface-2)',
    borderTop: `2px solid ${edge}`,
    borderRight: `2px solid ${edge}`,
    borderBottom: `2px solid ${edge}`,
    borderLeft: `4px solid ${accent}`,
    boxShadow: selected ? '0 0 0 4px rgba(23, 55, 98, 0.28)' : '0 8px 18px rgba(12, 35, 64, 0.08)',
    opacity: quiet ? 0.88 : 1,
    transition: 'opacity 200ms cubic-bezier(0.22, 1, 0.36, 1), background-color 200ms cubic-bezier(0.22, 1, 0.36, 1), box-shadow 200ms cubic-bezier(0.22, 1, 0.36, 1)',
    width: 220,
    textAlign: 'left',
  };
}

function StructuringStage({
  view,
  onView,
  reduced,
}: {
  view: 'UNADJUSTED' | 'ADJUSTED';
  onView: (view: 'UNADJUSTED' | 'ADJUSTED') => void;
  reduced: boolean;
}) {
  const quote = quoteLayer(WIND, 40, 160, view);
  const named = view === 'ADJUSTED' ? 'adjusted' : 'unadjusted';
  const [stop, setStop] = useState(reduced ? 2 : 0);
  useEffect(() => {
    if (reduced) {
      setStop(2);
      return undefined;
    }
    setStop(0);
    const timers = GRAPH_STOPS.map((_, index) => window.setTimeout(() => setStop(index), 500 + index * 1100));
    return () => timers.forEach((timer) => window.clearTimeout(timer));
  }, [reduced, view]);
  const focus = GRAPH_STOPS[stop] ?? 'occ';
  return (
    <Bench
      section="Structuring"
      title="Structuring Studio"
      decision={`Quote Northwater Wind occurrence XL on the ${named} catalogue. Expected loss ${money(quote.expectedLoss)}, loss on line ${formatPercent(quote.lossOnLine)}.`}
    >
      <div className="bench-controls" role="group" aria-label="View of risk">
        {(['UNADJUSTED', 'ADJUSTED'] as const).map((option) => (
          <button key={option} type="button" aria-pressed={view === option} onClick={() => onView(option)}>
            {option === 'UNADJUSTED' ? 'Unadjusted' : 'Adjusted'}
          </button>
        ))}
      </div>
      <p className="graph-step" aria-live="polite">{GRAPH_STEP[focus]}</p>
      <div className="tour-graph">
        <StructuringCanvas view={view} reduced={reduced} focus={focus} />
      </div>
      <p className="bench-note">
        Adjusted multiplies ground-up loss by growth 1.08, insurance-to-value 1.05, and loss-adjustment expense 1.04.
        The severity factor is {severityFactor('ADJUSTED').toFixed(3)}. The layer terms do not change.
      </p>
    </Bench>
  );
}

const GRAPH_STOPS = ['src', 'uplift', 'occ', 'quote'] as const;

const GRAPH_STEP: Record<(typeof GRAPH_STOPS)[number], string> = {
  src: 'Following the ground-up severity',
  uplift: 'Following the severity loads',
  occ: 'Following the occurrence layer',
  quote: 'Following the pricing output',
};

function TourNode({ data }: NodeProps) {
  return (
    <>
      <Handle type="target" id="left" position={Position.Left} />
      <Handle type="target" id="top" position={Position.Top} />
      <Handle type="source" id="right" position={Position.Right} />
      <Handle type="source" id="bottom" position={Position.Bottom} />
      {data.label as ReactNode}
    </>
  );
}

const TOUR_NODE_TYPES = { tour: TourNode };

function StructuringCanvas({
  view,
  reduced,
  focus,
}: {
  view: 'UNADJUSTED' | 'ADJUSTED';
  reduced: boolean;
  focus: string;
}) {
  const compact = useMediaQuery('(max-width: 720px)');
  const unadjusted = quoteLayer(WIND, 40, 160, 'UNADJUSTED');
  const adjusted = quoteLayer(WIND, 40, 160, 'ADJUSTED');
  const quiet = (id: string) => !reduced && focus !== id;
  const figure = (unadj: string, adj: string) => (
    <div style={{ marginTop: 4, fontWeight: 400 }}>
      <div style={{ fontWeight: view === 'UNADJUSTED' ? 700 : 500 }}>Unadj {unadj}</div>
      <div style={{ fontWeight: view === 'ADJUSTED' ? 700 : 500 }}>Adj {adj}</div>
    </div>
  );
  if (compact) {
    return (
      <div className="tour-graph-compact" aria-label="Structuring graph for a synthetic occurrence layer">
        <article>
          <strong>Northwater Wind</strong>
          <span>Ground-up severity</span>
        </article>
        <svg className="tour-wires" viewBox="0 0 320 36" aria-hidden="true">
          <path d="M160 0 V12 H80 V36" />
          <path d="M160 0 V12 H240 V36" />
          <text x="80" y="28" textAnchor="middle">adjusted</text>
          <text x="240" y="28" textAnchor="middle">unadjusted</text>
        </svg>
        <div className="tour-branch">
          <article className="is-uplift">
            <strong>Growth, ITV, LAE</strong>
            <span>Unadj 1.000 · Adj {severityFactor('ADJUSTED').toFixed(3)}</span>
          </article>
          <article className="is-occ">
            <strong>Occurrence XL 160 xs 40</strong>
            <span>Unadj {money(unadjusted.expectedLoss)} · Adj {money(adjusted.expectedLoss)}</span>
          </article>
        </div>
        <svg className="tour-wires" viewBox="0 0 320 28" aria-hidden="true">
          <path d="M80 0 V14 H240 V0" />
          <path d="M240 14 V28" />
        </svg>
        <article className="is-quote">
          <strong>Pricing output</strong>
          <span>Loss on line · Unadj {formatPercent(unadjusted.lossOnLine)} · Adj {formatPercent(adjusted.lossOnLine)}</span>
        </article>
      </div>
    );
  }
  const nodes: Node[] = [
    {
      id: 'src',
      type: 'tour',
      position: { x: 8, y: 128 },
      style: nodeChrome('LOSS_SOURCE', focus === 'src', quiet('src')),
      data: { label: <div><div>Northwater Wind</div><div style={{ marginTop: 4, fontWeight: 400 }}>Ground-up severity</div></div> },
    },
    {
      id: 'uplift',
      type: 'tour',
      position: { x: 292, y: 8 },
      style: nodeChrome('UPLIFT', focus === 'uplift', quiet('uplift')),
      data: { label: <div><div>Growth, ITV, LAE</div>{figure('1.000', severityFactor('ADJUSTED').toFixed(3))}</div> },
    },
    {
      id: 'occ',
      type: 'tour',
      position: { x: 292, y: 214 },
      style: nodeChrome('OCC_XL', focus === 'occ', quiet('occ')),
      data: {
        label: (
          <div>
            <div>Occurrence XL 160 xs 40</div>
            {figure(money(unadjusted.expectedLoss), money(adjusted.expectedLoss))}
          </div>
        ),
      },
    },
    {
      id: 'quote',
      type: 'tour',
      position: { x: 572, y: 128 },
      style: { ...nodeChrome('PRICING_OUTPUT', focus === 'quote', quiet('quote')), width: 248 },
      data: {
        label: (
          <div>
            <div>Pricing output</div>
            <div style={{ marginTop: 4, fontWeight: 400 }}>Loss on line</div>
            {figure(formatPercent(unadjusted.lossOnLine), formatPercent(adjusted.lossOnLine))}
          </div>
        ),
      },
    },
  ];
  const labelStyle = { fill: '#0c2340', fontSize: 12, fontWeight: 600 };
  const labelBgStyle = { fill: '#f6f9fc', fillOpacity: 0.96 };
  const edges: Edge[] = [
    { id: 'e1', type: 'smoothstep', source: 'src', target: 'uplift', sourceHandle: 'right', targetHandle: 'left', label: 'adjusted', labelStyle, labelBgStyle, labelBgPadding: [6, 8], style: { stroke: view === 'ADJUSTED' ? 'var(--accent)' : 'var(--text-muted)', strokeWidth: view === 'ADJUSTED' ? 2.5 : 1.5 } },
    { id: 'e2', type: 'smoothstep', source: 'uplift', target: 'occ', sourceHandle: 'bottom', targetHandle: 'top', style: { stroke: view === 'ADJUSTED' ? 'var(--accent)' : 'var(--text-muted)', strokeWidth: view === 'ADJUSTED' ? 2.5 : 1.5 } },
    { id: 'e3', type: 'smoothstep', source: 'src', target: 'occ', sourceHandle: 'right', targetHandle: 'left', label: 'unadjusted', labelStyle, labelBgStyle, labelBgPadding: [6, 8], style: { stroke: view === 'UNADJUSTED' ? 'var(--accent)' : 'var(--text-muted)', strokeWidth: view === 'UNADJUSTED' ? 2.5 : 1.5 } },
    { id: 'e4', type: 'smoothstep', source: 'occ', target: 'quote', sourceHandle: 'right', targetHandle: 'left', style: { stroke: 'var(--accent)', strokeWidth: 2.5 } },
  ];
  return (
    <ReactFlowProvider>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={TOUR_NODE_TYPES}
        fitView
        fitViewOptions={{ padding: 0.18, minZoom: 0.15, maxZoom: 1.25 }}
        minZoom={0.15}
        maxZoom={1.25}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        panOnDrag={false}
        zoomOnScroll={false}
        zoomOnPinch={false}
        zoomOnDoubleClick={false}
        proOptions={{ hideAttribution: true }}
        aria-label="Structuring graph for a synthetic occurrence layer"
      >
        <Background color="#c5d4e0" gap={22} />
        <GraphGuide reduced={reduced} />
      </ReactFlow>
    </ReactFlowProvider>
  );
}

function GraphGuide({ reduced }: { reduced: boolean }) {
  const { fitView } = useReactFlow();
  useEffect(() => {
    const fit = (duration: number) => {
      void fitView({ padding: 0.28, duration });
    };
    const frame = window.requestAnimationFrame(() => fit(reduced ? 0 : 640));
    const later = window.setTimeout(() => fit(0), 420);
    return () => {
      window.cancelAnimationFrame(frame);
      window.clearTimeout(later);
    };
  }, [reduced, fitView]);
  return null;
}

function PortfolioStage({
  book,
  onBook,
  reduced,
}: {
  book: 'gross' | 'net';
  onBook: (book: 'gross' | 'net') => void;
  reduced: boolean;
}) {
  const result = bookResult();
  const zoomed = useZoom(book, reduced);
  return (
    <Bench
      section="Portfolio"
      title="Portfolio Returns"
      decision={portfolioDecision()}
    >
      <div className="bench-controls" role="group" aria-label="Book view">
        {([result.gross, result.net]).map((side) => (
          <button key={side.id} type="button" aria-pressed={book === side.id} onClick={() => onBook(side.id)}>
            {side.label}
          </button>
        ))}
      </div>
      <div className={zoomed ? 'tour-lens is-guided' : 'tour-lens'}>
        <PortfolioCompareEpChart
          epDeltas={portfolioCurve()}
          labelA="With hedges"
          labelB="Without hedges"
          curveMode="aep_tvar"
          currency="USD"
        />
        <span className="tail-marker" aria-hidden="true" />
      </div>
      <p className="bench-note">
        Northwater 2027. Return is expected profit divided by the 1-in-250 AEP TVaR on this chart:
        {' '}{roundLabel(result.gross)} without hedges, {roundLabel(result.net)} with hedges.
        Profit falls by the premium. The cap takes {BOOK_INPUTS.tailCap} million off the tail from the 1-in-100 outward.
      </p>
    </Bench>
  );
}

function roundLabel(side: { profit: number; tvar250: number; returnOnTail: number }): string {
  return `${side.profit.toFixed(1)} / ${side.tvar250} is ${round1(side.returnOnTail * 100).toFixed(1)} percent`;
}

function OptimizerStage({
  aim,
  onAim,
  reduced,
}: {
  aim: OptimizerAim;
  onAim: (aim: OptimizerAim) => void;
  reduced: boolean;
}) {
  const built = buildFrontier(aim);
  const [picked, setPicked] = useState<number | null>(null);
  useEffect(() => setPicked(null), [aim]);
  const selected = picked ?? built.selected;
  const point = built.rows[selected] ?? built.rows[built.selected];
  const recommendation = peakLine(aim);
  const decision = picked == null
    ? optimizerDecision(aim)
    : `Inspecting ${point.line} percent. Expected profit ${point.profit.toFixed(1)} million, return on the 1-in-250 tail ${(point.perTail * 100).toFixed(1)} percent. The recommendation stays ${recommendation.line} percent, and the signed line stays ${OPTIMIZER_MODEL.signedLine} percent.`;
  return (
    <Bench
      section="Optimizer"
      title="Optimizer"
      decision={decision}
    >
      <div className="bench-controls" role="group" aria-label="Objective">
        {OPTIMIZER_AIMS.map((item) => (
          <button key={item.id} type="button" aria-pressed={aim === item.id} onClick={() => onAim(item.id)}>
            {item.label}
          </button>
        ))}
      </div>
      <div className="tour-lens">
        <div>
          <ParetoFrontierChart
            initial={built.initial}
            frontier={built.points}
            selectedIndex={selected}
            xKey={built.xKey}
            yKey={built.yKey}
            showTangent={aim === 'profit'}
            markedPeak={built.points[built.selected]}
            markedPeakLabel={OPTIMIZER_AIMS.find((item) => item.id === aim)?.label}
            onSelectPoint={setPicked}
          />
        </div>
      </div>
      <p className="bench-note">
        Each point is a line from 8 to 100 percent of the {OPTIMIZER_MODEL.limit} million limit.
        Profit, tail, and collateral come from one participation model, and the star is the peak of the objective.
        The diamond is the signed {OPTIMIZER_MODEL.signedLine} percent line.
      </p>
    </Bench>
  );
}

function snapshot(point: OptimizerPoint): PortfolioMetricsSnapshot {
  const ratio = point.perTail;
  return {
    expectedProfitM: point.profit,
    meanRocPct: point.collateralReturn * 100,
    returnOnCollateralPct: point.collateralReturn * 100,
    deployedCollateralM: point.collateral,
    grossPremiumM: point.premium,
    netPremiumM: point.premium,
    expectedLossM: point.expectedLoss,
    elCapitalRatio: point.collateral > 0 ? point.expectedLoss / point.collateral : 0,
    riskRewardRatio: ratio,
    returnToTvar100: point.profit / (point.tail * 0.68),
    returnToTvar250: ratio,
    returnToTvar500: point.profit / (point.tail * 1.22),
    returnToTvar1000: point.profit / (point.tail * 1.4),
    tvar50M: point.tail * 0.42,
    tvar100M: point.tail * 0.68,
    tvar250M: point.tail,
    tvar500M: point.tail * 1.22,
    tvar1000M: point.tail * 1.4,
    var100M: point.tail * 0.5,
    var250M: point.tail * 0.74,
  };
}

function buildFrontier(aim: OptimizerAim): {
  points: FrontierExplorerPoint[];
  rows: OptimizerPoint[];
  selected: number;
  initial: PortfolioMetricsSnapshot;
  xKey: 'tvar250M' | 'deployedCollateralM';
  yKey: 'expectedProfitM' | 'returnToTvar250' | 'returnOnCollateralPct';
} {
  const lines: number[] = [];
  for (let line = 12; line <= 100; line += 4) lines.push(line);
  const peak = peakLine(aim, optimizerGrid()).line;
  if (!lines.includes(peak)) lines.push(peak);
  lines.sort((a, b) => a - b);
  const rows = lines.map((line) => evaluateLine(line));
  const points: FrontierExplorerPoint[] = rows.map((row, index) => ({
    pointIndex: index,
    targetTvar250M: row.tail,
    status: 'Optimal',
    solver: 'synthetic',
    metrics: snapshot(row),
    layers: [],
    constraints: [],
    returnPeriodContributions: [],
  }));
  return {
    points,
    rows,
    selected: rows.findIndex((row) => row.line === peak),
    initial: snapshot(evaluateLine(OPTIMIZER_MODEL.signedLine)),
    xKey: aim === 'collateral' ? 'deployedCollateralM' : 'tvar250M',
    yKey: aim === 'profit' ? 'expectedProfitM' : aim === 'tail' ? 'returnToTvar250' : 'returnOnCollateralPct',
  };
}
