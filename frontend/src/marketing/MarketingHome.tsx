import { useEffect, useLayoutEffect, useRef, useState } from 'react';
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
  const [scrolled, setScrolled] = useState(false);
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
      const limit = hero ? Math.max(24, hero.offsetHeight - 72) : 12;
      const next = window.scrollY > limit;
      setScrolled((prev) => (prev === next ? prev : next));
    };
    onScroll();
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => window.removeEventListener('scroll', onScroll);
  }, []);

  return (
    <div className="kraken-home">
      <header className={scrolled ? 'kraken-header is-scrolled' : 'kraken-header'}>
        <a className="wordmark" href="/">
          <KrakenMark />
          <span>Kraken</span>
        </a>
        <nav className="kraken-nav" aria-label="Homepage">
          <a href="#tour-structuring">Structuring</a>
          <a href="#tour-portfolio">Portfolio</a>
          <a href="#tour-optimizer">Optimizer</a>
          <a href="#platform">Platform</a>
          <a href="/structuring">Open platform</a>
        </nav>
      </header>
      <main>
        <HeroFilm reduced={reduced} onTry={() => setDemoOpen(true)} />
        <section className="tour-band" aria-label="Platform tour">
          <PlatformTour reduced={reduced} />
        </section>

        <section className="band" id="platform">
          <div className="band-inner">
            <div className="prose platform-intro">
              <h2>Open the platform directly</h2>
              <p>Programme links, section bookmarks, and the menu inside the platform are unchanged. This page is only the front door.</p>
              <a className="kh-cta" href="/structuring">
                Open platform
              </a>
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
      </main>
      <footer className="kh-footer">
        <p>
          Kraken prices catastrophe reinsurance. The tour and the example use a synthetic book in the browser.
          No client book is loaded and nothing is saved.
        </p>
      </footer>
      {demoOpen ? <SyntheticDemo onClose={() => setDemoOpen(false)} /> : null}
    </div>
  );
}
