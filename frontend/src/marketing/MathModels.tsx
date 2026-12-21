import { useState } from 'react';

const MODELS = [
  {
    id: 'frontier',
    tab: 'Frontier',
    href: '/optimizer',
    link: 'Open the optimizer',
    title: 'Choose the line on the efficient frontier',
    copy: 'The optimizer searches line size for profit, tail return, collateral return, or volatility. Tail caps are a Rockafellar-Uryasev linear programme. Return on TVaR is a fractional programme, solved by Dinkelbach. Sharpe is a Markowitz quadratic programme on the exact trial covariance, including stochastic reinstatement premium. Heavy years are pooled into an active set so the solve can run across 100,000 trials and more. When retro is bought, a mixed-integer programme keeps the tower contiguous.',
    formulas: [
      { name: 'Rockafellar-Uryasev', math: <>α + (1/k) Σ z<sub>s</sub> ≤ budget, and z<sub>s</sub> ≥ max(L<sub>s</sub>(w) − α, 0).</> },
      { name: 'Dinkelbach', math: <>maximize profit(w) − λ · TVaR(w), then replace λ with that ratio.</> },
      { name: 'Sharpe', math: <>maximize profit(w) / √(wᵀΣw). The frontier minimizes wᵀΣw subject to expected profit at least μ.</> },
    ],
    notes: [
      'Kelley cuts restore a positive-semidefinite covariance. Σ includes stochastic reinstatement premium.',
      'The active set keeps each layer’s own heavy years, then adds any full-catalogue tail the reduced solve missed.',
    ],
  },
  {
    id: 'euler',
    tab: 'Euler capital',
    href: '/portfolio',
    link: 'Open Portfolio Returns',
    title: 'Split portfolio capital so the parts add up',
    copy: 'Portfolio TVaR is the mean of the heaviest years. Acerbi and Tasche split that mean across assumed programmes and outwards hedges. Trials strictly above the tied quantile count in full. Trials tied at the quantile share the remaining tail weight, so the split does not depend on sort order. The layer figures add exactly to portfolio TVaR. Identical layers receive the same capital. A hedge that pays in the tail takes a signed credit.',
    formulas: [
      { name: 'CoTVaR', math: <>CoTVaR<sub>i</sub> = (1/k) [ Σ<sub>L<sub>t</sub> &gt; q</sub> ℓ<sub>i,t</sub> + f Σ<sub>L<sub>t</sub> = q</sub> ℓ<sub>i,t</sub> ]</> },
      { name: 'Tied weight', math: <>f = (k − count above q) / count tied at q.</> },
      { name: 'Adding up', math: <>Σ<sub>i</sub> CoTVaR<sub>i</sub> = portfolio TVaR, including when the quantile is tied.</> },
    ],
    notes: [
      'A negative CoTVaR is capital relief from an outwards hedge, not a missing allocation.',
      'Symmetry holds because the tied-quantile weight is shared, not assigned by trial index.',
    ],
  },
  {
    id: 'kernel',
    tab: 'Treaty kernel',
    href: '/structuring',
    link: 'Open Structuring Studio',
    title: 'Price every event through the treaty graph',
    copy: 'The Rust kernel prices each trial event by event, on year-event loss tables of up to 1,000,000 trials. Occurrence and aggregate excess of loss apply paid reinstatements and stochastic reinstatement premium. An event below the franchise pays nothing. Surplus share cedes a proportional slice above retention. A drop-down tower keeps the retained corridor until the underlying limit is actually used. An industry-loss warranty erodes its limit in chronological order.',
    formulas: [
      { name: 'Occurrence', math: <>min(max(X − A, 0), L) × placed share, and zero when X is below the franchise. The year stops at (1 + n) L.</> },
      { name: 'Surplus', math: <>θ = min(lines / (lines + 1), max(0, (V − R) / V)), then min(lines × R, θ × X) × placed share.</> },
      { name: 'Reinstatement premium', math: <>(newly reinstated / L) × RIP rate × deposit × placed share.</> },
    ],
    notes: [
      'Drop-down attachment moves only by limit already eroded on earlier events in the same trial.',
      'Industry-loss warranty limit is consumed in event order, so a later storm sees the remaining cover.',
    ],
  },
  {
    id: 'severity',
    tab: 'Severity fit',
    href: '/burn',
    link: 'Open Burn and Claims',
    title: 'Fit the severity tail and solve the premium',
    copy: 'Burn and Claims fits left-truncated lognormal and Pareto peaks over a threshold on historical losses. Annual expected loss is a Poisson count capped by reinstatements. Credibility blends that experience with the modelled loss. Technical premium is solved in closed form so reinstatement premium stays proportional to the premium being priced, rather than subtracted as a fixed dollar.',
    formulas: [
      { name: 'Pareto survival', math: <>S(x) = (u / x)<sup>α</sup> for x &gt; u.</> },
      { name: 'Left-truncated lognormal', math: <>restore parent μ and σ from E[Y | Y &gt; u] and Var(Y | Y &gt; u).</> },
      { name: 'Capped Poisson', math: <>E[min(N × severity, cap)] with N ~ Poisson(λ).</> },
      { name: 'Technical premium', math: <>P = (EL + capital charge) / ((1 − expense ratio) + RIP ratio).</> },
    ],
    notes: [
      'RIP ratio is expected reinstatement premium divided by the quoted premium, so the credit scales with P.',
      'Credibility weight sits on the burn. The modelled expected loss keeps the complementary weight.',
    ],
  },
  {
    id: 'wind',
    tab: 'Wind field',
    href: '/exposuremap',
    link: 'Open the map',
    title: 'Place wind on the exposure from the track',
    copy: 'The map holds wind at the eyewall value inside Rmax, then decays a Holland profile from that peak using Vmax, Rmax, and the Holland B shape. Translation adds a right-of-track term anchored at Vmax, so the peak stays Vmax. Outside Rmax the profile starts at that same peak and decays, so the field is continuous at the eyewall. Track segments interpolate intensity along the path. County aggregates sum insured value inside each wind-speed band.',
    formulas: [
      { name: 'Holland', math: <>V(r) = Vmax √[(Rmax / r)<sup>B</sup> exp(1 − (Rmax / r)<sup>B</sup>)].</> },
      { name: 'Right-of-track boost', math: <>½ Vt [cos(bearing − (heading + 90°)) − 1], zero at the right-front eyewall so the peak stays Vmax.</> },
      { name: 'Outside Rmax', math: <>V = Vsym + boost × (Vsym / Vmax), so the profile meets the eyewall value.</> },
    ],
    notes: [
      'Along a segment, intensity and Rmax interpolate between the two track fixes.',
      'Exposure stays aggregated. Location rows are read only to count insured value inside each wind band.',
    ],
  },
] as const;

function FrontierFigure() {
  return (
    <figure className="fig models-fig" aria-label="Efficient frontier of expected profit against tail risk, with the peak of the objective marked">
      <div className="studio-chrome">
        <span>Efficient frontier</span>
        <span>Profit against tail</span>
      </div>
      <svg className="fig-svg" viewBox="0 0 640 360" aria-hidden="true">
        <rect width="640" height="360" fill="#f4f8fb" />
        <path d="M64 88 H604 M64 156 H604 M64 224 H604" fill="none" stroke="#d5e2ec" strokeWidth="1" />
        <path d="M64 28 V292 H604" fill="none" stroke="#8aa0b3" strokeWidth="1.25" />
        <path d="M96 268 C 176 258, 244 214, 320 154 S 420 62, 476 58 S 556 118, 600 198" fill="none" stroke="#0c2340" strokeWidth="2.6" />
        <path d="M96 276 C 184 270, 256 236, 332 186 S 432 108, 492 104 S 564 156, 600 214" fill="none" stroke="#c46b86" strokeWidth="2.2" strokeDasharray="6 5" />
        <path d="M476 44 L480.2 56.2 L493 56.6 L482.6 64.4 L486.4 76.6 L476 69.4 L465.6 76.6 L469.4 64.4 L459 56.6 L471.8 56.2 Z" fill="#0c2340" />
        <path d="M320 154 L336 170 L320 186 L304 170 Z" fill="none" stroke="#0c2340" strokeWidth="1.6" />
        <text x="64" y="322" fill="#3d5568" fontSize="13" fontFamily="IBM Plex Sans, system-ui, sans-serif">Lower tail</text>
        <text x="604" y="322" textAnchor="end" fill="#3d5568" fontSize="13" fontFamily="IBM Plex Sans, system-ui, sans-serif">Higher tail</text>
        <text x="64" y="346" fill="#3d5568" fontSize="13" fontFamily="IBM Plex Sans, system-ui, sans-serif">The peak is the objective. The diamond is the signed line.</text>
      </svg>
      <div className="fig-meta">
        <span className="swatch swatch-agg">Profit against tail</span>
        <span className="swatch swatch-occ">Collateral return</span>
        <span className="swatch swatch-peak">Peak of the objective</span>
        <span className="swatch swatch-signed">Signed line</span>
        <span className="fig-axis">Schematic, not a loaded book</span>
      </div>
    </figure>
  );
}

function EulerFigure() {
  return (
    <figure className="fig models-fig" aria-label="Euler Co-TVaR slices of the portfolio tail, with a signed hedge credit">
      <svg className="fig-svg" viewBox="0 0 640 340" aria-hidden="true">
        <rect width="640" height="340" fill="#f4f8fb" />
        <path d="M220 40 V248" fill="none" stroke="#b7c9d4" strokeWidth="1.25" />
        <rect x="220" y="56" width="180" height="36" fill="#0c2340" />
        <rect x="220" y="108" width="180" height="36" fill="#c46b86" />
        <rect x="140" y="160" width="80" height="36" fill="rgba(91, 180, 159, 0.22)" stroke="#5bb49f" strokeWidth="2.2" />
        <rect x="220" y="264" width="280" height="20" fill="#0c2340" />
        <path d="M500 40 V284" fill="none" stroke="#8aa0b3" strokeWidth="1" strokeDasharray="4 3.5" />
      </svg>
      <div className="fig-meta">
        <span className="swatch swatch-agg">Assumed programme</span>
        <span className="swatch swatch-occ">Identical layer</span>
        <span className="swatch swatch-hedge">Signed hedge relief</span>
        <span className="fig-axis">Slices add to portfolio TVaR</span>
      </div>
    </figure>
  );
}

function KernelFigure() {
  const node = (x: number, y: number, w: number, label: string, accent: string) => (
    <g key={label}>
      <rect x={x} y={y} width={w} height="52" fill="#f7fafc" stroke="#b7c9d4" />
      <rect x={x} y={y} width="4" height="52" fill={accent} />
      <text x={x + 16} y={y + 32} fill="#0c2340" fontSize="15" fontWeight="600" fontFamily="IBM Plex Sans, system-ui, sans-serif">
        {label}
      </text>
    </g>
  );

  return (
    <figure className="fig models-fig" aria-label="Event-level treaty graph from the year-event table through occurrence, aggregate, surplus, drop-down, and industry-loss covers">
      <svg className="fig-svg" viewBox="0 0 680 380" aria-hidden="true">
        <rect width="680" height="380" fill="#f7fafc" />
        <g fill="none" stroke="#8aa0b3" strokeWidth="1.25">
          <path d="M196 190 C 220 190, 220 66, 244 66" />
          <path d="M196 190 H244" />
          <path d="M196 190 C 220 190, 220 314, 244 314" />
          <path d="M420 66 H456" />
          <path d="M420 190 C 438 190, 438 66, 456 66" />
          <path d="M420 314 H456" />
        </g>
        {node(28, 164, 168, 'Year-event table', '#6e9cd4')}
        {node(244, 40, 176, 'Occurrence XL', '#d4899e')}
        {node(244, 164, 176, 'Surplus share', '#90939b')}
        {node(244, 288, 176, 'Aggregate XL', '#d4899e')}
        {node(456, 40, 196, 'Drop-down tower', '#5bb49f')}
        {node(456, 288, 196, 'Industry-loss warranty', '#1d4e89')}
      </svg>
    </figure>
  );
}

function SeverityFigure() {
  return (
    <figure className="fig models-fig" aria-label="Peaks-over-threshold survival curve above the threshold, with a reinstatement cap on annual expected loss">
      <svg className="fig-svg" viewBox="0 0 640 340" aria-hidden="true">
        <rect width="640" height="340" fill="#f4f8fb" />
        <path d="M56 92 H604 M56 160 H604 M56 228 H604" fill="none" stroke="#d5e2ec" strokeWidth="1" />
        <path d="M56 28 V292 H604" fill="none" stroke="#8aa0b3" strokeWidth="1.25" />
        <path d="M168 36 V292" fill="none" stroke="#8aa0b3" strokeWidth="1.2" strokeDasharray="4 3.5" />
        <path d="M168 72 C 230 96, 320 168, 410 214 C 490 248, 560 266, 600 274" fill="none" stroke="#0c2340" strokeWidth="2.4" />
        <path d="M168 72 C 240 88, 340 128, 430 168 C 510 200, 560 228, 600 242" fill="none" stroke="#c46b86" strokeWidth="2.2" />
        <path d="M168 214 H600" fill="none" stroke="#3d9a86" strokeWidth="2" strokeDasharray="6 5" />
      </svg>
      <div className="fig-meta">
        <span className="swatch swatch-agg">Lognormal tail</span>
        <span className="swatch swatch-occ">Pareto tail</span>
        <span className="swatch swatch-hedge">Reinstatement cap</span>
        <span className="fig-axis">Threshold u</span>
      </div>
    </figure>
  );
}

function WindFigure() {
  return (
    <figure className="fig models-fig" aria-label="Wind held at the eyewall through Rmax, then decaying, with a stronger right-of-track curve">
      <svg className="fig-svg" viewBox="0 0 640 340" aria-hidden="true">
        <rect width="640" height="340" fill="#f4f8fb" />
        <path d="M56 92 H604 M56 160 H604 M56 228 H604" fill="none" stroke="#d5e2ec" strokeWidth="1" />
        <path d="M56 28 V292 H604" fill="none" stroke="#8aa0b3" strokeWidth="1.25" />
        <path d="M248 40 V292" fill="none" stroke="#8aa0b3" strokeWidth="1.2" strokeDasharray="4 3.5" />
        <path d="M72 78 H248 C 292 118, 360 176, 448 214 S 560 248, 592 258" fill="none" stroke="#0c2340" strokeWidth="2.4" />
        <path d="M72 102 H248 C 300 138, 372 196, 456 228 S 564 258, 592 266" fill="none" stroke="#c46b86" strokeWidth="2.2" />
        <circle cx="248" cy="78" r="5" fill="#0c2340" />
      </svg>
      <div className="fig-meta">
        <span className="swatch swatch-agg">Right of track</span>
        <span className="swatch swatch-occ">Left of track</span>
        <span className="fig-axis">Radius, peak at Rmax</span>
      </div>
    </figure>
  );
}

const FIGURES = {
  frontier: FrontierFigure,
  euler: EulerFigure,
  kernel: KernelFigure,
  severity: SeverityFigure,
  wind: WindFigure,
} as const;

export function MathModels() {
  const [active, setActive] = useState<(typeof MODELS)[number]['id']>('frontier');
  const model = MODELS.find((item) => item.id === active) ?? MODELS[0];
  const Figure = FIGURES[model.id];

  const moveTab = (from: number, direction: 1 | -1) => {
    const next = MODELS[(from + direction + MODELS.length) % MODELS.length];
    setActive(next.id);
    document.getElementById(`model-tab-${next.id}`)?.focus();
  };

  return (
    <section className="models-band" id="models" aria-labelledby="models-heading">
      <div className="models-lead">
        <h2 id="models-heading">See the solvers behind the price</h2>
        <p>
          Five models carry the hardest work on the platform. Each panel states the formulation the engine runs and draws the structure of that solve.
        </p>
      </div>
      <div className="models-tabs" role="tablist" aria-label="Mathematical models">
        {MODELS.map((item, index) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            id={`model-tab-${item.id}`}
            aria-controls={`model-panel-${item.id}`}
            aria-selected={item.id === model.id}
            tabIndex={item.id === model.id ? 0 : -1}
            className={item.id === model.id ? 'is-selected' : undefined}
            onClick={() => setActive(item.id)}
            onKeyDown={(event) => {
              if (event.key === 'ArrowRight') {
                event.preventDefault();
                moveTab(index, 1);
              } else if (event.key === 'ArrowLeft') {
                event.preventDefault();
                moveTab(index, -1);
              }
            }}
          >
            {item.tab}
          </button>
        ))}
      </div>
      <div
        className="models-panel"
        role="tabpanel"
        id={`model-panel-${model.id}`}
        aria-labelledby={`model-tab-${model.id}`}
      >
        <div className="models-copy">
          <h3>{model.title}</h3>
          <p>{model.copy}</p>
          <ul className="models-formulas">
            {model.formulas.map((formula) => (
              <li key={formula.name}>
                <span className="formula-name">{formula.name}</span>
                <span className="formula-math">{formula.math}</span>
              </li>
            ))}
          </ul>
          <ul className="models-notes">
            {model.notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
          <a className="study-link models-link" href={model.href}>
            {model.link}
          </a>
        </div>
        <Figure />
      </div>
    </section>
  );
}
