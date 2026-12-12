import { useEffect, useLayoutEffect, useState } from 'react';
import { CatastropheStage, HedgeTails, ViewCurves } from './CatastropheStage';
import { InkField } from './InkField';
import { SyntheticDemo } from './SyntheticDemo';
import { usePrefersReducedMotion } from './useMedia';
import './marketing.css';

const STORY = [
  {
    title: 'Follow the storm into the book',
    body: 'A catalogue year is a track, a day, and a region peril. Windstorm, earthquake, flood, wildfire, and convective storm stay on those codes from the map to the price.',
    t: 0.18,
    label: 'A cyclone still offshore of a coast, with an eye and rainbands.',
  },
  {
    title: 'Count value inside the footprint',
    body: 'Insured value is shown by county and state. Individual locations are read only to count value inside the storm shape.',
    t: 0.4,
    label: 'A coastal city and shore lights brightening as the track comes in.',
  },
  {
    title: 'Pay the window you actually sold',
    body: 'Occurrence excess, aggregate excess, quota share, and industry-loss warranties share one graph. The layer pays between the attachment and the limit, with reinstatements when the contract includes them.',
    t: 0.64,
    label: 'An occurrence window: retention, the layer, and exhaustion above it.',
  },
  {
    title: 'Buy the hedge that moves the tail',
    body: 'Portfolio returns shows occurrence and aggregate loss from 1-in-10 out to 1-in-1000. A retrocession hedge is worth buying when the net tail falls by more than the premium it costs.',
    t: 0.92,
    label: 'A gross tail and a lower net tail after the hedge.',
  },
] as const;

const DESK = [
  { href: '/structuring', name: 'Structuring Studio', text: 'Build occurrence and aggregate layers on a graph and read both views of risk.' },
  { href: '/exposuremap', name: 'Exposure & Map', text: 'Stress a deal or the book against wind fields and aggregated exposure.' },
  { href: '/burn', name: 'Burn & Claims', text: 'Fit experience to historical claims and blend it into the layer when you choose.' },
  { href: '/contracts', name: 'Contracts', text: 'Keep treaty, industry-loss warranty, and retro dossiers in one ledger.' },
  { href: '/submissions', name: 'Submissions', text: 'Review a draft from a drop-in, an email, or a watched folder before it is written.' },
  { href: '/portfolio', name: 'Portfolio Returns', text: 'Read occurrence and aggregate tails and the capital each deal adds.' },
  { href: '/planning', name: 'Business Planning', text: 'Roll the book to a pro-forma date with rate change, line scaling, and layer edits.' },
  { href: '/optimizer', name: 'Optimizer', text: 'Search line size for profit, tail return, collateral return, or volatility.' },
  { href: '/retro', name: 'Retro & Scenarios', text: 'Price a hedge on the portfolio and compare gross to net.' },
  { href: '/simulations', name: 'Simulation Sets', text: 'Hold the event-loss tables the structuring graph prices.' },
  { href: '/models', name: 'Models & Operations', text: 'Run model jobs and keep exposure sync next to the contract.' },
  { href: '/audit', name: 'Audit & Benchmarks', text: 'Trace each figure to the run that produced it.' },
] as const;

function KrakenMark() {
  return (
    <svg className="mark" viewBox="0 0 36 36" aria-hidden="true">
      <path
        d="M18 5c7 2 10 9 7 14-2.2 3.6-7 4.6-10.2 2.2-2.2-1.6-2.6-4.6-.4-6.6 1.6-1.4 3.8-.6 4.2 1.2"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
      />
      <path
        d="M8 20c2 6 8 9 14 7M6 27c5 3 12 2 16-2"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
      />
      <circle cx="18.2" cy="16.4" r="1.35" fill="currentColor" />
    </svg>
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
    theme?.setAttribute('content', '#071418');
    const previousBody = document.body.style.backgroundColor;
    document.body.style.backgroundColor = '#071418';
    const hash = window.location.hash.replace('#', '');
    if (hash) {
      document.getElementById(hash)?.scrollIntoView();
    }
    return () => {
      document.documentElement.classList.remove('kraken-marketing');
      if (previousTheme) theme?.setAttribute('content', previousTheme);
      document.body.style.backgroundColor = previousBody;
    };
  }, []);

  useEffect(() => {
    const onScroll = () => {
      const next = window.scrollY > 12;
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
          <a href="#story">The storm</a>
          <a href="#views">The layer</a>
          <a href="#hedge">The hedge</a>
          <a href="#desk">The desk</a>
          <a href="/structuring">Open the desk</a>
        </nav>
      </header>
      <main>
        <section className="hero" id="top">
          <InkField reduced={reduced} />
          <div className="hero-copy">
            <h1>See the tail before you bind.</h1>
            <p>
              Kraken prices a catastrophe layer against the portfolio it joins, then shows the hedge that pulls
              that tail back.
            </p>
            <button type="button" className="kh-cta" onClick={() => setDemoOpen(true)}>
              Try it
            </button>
          </div>
          <div className="hero-stage">
            <CatastropheStage t={0.36} anchor="end" label="A hurricane with an eye and rainbands tracking toward a coast." />
          </div>
        </section>

        <section className="story-static" id="story">
          {STORY.map((chapter) => (
            <article key={chapter.title} className="story-chapter">
              <h2>{chapter.title}</h2>
              <p>{chapter.body}</p>
              <CatastropheStage t={chapter.t} label={chapter.label} />
            </article>
          ))}
        </section>

        <section className="band band-foam" id="views">
          <div className="band-inner split">
            <div className="prose">
              <h2>Keep the supplied catalogue and your own loads apart</h2>
              <p>
                Unadjusted is the simulation set exactly as it arrived. Adjusted multiplies that deal&apos;s growth,
                insurance-to-value, and loss-adjustment expense before the layer is priced. The product of those
                three is the severity factor the kernel applies.
              </p>
              <p>
                A single historical loss is replayed on the same contract terms as a full stochastic year, so the
                two cannot drift apart. Ink on the chart is the supplied catalogue. Teal is that catalogue after
                the severity factor.
              </p>
            </div>
            <ViewCurves />
          </div>
        </section>

        <section className="band band-deep" id="hedge">
          <div className="band-inner split flip">
            <HedgeTails />
            <div className="prose">
              <h2>Search lines that improve the book you hold</h2>
              <p>
                The optimizer hunts participation inside the limits you set. Ask for the highest expected
                underwriting profit, the best profit per unit of tail, the best return on collateral, or the
                highest profit per unit of annual volatility.
              </p>
              <p>
                The answer is a recommended line. It does not rewrite the signed line on the contract. Gross and
                net of hedges stay in the same tail view.
              </p>
              <p>
                The upper line is a synthetic windstorm layer. The lower line is the same layer after a 70 percent
                recovery above 80 million, capped at 90.
              </p>
            </div>
          </div>
        </section>

        <section className="band" id="desk">
          <div className="band-inner">
            <div className="prose desk-intro">
              <h2>Open the desk directly</h2>
              <p>
                Programme links, section bookmarks, and the menu inside the desk are unchanged. This page is only
                the front door.
              </p>
              <a className="kh-cta" href="/structuring">
                Open the desk
              </a>
            </div>
            <ul className="desk-index">
              {DESK.map((item) => (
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
          Kraken prices catastrophe reinsurance. The example on this page is a synthetic Pareto severity computed
          in the browser. No client book is loaded and nothing is saved.
        </p>
      </footer>
      {demoOpen ? <SyntheticDemo onClose={() => setDemoOpen(false)} /> : null}
    </div>
  );
}
