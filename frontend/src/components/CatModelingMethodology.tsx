import { useState } from 'react';
import { SortableTh } from './SortableTh';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';

const FORMAT_ROWS = [
  {
    format: 'RMS ELT',
    required: 'EventID, mean / Loss, plus Rate or paired Event-Rate table',
    optional: 'StdDevI / Standard Deviation Independent, StdDevC / Standard Deviation Correlated, Exposure, Region/Peril',
    path: 'Simulates to 100,000 years on the shared catalogue occurrence clock with Beta SU capped at Exposure',
  },
  {
    format: 'RMS PLT',
    required: 'Period, EventID, Loss, declared num_trials',
    optional: 'Day (from file or event-info table), Region/Peril',
    path: 'Kept at native length for standalone pricing; expanded & rank-reordered to 100k for portfolio UNL',
  },
  {
    format: 'AIR YELT / YLT',
    required: 'Year, EventID, Loss, declared num_trials',
    optional: 'Day (from file or event-info table), Region/Peril',
    path: 'Already simulated — never re-simulated; native length prices the deal, 100k book view feeds UNL',
  },
  {
    format: 'AIR ELT',
    required: 'EventID, Rate, Mean, declared unit',
    optional: 'StdDevI, StdDevC, Exposure (AIR YLT preferred when both are supplied)',
    path: 'Simulates to 100,000 years on the shared AIR catalogue occurrence clock with Beta SU',
  },
] as const;

const PRESERVATION_ROWS = [
  {
    capability: 'Standalone deal EL, OEP, AEP & layer recoveries',
    status: 'Preserved (exact)',
    detail: 'Always priced on the deal’s native vendor view (RMS or AIR) at its uploaded or 100k simulated length.',
  },
  {
    capability: 'Declared loss units (USD, USD_K, USD_M) & vendor EventIDs',
    status: 'Preserved (exact)',
    detail: 'Converted explicitly to stored $M at ingest; never rescaled by magnitude. Vendor EventIDs stay on the native table.',
  },
  {
    capability: 'Same-vendor occurrence clash & hours-clause coincidence',
    status: 'Preserved (same vendor as master)',
    detail: 'Deals on the active master catalogue share the exact (trial_id, EventID, day) clock and net directly in UNL/retro.',
  },
  {
    capability: 'Portfolio tail contribution from single-vendor deals (no EDM/CEDE)',
    status: 'Preserved via Iman-Conover',
    detail: 'Same loss amounts placed on master years by peril-region Gaussian copula at configurable rho (0.00 for non-overlapping perils).',
  },
  {
    capability: 'Sub-regional Cresta / county footprint & lat/lon clash',
    status: 'Not recoverable without EDM/CEDE',
    detail: 'A loss table without exposure locations cannot reconstruct county-level correlation or surge vs. wind split.',
  },
  {
    capability: 'True AIR EventID ↔ RMS EventID event identity & site-level SU',
    status: 'Not recoverable without EDM/CEDE',
    detail: 'AIR and RMS catalogues do not share storm numbers; cross-vendor mapping aligns annual tails, not individual storm IDs.',
  },
] as const;

/** Diagram 1: Ingest pipeline from vendor CSV/Parquet files into canonical YELT. */
function IngestPipelineDiagram() {
  const width = 680;
  const height = 196;
  const font = { fontFamily: 'IBM Plex Sans, system-ui, sans-serif' };
  const inputs = [
    { y: 16, label: 'RMS ELT', sub: 'Rate or Event-Rate table' },
    { y: 60, label: 'RMS PLT', sub: 'Period + EventID + Loss' },
    { y: 104, label: 'AIR YELT / YLT', sub: 'Year + EventID + Loss' },
    { y: 148, label: 'AIR ELT', sub: 'Rate + Mean + SDs + Exp' },
  ];

  return (
    <figure className="method-figure">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="Ingest pipeline showing RMS ELT, RMS PLT, AIR YELT/YLT, and AIR ELT flowing through header detection, unit conversion, and validation into a canonical Parquet YELT."
      >
        <defs>
          <marker id="cat-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
            <path d="M 0 1 L 8 5 L 0 9 z" fill="#475569" />
          </marker>
        </defs>

        {inputs.map((item) => (
          <g key={item.label}>
            <rect x="10" y={item.y} width="154" height="34" rx="6" fill="#f8fafc" stroke="#173762" strokeWidth="1.2" />
            <text x="20" y={item.y + 15} fontSize="11.5" fontWeight="650" fill="#0f172a" {...font}>
              {item.label}
            </text>
            <text x="20" y={item.y + 28} fontSize="9.8" fill="#475569" {...font}>
              {item.sub}
            </text>
            <line x1="164" y1={item.y + 17} x2="206" y2="96" stroke="#64748b" strokeWidth="1.15" markerEnd="url(#cat-arrow)" />
          </g>
        ))}

        {/* Validation & Unit Conversion box */}
        <rect x="210" y="26" width="218" height="140" rx="8" fill="#f0fdfa" stroke="#115e59" strokeWidth="1.4" />
        <text x="224" y="48" fontSize="12" fontWeight="700" fill="#115e59" {...font}>
          Header Detection &amp; Guardrails
        </text>
        <text x="224" y="68" fontSize="10.5" fill="#0f172a" {...font}>• Detect by columns, never filename</text>
        <text x="224" y="86" fontSize="10.5" fill="#0f172a" {...font}>• Explicit unit: USD, USD_K, USD_M → $M</text>
        <text x="224" y="104" fontSize="10.5" fill="#0f172a" {...font}>• Open region-peril keys (e.g. US-HI-WS)</text>
        <text x="224" y="122" fontSize="10.5" fill="#0f172a" {...font}>• Vendor day from file or event table</text>
        <text x="224" y="140" fontSize="10.5" fill="#991b1b" fontWeight="600" {...font}>• Reject missing Rate, unit, or truncated rows</text>
        <text x="224" y="156" fontSize="9.8" fill="#475569" {...font}>(failed ELTs never fall back to claims)</text>

        <line x1="428" y1="96" x2="466" y2="96" stroke="#115e59" strokeWidth="1.5" markerEnd="url(#cat-arrow)" />

        {/* Canonical Parquet YELT box */}
        <rect x="470" y="34" width="200" height="124" rx="8" fill="#eff6ff" stroke="#173762" strokeWidth="1.5" />
        <text x="484" y="56" fontSize="12" fontWeight="700" fill="#173762" {...font}>
          Canonical Parquet YELT
        </text>
        <text x="484" y="76" fontSize="10.5" fill="#0f172a" fontFamily="ui-monospace, SFMono-Regular, monospace">
          trial_id (uint32)
        </text>
        <text x="484" y="93" fontSize="10.5" fill="#0f172a" fontFamily="ui-monospace, SFMono-Regular, monospace">
          event_id (uint64)
        </text>
        <text x="484" y="110" fontSize="10.5" fill="#0f172a" fontFamily="ui-monospace, SFMono-Regular, monospace">
          day_of_year (uint16)
        </text>
        <text x="484" y="127" fontSize="10.5" fill="#0f172a" fontFamily="ui-monospace, SFMono-Regular, monospace">
          rp_id → rp_keys_json
        </text>
        <text x="484" y="144" fontSize="10.5" fill="#0f172a" fontFamily="ui-monospace, SFMono-Regular, monospace">
          loss_amount ($M float64)
        </text>
      </svg>
      <figcaption>
        Every vendor format normalizes into the same columnar Parquet YELT sorted by (trial, day, event). Declared units
        convert explicitly to $M with zero magnitude guessing, and custom vendor region-peril keys travel all the way into
        the Rust EP split kernel.
      </figcaption>
    </figure>
  );
}

/** Diagram 2: Bounded Beta secondary uncertainty vs unbounded LogNormal + shared StdDevC shock. */
function BetaSecondaryUncertaintyChart() {
  const width = 640;
  const height = 210;
  const padL = 44;
  const padR = 24;
  const padT = 28;
  const padB = 34;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;
  const baseY = padT + plotH;
  const font = { fontFamily: 'IBM Plex Sans, system-ui, sans-serif' };

  // Smooth schematic Beta(alpha=2.2, beta=3.2) supported strictly on [0, Exposure=1.0]
  const expX = padL + plotW * 0.76;
  const betaPoints: string[] = [];
  for (let i = 0; i <= 60; i++) {
    const u = i / 60;
    const density = Math.pow(u, 1.2) * Math.pow(1 - u, 2.2) * 14.2;
    const x = padL + u * (expX - padL);
    const y = baseY - Math.min(1, density) * (plotH - 12);
    betaPoints.push(`${x.toFixed(1)},${y.toFixed(1)}`);
  }
  const betaFill = `${padL},${baseY} ${betaPoints.join(' ')} ${expX.toFixed(1)},${baseY}`;

  // Schematic LogNormal spilling past Exposure cap
  const lnPoints: string[] = [];
  for (let i = 1; i <= 75; i++) {
    const xNorm = (i / 75) * 1.3;
    const mu = -0.95;
    const sig = 0.65;
    const lnVal = (1 / (xNorm * sig * Math.sqrt(2 * Math.PI))) * Math.exp(-Math.pow(Math.log(xNorm) - mu, 2) / (2 * sig * sig));
    const x = padL + (xNorm / 1.3) * plotW;
    const y = baseY - Math.min(1, lnVal * 0.65) * (plotH - 12);
    lnPoints.push(`${x.toFixed(1)},${y.toFixed(1)}`);
  }

  const meanX = padL + (expX - padL) * 0.41;

  return (
    <figure className="method-figure">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="Density comparison showing Beta secondary uncertainty strictly bounded between zero and Exposure, while LogNormal spills past the Exposure limit."
      >
        <line x1={padL} y1={baseY} x2={width - padR} y2={baseY} stroke="#cbd5e1" strokeWidth="1.2" />
        <line x1={padL} y1={padT} x2={padL} y2={baseY} stroke="#cbd5e1" strokeWidth="1.2" />

        {/* LogNormal spill highlight past Exposure */}
        <rect x={expX} y={padT} width={width - padR - expX} height={plotH} fill="#fef2f2" />
        <text x={expX + 8} y={padT + 15} fontSize="10" fontWeight="650" fill="#991b1b" {...font}>
          Impossible (&gt; Exposure)
        </text>

        {/* Beta fill & curve */}
        <polygon points={betaFill} fill="rgba(17, 94, 89, 0.16)" />
        <polyline points={betaPoints.join(' ')} fill="none" stroke="#115e59" strokeWidth="2.3" />

        {/* LogNormal dashed curve */}
        <polyline points={lnPoints.join(' ')} fill="none" stroke="#b91c1c" strokeWidth="1.6" strokeDasharray="5 4" />

        {/* Mean & Exposure vertical lines */}
        <line x1={meanX} y1={padT + 16} x2={meanX} y2={baseY} stroke="#173762" strokeWidth="1.2" strokeDasharray="3 3" />
        <text x={meanX + 4} y={padT + 26} fontSize="10.5" fontWeight="600" fill="#173762" {...font}>
          ELT Mean
        </text>

        <line x1={expX} y1={padT} x2={expX} y2={baseY} stroke="#0f172a" strokeWidth="1.5" />
        <text x={expX - 58} y={padT + 13} fontSize="10.5" fontWeight="700" fill="#0f172a" {...font}>
          Exposure Cap
        </text>

        {/* Legend */}
        <line x1={padL + 10} y1="14" x2={padL + 30} y2="14" stroke="#115e59" strokeWidth="2.3" />
        <text x={padL + 36} y="18" fontSize="11" fill="#0f172a" fontWeight="600" {...font}>
          Beta SU on [0, Exposure] (StdDevC shared + StdDevI per deal)
        </text>
        <line x1={padL + 370} y1="14" x2={padL + 390} y2="14" stroke="#b91c1c" strokeWidth="1.6" strokeDasharray="5 4" />
        <text x={padL + 396} y="18" fontSize="11" fill="#475569" {...font}>
          Unbounded LogNormal
        </text>

        {/* Axis labels */}
        <text x={padL - 4} y={baseY + 16} fontSize="10.5" fill="#475569" {...font}>0</text>
        <text x={expX - 24} y={baseY + 16} fontSize="10.5" fontWeight="600" fill="#0f172a" {...font}>Exposure</text>
        <text x={padL + plotW / 2 - 70} y={height - 4} fontSize="10.5" fill="#475569" {...font}>
          Simulated event severity on (trial, EventID)
        </text>
      </svg>
      <figcaption>
        For each simulated occurrence on a vendor catalogue, the platform draws one shared correlated shock (StdDevC) per
        occurrence (trial, EventID, day) and blends each row’s independent shock (StdDevI) so the row’s total CV equals
        (StdDevI + StdDevC) / mean while strictly respecting the [0, Exposure] Beta support. When one event is split over
        several region rows, the SD of the event total is sqrt(sum StdDevI²) + sum StdDevC. When both SDs are 0, severity
        equals the capped mean.
      </figcaption>
    </figure>
  );
}

/** Diagram 3: Why raw tiling fails vs Divisor Repeat + Iman-Conover reorder. */
function ShortYltExpansionChart() {
  const width = 660;
  const height = 198;
  const font = { fontFamily: 'IBM Plex Sans, system-ui, sans-serif' };
  // 4 native years repeated 2x = 8 book years
  const rawTiled = [12, 42, 8, 28, 12, 42, 8, 28];
  const reordered = [42, 8, 28, 12, 28, 12, 42, 8];
  const colors = ['#173762', '#b91c1c', '#64748b', '#0f766e'];
  const rawIdx = [0, 1, 2, 3, 0, 1, 2, 3];
  const reoIdx = [1, 2, 3, 0, 3, 0, 1, 2];

  const renderBars = (
    offsetX: number,
    title: string,
    titleColor: string,
    vals: number[],
    idxs: number[],
    note: string,
  ) => {
    const plotW = 286;
    const baseY = 148;
    const maxH = 92;
    const barW = 26;
    const gap = 9;
    return (
      <g>
        <text x={offsetX} y="20" fontSize="12" fontWeight="700" fill={titleColor} {...font}>
          {title}
        </text>
        <line x1={offsetX} y1={baseY} x2={offsetX + plotW} y2={baseY} stroke="#cbd5e1" strokeWidth="1.1" />
        {vals.map((v, i) => {
          const h = (v / 45) * maxH;
          const x = offsetX + 6 + i * (barW + gap);
          const y = baseY - h;
          return (
            <g key={`${title}-${i}`}>
              <rect x={x} y={y} width={barW} height={h} rx="2" fill={colors[idxs[i]]} opacity={0.9} />
              <text x={x + 5} y={baseY + 13} fontSize="9.5" fill="#475569" {...font}>
                Y{i + 1}
              </text>
            </g>
          );
        })}
        <text x={offsetX} y="182" fontSize="10.2" fill="#475569" {...font}>
          {note}
        </text>
      </g>
    );
  };

  return (
    <figure className="method-figure">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="Side-by-side bar chart comparing raw tiling of a short YLT against divisor repeat plus Iman-Conover whole-year reordering."
      >
        {renderBars(
          14,
          'Raw Tiling (Rejected)',
          '#991b1b',
          rawTiled,
          rawIdx,
          'Y1 and Y5 (and Y2 and Y6) are exact periodic copies — fabricates dependence.',
        )}
        <line x1="330" y1="14" x2="330" y2="188" stroke="#e2e8f0" strokeWidth="1.2" />
        {renderBars(
          352,
          'Repeat + Iman-Conover Whole-Year Reorder',
          '#115e59',
          reordered,
          reoIdx,
          'Exact same annual multiset (EL, OEP, AEP unchanged) aligned to master ranks.',
        )}
      </svg>
      <figcaption>
        Example expanding 4 native years onto 8 book years (same logic as 10k, 20k, 25k, or 50k onto 100,000). Whole
        years move together so OEP and AEP match the native table identically. When native N does not divide 100,000, the
        platform expands by empirical quantiles and scales each region-peril once so mapped AAL equals native AAL for roll-up
        (within 2%; a thinly hit region keeps its loss sizes instead) while standalone pricing always remains on the native
        table.
      </figcaption>
    </figure>
  );
}

/** Diagram 4: Orthogonal axes — Model View (RMS/AIR) vs Uplift View (UNADJUSTED/ADJUSTED). */
function TwoAxesMatrixDiagram() {
  const width = 640;
  const height = 196;
  const font = { fontFamily: 'IBM Plex Sans, system-ui, sans-serif' };

  return (
    <figure className="method-figure">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="2 by 2 matrix showing Model View (RMS vs AIR) on the horizontal axis and Uplift View (Unadjusted vs Adjusted) on the vertical axis."
      >
        {/* Column headers */}
        <text x="275" y="20" textAnchor="middle" fontSize="11.5" fontWeight="700" fill="#173762" {...font}>
          Model View: RMS (nativeSimSetId)
        </text>
        <text x="515" y="20" textAnchor="middle" fontSize="11.5" fontWeight="700" fill="#115e59" {...font}>
          Model View: AIR (nativeSimSetId)
        </text>

        {/* Row headers */}
        <text x="16" y="72" fontSize="11.5" fontWeight="700" fill="#0f172a" {...font}>
          ViewOfRisk:
        </text>
        <text x="16" y="88" fontSize="11" fill="#475569" {...font}>
          UNADJUSTED
        </text>
        <text x="16" y="144" fontSize="11.5" fontWeight="700" fill="#0f172a" {...font}>
          ViewOfRisk:
        </text>
        <text x="16" y="160" fontSize="11" fill="#475569" {...font}>
          ADJUSTED
        </text>

        {/* Cells */}
        <rect x="165" y="34" width="220" height="64" rx="7" fill="#eff6ff" stroke="#173762" strokeWidth="1.2" />
        <text x="180" y="57" fontSize="11" fontWeight="650" fill="#0f172a" {...font}>RMS · Unadjusted</text>
        <text x="180" y="74" fontSize="10" fill="#475569" {...font}>Raw RMS table via sim_set_id</text>
        <text x="180" y="88" fontSize="9.8" fill="#475569" {...font}>Growth = 1 · ITV = 1 · LAE = 1</text>

        <rect x="405" y="34" width="220" height="64" rx="7" fill="#f0fdfa" stroke="#115e59" strokeWidth="1.2" />
        <text x="420" y="57" fontSize="11" fontWeight="650" fill="#0f172a" {...font}>AIR · Unadjusted</text>
        <text x="420" y="74" fontSize="10" fill="#475569" {...font}>Raw AIR table via sim_set_id</text>
        <text x="420" y="88" fontSize="9.8" fill="#475569" {...font}>Growth = 1 · ITV = 1 · LAE = 1</text>

        <rect x="165" y="110" width="220" height="68" rx="7" fill="#dbeafe" stroke="#173762" strokeWidth="1.5" />
        <text x="180" y="133" fontSize="11" fontWeight="700" fill="#173762" {...font}>RMS · Adjusted</text>
        <text x="180" y="150" fontSize="10" fill="#0f172a" {...font}>RMS table + deal uplift rules</text>
        <text x="180" y="165" fontSize="9.8" fill="#475569" {...font}>(Growth × ITV × LAE + severity curve)</text>

        <rect x="405" y="110" width="220" height="68" rx="7" fill="#ccfbf1" stroke="#115e59" strokeWidth="1.5" />
        <text x="420" y="133" fontSize="11" fontWeight="700" fill="#115e59" {...font}>AIR · Adjusted</text>
        <text x="420" y="150" fontSize="10" fill="#0f172a" {...font}>AIR table + deal uplift rules</text>
        <text x="420" y="165" fontSize="9.8" fill="#475569" {...font}>(Growth × ITV × LAE + severity curve)</text>
      </svg>
      <figcaption>
        Model View (RMS vs. AIR) and Uplift View (Unadjusted vs. Adjusted) are strictly independent axes. Switching the
        active model view points ContractFull.sim_set_id at that vendor’s native table; the existing uplift DAG runs
        unchanged. Optional layer or peril overrides run a separate DAG pass per vendor so RMS and AIR are never blended
        inside one pass.
      </figcaption>
    </figure>
  );
}

/** Diagram 5: Effect of Gaussian copula rho on master vs cross-vendor rank alignment. */
function CopulaRhoComparisonChart() {
  const width = 660;
  const height = 212;
  const font = { fontFamily: 'IBM Plex Sans, system-ui, sans-serif' };

  // Deterministic pseudo-normal rank pairs for three rho panels
  const baseZ1 = [-1.9, -1.5, -1.3, -1.1, -0.9, -0.7, -0.5, -0.4, -0.2, -0.1, 0.0, 0.15, 0.3, 0.45, 0.6, 0.8, 1.0, 1.25, 1.55, 1.95];
  const baseZ2 = [0.8, -0.9, 1.4, -0.2, -1.3, 1.1, -0.7, 0.5, 1.6, -1.5, 0.2, -0.6, 1.2, -1.1, 0.4, -0.8, 0.9, -0.3, 0.6, -0.5];

  const panels = [
    { offsetX: 16, rho: 0.0, title: 'rho = 0.00 (Non-overlapping)', color: '#64748b', caption: 'e.g. CS with no master CS' },
    { offsetX: 232, rho: 0.7, title: 'rho = 0.70 (Default overlap)', color: '#115e59', caption: 'e.g. US-FL-WS / US-CA-EQ' },
    { offsetX: 448, rho: 1.0, title: 'rho = 1.00 (Rank lockstep)', color: '#173762', caption: 'Same-vendor short table' },
  ];

  const boxW = 192;
  const boxH = 126;
  const topY = 34;

  const toPct = (z: number) => Math.max(0.05, Math.min(0.95, 0.5 + z * 0.21));

  return (
    <figure className="method-figure">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="Three rank scatter plots illustrating Gaussian copula tail alignment at rho equals 0.00, 0.70, and 1.00 between master catalogue annual ranks and mapped deal annual ranks."
      >
        {panels.map((panel) => (
          <g key={panel.title}>
            <text x={panel.offsetX + boxW / 2} y="22" textAnchor="middle" fontSize="11" fontWeight="700" fill={panel.color} {...font}>
              {panel.title}
            </text>
            <rect x={panel.offsetX} y={topY} width={boxW} height={boxH} rx="5" fill="#f8fafc" stroke="#cbd5e1" strokeWidth="1.1" />
            {/* Highlight top-right tail quadrant */}
            <rect
              x={panel.offsetX + boxW * 0.72}
              y={topY}
              width={boxW * 0.28}
              height={boxH * 0.28}
              fill="rgba(17, 94, 89, 0.09)"
            />
            <text x={panel.offsetX + boxW - 4} y={topY + 12} textAnchor="end" fontSize="8.8" fill="#115e59" {...font}>
              Tail zone
            </text>
            {baseZ1.map((z1, idx) => {
              const z2 = baseZ2[idx];
              const yZ = panel.rho * z1 + Math.sqrt(Math.max(0, 1 - panel.rho * panel.rho)) * z2;
              const cx = panel.offsetX + toPct(z1) * boxW;
              const cy = topY + (1 - toPct(yZ)) * boxH;
              return <circle key={idx} cx={cx} cy={cy} r="3.2" fill={panel.color} opacity={0.85} />;
            })}
            <text x={panel.offsetX + boxW / 2} y={topY + boxH + 15} textAnchor="middle" fontSize="9.8" fill="#475569" {...font}>
              Master annual rank →
            </text>
            <text x={panel.offsetX + boxW / 2} y={topY + boxH + 30} textAnchor="middle" fontSize="9.8" fontWeight="600" fill={panel.color} {...font}>
              {panel.caption}
            </text>
          </g>
        ))}
      </svg>
      <figcaption>
        Cross-vendor Iman-Conover mapping reorders whole year blocks per peril-region onto the active master’s annual rank
        using Van der Waerden normal scores: Z_target × rho + Z_noise × sqrt(1 − rho²). Loss amounts are untouched; only
        which master year each block lands on changes.
      </figcaption>
    </figure>
  );
}

export function CatModelingMethodology() {
  const [fmtSort, setFmtSort] = useState<TableSort | null>(null);
  const [presSort, setPresSort] = useState<TableSort | null>(null);

  const sortedFormats = sortBy([...FORMAT_ROWS], fmtSort, (row, col) => {
    if (col === 'required') return row.required;
    if (col === 'optional') return row.optional;
    if (col === 'path') return row.path;
    return row.format;
  });

  const sortedPreservation = sortBy([...PRESERVATION_ROWS], presSort, (row, col) => {
    if (col === 'status') return row.status;
    if (col === 'detail') return row.detail;
    return row.capability;
  });

  return (
    <div className="method-note" data-testid="cat-modeling-methodology">
      <section className="method-lecture">
        <h2>1. Vendor Loss Table Ingest &amp; Unit Guardrails</h2>
        <p>
          The platform ingests RMS and AIR catastrophe model outputs in CSV or Parquet across both the{' '}
          <strong>SimSet Catalog</strong> and <strong>Submission Drop-in</strong>. Every file is detected by its column
          headers rather than its filename and normalized into one canonical columnar Parquet YELT sorted by{' '}
          <code>(trial_id, day_of_year, event_id)</code>.
        </p>
        <ul>
          <li>
            <strong>Explicit units only:</strong> Uploaders declare <code>USD</code>, <code>USD_K</code>, or{' '}
            <code>USD_M</code> (plus <code>USD_B</code> for industry catalogues). Amounts convert explicitly to stored{' '}
            <code>$M</code>. The platform never guesses or rescales units from number magnitude.
          </li>
          <li>
            <strong>Missing Rate on RMS ELTs:</strong> Pair the ELT with an uploaded vendor Event-Rate / Event-Info table
            for the same catalogue ID. If neither a <code>Rate</code> column nor an event-rate table is provided, ingest
            rejects clearly — a failed ELT never falls back to claims parsing.
          </li>
          <li>
            <strong>Open region-peril keys:</strong> Vendor keys such as <code>US-HI-WS</code> are accepted and stored in{' '}
            <code>sim_sets.rp_keys_json</code>, then passed directly into the Rust EP split kernel.
          </li>
        </ul>
        <IngestPipelineDiagram />
        <div className="table-wrap" style={{ marginTop: 12 }}>
          <table data-testid="method-formats-table">
            <thead>
              <tr>
                <SortableTh column="format" sort={fmtSort} onSort={(c) => setFmtSort((cur) => toggleSort(cur, c))}>
                  Format
                </SortableTh>
                <SortableTh column="required" sort={fmtSort} onSort={(c) => setFmtSort((cur) => toggleSort(cur, c))}>
                  Required Columns
                </SortableTh>
                <SortableTh column="optional" sort={fmtSort} onSort={(c) => setFmtSort((cur) => toggleSort(cur, c))}>
                  Optional Fields
                </SortableTh>
                <SortableTh column="path" sort={fmtSort} onSort={(c) => setFmtSort((cur) => toggleSort(cur, c))}>
                  Platform Processing
                </SortableTh>
              </tr>
            </thead>
            <tbody>
              {sortedFormats.map((row) => (
                <tr key={row.format}>
                  <td style={{ fontWeight: 600 }}>{row.format}</td>
                  <td>{row.required}</td>
                  <td>{row.optional}</td>
                  <td>{row.path}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="method-lecture">
        <h2>2. 100,000-Year Shared Occurrence Clock &amp; Beta Secondary Uncertainty</h2>
        <p>
          Every vendor ELT is simulated to <strong>100,000 simulation years</strong>. Rather than drawing independent
          storms per deal, the platform persists one shared occurrence set <code>(trial_id, EventID, day_of_year, Z_corr)</code>{' '}
          per vendor catalogue ID, seed, and trial count. Every deal ELT referencing that catalogue reuses the exact same
          storm occurrences and replaces only the deal’s severity loss.
        </p>
        <p className="method-formula">
          Loss ∈ [0, Exposure] · Row SD = StdDevI + StdDevC · Event SD = sqrt(sum StdDevI²) + sum StdDevC · Z_corr shared
          across deals on (trial, EventID, day)
        </p>
        <p>
          Vendor ELT severity uses a bounded <strong>Beta distribution</strong> on <code>[0, Exposure]</code>.{' '}
          <code>StdDevC</code> drives the catalogue-wide correlated shock so two deals exposed to the same hurricane move
          together, while <code>StdDevI</code> adds per-deal independent uncertainty. Event days come strictly from the
          vendor file or event-info table — vendor files never default to day 240.
        </p>
        <BetaSecondaryUncertaintyChart />
      </section>

      <section className="method-lecture">
        <h2>3. Short YLTs &amp; PLTs onto the 100,000-Year Book</h2>
        <p>
          An uploaded AIR YLT or RMS PLT is already simulated, so the platform never re-simulates it.{' '}
          <strong>Standalone deal pricing always runs on the native uploaded length</strong> so deal EL, OEP, and AEP stay
          exact.
        </p>
        <p>
          To include that deal in the 100,000-year portfolio UNL and retro roll-up without fabricating periodic copies, the
          platform builds a separate 100,000-year book view (<code>{'{native}-b100k'}</code>, hidden from the catalog list):
        </p>
        <ul>
          <li>
            <strong>Divisor lengths (10k, 20k, 25k, 50k):</strong> Each native year repeats <code>100,000 / N</code> times
            so the annual loss multiset is unchanged, then whole years are Iman-Conover reordered onto the target rank.
            Because every year’s events move together, EL, OEP, and AEP all remain exact while raw tiling artifacts vanish.
          </li>
          <li>
            <strong>Non-divisor lengths:</strong> Native years expand onto 100,000 years by empirical quantiles. Each
            region-peril is scaled once so mapped AAL equals native AAL for portfolio roll-up, when that takes at most 2%. A
            region hit in a few years only keeps its loss sizes, and the drift of its AAL is reported. Standalone pricing
            stays on the native table.
          </li>
        </ul>
        <ShortYltExpansionChart />
      </section>

      <section className="method-lecture">
        <h2>4. Two Orthogonal Axes: Model View vs. Uplift View</h2>
        <p>
          Most inwards programmes carry both an RMS view and an AIR view. The platform keeps{' '}
          <strong>Model View</strong> (<code>RMS</code> vs. <code>AIR</code>) strictly separate from{' '}
          <strong>Uplift View</strong> (<code>ViewOfRisk</code>: <code>UNADJUSTED</code> vs. <code>ADJUSTED</code>).
        </p>
        <ul>
          <li>
            <strong>Firm-Wide Primary Portfolio Rollup Model:</strong> Configured in <code>/settings</code> →{' '}
            <em>Cat Model Connections</em> (synced with Master Catalogue vendor below), selecting <code>RMS</code> or{' '}
            <code>AIR</code> as the baseline clock for all joined portfolio EP curves (<code>OEP</code>,{' '}
            <code>AEP</code>, <code>VaR</code>, <code>TVaR</code>, <code>Co-TVaR</code>) and all{' '}
            <code>UNADJUSTED</code> portfolio metrics.
          </li>
          <li>
            <strong>Per-Deal Multi-Vendor <code>LOSS_SOURCE</code> &amp; Experience Mix:</strong> When both{' '}
            <code>RMS</code> and <code>AIR</code> runs are ticked on a deal, each vendor is evaluated in its own clean
            DAG pass (respecting optional per-vendor House Uplifts). On the <code>ADJUSTED</code> view, joined risk/EP
            curves stay on the Primary Rollup Model with Adjusted loadings applied, while Expected Loss, Expected RIP
            (capped at contractual reinstatements), Loss Ratio, and Expected Profit use the deal&apos;s per-layer,
            per-peril Experience Mix weights across <code>RMS</code>, <code>AIR</code>, Burn, and Pareto. Clicking a{' '}
            <code>100%</code> column preset automatically fills unmodelled (<code>—</code>) perils from an available
            model directly in the UI (editable per row), and a bounded Deal Analytics structural cache re-projects
            Experience Mix edits in milliseconds without re-evaluating the full book.
          </li>
          <li>
            <strong>Additive Sub-Portfolios &amp; Custom Groupings:</strong> Multiple ticked runs of the same vendor sum
            additively at <code>(trial_id, day_of_year, event_id, rp_id)</code> prior to non-linear layer attachments,
            with optional <code>Custom Groupings</code> tags for <code>REGION_PERIL_FILTER</code> routing.
          </li>
        </ul>
        <TwoAxesMatrixDiagram />
      </section>

      <section className="method-lecture">
        <h2>5. Master Catalogue &amp; Cross-Vendor Roll-Up (Iman-Conover Copula)</h2>
        <p>
          The portfolio rolls up on <strong>one active 100,000-year master catalogue</strong> (default <code>RMS</code>,
          switchable to <code>AIR</code> in the Workbench tab above). Every in-scope deal contributes a 100,000-year book
          view on that master clock:
        </p>
        <ul>
          <li>
            <strong>Same vendor as master:</strong> UNL and retro consume the deal’s native 100,000-year table (or
            master-aligned 100k view if short) and match <code>(trial_id, EventID)</code> directly on the master catalogue.
          </li>
          <li>
            <strong>Cross-vendor / single-vendor deal without EDM/CEDE:</strong> For each overlapping peril-region (exact
            region-peril on the master, else same-peril proxy), the platform scores the master annual loss vector with a
            Gaussian copula at the configurable <code>rho</code> (default <code>0.70</code>, editable per peril-region) and
            reorders whole deal years to match those scores.
          </li>
          <li>
            <strong>Missing-Peril Iman-Conover Bridge (Dual-Vendor Deal Missing One Peril in Primary Model):</strong> If
            the firm rolls up in <code>RMS</code> and a deal has <code>RMS</code> for Hurricane (<code>WS</code>) plus{' '}
            <code>AIR</code> for Hurricane and Convective Storm (<code>WS + CS</code>, no <code>RMS</code> run for{' '}
            <code>CS</code>), overlapping <code>WS</code> uses <code>RMS</code> only (zero double-counting), while
            missing <code>CS</code> is bridged from <code>AIR</code> onto the <code>RMS</code> 100k clock via
            Iman-Conover copula in both Unadjusted and Adjusted rollups (~15–40 ms per peril, persisted once as a
            content-hashed <code>-b100k</code> Parquet; carrying <code>AIR</code>&apos;s uplift factor when models are
            scaled separately, showing <code>—</code> under <code>RMS</code> in Experience Mix, and auto-defaulting the{' '}
            <code>CS</code> row to <code>100% AIR Adjusted</code>).
          </li>
          <li>
            <strong>Non-overlapping perils:</strong> When a deal has a peril absent from the master (for example convective
            storm <code>CS</code> against a wind/quake master), it maps independently at <code>rho = 0.00</code> so it
            still enters UNL without inheriting another peril’s tail.
          </li>
        </ul>
        <CopulaRhoComparisonChart />
        <div className="table-wrap" style={{ marginTop: 12 }}>
          <table data-testid="method-preservation-table">
            <thead>
              <tr>
                <SortableTh column="capability" sort={presSort} onSort={(c) => setPresSort((cur) => toggleSort(cur, c))}>
                  Dimension
                </SortableTh>
                <SortableTh column="status" sort={presSort} onSort={(c) => setPresSort((cur) => toggleSort(cur, c))}>
                  Cross-Vendor Status
                </SortableTh>
                <SortableTh column="detail" sort={presSort} onSort={(c) => setPresSort((cur) => toggleSort(cur, c))}>
                  How the Platform Handles It
                </SortableTh>
              </tr>
            </thead>
            <tbody>
              {sortedPreservation.map((row) => (
                <tr key={row.capability}>
                  <td style={{ fontWeight: 600 }}>{row.capability}</td>
                  <td>
                    <span className={row.status.startsWith('Preserved') ? 'pass' : 'badge'}>{row.status}</span>
                  </td>
                  <td>{row.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
