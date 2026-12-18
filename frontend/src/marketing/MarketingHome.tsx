import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { MathModels } from './MathModels';
import { PlatformTour } from './PlatformTour';
import { SyntheticDemo } from './SyntheticDemo';
import { usePrefersReducedMotion } from './useMedia';
import './marketing.css';

const PLATFORM = [
  { href: '/structuring', name: 'Structuring Studio', text: 'Build occurrence and aggregate layers on a graph and read both views of risk.' },
  { href: '/exposuremap', name: 'Exposure and Map', text: 'Stress a deal or the book against wind fields and aggregated exposure.' },
  { href: '/burn', name: 'Burn and Claims', text: 'Fit experience to historical claims and blend it into the layer when you choose.' },
  { href: '/contracts', name: 'Programs', text: 'Keep treaty, industry-loss warranty, and retro dossiers in one ledger.' },
  { href: '/submissions', name: 'Submissions', text: 'Review a draft from a drop-in, an email, or a watched folder before it is written.' },
  { href: '/portfolio', name: 'Portfolio Returns', text: 'Read occurrence and aggregate tails and the capital each deal adds.' },
  { href: '/planning', name: 'Business Planning', text: 'Roll the book to a pro-forma date with rate change, line scaling, and layer edits.' },
  { href: '/optimizer', name: 'Optimizer', text: 'Search line size for profit, tail return, collateral return, or volatility.' },
  { href: '/retro', name: 'Retro and Scenarios', text: 'Price a hedge on the portfolio and compare gross to net.' },
  { href: '/simulations', name: 'Simulation Sets', text: 'Hold the event-loss tables the structuring graph prices.' },
  { href: '/models', name: 'Models and Operations', text: 'Run model jobs and keep exposure sync next to the contract.' },
  { href: '/audit', name: 'Audit and Benchmarks', text: 'Trace each figure to the run that produced it.' },
] as const;

function KrakenMark() {
  return (
    <svg className="mark" viewBox="0 0 36 36" aria-hidden="true">
      <rect width="36" height="36" rx="8" fill="#0c2340" />
      <path d="M12 9.5v17M12 18l9.5-8.5M12 18l9.5 8.5" fill="none" stroke="#f7fafc" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

const FOOTPRINT: ReadonlyArray<readonly [number, number, boolean]> = [
  [78, 72, false],
  [118, 64, false],
  [164, 84, false],
  [210, 68, true],
  [246, 96, true],
  [198, 112, true],
  [242, 136, true],
  [286, 118, true],
  [268, 168, true],
  [312, 156, true],
  [318, 174, true],
  [336, 178, false],
  [378, 148, false],
  [424, 112, false],
  [472, 96, false],
  [528, 84, false],
  [584, 72, false],
  [136, 104, false],
  [360, 88, false],
];

function StructuringFigure() {
  return (
    <figure className="fig fig-graph" aria-label="Structuring graph from ground-up severity through occurrence and aggregate layers to the price">
      <svg className="fig-wires" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        <path d="M18 50 C 34 50, 34 18, 50 18" />
        <path d="M18 50 L 50 50" />
        <path d="M18 50 C 34 50, 34 82, 50 82" />
        <path d="M50 18 C 66 18, 66 50, 82 50" />
        <path d="M50 50 L 82 50" />
        <path d="M50 82 C 66 82, 66 50, 82 50" />
      </svg>
      <p className="g-node g-source">Ground-up severity</p>
      <p className="g-node g-filter">Severity loads</p>
      <p className="g-node g-layer">Occurrence layer</p>
      <p className="g-node g-layer g-aggregate">Aggregate layer</p>
      <p className="g-node g-price">Pricing output</p>
    </figure>
  );
}

function PortfolioFigure() {
  return (
    <figure className="fig fig-curves" aria-label="Occurrence, aggregate, and hedged exceedance curves">
      <svg className="fig-svg" viewBox="0 0 640 320" aria-hidden="true">
        <rect x="448" y="24" width="156" height="248" fill="rgba(12, 35, 64, 0.045)" />
        <path d="M48 108 H604 M48 176 H604 M48 244 H604" fill="none" stroke="#e1ebf2" strokeWidth="1" />
        <path d="M48 28 V272 H604" fill="none" stroke="#b7c9d4" strokeWidth="1.25" />
        <path d="M72 246 C 170 236, 290 206, 410 158 S 560 72, 588 46" fill="none" stroke="#0c2340" strokeWidth="2.4" />
        <path d="M72 252 C 180 246, 300 214, 420 176 S 560 96, 588 74" fill="none" stroke="#d4899e" strokeWidth="2.4" />
        <path d="M72 252 C 190 248, 320 228, 440 198 S 560 156, 588 146" fill="none" stroke="#5bb49f" strokeWidth="2.4" strokeDasharray="6 5" />
      </svg>
      <div className="fig-meta">
        <span className="swatch swatch-agg">Aggregate</span>
        <span className="swatch swatch-occ">Occurrence</span>
        <span className="swatch swatch-hedge">Hedged</span>
        <span className="fig-axis">Loss against return period</span>
      </div>
    </figure>
  );
}

function ExposureFigure() {
  return (
    <figure className="fig fig-map" aria-label="Wind field crossing a coastline, with exposure marked where the footprint covers aggregated counties">
      <svg className="fig-svg" viewBox="0 0 720 460" aria-hidden="true">
        <rect width="720" height="460" fill="#d5e3ee" />
        <path d="M0 390 C 140 372, 260 404, 420 378 S 640 360, 720 384" fill="none" stroke="rgba(12, 35, 64, 0.12)" strokeWidth="1.2" />
        <path d="M0 424 C 180 408, 340 436, 520 412 S 680 400, 720 418" fill="none" stroke="rgba(12, 35, 64, 0.08)" strokeWidth="1.2" />
        <path
          d="M0 0 H720 V196 C 560 228, 390 168, 220 208 C 110 230, 40 188, 0 214 Z"
          fill="#f7fafc"
          stroke="#0c2340"
          strokeWidth="1.35"
        />
        <g transform="translate(400 268) rotate(-12)">
          <ellipse rx="150" ry="72" fill="rgba(12, 35, 64, 0.06)" stroke="#0c2340" strokeWidth="1.15" />
          <ellipse rx="96" ry="44" fill="none" stroke="#1d4e89" strokeWidth="1.2" />
          <ellipse rx="48" ry="22" fill="rgba(29, 78, 137, 0.16)" stroke="#1d4e89" strokeWidth="1.45" />
        </g>
        {FOOTPRINT.map(([x, y, inside]) => (
          <rect
            key={`${x}-${y}`}
            x={x}
            y={y}
            width="18"
            height="12"
            fill={inside ? '#0c2340' : 'none'}
            stroke={inside ? '#0c2340' : '#8aa0b3'}
            strokeWidth="1"
          />
        ))}
        <path
          d="M196 58 H392 V188 H196 Z"
          fill="none"
          stroke="#0c2340"
          strokeWidth="1.15"
          strokeDasharray="4 3.5"
        />
      </svg>
      <div className="fig-meta">
        <span>Wind field</span>
        <span>County aggregate</span>
        <span className="fig-axis">Footprint</span>
      </div>
    </figure>
  );
}

function OptimizerFigure() {
  return (
    <figure className="fig fig-frontier" aria-label="Optimizer frontier marking the peak of the objective and the signed line">
      <svg className="fig-svg" viewBox="0 0 640 300" aria-hidden="true">
        <path d="M56 86 H600 M56 148 H600 M56 210 H600" fill="none" stroke="#e1ebf2" strokeWidth="1" />
        <path d="M56 28 V248 H600" fill="none" stroke="#b7c9d4" strokeWidth="1.25" />
        <path d="M84 228 C 150 224, 210 186, 286 132 S 390 52, 432 48 S 520 108, 584 186" fill="none" stroke="#0c2340" strokeWidth="2.4" />
        <path d="M432 34 L436.2 46.2 L449 46.6 L438.6 54.4 L442.4 66.6 L432 59.4 L421.6 66.6 L425.4 54.4 L415 46.6 L427.8 46.2 Z" fill="#0c2340" />
        <path d="M250 156 L266 172 L250 188 L234 172 Z" fill="none" stroke="#0c2340" strokeWidth="1.6" />
      </svg>
      <div className="fig-meta">
        <span className="swatch swatch-agg">Return against tail</span>
        <span className="swatch swatch-peak">Peak of the objective</span>
        <span className="swatch swatch-signed">Signed line</span>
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
      const hero = document.getElementById('top');
      const studies = document.querySelector('.studies') as HTMLElement | null;
      const models = document.getElementById('models');
      const tour = document.querySelector('.tour-band') as HTMLElement | null;
      const y = window.scrollY;
      const heroLimit = hero ? Math.max(24, hero.offsetHeight - 72) : 12;
      const lightAt = studies ? Math.max(heroLimit, studies.offsetTop - 8) : heroLimit;
      const line = 160;
      const modelsRect = models?.getBoundingClientRect();
      const tourTop = tour?.getBoundingClientRect().top ?? Number.POSITIVE_INFINITY;
      const inModels = !!modelsRect && modelsRect.top <= line && modelsRect.bottom > line && tourTop > line;
      const next = inModels || (y > heroLimit && y < lightAt) ? 'dark' : y >= lightAt ? 'light' : 'hero';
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
          <a href="/structuring">Open platform</a>
        </nav>
      </header>
      <main>
        <HeroFilm reduced={reduced} onTry={() => setDemoOpen(true)} />

        <section className="waterline" aria-label="What the platform does">
          <div className="waterline-inner">
            <h2>The book, from layer to line.</h2>
            <p>
              Kraken prices catastrophe reinsurance. Structure the treaty, read what it does to the portfolio, place the storm, and choose the line.
            </p>
          </div>
        </section>
        <div className="horizon" aria-hidden="true" />

        <div className="studies">
          <article className="study">
            <div className="study-copy">
              <h2>Build the layer on a graph</h2>
              <p>
                Structuring Studio draws occurrence and aggregate covers on one graph. You read both views of the same risk, and the price stays with the terms.
              </p>
              <a className="study-link" href="/structuring">Open Structuring Studio</a>
            </div>
            <StructuringFigure />
          </article>

          <article className="study study-returns">
            <PortfolioFigure />
            <div className="study-copy">
              <h2>Read the deal inside the book</h2>
              <p>
                Portfolio Returns shows occurrence and aggregate tails, and the capital each deal adds. Deal analytics reads that programme on its own: expected loss, rate on line, and what a hedge changes.
              </p>
              <a className="study-link" href="/portfolio">Open Portfolio Returns</a>
            </div>
          </article>

          <article className="study study-map">
            <div className="study-copy">
              <h2>Place the storm on the exposure</h2>
              <p>
                The catastrophe map stresses a deal or the book against a wind field. Exposure stays aggregated to county or state. Location rows are read only to count insured value inside that footprint.
              </p>
              <a className="study-link" href="/exposuremap">Open the map</a>
            </div>
            <ExposureFigure />
          </article>

          <article className="study study-plan">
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
            <ul className="platform-index">
              {PLATFORM.map((item) => (
                <li key={item.href}>
                  <a href={item.href}>
                    <h3>{item.name}</h3>
                    <p>{item.text}</p>
                  </a>
                </li>
              ))}
            </ul>
          </div>
        </section>

        <section className="close-band" aria-label="Enter the platform">
          <div className="close-inner">
            <div className="study-copy">
              <h2>Open the platform</h2>
              <p>This page is the front door. The work starts in Structuring Studio.</p>
            </div>
            <a className="kh-cta" href="/structuring">Open platform</a>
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
