import { useState } from 'react';
import { SortableTh } from './SortableTh';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';

const METHOD_GUIDE = [
  {
    problem: 'Occurrence XL (model too light on severity)',
    technique: 'Structuring Studio → Skew Adjusted View',
    why: 'Fast piecewise severity curve; flows straight into Deal Analytics & Optimizer.',
  },
  {
    problem: 'Industry Curve / ILW (match broker OEP points)',
    technique: 'YELT Reshaper → OEP Targets',
    why: 'Two-way top-down event cloning/thinning hits exact OEP return periods.',
  },
  {
    problem: 'Aggregate XL (model lacks frequency, events capped)',
    technique: 'YELT Reshaper → Frequency × (NegBin) + AEP Targets',
    why: 'Stacks multiple events in bursty seasons so aggregate retention erodes realistically.',
  },
  {
    problem: 'Multi-Deal Portfolio Rollup (keep deal correlation)',
    technique: 'YELT Reshaper → Year-Block Resampling on shared SimSet',
    why: 'Moves whole active seasons together, keeping event-year correlation intact across programmes.',
  },
];

/**
 * Methodology note for Curve Shifting & YELT Reshaping.
 * Explains Severity Uplift, Poisson Frequency Cloning, Clustered Negative Binomial,
 * Year-Block Resampling, and Two-Way OEP vs. AEP Exceedance Targeting with clear
 * worked examples and SVG diagrams.
 */

function AggregateCapExampleChart() {
  const width = 540;
  const height = 215;
  const padL = 138;
  const padR = 24;
  const padT = 24;
  const maxVal = 40;
  const plotW = width - padL - padR;
  const xOf = (v: number) => padL + (v / maxVal) * plotW;
  const attX = xOf(25);
  const type = { fill: '#0f172a', fontSize: 11.5, fontFamily: 'IBM Plex Sans, system-ui, sans-serif' };
  const muted = { fill: '#475569', fontSize: 10.5, fontFamily: 'IBM Plex Sans, system-ui, sans-serif' };

  const rows = [
    {
      label: 'Base Model (2 events)',
      sub: '2 × $10m capped = $20m',
      bars: [
        { x: 0, w: 10, fill: '#64748b' },
        { x: 10, w: 10, fill: '#94a3b8' },
      ],
      rec: '$0m agg loss',
      recColor: '#64748b',
    },
    {
      label: '1.5× Severity Uplift',
      sub: '2 × $15m → capped at $10m',
      bars: [
        { x: 0, w: 10, fill: '#d97706' },
        { x: 10, w: 10, fill: '#f59e0b' },
      ],
      rec: '$0m agg loss (capped!)',
      recColor: '#b45309',
    },
    {
      label: '1.5× Frequency (Clone)',
      sub: '3 × $10m events = $30m',
      bars: [
        { x: 0, w: 10, fill: '#0f766e' },
        { x: 10, w: 10, fill: '#14b8a6' },
        { x: 20, w: 10, fill: '#2dd4bf' },
      ],
      rec: '$5m agg recovery',
      recColor: '#0f766e',
    },
    {
      label: 'Clustered Burst Season',
      sub: '4 × $10m events = $40m',
      bars: [
        { x: 0, w: 10, fill: '#1d4ed8' },
        { x: 10, w: 10, fill: '#2563eb' },
        { x: 20, w: 10, fill: '#3b82f6' },
        { x: 30, w: 10, fill: '#60a5fa' },
      ],
      rec: '$15m full limit!',
      recColor: '#1d4ed8',
    },
  ];

  return (
    <figure className="method-figure">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="Worked example of a $15m xs $25m Aggregate XL with a $10m per-event cap. Scaling severity by 1.5x adds zero aggregate loss because events stay capped at $10m, while adding a 3rd or 4th event erodes the $25m retention."
      >
        {[0, 10, 20, 25, 30, 40].map((v) => (
          <g key={v}>
            <line
              x1={xOf(v)}
              y1={padT}
              x2={xOf(v)}
              y2={height - 26}
              stroke={v === 25 ? '#dc2626' : '#e2e8f0'}
              strokeWidth={v === 25 ? 1.5 : 1}
              strokeDasharray={v === 25 ? '4 3' : undefined}
            />
            <text
              x={xOf(v)}
              y={height - 10}
              textAnchor="middle"
              {...(v === 25 ? { ...muted, fill: '#dc2626', fontWeight: 700 } : muted)}
            >
              ${v}m
            </text>
          </g>
        ))}
        <text x={attX + 4} y={padT - 8} fill="#dc2626" fontSize="10.5" fontWeight="650">
          Agg Retention ($25m)
        </text>

        {rows.map((r, i) => {
          const y = padT + 10 + i * 40;
          return (
            <g key={r.label}>
              <text x={0} y={y + 11} {...type} fontWeight="600">
                {r.label}
              </text>
              <text x={0} y={y + 24} {...muted}>
                {r.sub}
              </text>
              {r.bars.map((b, bi) => (
                <rect
                  key={bi}
                  x={xOf(b.x) + 0.5}
                  y={y + 2}
                  width={Math.max(1, xOf(b.x + b.w) - xOf(b.x) - 1.5)}
                  height={20}
                  rx={3}
                  fill={b.fill}
                />
              ))}
              <text
                x={Math.min(width - 4, xOf(r.bars.reduce((s, b) => s + b.w, 0)) + 6)}
                y={y + 16}
                fill={r.recColor}
                fontSize="10.5"
                fontWeight="650"
              >
                {r.rec}
              </text>
            </g>
          );
        })}
      </svg>
      <figcaption>
        Worked example: <strong>$15m xs $25m Aggregate XL</strong> with a <strong>$10m per-event cap</strong>.
        Once individual storms hit the $10m cap, a 1.5× severity uplift adds <strong>$0</strong> to the aggregate.
        Only additional events (Frequency Cloning or Clustered NegBin) erode the $25m retention.
      </figcaption>
    </figure>
  );
}

function FrequencyClusteringChart() {
  const width = 540;
  const height = 200;
  const padL = 42;
  const padR = 16;
  const padT = 26;
  const padB = 34;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;
  const baseline = padT + plotH;

  // Exact probabilities (%) for mean = 1.5 events/yr:
  // Poisson(1.5) vs Negative Binomial(mean=1.5, dispersion D=3.0 => r=0.75, p=1/3)
  const buckets = [
    { k: '0', pois: 22.3, nb: 43.9 },
    { k: '1', pois: 33.5, nb: 21.9 },
    { k: '2', pois: 25.1, nb: 12.8 },
    { k: '3', pois: 12.6, nb: 7.8 },
    { k: '4', pois: 4.7, nb: 4.9 },
    { k: '5', pois: 1.4, nb: 3.1 },
    { k: '6+', pois: 0.4, nb: 5.6 },
  ];
  const maxPct = 48;
  const groupW = plotW / buckets.length;
  const barW = Math.min(20, (groupW - 14) / 2);
  const yOf = (pct: number) => padT + (1 - pct / maxPct) * plotH;
  const muted = { fill: '#475569', fontSize: 10.5, fontFamily: 'IBM Plex Sans, system-ui, sans-serif' };

  return (
    <figure className="method-figure">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="Comparison of annual event count distributions with the same mean of 1.5 events per year: Poisson vs Clustered Negative Binomial with dispersion 3.0. Negative Binomial produces far more 0-event quiet years and 5-to-6+ burst years."
      >
        {[0, 15, 30, 45].map((pct) => (
          <g key={pct}>
            <line x1={padL} y1={yOf(pct)} x2={width - padR} y2={yOf(pct)} stroke="#e2e8f0" strokeWidth="1" />
            <text x={padL - 6} y={yOf(pct) + 4} textAnchor="end" {...muted}>
              {pct}%
            </text>
          </g>
        ))}

        {/* Highlight the 4+ burst zone */}
        <rect
          x={padL + 4 * groupW - 2}
          y={padT}
          width={3 * groupW + 2}
          height={plotH}
          fill="#eff6ff"
          opacity="0.7"
        />
        <text x={padL + 5.5 * groupW} y={padT + 13} textAnchor="middle" fill="#1d4ed8" fontSize="10" fontWeight="650">
          Aggregate-attaching burst years (4+ events)
        </text>

        {buckets.map((b, i) => {
          const cx = padL + i * groupW + groupW / 2;
          const pH = (b.pois / maxPct) * plotH;
          const nH = (b.nb / maxPct) * plotH;
          return (
            <g key={b.k}>
              <rect x={cx - barW - 2} y={baseline - pH} width={barW} height={pH} rx={2} fill="#0f766e" />
              <rect x={cx + 2} y={baseline - nH} width={barW} height={nH} rx={2} fill="#1d4ed8" />
              <text x={cx} y={baseline + 15} textAnchor="middle" {...muted} fontWeight="600">
                {b.k}
              </text>
            </g>
          );
        })}

        <text x={padL + plotW / 2} y={height - 4} textAnchor="middle" {...muted}>
          Events per simulated year (both curves have the exact same mean: 1.5 events/yr)
        </text>

        {/* Legend */}
        <rect x={padL + 4} y={6} width={10} height={10} rx={2} fill="#0f766e" />
        <text x={padL + 18} y={15} {...muted} fontWeight="600">
          Uniform Poisson (D = 1.0)
        </text>
        <rect x={padL + 178} y={6} width={10} height={10} rx={2} fill="#1d4ed8" />
        <text x={padL + 192} y={15} {...muted} fontWeight="600">
          Clustered NegBin (D = 3.0)
        </text>
      </svg>
      <figcaption>
        Same average frequency (<strong>1.5 events/yr</strong>), completely different aggregate risk.
        <strong> Uniform Poisson</strong> puts only 6.5% of years at 4+ events; <strong>Clustered Negative Binomial (D = 3.0)</strong> puts <strong>13.6%</strong> of years in 4+ event bursts (more than 2× the aggregate-attaching seasons), balanced by more quiet 0-event years.
      </figcaption>
    </figure>
  );
}

function OepVsAepShiftChart() {
  const width = 540;
  const height = 198;
  const padL = 48;
  const padR = 20;
  const padT = 26;
  const padB = 32;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;
  const rps = [2, 5, 10, 25, 50, 100];
  const xOf = (rp: number) => padL + ((Math.log10(rp) - Math.log10(2)) / (Math.log10(100) - Math.log10(2))) * plotW;
  const maxY = 140;
  const yOf = (v: number) => padT + (1 - v / maxY) * plotH;
  const muted = { fill: '#475569', fontSize: 10.5, fontFamily: 'IBM Plex Sans, system-ui, sans-serif' };

  const baseOep = [12, 28, 44, 68, 86, 104];
  const baseAep = [16, 36, 55, 81, 101, 120];
  const aepBoostAep = [22, 50, 74, 102, 120, 136];
  const aepBoostOep = [13, 30, 47, 71, 89, 107];

  const pathOf = (vals: number[]) =>
    vals.map((v, i) => `${i === 0 ? 'M' : 'L'} ${xOf(rps[i]).toFixed(1)} ${yOf(v).toFixed(1)}`).join(' ');

  return (
    <figure className="method-figure">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="Return period curves comparing Base OEP and Base AEP against AEP-Targeted Reshaped OEP and AEP. AEP targeting lifts the AEP curve substantially while keeping single-event OEP nearly unchanged."
      >
        {[0, 35, 70, 105, 140].map((v) => (
          <g key={v}>
            <line x1={padL} y1={yOf(v)} x2={width - padR} y2={yOf(v)} stroke="#e2e8f0" strokeWidth="1" />
            <text x={padL - 6} y={yOf(v) + 4} textAnchor="end" {...muted}>
              ${v}m
            </text>
          </g>
        ))}
        {rps.map((rp) => (
          <g key={rp}>
            <line x1={xOf(rp)} y1={padT} x2={xOf(rp)} y2={padT + plotH} stroke="#f1f5f9" strokeWidth="1" />
            <text x={xOf(rp)} y={padT + plotH + 15} textAnchor="middle" {...muted}>
              {rp}yr
            </text>
          </g>
        ))}

        <path d={pathOf(baseOep)} fill="none" stroke="#94a3b8" strokeWidth="2" strokeDasharray="4 3" />
        <path d={pathOf(aepBoostOep)} fill="none" stroke="#0f766e" strokeWidth="2" />
        <path d={pathOf(baseAep)} fill="none" stroke="#cbd5e1" strokeWidth="2" strokeDasharray="4 3" />
        <path d={pathOf(aepBoostAep)} fill="none" stroke="#1d4ed8" strokeWidth="2.6" />

        {/* Callout arrow between Base AEP and Targeted AEP at 10yr */}
        <line x1={xOf(10)} y1={yOf(55) - 3} x2={xOf(10)} y2={yOf(74) + 3} stroke="#1d4ed8" strokeWidth="1.5" />
        <text x={xOf(10) + 6} y={yOf(66)} fill="#1d4ed8" fontSize="10" fontWeight="650">
          +35% AEP (multi-event stacking)
        </text>
        <text x={xOf(25) + 4} y={yOf(68) + 14} fill="#0f766e" fontSize="10" fontWeight="600">
          OEP barely moves (+4%)
        </text>

        {/* Legend */}
        <line x1={padL} y1={11} x2={padL + 16} y2={11} stroke="#94a3b8" strokeWidth="2" strokeDasharray="4 3" />
        <text x={padL + 20} y={15} {...muted}>Base OEP/AEP</text>
        <line x1={padL + 115} y1={11} x2={padL + 131} y2={11} stroke="#0f766e" strokeWidth="2" />
        <text x={padL + 135} y={15} {...muted}>Reshaped OEP</text>
        <line x1={padL + 235} y1={11} x2={padL + 251} y2={11} stroke="#1d4ed8" strokeWidth="2.6" />
        <text x={padL + 255} y={15} {...muted} fontWeight="600">Reshaped AEP (Targeted)</text>
      </svg>
      <figcaption>
        <strong>AEP Targeting</strong> prioritizes adding a 2nd or 3rd moderate event into already-active years.
        That lifts the <strong>AEP curve</strong> (aggregate retention erosion) sharply while keeping single-event <strong>OEP</strong> realistic.
      </figcaption>
    </figure>
  );
}

export function CurveShiftingMethodology({ onClose }: { onClose?: () => void }) {
  const [guideSort, setGuideSort] = useState<TableSort | null>(null);
  const guideRows = sortBy(METHOD_GUIDE, guideSort, (row, column) => {
    if (column === 'problem') return row.problem;
    if (column === 'technique') return row.technique;
    if (column === 'why') return row.why;
    return null;
  });
  return (
    <div className="method-note" data-testid="curve-shifting-methodology" style={{ maxWidth: 860, margin: '0 auto' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14, gap: 12 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 18 }}>Curve Shifting &amp; YELT Reshaping — Methodology</h2>
          <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 2 }}>
            How severity uplifts, frequency cloning, clustering, year-block resampling, and OEP/AEP targeting work under the hood.
          </div>
        </div>
        {onClose && (
          <button type="button" className="btn btn-ghost" onClick={onClose}>
            ← Back
          </button>
        )}
      </div>

      <section className="method-lecture">
        <h2>1. Two Tools, Two Different Jobs</h2>
        <p>
          RoaringLion gives you two non-destructive ways to express an underwriter’s view when a vendor cat model
          disagrees with historical experience:
        </p>
        <ul style={{ margin: '6px 0 10px 18px', fontSize: 13, lineHeight: 1.55 }}>
          <li>
            <strong>Skew Adjusted View (Structuring Studio → UpliftSet):</strong> multiplies the dollar size of
            existing simulated events along a piecewise severity curve. Fast, reversible, and flows automatically
            into Structuring Studio, Deal Analytics, Portfolio Returns, and the Optimizer—<em>without changing event counts</em>.
          </li>
          <li>
            <strong>Non-Destructive YELT Reshaper (Simulation Sets):</strong> builds a brand-new Simulation Set by
            scaling severity, injecting/thinning real events (<strong>Poisson</strong>, <strong>Clustered NegBin</strong>,
            or <strong>Year-Block</strong>), and/or matching exact <strong>OEP</strong> and <strong>AEP</strong> return-period targets.
          </li>
        </ul>
      </section>

      <section className="method-lecture">
        <h2>2. Piecewise Severity Uplift — Great for Occurrence, Limited for Capped Aggregates</h2>
        <p>
          In the <strong>Adjusted View Shaper</strong>, you enter target OEP losses (or mimic a fitted Pareto/Burn curve).
          For each return period, the engine computes a multiplier <code>factor = target / model</code> at the
          model’s unadjusted loss threshold, then linearly interpolates that multiplier for every simulated event.
        </p>
        <p className="method-formula">
          L’<sub>event</sub> = L<sub>event</sub> × f(L<sub>event</sub>) &nbsp;&nbsp;(event count per year N<sub>t</sub> stays identical)
        </p>
        <p>
          Because <code>N<sub>t</sub></code> never changes, severity uplift works well on <strong>Occurrence XL</strong> layers.
          On an <strong>Aggregate XL</strong> with a per-event cap, however, multiplying already-capped storms adds zero
          aggregate erosion:
        </p>
        <AggregateCapExampleChart />
      </section>

      <section className="method-lecture">
        <h2>3. Frequency Scaling: Uniform (Poisson) vs. Clustered (NegBin) vs. Year-Block</h2>
        <p>
          When historical burns show the vendor model is missing <em>frequency</em> (very common in Severe Convective Storm,
          wildfire, and active hurricane periods), use the <strong>YELT Reshaper</strong> to clone or thin real catalog events:
        </p>
        <ul style={{ margin: '6px 0 10px 18px', fontSize: 13, lineHeight: 1.55 }}>
          <li>
            <strong>Uniform (Poisson):</strong> clones <code>(f − 1) × N</code> real events and drops them independently
            into random trials <code>1…10,000</code>. Raises AEP faster than OEP and erodes aggregate retentions even under
            per-event caps.
          </li>
          <li>
            <strong>Clustered (Negative Binomial, Dispersion D &gt; 1):</strong> draws a Gamma activity weight per trial
            (<code>k = μ / (D − 1)</code>) before assigning cloned events. Quiet years stay quiet while active seasons
            receive multi-event bursts—matching the overdispersed clustering seen in real SCS, wildfire, and ENSO seasons.
          </li>
          <li>
            <strong>Year-Block Resampling:</strong> clones (or removes) <em>entire active simulated years</em> as intact
            blocks into quiet trials. Because every event in a cloned season moves together with its original event IDs and
            calendar days, this preserves <strong>100% of intra-year clustering</strong> and, when applied to a shared
            Simulation Set, preserves <strong>cross-peril and cross-programme correlation</strong> in portfolio rollups.
          </li>
        </ul>
        <p className="method-formula">
          NegBin Gamma–Poisson mixture: &nbsp;Var(N<sub>add</sub>) / E[N<sub>add</sub>] = 1 + μ<sub>add</sub> / k = D
        </p>
        <FrequencyClusteringChart />
      </section>

      <section className="method-lecture">
        <h2>4. Two-Way OEP vs. AEP Exceedance Targeting</h2>
        <p>
          Both target loops walk your return-period anchors <strong>top-down</strong> (highest loss band first) and either
          inject or thin real catalog events so the final YELT matches your exact exceedance probabilities:
        </p>
        <ul style={{ margin: '6px 0 10px 18px', fontSize: 13, lineHeight: 1.55 }}>
          <li>
            <strong>OEP Targets (Single-Event Curve):</strong> when a band needs more exceedances, the reshaper injects
            in-band events into <em>quiet years</em> (<code>OEP ≤ target</code>) so upper OEP bands stay untouched. Ideal for
            Occurrence XL, Cat Bonds, and ILW industry curves.
          </li>
          <li>
            <strong>AEP Targets (Aggregate Annual Curve):</strong> when a band needs more aggregate exceedances, the
            reshaper prioritizes <em>already-active years</em> below the target (<code>0 &lt; AEP ≤ target</code>) and adds
            a 2nd/3rd real event sized to cross the gap—lifting AEP naturally without creating unrealistic mega-events on the OEP curve.
          </li>
        </ul>
        <OepVsAepShiftChart />
      </section>

      <section className="method-lecture">
        <h2>5. Key Parameters: Seed, Dispersion (D) &amp; Portfolio Rollups</h2>
        <ul style={{ margin: '6px 0 10px 18px', fontSize: 13, lineHeight: 1.55 }}>
          <li>
            <strong>Seed (e.g. <code>2027</code>):</strong> the starting number for the random number generator that picks
            which catalog events to clone and which simulated years (<code>1…N</code>) receive them. Same settings + same
            seed always produce the <strong>exact same YELT, EL, and TVaR</strong> for full auditability. Change the seed
            only if you want a fresh random draw to check sensitivity to simulation noise; otherwise leave it at <code>2027</code>.
          </li>
          <li>
            <strong>Dispersion (D, e.g. <code>2.5</code> — Clustered NegBin only):</strong> controls how tightly added
            events cluster into active burst seasons (the variance-to-mean ratio <code>D = Var(N) / E[N]</code>).
            It does <em>not</em> change average event frequency or ground-up AAL—only how events group across years:
            <code> D = 1.0</code> is pure independent Poisson; <code>D = 2.0–3.5</code> produces realistic clustered
            SCS, wildfire, or active hurricane seasons (recommended starting range for Aggregate XL); <code>D = 5.0+</code> creates
            extreme boom-or-bust seasons.
          </li>
          <li>
            <strong>Rolling Up Modified Deals With the Rest of the Book:</strong> <em>All</em> curve-shifting modes
            (Severity Uplift, Poisson, Clustered NegBin, Year-Block, and OEP/AEP Targets) roll up cleanly with every
            unmodified deal in Portfolio Returns, Deal Analytics, Euler Co-TVaR, and the Optimizer without breaking
            anything—every trial <code>1…N</code> stays aligned across the book. In all modes, the deal’s original
            events keep their exact original trial &amp; event IDs (preserving correlation with other deals). Only newly
            cloned events in Poisson/NegBin land in new random years on that deal (making the added events slightly more
            diversifying at the portfolio tail); use <strong>Year-Block Resampling</strong> on a shared Simulation Set
            only when you want whole reshaped seasons to stay 100% synchronized across multiple deals simultaneously.
          </li>
        </ul>
      </section>

      <section className="method-lecture">
        <h2>6. Quick Guide — Which Method Should I Use?</h2>
        <div className="table-wrap">
          <table className="dense-table">
            <thead>
              <tr>
                <SortableTh column="problem" sort={guideSort} onSort={(column) => setGuideSort((current) => toggleSort(current, column))}>Deal / Problem</SortableTh>
                <SortableTh column="technique" sort={guideSort} onSort={(column) => setGuideSort((current) => toggleSort(current, column))}>Recommended Technique</SortableTh>
                <SortableTh column="why" sort={guideSort} onSort={(column) => setGuideSort((current) => toggleSort(current, column))}>Why</SortableTh>
              </tr>
            </thead>
            <tbody>
              {guideRows.map((row) => (
                <tr key={row.problem}>
                  <td><strong>{row.problem}</strong></td>
                  <td>{row.technique}</td>
                  <td>{row.why}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
