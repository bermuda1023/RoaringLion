import { useEffect, useId, useState, type ReactNode } from 'react';
import { PERILS, formatMillions, formatPercent, quoteLayer, type LayerQuote } from './syntheticBook';
import {
  HEDGE_PREMIUM,
  OPTIMIZER_AIMS,
  OPTIMIZER_ROWS,
  PORTFOLIO,
  PORTFOLIO_CURVE,
  portfolioDecision,
  type OptimizerAim,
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
    }, 7000);
    return () => window.clearInterval(timer);
  }, [paused, reduced]);

  const unadjusted = quoteLayer(WIND, 40, 160, 'UNADJUSTED');
  const adjusted = quoteLayer(WIND, 40, 160, 'ADJUSTED');
  const quote = view === 'ADJUSTED' ? adjusted : unadjusted;
  const aimSpec = OPTIMIZER_AIMS.find((item) => item.id === aim) ?? OPTIMIZER_AIMS[1];
  const chosen = OPTIMIZER_ROWS.find((row) => row.line === aimSpec.pick) ?? OPTIMIZER_ROWS[1];

  const structuring = (
    <StructuringPanel
      view={view}
      onView={setView}
      unadjusted={unadjusted}
      adjusted={adjusted}
    />
  );
  const portfolio = <PortfolioPanel book={book} onBook={setBook} />;
  const optimizer = (
    <OptimizerPanel aim={aim} onAim={setAim} because={aimSpec.because} chosenLine={chosen.line} chosenProfit={chosen.profit} />
  );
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
      <div
        id={`${baseId}-panel`}
        role="tabpanel"
        aria-labelledby={`tour-${scene}`}
        className="tour-panel"
        data-scene={scene}
        key={scene}
      >
        {active}
      </div>
    </section>
  );
}

function Bench({
  section,
  crumb,
  title,
  decision,
  children,
}: {
  section: string;
  crumb: string;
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
        <p className="bench-crumb">{crumb}</p>
        <h2>{title}</h2>
        <p className="decision" role="status">{decision}</p>
        {children}
      </div>
    </div>
  );
}

function payLabel(loss: number): string {
  return loss >= 159.95 ? 'Exhausted' : money(loss);
}

function StructuringPanel({
  view,
  onView,
  unadjusted,
  adjusted,
}: {
  view: 'UNADJUSTED' | 'ADJUSTED';
  onView: (view: 'UNADJUSTED' | 'ADJUSTED') => void;
  unadjusted: LayerQuote;
  adjusted: LayerQuote;
}) {
  const quote = view === 'ADJUSTED' ? adjusted : unadjusted;
  const quoted = view === 'ADJUSTED' ? 'adjusted' : 'unadjusted';
  return (
    <Bench
      section="Structuring"
      crumb="Underwriting / Structuring Studio"
      title="Structuring Studio"
      decision={`Quote Northwater Wind occurrence XL on the ${quoted} catalogue. Expected loss ${money(quote.expectedLoss)}, rate on line ${formatPercent(quote.rateOnLine)}.`}
    >
      <div className="bench-controls" role="group" aria-label="View of risk">
        {(['UNADJUSTED', 'ADJUSTED'] as const).map((option) => (
          <button key={option} type="button" aria-pressed={view === option} onClick={() => onView(option)}>
            {option === 'UNADJUSTED' ? 'Unadjusted' : 'Adjusted'}
          </button>
        ))}
      </div>
      <table className="bench-table">
        <caption>Occurrence layer, 40 million attachment, 160 million limit, one reinstatement.</caption>
        <thead>
          <tr>
            <th scope="col">Figure</th>
            <th scope="col">Unadjusted</th>
            <th scope="col">Adjusted</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <th scope="row">Expected loss</th>
            <td className={view === 'UNADJUSTED' ? 'is-quoted' : undefined}>{money(unadjusted.expectedLoss)}</td>
            <td className={view === 'ADJUSTED' ? 'is-quoted' : undefined}>{money(adjusted.expectedLoss)}</td>
          </tr>
          <tr>
            <th scope="row">Rate on line</th>
            <td className={view === 'UNADJUSTED' ? 'is-quoted' : undefined}>{formatPercent(unadjusted.rateOnLine)}</td>
            <td className={view === 'ADJUSTED' ? 'is-quoted' : undefined}>{formatPercent(adjusted.rateOnLine)}</td>
          </tr>
          <tr>
            <th scope="row">1-in-100</th>
            <td className={view === 'UNADJUSTED' ? 'is-quoted' : undefined}>{payLabel(unadjusted.lossAt100)}</td>
            <td className={view === 'ADJUSTED' ? 'is-quoted' : undefined}>{payLabel(adjusted.lossAt100)}</td>
          </tr>
          <tr>
            <th scope="row">1-in-250</th>
            <td className={view === 'UNADJUSTED' ? 'is-quoted' : undefined}>{payLabel(unadjusted.lossAt250)}</td>
            <td className={view === 'ADJUSTED' ? 'is-quoted' : undefined}>{payLabel(adjusted.lossAt250)}</td>
          </tr>
        </tbody>
      </table>
      <p className="bench-note">
        Adjusted multiplies ground-up loss by growth 1.08, insurance-to-value 1.05, and loss-adjustment expense 1.04.
        The severity factor is 1.179. The layer terms do not change.
      </p>
    </Bench>
  );
}

function PortfolioPanel({ book, onBook }: { book: 'gross' | 'net'; onBook: (book: 'gross' | 'net') => void }) {
  const gross = PORTFOLIO[0];
  const net = PORTFOLIO[1];
  const peak = Math.max(...PORTFOLIO_CURVE.map((point) => point.gross));
  const pathFor = (key: 'gross' | 'net') =>
    PORTFOLIO_CURVE.map((point, index) => {
      const x = 28 + (index / (PORTFOLIO_CURVE.length - 1)) * 250;
      const y = 132 - (point[key] / peak) * 108;
      return `${index === 0 ? 'M' : 'L'} ${x.toFixed(1)} ${y.toFixed(1)}`;
    }).join(' ');

  return (
    <Bench
      section="Portfolio"
      crumb="Portfolio / Portfolio Returns"
      title="Portfolio Returns"
      decision={portfolioDecision()}
    >
      <div className="bench-controls" role="group" aria-label="Book view">
        {PORTFOLIO.map((side) => (
          <button key={side.id} type="button" aria-pressed={book === side.id} onClick={() => onBook(side.id)}>
            {side.label}
          </button>
        ))}
      </div>
      <div className="bench-split">
      <table className="bench-table">
        <caption>Northwater 2027, synthetic book. Tail return is expected profit divided by 1-in-250 TVaR.</caption>
        <thead>
          <tr>
            <th scope="col">Figure</th>
            <th scope="col">Without hedges</th>
            <th scope="col">With hedges</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <th scope="row">1-in-250 TVaR</th>
            <td className={book === 'gross' ? 'is-quoted' : undefined}>{money(gross.tvar)}</td>
            <td className={book === 'net' ? 'is-quoted' : undefined}>{money(net.tvar)}</td>
          </tr>
          <tr>
            <th scope="row">Return on that tail</th>
            <td className={book === 'gross' ? 'is-quoted' : undefined}>{gross.returnOnTail.toFixed(1)} percent</td>
            <td className={book === 'net' ? 'is-quoted' : undefined}>{net.returnOnTail.toFixed(1)} percent</td>
          </tr>
          <tr>
            <th scope="row">Expected profit</th>
            <td>{money(gross.profit)}</td>
            <td>{money(net.profit)}</td>
          </tr>
          <tr>
            <th scope="row">Hedge premium</th>
            <td>0</td>
            <td>{money(HEDGE_PREMIUM)}</td>
          </tr>
        </tbody>
      </table>
      <div>
      <svg className="tail-chart" viewBox="0 0 300 148" role="img" aria-label="Occurrence loss by return period. Navy is without hedges. Teal is with hedges.">
        <path className={book === 'gross' ? 'is-focus' : undefined} d={pathFor('gross')} fill="none" stroke="#0c2340" strokeWidth="2.5" />
        <path className={book === 'net' ? 'is-focus' : undefined} d={pathFor('net')} fill="none" stroke="#0f766e" strokeWidth="2.5" />
      </svg>
      <div className="chart-ticks" aria-hidden="true">
        {PORTFOLIO_CURVE.map((point) => (
          <span key={point.period}>{point.period}</span>
        ))}
      </div>
      <p className="bench-note">Return period, 1 in N. Losses in USD millions. Navy is without hedges. Teal is with hedges.</p>
      </div>
      </div>
    </Bench>
  );
}

function OptimizerPanel({
  aim,
  onAim,
  because,
  chosenLine,
  chosenProfit,
}: {
  aim: OptimizerAim;
  onAim: (aim: OptimizerAim) => void;
  because: string;
  chosenLine: number;
  chosenProfit: number;
}) {
  return (
    <Bench
      section="Optimizer"
      crumb="Optimizer / Results"
      title="Optimizer"
      decision={`Recommend ${chosenLine} percent of the 160 million limit, about ${money((160 * chosenLine) / 100)} of limit. Expected profit ${money(chosenProfit)}.`}
    >
      <div className="bench-controls" role="group" aria-label="Objective">
        {OPTIMIZER_AIMS.map((item) => (
          <button key={item.id} type="button" aria-pressed={aim === item.id} onClick={() => onAim(item.id)}>
            {item.label}
          </button>
        ))}
      </div>
      <table className="bench-table">
        <caption>Synthetic frontier for one occurrence layer. The signed line is 100 percent and is not rewritten.</caption>
        <thead>
          <tr>
            <th scope="col">Line</th>
            <th scope="col">Profit</th>
            <th scope="col">1-in-250 tail</th>
            <th scope="col">Profit per tail</th>
            <th scope="col">Collateral return</th>
          </tr>
        </thead>
        <tbody>
          {OPTIMIZER_ROWS.map((row) => (
            <tr key={row.line} className={row.line === chosenLine ? 'is-pick' : undefined}>
              <th scope="row">{row.line} percent</th>
              <td>{money(row.profit)}</td>
              <td>{money(row.tail)}</td>
              <td>{row.perTail.toFixed(3)}</td>
              <td>{row.collateral.toFixed(1)} percent</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="bench-note">{because}</p>
    </Bench>
  );
}
