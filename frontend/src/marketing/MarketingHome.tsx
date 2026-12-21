import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ExposureFigure } from './ExposureFigure';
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
      <svg className="fig-svg" viewBox="0 0 640 340" aria-hidden="true">
        <rect x="0" y="0" width="640" height="340" fill="#f4f8fb" />
        <rect x="468" y="36" width="132" height="248" fill="rgba(12, 35, 64, 0.05)" />
        <path d="M56 96 H600 M56 156 H600 M56 216 H600 M56 276 H600" fill="none" stroke="#d5e2ec" strokeWidth="1" />
        <path d="M56 36 V292 H600" fill="none" stroke="#8aa0b3" strokeWidth="1.25" />
        <path d="M80 268 C 176 256, 292 220, 408 168 S 548 78, 584 52" fill="none" stroke="#0c2340" strokeWidth="2.6" />
        <path d="M80 276 C 186 268, 304 232, 420 190 S 552 108, 584 82" fill="none" stroke="#c46b86" strokeWidth="2.4" />
        <path d="M80 278 C 196 272, 322 248, 438 214 S 556 168, 584 156" fill="none" stroke="#3d9a86" strokeWidth="2.4" strokeDasharray="7 5" />
        <text x="56" y="322" fill="#3d5568" fontSize="13" fontFamily="IBM Plex Sans, system-ui, sans-serif">Shorter return period</text>
        <text x="600" y="322" textAnchor="end" fill="#3d5568" fontSize="13" fontFamily="IBM Plex Sans, system-ui, sans-serif">Longer return period</text>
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

function OptimizerFigure() {
  return (
    <figure className="fig fig-frontier" aria-label="Optimizer frontier marking the peak of the objective and the signed line">
      <svg className="fig-svg" viewBox="0 0 640 320" aria-hidden="true">
        <rect x="0" y="0" width="640" height="320" fill="#f4f8fb" />
        <path d="M56 88 H600 M56 148 H600 M56 208 H600 M56 268 H600" fill="none" stroke="#d5e2ec" strokeWidth="1" />
        <path d="M56 36 V276 H600" fill="none" stroke="#8aa0b3" strokeWidth="1.25" />
        <path d="M84 252 C 150 246, 214 206, 292 148 S 396 64, 436 60 S 524 122, 588 204" fill="none" stroke="#0c2340" strokeWidth="2.6" />
        <path d="M436 42 L440.4 54.6 L453.6 55 L443 62.8 L447 75.4 L436 67.8 L425 75.4 L429 62.8 L418.4 55 L431.6 54.6 Z" fill="#0c2340" />
        <path d="M252 168 L270 186 L252 204 L234 186 Z" fill="none" stroke="#0c2340" strokeWidth="1.7" />
        <text x="56" y="304" fill="#3d5568" fontSize="13" fontFamily="IBM Plex Sans, system-ui, sans-serif">Smaller line</text>
        <text x="600" y="304" textAnchor="end" fill="#3d5568" fontSize="13" fontFamily="IBM Plex Sans, system-ui, sans-serif">Larger line</text>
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
              <p>This page is the front door. The work starts in Programs.</p>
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
