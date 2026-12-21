import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ExposureFigure } from './ExposureFigure';
import { MathModels } from './MathModels';
import { PlatformTour } from './PlatformTour';
import { SyntheticDemo } from './SyntheticDemo';
import { PERILS, formatMillions, formatPercent, quoteLayer, severityFactor } from './syntheticBook';
import {
  OPTIMIZER_MODEL,
  evaluateLine,
  peakLine,
  portfolioCurve,
} from './tourDecisions';
import { usePrefersReducedMotion } from './useMedia';
import './marketing.css';

const PLATFORM = [
  {
    title: 'Price the layer',
    items: [
      { href: '/structuring', name: 'Structuring Studio', text: 'Build occurrence and aggregate layers on a graph and read both views of risk.' },
      { href: '/burn', name: 'Burn and Claims', text: 'Fit experience to historical claims and blend it into the layer when you choose.' },
      { href: '/simulations', name: 'Simulation Sets', text: 'Hold the event-loss tables the structuring graph prices.' },
    ],
  },
  {
    title: 'Read the book',
    items: [
      { href: '/exposuremap', name: 'Exposure and Map', text: 'Stress a deal or the book against wind fields and aggregated exposure.' },
      { href: '/portfolio', name: 'Portfolio Returns', text: 'Read occurrence and aggregate tails and the capital each deal adds.' },
      { href: '/retro', name: 'Retro and Scenarios', text: 'Price a hedge on the portfolio and compare gross to net.' },
    ],
  },
  {
    title: 'Place and review',
    items: [
      { href: '/contracts', name: 'Programs', text: 'Keep treaty, industry-loss warranty, and retro dossiers in one ledger.' },
      { href: '/submissions', name: 'Submissions', text: 'Review a draft from a drop-in, an email, or a watched folder before it is written.' },
      { href: '/models', name: 'Models and Operations', text: 'Run model jobs and keep exposure sync next to the contract.' },
    ],
  },
  {
    title: 'Choose the year',
    items: [
      { href: '/optimizer', name: 'Optimizer', text: 'Search line size for profit, tail return, collateral return, or volatility.' },
      { href: '/planning', name: 'Business Planning', text: 'Roll the book to a pro-forma date with rate change, line scaling, and layer edits.' },
      { href: '/audit', name: 'Audit and Benchmarks', text: 'Trace each figure to the run that produced it.' },
    ],
  },
] as const;

function KrakenMark() {
  return (
    <svg className="mark" viewBox="0 0 36 36" aria-hidden="true">
      <rect width="36" height="36" rx="8" fill="#0c2340" />
      <path d="M12 9.5v17M12 18l9.5-8.5M12 18l9.5 8.5" fill="none" stroke="#f7fafc" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function StructuringFigure() {
  const wind = PERILS[0];
  const unadjusted = quoteLayer(wind, 40, 160, 'UNADJUSTED');
  const adjusted = quoteLayer(wind, 40, 160, 'ADJUSTED');
  const node = (x: number, y: number, w: number, title: string, detail: string, accent: string, compact = false) => (
    <g key={`${title}-${x}-${y}`}>
      <rect x={x} y={y} width={w} height="58" fill="#f7fafc" stroke="#c5d4e0" />
      <rect x={x} y={y} width="4" height="58" fill={accent} />
      <text x={x + (compact ? 10 : 14)} y={y + 24} fill="#0c2340" fontSize={compact ? 13 : 15} fontWeight="700" fontFamily="IBM Plex Sans, system-ui, sans-serif">
        {title}
      </text>
      <text x={x + (compact ? 10 : 14)} y={y + 44} fill="#3d5568" fontSize={compact ? 13 : 14} fontWeight="500" fontFamily="IBM Plex Sans, system-ui, sans-serif">
        {detail}
      </text>
    </g>
  );

  const flowLabel = 'Ground-up severity feeds severity loads on the adjusted path, and both layers directly on the unadjusted path. Severity loads feed the occurrence layer and the aggregate layer. Both layers feed the pricing output.';
  const label = (x: number, y: number, text: string) => (
    <g key={text}>
      <rect x={x} y={y - 13} width={text.length * 6.4 + 8} height="18" fill="#eef4f8" />
      <text x={x + 4} y={y} fill="#3d5568" fontSize="12" fontWeight="650" fontFamily="IBM Plex Sans, system-ui, sans-serif">
        {text}
      </text>
    </g>
  );

  return (
    <figure className="fig fig-studio" aria-label="Structuring graph from ground-up severity through loads and both layers to the price">
      <div className="studio-chrome">
        <span>Structuring Studio</span>
        <span>Occurrence and aggregate</span>
      </div>
      <svg className="fig-svg studio-svg studio-svg-wide" viewBox="0 0 720 400" role="img" aria-label={flowLabel}>
        <defs>
          <pattern id="studio-dots" width="18" height="18" patternUnits="userSpaceOnUse">
            <circle cx="1" cy="1" r="0.9" fill="rgba(12, 35, 64, 0.16)" />
          </pattern>
          <marker id="studio-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M0 0 L10 5 L0 10 Z" fill="#5d7386" />
          </marker>
        </defs>
        <rect width="720" height="400" fill="#eef4f8" />
        <rect width="720" height="400" fill="url(#studio-dots)" />
        <g fill="none" stroke="#5d7386" strokeWidth="1.7" markerEnd="url(#studio-arrow)">
          <path d="M182 168 C 201 168, 201 43, 220 43" />
          <path d="M396 41 C 416 41, 520 54, 534 78" />
          <path d="M396 26 H656 V221 H632" />
          <path d="M632 107 H688 V343 H632" />
          <path d="M534 250 V314" />
        </g>
        <g fill="none" stroke="#6d8498" strokeWidth="1.7" strokeDasharray="5 4" markerEnd="url(#studio-arrow)">
          <path d="M182 178 C 280 178, 350 112, 436 112" />
          <path d="M182 198 C 280 198, 350 221, 436 221" />
        </g>
        {label(186, 118, 'adjusted')}
        {label(248, 186, 'unadjusted')}
        {node(14, 150, 168, 'Ground-up severity', 'Windstorm catalogue', '#6e9cd4')}
        {node(220, 14, 176, 'Severity loads', `Factor ${severityFactor('ADJUSTED').toFixed(3)}`, '#90939b')}
        {node(436, 78, 196, 'Occurrence layer', '160 xs 40', '#d4899e')}
        {node(436, 192, 196, 'Aggregate layer', 'Same graph, second view', '#d4899e')}
        {node(220, 314, 412, 'Pricing output', `Loss on line ${formatPercent(adjusted.lossOnLine)}`, '#5bb49f')}
      </svg>
      <svg className="fig-svg studio-svg studio-svg-narrow" viewBox="0 0 360 448" role="img" aria-label={flowLabel}>
        <defs>
          <pattern id="studio-dots-narrow" width="18" height="18" patternUnits="userSpaceOnUse">
            <circle cx="1" cy="1" r="0.9" fill="rgba(12, 35, 64, 0.16)" />
          </pattern>
          <marker id="studio-arrow-narrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M0 0 L10 5 L0 10 Z" fill="#5d7386" />
          </marker>
        </defs>
        <rect width="360" height="448" fill="#eef4f8" />
        <rect width="360" height="448" fill="url(#studio-dots-narrow)" />
        <g fill="none" stroke="#5d7386" strokeWidth="1.7" markerEnd="url(#studio-arrow-narrow)">
          <path d="M180 74 V116" />
          <path d="M140 174 V190 H86 V222" />
          <path d="M220 174 V190 H274 V222" />
          <path d="M86 280 V318 H180 V348" />
          <path d="M274 280 V318 H180 V348" />
        </g>
        <g fill="none" stroke="#6d8498" strokeWidth="1.7" strokeDasharray="5 4" markerEnd="url(#studio-arrow-narrow)">
          <path d="M48 37 H10 V251 H16" />
          <path d="M312 37 H350 V251 H344" />
        </g>
        {label(188, 100, 'adjusted')}
        {label(132, 210, 'unadjusted')}
        {node(48, 16, 264, 'Ground-up severity', 'Windstorm catalogue', '#6e9cd4')}
        {node(70, 116, 220, 'Severity loads', `Factor ${severityFactor('ADJUSTED').toFixed(3)}`, '#90939b')}
        {node(16, 222, 158, 'Occurrence', '160 xs 40', '#d4899e', true)}
        {node(186, 222, 158, 'Aggregate', 'Second view', '#d4899e', true)}
        {node(48, 348, 264, 'Pricing output', `Loss on line ${formatPercent(adjusted.lossOnLine)}`, '#5bb49f')}
      </svg>
      <div className="studio-readout">
        <div>
          <span>Unadjusted expected loss</span>
          <strong>{formatMillions(unadjusted.expectedLoss)} million</strong>
        </div>
        <div>
          <span>Adjusted expected loss</span>
          <strong>{formatMillions(adjusted.expectedLoss)} million</strong>
        </div>
        <div>
          <span>Synthetic example</span>
          <strong>Nothing is saved</strong>
        </div>
      </div>
    </figure>
  );
}

function curvePath(points: { x: number; y: number }[]): string {
  return points.map((point, index) => `${index === 0 ? 'M' : 'L'}${point.x.toFixed(1)} ${point.y.toFixed(1)}`).join(' ');
}

function PortfolioFigure() {
  const curve = portfolioCurve();
  const width = 640;
  const height = 340;
  const left = 58;
  const right = 612;
  const top = 28;
  const bottom = 268;
  const maxLoss = Math.max(...curve.map((point) => point.aepB)) * 1.12;
  const xAt = (period: number) => {
    const start = Math.log(10);
    const end = Math.log(500);
    return left + ((Math.log(period) - start) / (end - start)) * (right - left);
  };
  const yAt = (loss: number) => bottom - (loss / maxLoss) * (bottom - top);
  const aggregate = curve.map((point) => ({ x: xAt(point.returnPeriod), y: yAt(point.aepB) }));
  const occurrence = curve.map((point) => ({ x: xAt(point.returnPeriod), y: yAt(point.oepB) }));
  const hedged = curve.map((point) => ({ x: xAt(point.returnPeriod), y: yAt(point.aepA) }));
  const area = `${curvePath(aggregate)} L${aggregate[aggregate.length - 1].x.toFixed(1)} ${bottom} L${aggregate[0].x.toFixed(1)} ${bottom} Z`;

  return (
    <figure className="fig fig-curves" aria-label="Occurrence, aggregate, and hedged exceedance curves">
      <div className="studio-chrome">
        <span>Portfolio Returns</span>
        <span>Synthetic book</span>
      </div>
      <svg className="fig-svg" viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
        <rect width={width} height={height} fill="#f4f8fb" />
        <rect x={xAt(100)} y={top} width={right - xAt(100)} height={bottom - top} fill="rgba(12, 35, 64, 0.05)" />
        {[0.25, 0.5, 0.75, 1].map((tick) => (
          <g key={tick}>
            <path d={`M${left} ${yAt(maxLoss * tick)} H${right}`} fill="none" stroke="#d5e2ec" />
            <text x={left - 8} y={yAt(maxLoss * tick) + 4} textAnchor="end" fill="#3d5568" fontSize="12" fontFamily="IBM Plex Sans, system-ui, sans-serif">
              {formatMillions(maxLoss * tick)}
            </text>
          </g>
        ))}
        <path d={`M${left} ${top} V${bottom} H${right}`} fill="none" stroke="#8aa0b3" strokeWidth="1.25" />
        <path d={area} fill="rgba(12, 35, 64, 0.08)" />
        <path d={curvePath(aggregate)} fill="none" stroke="#0c2340" strokeWidth="2.6" />
        <path d={curvePath(occurrence)} fill="none" stroke="#c46b86" strokeWidth="2.4" />
        <path d={curvePath(hedged)} fill="none" stroke="#3d9a86" strokeWidth="2.4" strokeDasharray="7 5" />
        {curve.map((point) => (
          <text key={point.returnPeriod} x={xAt(point.returnPeriod)} y="292" textAnchor="middle" fill="#3d5568" fontSize="13" fontFamily="IBM Plex Sans, system-ui, sans-serif">
            1-in-{point.returnPeriod}
          </text>
        ))}
      </svg>
      <p className="fig-caption">
        1-in-250 aggregate exceedance {(curve.find((point) => point.returnPeriod === 250)?.aepB ?? 0).toFixed(1)} million, {(curve.find((point) => point.returnPeriod === 250)?.aepA ?? 0).toFixed(1)} with hedges. Axis labels are loss in millions.
      </p>
      <div className="fig-meta">
        <span className="swatch swatch-agg">Aggregate</span>
        <span className="swatch swatch-occ">Occurrence</span>
        <span className="swatch swatch-hedge">Hedged aggregate</span>
        <span className="fig-axis">Exceedance loss against return period</span>
      </div>
    </figure>
  );
}

function OptimizerFigure() {
  const peak = peakLine('tail');
  const signed = evaluateLine(OPTIMIZER_MODEL.signedLine);
  const lines = [...new Set([20, 40, peak.line, 60, 80, 100])].sort((a, b) => a - b);
  const high = Math.max(...lines.map((line) => evaluateLine(line).perTail));
  return (
    <figure className="fig fig-line" aria-label="Line search for profit per 1-in-250 tail, with the recommended line and the signed line marked">
      <div className="studio-chrome">
        <span>Optimizer and planning</span>
        <span>Synthetic line search</span>
      </div>
      <div className="line-board">
        <div className="line-picks">
          <div>
            <span>Recommended line</span>
            <strong>{peak.line} percent</strong>
            <em>Peak of profit per 1-in-250 tail</em>
          </div>
          <div>
            <span>Signed line</span>
            <strong>{signed.line} percent</strong>
            <em>Held while the search runs</em>
          </div>
        </div>
        <ol className="line-ladder">
          {lines.map((line) => {
            const point = evaluateLine(line);
            const width = `${Math.max(8, (point.perTail / high) * 100)}%`;
            return (
              <li key={line} className={line === peak.line ? 'is-peak' : line === signed.line ? 'is-signed' : undefined}>
                <span>{line}%</span>
                <i style={{ width }} />
                <b>{(point.perTail * 100).toFixed(1)}</b>
              </li>
            );
          })}
        </ol>
        <p className="line-note">Return on the 1-in-250 tail, in percent, on the synthetic participation. The profit-against-tail frontier is drawn with the solvers.</p>
      </div>
      <div className="plan-strip">
        <span>Rate change</span>
        <span>Line scale</span>
        <span>Layer edit</span>
      </div>
    </figure>
  );
}

function HeroFilm({ reduced, onTry }: { reduced: boolean; onTry: () => void }) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const [muted, setMuted] = useState(true);
  const [playing, setPlaying] = useState(!reduced);

  useLayoutEffect(() => {
    const video = videoRef.current;
    if (!video) return;
    video.muted = true;
    if (reduced) {
      video.pause();
      setPlaying(false);
      return;
    }
    try {
      const pending = video.play?.();
      if (pending && typeof pending.then === 'function') {
        pending.then(() => setPlaying(!video.paused)).catch(() => setPlaying(false));
      }
    } catch {
      setPlaying(false);
    }
  }, [reduced]);

  const togglePlay = () => {
    const video = videoRef.current;
    if (!video) return;
    if (video.paused) {
      const pending = video.play?.();
      if (pending && typeof pending.then === 'function') {
        pending.then(() => setPlaying(true)).catch(() => setPlaying(false));
      } else {
        setPlaying(true);
      }
      return;
    }
    video.pause();
    setPlaying(false);
  };

  const toggleMuted = () => {
    const video = videoRef.current;
    if (!video) return;
    const next = !video.muted;
    video.muted = next;
    setMuted(next);
  };

  return (
    <section className="hero hero-film" id="top" aria-label="Introduction">
      <div className="hero-film-media">
        <video
          ref={videoRef}
          className="hero-video"
          autoPlay={!reduced}
          muted={muted}
          loop
          playsInline
          preload="auto"
          poster="/media/kraken-hero-poster.jpg"
          aria-label="Kraken film: a storm breaking over the sea, then the platform"
          onPlay={() => setPlaying(true)}
          onPause={() => setPlaying(false)}
        >
          <source src="/media/kraken-hero.mp4" type="video/mp4" />
        </video>
        <div className="hero-film-top" aria-hidden="true" />
        <div className="hero-film-shade" aria-hidden="true" />
      </div>
      <div className="hero-controls" role="group" aria-label="Video">
        <button type="button" onClick={togglePlay}>
          {playing ? 'Pause' : 'Play'}
        </button>
        <button type="button" onClick={toggleMuted}>
          {muted ? 'Unmute' : 'Mute'}
        </button>
      </div>
      <div className="hero-copy">
        <h1>See the tail before you bind.</h1>
        <p>Price the layer, see what the hedge does to the book, and read the line the optimizer would hold.</p>
        <button type="button" className="kh-cta" onClick={onTry}>
          Try it
        </button>
      </div>
    </section>
  );
}

export function MarketingHome() {
  const reduced = usePrefersReducedMotion();
  const [bar, setBar] = useState<'hero' | 'dark' | 'light'>('hero');
  const [demoOpen, setDemoOpen] = useState(false);

  useLayoutEffect(() => {
    document.title = 'Kraken. See the tail before you bind';
    document.documentElement.classList.add('kraken-marketing');
    const theme = document.querySelector('meta[name="theme-color"]');
    const previousTheme = theme?.getAttribute('content');
    theme?.setAttribute('content', '#061018');
    const previousBody = document.body.style.backgroundColor;
    document.body.style.backgroundColor = '#061018';
    return () => {
      document.documentElement.classList.remove('kraken-marketing');
      if (previousTheme) theme?.setAttribute('content', previousTheme);
      document.body.style.backgroundColor = previousBody;
    };
  }, []);

  useEffect(() => {
    const scrollHash = () => {
      const hash = window.location.hash.replace('#', '').toLowerCase();
      const target = hash === 'desk' ? 'platform' : hash;
      if (target) document.getElementById(target)?.scrollIntoView({ block: 'start' });
    };
    scrollHash();
    const frame = window.requestAnimationFrame(scrollHash);
    window.addEventListener('hashchange', scrollHash);
    return () => {
      window.cancelAnimationFrame(frame);
      window.removeEventListener('hashchange', scrollHash);
    };
  }, [reduced]);

  useEffect(() => {
    const onScroll = () => {
      const y = window.scrollY;
      const line = 72;
      if (y <= 16) {
        setBar((prev) => (prev === 'hero' ? prev : 'hero'));
        return;
      }
      const covers = (selector: string) => {
        const el = document.querySelector(selector);
        if (!el) return false;
        const rect = el.getBoundingClientRect();
        return rect.top <= line && rect.bottom > line;
      };
      const next = covers('#top') || covers('.waterline') || covers('.study-map') || covers('.models-band') || covers('.close-band') || covers('.kh-footer')
        ? 'dark'
        : 'light';
      setBar((prev) => (prev === next ? prev : next));
    };
    onScroll();
    let live = true;
    const late = window.setTimeout(onScroll, 400);
    document.fonts?.ready.then(() => {
      if (live) onScroll();
    });
    window.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', onScroll);
    return () => {
      live = false;
      window.clearTimeout(late);
      window.removeEventListener('scroll', onScroll);
      window.removeEventListener('resize', onScroll);
    };
  }, []);

  return (
    <div className="kraken-home">
      <a className="kh-skip" href="#main">Skip to content</a>
      <header className={bar === 'light' ? 'kraken-header is-scrolled' : bar === 'dark' ? 'kraken-header is-darkbar' : 'kraken-header'}>
        <a className="wordmark" href="/">
          <KrakenMark />
          <span>Kraken</span>
        </a>
        <nav className="kraken-nav" aria-label="Homepage">
          <a href="#tour-structuring">Structuring</a>
          <a href="#tour-portfolio">Portfolio</a>
          <a href="#tour-optimizer">Optimizer</a>
          <a href="#models">Models</a>
          <a href="#platform">Platform</a>
          <a href="/contracts">Open platform</a>
        </nav>
      </header>
      <main id="main">
        <HeroFilm reduced={reduced} onTry={() => setDemoOpen(true)} />

        <section className="waterline" aria-label="What the platform does">
          <div className="waterline-inner">
            <h2>The book, from layer to line.</h2>
            <p>
              Kraken prices catastrophe reinsurance. Structure the treaty, read what it does to the portfolio, place the storm, and choose the line.
            </p>
          </div>
          <nav className="waterline-path" aria-label="From layer to line">
            <a href="#study-structuring">Structure the treaty</a>
            <a href="#study-portfolio">Read the portfolio</a>
            <a href="#study-map">Place the storm</a>
            <a href="#study-plan">Choose the line</a>
          </nav>
        </section>

        <div className="studies">
          <article className="study" id="study-structuring">
            <div className="study-copy">
              <h2>Build the layer on a graph</h2>
              <p>
                Structuring Studio draws occurrence and aggregate covers on one graph. You read both views of the same risk, and the price stays with the terms.
              </p>
              <a className="study-link" href="/structuring">Open Structuring Studio</a>
            </div>
            <StructuringFigure />
          </article>

          <article className="study study-returns" id="study-portfolio">
            <PortfolioFigure />
            <div className="study-copy">
              <h2>Read the deal inside the book</h2>
              <p>
                Portfolio Returns shows occurrence and aggregate tails, and the capital each deal adds. Deal analytics reads that programme on its own: expected loss, rate on line, and what a hedge changes.
              </p>
              <a className="study-link" href="/portfolio">Open Portfolio Returns</a>
            </div>
          </article>

          <article className="study study-map" id="study-map">
            <div className="study-copy">
              <h2>Place the storm on the exposure</h2>
              <p>
                The catastrophe map stresses a deal or the book against a wind field. Exposure stays aggregated to county or state. Location rows are read only to count insured value inside that footprint.
              </p>
              <a className="study-link" href="/exposuremap">Open the map</a>
            </div>
            <ExposureFigure />
          </article>

          <article className="study study-plan" id="study-plan">
            <div className="study-copy">
              <h2>Choose the line, then roll the year</h2>
              <p>
                The optimizer searches line size for profit, tail return, collateral return, or volatility. Business planning takes the same book to a pro-forma date with rate change, line scaling, and layer edits.
              </p>
              <a className="study-link" href="/optimizer">Open the optimizer</a>
            </div>
            <OptimizerFigure />
          </article>
        </div>

        <MathModels />

        <section className="tour-band" aria-label="Platform tour">
          <div className="tour-lead">
            <h2>Work an example in the browser</h2>
            <p>
              The figures here are a synthetic book, calculated in the browser. No client portfolio is loaded and nothing is saved.
            </p>
          </div>
          <PlatformTour reduced={reduced} />
        </section>

        <section className="ledger-band" id="platform">
          <div className="ledger">
            <div className="ledger-lead">
              <h2>Every part of the platform</h2>
              <p>Open a section directly. Bookmarks and the menu inside the platform use these same paths.</p>
            </div>
            <div className="platform-groups">
              {PLATFORM.map((group) => (
                <section key={group.title} className="platform-group">
                  <h3>{group.title}</h3>
                  <ul className="platform-index">
                    {group.items.map((item) => (
                      <li key={item.href}>
                        <a href={item.href}>
                          <strong>{item.name}</strong>
                          <p>{item.text}</p>
                        </a>
                      </li>
                    ))}
                  </ul>
                </section>
              ))}
            </div>
          </div>
        </section>

        <section className="close-band" aria-label="Enter the platform">
          <div className="close-inner">
            <div className="study-copy">
              <h2>Open the platform</h2>
              <p>This page is the front door. The work starts in Programs, then the layer, the book, and the line.</p>
            </div>
            <a className="kh-cta" href="/contracts">Open platform</a>
          </div>
        </section>
      </main>
      <footer className="kh-footer">
        <p className="footer-name">Kraken</p>
        <div className="footer-note">
          <p>Kraken prices catastrophe reinsurance.</p>
          <p>The worked example uses a synthetic book in the browser. No client book is loaded and nothing is saved.</p>
        </div>
      </footer>
      {demoOpen ? <SyntheticDemo onClose={() => setDemoOpen(false)} /> : null}
    </div>
  );
}
