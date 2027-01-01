import { useMemo, useState, type ReactNode } from 'react';

type ManualCategory =
  | 'Getting Started'
  | 'Playbooks'
  | 'Underwriting'
  | 'Exposure & Weather'
  | 'Structuring & Math'
  | 'Portfolio & Optimizer'
  | 'Data & Governance'
  | 'Reference';

interface ManualSection {
  id: string;
  group: ManualCategory;
  title: string;
  summary: string;
  keywords: string;
  content: ReactNode;
}

const CATEGORY_FILTERS: readonly ('All' | ManualCategory)[] = [
  'All',
  'Getting Started',
  'Playbooks',
  'Underwriting',
  'Exposure & Weather',
  'Structuring & Math',
  'Portfolio & Optimizer',
  'Data & Governance',
  'Reference',
];

const calloutStyle: React.CSSProperties = {
  background: 'var(--bg-subtle, #f8fafc)',
  borderLeft: '3px solid var(--accent, #1d4ed8)',
  padding: '10px 12px',
  borderRadius: '0 6px 6px 0',
  margin: '10px 0',
  fontSize: 13,
};

const warnCalloutStyle: React.CSSProperties = {
  background: 'rgba(245, 158, 11, 0.09)',
  borderLeft: '3px solid #d97706',
  padding: '10px 12px',
  borderRadius: '0 6px 6px 0',
  margin: '10px 0',
  fontSize: 13,
};

const formulaBoxStyle: React.CSSProperties = {
  background: 'var(--bg-subtle, #f1f5f9)',
  border: '1px solid var(--border, #e2e8f0)',
  borderRadius: 6,
  padding: '9px 12px',
  fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
  fontSize: 12.5,
  overflowX: 'auto',
  margin: '8px 0 12px',
};

const MANUAL_SECTIONS: ManualSection[] = [
  {
    id: 'overview',
    group: 'Getting Started',
    title: '1. Platform Overview, Architecture & URL Navigation',
    summary:
      'How Kraken connects intake, exposure, experience rating, DAG structuring, portfolio analytics, business planning, and joint optimization on one database-backed engine.',
    keywords:
      'overview workflow url routing navigation deep link sidebar keyboard ask kraken architecture rust highs database',
    content: (
      <>
        <p>
          <strong>Kraken (RoaringLion)</strong> is an end-to-end catastrophe reinsurance underwriting, geospatial
          exposure, experience rating, DAG treaty structuring, collateralized portfolio analytics, business planning,
          and joint inwards/outwards optimization workbench.
        </p>
        <div style={calloutStyle}>
          <strong>Core Design Guarantees:</strong>
          <ul style={{ margin: '6px 0 0', paddingLeft: 18 }}>
            <li>
              <strong>100% Database-Backed Persistence:</strong> Every programme, layer graph, uploaded YELT/ELT,
              location exposure rollup, burn/Pareto fit, fund assumption, business plan, and audit manifest is stored in
              PostgreSQL (never ephemeral browser cache).
            </li>
            <li>
              <strong>Zero Silent Invention:</strong> Missing contract terms (such as blank <code>placedShare</code> or
              reinstatement count) halt pricing or binding with an explicit diagnostic rather than inventing defaults.
              Layers without an attached loss catalogue are marked <code>noLossData</code> (&ldquo;Expected loss is
              unknown and not zero&rdquo;) rather than a modelled <code>$0</code>.
            </li>
            <li>
              <strong>Single Compiled Financial Kernel:</strong> Stochastic 100,000-trial rollups, deterministic event
              traces, historical burn runs, and optimizer matrices execute through the exact same compiled{' '}
              <strong>Rust (PyO3 + Rayon)</strong> treaty math and <strong>HiGHS</strong> LP/MILP/QP solver.
            </li>
          </ul>
        </div>

        <h4>End-to-End Underwriting Lifecycle</h4>
        <ol>
          <li>
            <strong>Configure Desk Assumptions (<code>/settings</code>)</strong> — Set centralized Fund &amp; Technical
            Pricing rates (Collateral Yield, Fees, Target RoC, Brokerage, Fronting/Tax, Opex, Margin), Directory, and AI
            provider once for the desk.
          </li>
          <li>
            <strong>Submissions Intake (<code>/submissions</code>)</strong> — Ingest broker slips, emails, SOVs, and loss
            files into reviewable drafts; link prior-year renewals; promote approved drafts into unbound programmes.
          </li>
          <li>
            <strong>Programs / Deal Dossier (<code>/contracts</code>)</strong> — Manage programme metadata, workflow
            status stages, per-layer written/estimated-signed/signed lines, RARC rate-change metrics, and per-layer
            binding. Use the workflow bar for <strong>Cat Modeling</strong> (<code>/models</code>),{' '}
            <strong>Underwriting Notes</strong> (<code>/notes</code>), <strong>Burn &amp; Claims</strong> (
            <code>/burn</code>), <strong>Structuring Studio</strong> (<code>/structuring</code>),{' '}
            <strong>Exposure &amp; Map</strong> (<code>/exposuremap</code>), and <strong>Files</strong> (
            <code>/files</code>).
          </li>
          <li>
            <strong>Exposure &amp; Map (<code>/exposuremap</code>)</strong> — Upload RMS <code>ert_fast</code> Location
            Parquet files, inspect county/state TIV concentration, run live/historical HURDAT2 hurricanes, draw custom
            hazard footprints (e.g. tornado paths), and evaluate Wildfire Radius Clauses.
          </li>
          <li>
            <strong>Burn &amp; Claims (<code>/burn</code>)</strong> — Trend historical losses, group multi-state claims
            by PCS code and hours clause, compute chronological historical burn EL, and fit per-peril Pareto, GPD, or
            Truncated-Lognormal tail curves on a 100% market basis.
          </li>
          <li>
            <strong>Structuring Studio (<code>/structuring</code>)</strong> — Wire reusable treaty geometry nodes to
            year-specific <strong>Pricing Output</strong> nodes, blend experience EL by peril, or non-destructively
            reshape deal/industry YELTs (severity, frequency, and return-period OEP targets).
          </li>
          <li>
            <strong>Portfolio Returns &amp; Retro (<code>/portfolio</code>, <code>/retro</code>)</strong> — Evaluate
            live OEP/AEP curves, side-by-side hedge accretion, Profit Build-Up waterfalls, exact Acerbi–Tasche Euler
            Co-TVaR, and net-of-collateral retro allocations.
          </li>
          <li>
            <strong>Business Planning &amp; Optimizer (<code>/planning</code>, <code>/optimizer</code>)</strong> —
            Project renewal books with cohort rate/line rules, track 5-step Live Drift variance bridges, and jointly
            co-optimize assumed lines with contiguous outwards retro/ILW towers.
          </li>
        </ol>

        <h4>Shareable Deep-Link URL Reference</h4>
        <p>
          Every view synchronizes directly with the browser URL bar. Click the <strong>Kraken</strong> logo/title in the
          top-left sidebar at any time to return directly to the <strong>Programs</strong> home ledger (
          <code>/contracts</code>), or copy any URL to bookmark or share the exact programme, tab, or comparison mode
          with a colleague:
        </p>
        <table className="dense-table">
          <thead>
            <tr>
              <th>URL Route</th>
              <th>Destination Workbench</th>
              <th>Notes</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><code>/contracts</code> · <code>/{'{id}'}/contracts/layers</code></td>
              <td>Programs Ledger &amp; Dossier Tabs</td>
              <td>Sub-tabs include <code>profile</code>, <code>layers</code>, <code>exposure</code>, <code>history</code></td>
            </tr>
            <tr>
              <td><code>/{'{id}'}/notes</code> · <code>/{'{id}'}/files</code></td>
              <td>Underwriting Notes &amp; Programme Files</td>
              <td>AI underwriting memo, timestamped discussion trail, and lazy 4-bucket deal folders (<code>Submission</code>, <code>Legal Contract</code> with AI <code>Draft</code>/<code>FOT</code>/<code>Final</code> triage, <code>Correspondence</code>, <code>Pricing</code>)</td>
            </tr>
            <tr>
              <td><code>/submissions</code></td>
              <td>Submissions Inbox</td>
              <td>Email/folder/manual submission drafts prior to ledger creation</td>
            </tr>
            <tr>
              <td><code>/exposuremap</code> · <code>/exposuremap/portfolio</code></td>
              <td>Exposure &amp; Map Workbench</td>
              <td>Full-viewport geospatial TIV, live weather, Drawn Shape &amp; WF Radius</td>
            </tr>
            <tr>
              <td><code>/burn</code> · <code>/{'{id}'}/burn</code></td>
              <td>Burn, Claims &amp; Experience Rating</td>
              <td>100%-basis historical trending, burn cost, and statistical tail fitting</td>
            </tr>
            <tr>
              <td><code>/structuring</code> · <code>/{'{id}'}/structuring</code></td>
              <td>Structuring Studio (DAG Canvas)</td>
              <td>Visual graph builder, Technical Pricing, Experience Blend &amp; YELT Reshaper</td>
            </tr>
            <tr>
              <td><code>/portfolio</code> · <code>/portfolio/compare</code></td>
              <td>Portfolio Returns</td>
              <td>100k-trial OEP/AEP, Profit Build-Up, Co-TVaR &amp; Hedge Accretion</td>
            </tr>
            <tr>
              <td><code>/planning</code></td>
              <td>Business Planning</td>
              <td>Pro-forma snapshot projection, cohort rules &amp; Live Drift Variance Bridge</td>
            </tr>
            <tr>
              <td><code>/optimizer</code> · <code>/optimizer/method</code></td>
              <td>Portfolio Optimizer &amp; Math Method</td>
              <td>Joint inwards/outwards LP/MILP/QP solver &amp; mathematical proofs</td>
            </tr>
            <tr>
              <td><code>/retro</code></td>
              <td>Retro Allocation &amp; Scenarios</td>
              <td>Gross-vs-Net layer economics, trapped collateral &amp; ILW profit attribution</td>
            </tr>
            <tr>
              <td><code>/simulations</code> · <code>/models</code> · <code>/operations</code> · <code>/audit</code></td>
              <td>Simulations, Cat Modeling, Models &amp; Operations, Audit</td>
              <td>YELT/ELT catalogues, deal cat-model runs &amp; recipes, book-wide job monitor, master catalog &amp; revaluation, and SHA-256 lineage ledger</td>
            </tr>
            <tr>
              <td><code>/settings</code> · <code>/manual</code></td>
              <td>Settings &amp; User Manual</td>
              <td>Directory, AI provider, centralized Fund Assumptions &amp; this handbook</td>
            </tr>
          </tbody>
        </table>
      </>
    ),
  },
  {
    id: 'playbooks',
    group: 'Playbooks',
    title: '2. Step-by-Step Operational Playbooks',
    summary:
      'Three concrete desk workflows: pricing & binding a new submission, responding to a live catastrophe / wildfire radius event, and running a renewal optimization cycle.',
    keywords:
      'playbook walkthrough tutorial step by step new submission bind live hurricane tornado wildfire radius renewal planning optimize',
    content: (
      <>
        <h4>Playbook A — Pricing, Blending &amp; Binding a New Cat XL Submission</h4>
        <ol>
          <li>
            <strong>Verify Fund Settings:</strong> Confirm <em>Settings → Fund &amp; Technical Pricing</em> has active
            Target RoC, Expense, and Margin assumptions saved (if unset, technical prices show an amber warning).
          </li>
          <li>
            <strong>Ingest &amp; Promote:</strong> Drop the broker slip PDF, historical loss exhibit, and YELT/exposure
            files into <strong>Submissions</strong> (<code>/submissions</code>). Match to the prior-year contract if a
            renewal, review parsed terms, and click <strong>Promote to Program</strong> (starts unbound at workflow
            stage <em>Submission In</em>).
          </li>
          <li>
            <strong>Attach Loss &amp; Exposure Data:</strong> Upload the deal&apos;s YELT/ELT CSV in{' '}
            <strong>Simulation Sets</strong> (declaring <code>USD</code>, <code>USD_M</code>, or <code>USD_B</code> and
            explicit <code>num_trials</code>) and its <code>ert_fast</code> Location Parquet in{' '}
            <strong>Exposure &amp; Map</strong>. Record the exact EDM/CEDE portfolio recipe in{' '}
            <strong>Cat Models</strong> (<code>/models</code>).
          </li>
          <li>
            <strong>Experience Rate in Burn &amp; Claims (<code>/{'{id}'}/burn</code>):</strong> Set the historical year
            window, annual severity trend, exposure growth index, and treaty hours clause (e.g. 168 hrs for WS). Fit a
            per-peril Pareto or GPD tail curve and save the per-peril fit.
          </li>
          <li>
            <strong>Structure &amp; Price in Structuring Studio (<code>/{'{id}'}/structuring</code>):</strong>
            <ul>
              <li>
                Wire <code>LOSS_SOURCE</code> → treaty layer nodes (e.g. <code>OCC_XL</code> or{' '}
                <code>CASCADING_TOWER</code>) → <code>PRICING_OUTPUT</code> nodes (one per layer).
              </li>
              <li>
                On each layer node, enter 100% treaty terms: Attachment, Limit, Franchise, Reinstatements (or check{' '}
                <em>Unlimited</em>).
              </li>
              <li>
                On each <code>PRICING_OUTPUT</code> node, enter year-specific commercial terms: Deposit Premium (or ROL),
                Brokerage %, Placed Share %, Written Line %, and Estimated Signed Line %.
              </li>
              <li>
                Optional: Adjust per-peril Experience Blend weights (default 100% Cat Model) or open the{' '}
                <strong>Adjusted View YELT Reshaper</strong> to preview and commit a frequency/severity/OEP skew.
              </li>
            </ul>
          </li>
          <li>
            <strong>Generate AI Notes &amp; Advance Stage:</strong> In <strong>Underwriting Notes</strong> (
            <code>/{'{id}'}/notes</code>), generate AI notes grounded in the deal documents, exposure deltas, EP curves,
            and RARC figures. Update workflow stage to <em>Waiting for FOT</em> → <em>FOT Received</em>.
          </li>
          <li>
            <strong>Authorize &amp; Bind Specific Layers:</strong> Move authorized layers to <code>AUTHORIZED</code> or{' '}
            <code>FIRM_ORDER</code> status, enter final <strong>Signed Line %</strong> on their Pricing Outputs, and
            click <strong>Bind Layer</strong>. Declined layers stay unbound on the same graph without polluting bound
            portfolio totals.
          </li>
        </ol>

        <h4>Playbook B — Live Catastrophe Response (Hurricane, Tornado Swath, or Wildfire Radius)</h4>
        <ol>
          <li>
            Open <strong>Exposure &amp; Map</strong> (<code>/exposuremap/portfolio</code>) with Programme Filter set to{' '}
            <strong>All</strong> (automatically scopes to active assumed contracts only).
          </li>
          <li>
            <strong>For a Landfalling Hurricane:</strong> Toggle live NHC forecast cones or select an active/historical
            HURDAT2 track, compare <code>Obs−GFS</code> / <code>Obs−ECMWF</code> wind-field diffs, and run the
            Holland/Willoughby wind footprint across county exposures and book structures.
          </li>
          <li>
            <strong>For a Tornado Path or Severe Hail Swath:</strong>
            <ul>
              <li>Set the top peril bar to <code>CS</code> (Severe Convective Storm).</li>
              <li>
                Click <strong>Draw Shape</strong> and click 3+ vertices along the damage corridor (or upload a NWS/SPC
                GeoJSON polygon). The polygon auto-closes and displays <strong>In-Shape TIV</strong> by client.
              </li>
              <li>
                Select the matching <strong>Simulation Set Region-Peril</strong> (e.g. <code>US-MW-CS</code>) and Damage
                Ratio %, then click <strong>Run Shape Through Book Structures →</strong> to compute gross, ceded, and
                net layer losses across every affected treaty.
              </li>
            </ul>
          </li>
          <li>
            <strong>For an Active Wildfire Cluster (Radius Clause):</strong>
            <ul>
              <li>Select <code>WF</code> in the top peril bar (or enable live NIFC Wildfire perimeters).</li>
              <li>
                Click <strong>WF Radius</strong>, click the anchor point on the map, and set the treaty radius (e.g.{' '}
                <code>150 mi</code> or <code>200 mi</code>).
              </li>
              <li>
                Inspect the geodesic circle overlay comparing <strong>Burning-Fire WF TIV</strong> vs.{' '}
                <strong>Total Circle WF TIV</strong> per cedent, then click{' '}
                <strong>Push Radius Losses Through Structures →</strong>.
              </li>
            </ul>
          </li>
        </ol>

        <h4>Playbook C — Renewal Business Planning &amp; Joint Inwards/Outwards Optimization</h4>
        <ol>
          <li>
            <strong>Build Pro-Forma Renewal Plan (<code>/planning</code>):</strong> Snapshot the current bound book to
            your target renewal date (e.g. 1/1). Apply cohort rate-change rules (e.g. +8% US Wind, −3% Intl EQ), scale
            target lines, mark non-renewals, and add hypothetical target deals on a 100% treaty basis. Save the plan.
          </li>
          <li>
            <strong>Co-Optimize Inwards &amp; Retro (<code>/optimizer</code>):</strong> Select your objective (e.g.{' '}
            <em>Maximize Return on 1-in-250 TVaR</em> or <em>Maximize Underwriting Sharpe Ratio</em>), set Fund Capital
            and peril TVaR sub-limits, enable candidate Outwards Retro structures (Contiguous Cat XL Tower, Agg XL,
            Quota Share Sidecar, Industry ILWs), and click <strong>Solve</strong> or <strong>Run Efficient Frontier</strong>.
          </li>
          <li>
            <strong>Verify Net Accretion (<code>/portfolio/compare</code> &amp; <code>/retro</code>):</strong> Inspect
            the Side-by-Side hedge comparison banner (RoTVaR uplift in percentage points, TVaR 250 saved, cents spent
            per dollar of TVaR saved) and review per-layer net economics after trapped collateral.
          </li>
          <li>
            <strong>Track Execution Drift During Renewals (<code>/planning</code>):</strong> As real submissions quote
            and bind, monitor the 5-step <strong>Live Drift Variance Bridge</strong> reconciling actual bound + pipeline
            performance against your saved Business Plan.
          </li>
        </ol>
      </>
    ),
  },
  {
    id: 'submissions',
    group: 'Underwriting',
    title: '3. Submissions Inbox & Document Intake',
    summary:
      'Ingesting broker emails, slips, SOVs, and loss exhibits into structured drafts while preserving full document provenance.',
    keywords: 'submissions intake email draft attachment slip parse programme create renewal match provenance',
    content: (
      <>
        <p>
          The <strong>Submissions</strong> inbox (<code>/submissions</code>) isolates noisy incoming broker emails and
          file drops from the governed programme ledger until an underwriter reviews and promotes them.
        </p>
        <ul>
          <li>
            <strong>Collision-Proof Draft Grouping:</strong> Attachments arriving in the same email message are grouped
            into one submission draft. Separate emails that happen to share generic filenames (e.g.{' '}
            <code>Slip.pdf</code> or <code>LossHistory.xlsx</code>) remain isolated in separate drafts.
          </li>
          <li>
            <strong>Automated Renewal Matching:</strong> Parsed cedent names, treaty titles, inception dates, and
            brokers are scored against existing programmes to link prior-year contract IDs automatically for RARC and
            exposure-movement comparisons.
          </li>
          <li>
            <strong>Database Provenance:</strong> Raw uploaded documents and extracted structured metadata persist in the
            database so AI Underwriting Notes and peer reviewers can trace every figure back to its source attachment.
          </li>
          <li>
            <strong>Safe Promotion Guardrail:</strong> Promoting a draft creates an unbound programme in{' '}
            <code>SUBMISSION</code> status. The API rejects creating any new programme directly in <code>BOUND</code>{' '}
            status—binding always occurs at the individual layer level once complete terms and a Pricing Output exist.
          </li>
        </ul>
      </>
    ),
  },
  {
    id: 'programs',
    group: 'Underwriting',
    title: '4. Programs (CMS), Share-Basis Hierarchy, Layer Binding & RARC',
    summary:
      'Complete reference for dossier management, optimistic concurrency, share-basis selection, per-layer binding rules, and all four RARC rate-change estimators.',
    keywords:
      'programs cms contracts dossier layers binding status signed line estimated signed line written line share basis rarc power curve concurrency expectedversion tear sheet',
    content: (
      <>
        <p>
          The <strong>Programs</strong> ledger (<code>/contracts</code>) manages Assumed Treaties, Inwards Retro,
          Outwards UNL Retro hedges, and Industry Loss Warranties (ILWs). Inside a programme dossier,{' '}
          <strong>Layers &amp; Lines</strong> consolidates layer economics, Estimated Signed Lines, the{' '}
          <strong>Tear Sheet PDF</strong> generator, and direct launch into <strong>Structuring Studio</strong>.
        </p>

        <h4>Share-Basis Hierarchy (How &ldquo;Our Share&rdquo; Is Resolved Everywhere)</h4>
        <p>
          To ensure portfolio rollups, expected loss, deposit premium, and underwriting ratios are always computed on a
          consistent participation basis, Kraken resolves a layer&apos;s active share using the contract/layer lifecycle
          status:
        </p>
        <table className="dense-table">
          <thead>
            <tr>
              <th>Status Family</th>
              <th>Statuses Included</th>
              <th>Share Resolution Rule</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>Final / Closed Statuses</strong></td>
              <td><code>BOUND</code>, <code>BOUND_FOR_OPS</code>, <code>PLANNED</code>, <code>DECLINED</code>, <code>NTU</code>, <code>EXPIRED</code></td>
              <td>
                Uses <strong>Signed Line</strong> exclusively. If a stored Signed Line is explicitly <code>0%</code> (e.g.
                allocated zero on signing), it stays <code>0%</code> and never falls back to Written Line.
              </td>
            </tr>
            <tr>
              <td><strong>Open Pipeline Statuses</strong></td>
              <td><code>SUBMISSION</code>, <code>QUOTED</code>, <code>AUTHORIZED</code>, <code>FIRM_ORDER</code></td>
              <td>
                1st: <strong>Signed Line</strong> (when set, including <code>0%</code>) → 2nd:{' '}
                <strong>Estimated Signed Line</strong> (when set, including <code>0%</code>) → 3rd:{' '}
                <strong>Written Line</strong>. Leave the signed line empty while a layer is not signed. A layer that is
                not signed, or signed at <code>0%</code>, cannot be bound: enter the signed line first.
              </td>
            </tr>
          </tbody>
        </table>
        <p>
          <em>Note:</em> In <strong>Burn &amp; Claims</strong> and 100% treaty layer editors, metrics are displayed on a{' '}
          <strong>100% market basis</strong> so Cat Model, Historical Burn, and Fitted Pareto figures compare
          like-for-like without share distortion.
        </p>

        <h4>Layer-Level Status &amp; Binding Rules</h4>
        <ul>
          <li>
            <strong>Per-Layer Status (<code>params.status</code>):</strong> Multi-layer submissions routinely authorize
            Layers 2 and 3 while declining Layer 1. Each layer carries its own status on the DAG independently of the
            programme header.
          </li>
          <li>
            <strong>Strict Prerequisites to Bind a Layer:</strong>
            <ol>
              <li>The layer must currently be in <code>AUTHORIZED</code> or <code>FIRM_ORDER</code> status.</li>
              <li>
                All required treaty terms must be populated: <code>placedShare</code>, <code>reinstatements</code> (or
                explicit <code>reinstatementsUnlimited: true</code>), and <code>cessionShare</code> on proportional
                nodes.
              </li>
              <li>
                A <code>PRICING_OUTPUT</code> node belonging to the <em>same programme</em> must be wired directly to
                that layer.
              </li>
            </ol>
          </li>
          <li>
            <strong>Portfolio Inclusion Rule:</strong> Even when a programme header is <code>BOUND</code>,{' '}
            <strong>only layers whose own status is <code>BOUND</code> or <code>BOUND_FOR_OPS</code></strong> are
            included in Bound Portfolio Returns, UNL Retro Snapshots, and the Optimizer&apos;s locked bound book.
          </li>
          <li>
            <strong>Optimistic Concurrency (<code>expectedVersion</code>):</strong> Every programme update submits the{' '}
            <code>version</code> loaded by your browser. If another underwriter or background task incremented the
            programme version in the interim, the API returns HTTP <code>409 Conflict</code> rather than overwriting
            concurrent edits.
          </li>
        </ul>

        <h4>Four Risk-Adjusted Rate Change (RARC) Estimators</h4>
        <p>
          When a programme links to its expiring prior-year contract (<code>priorContractId</code>), Kraken computes
          four distinct RARC metrics so attachment shifts, limit changes, and exposure growth are properly separated:
        </p>
        <table className="dense-table">
          <thead>
            <tr>
              <th>RARC Estimator</th>
              <th>Mathematical Definition</th>
              <th>Best Used When</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>1. Power-Curve RARC (Default Headline)</strong></td>
              <td>
                Fits log-linear schedule <code>ln(ROL) = a + b · ln(EL%)</code> across prior-year layers (requires ≥2
                layers with distinct positive EL% and ROL%), then compares renewal ROL against prior curve prediction at
                the renewal layer&apos;s EL%.
              </td>
              <td>Multi-layer towers where attachment/limit shifted or exposure grew year-over-year.</td>
            </tr>
            <tr>
              <td><strong>2. Exposure-Band ROL Change</strong></td>
              <td>
                Compares ROL across overlapping normalised attachment-to-exhaustion bands (% of TIV) weighted by band
                width.
              </td>
              <td>Cedent TIV grew/shrank materially and layers were re-indexed to TIV.</td>
            </tr>
            <tr>
              <td><strong>3. Nearest-EL% Match</strong></td>
              <td>
                Matches each renewal layer to the expiring layer with the closest modelled Loss on Line (EL%) and
                computes risk-adjusted ROL/ELR change.
              </td>
              <td>Single-layer renewals or towers where empirical curve fit has &lt;2 anchor layers.</td>
            </tr>
            <tr>
              <td><strong>4. Same-Attachment Premium on Line</strong></td>
              <td>
                Compares raw ROL at identical nominal dollar attachment &amp; limit (completely independent of model
                uplifts).
              </td>
              <td>Pure commercial rate-on-line check free of cat-model version changes.</td>
            </tr>
          </tbody>
        </table>
        <p>
          <strong>Apples-to-Apples YoY Model Basis (<code>rateChangeModelVendor</code>):</strong> By default, renewal
          Rate Change uses your firm-wide <strong>Primary Portfolio Rollup Model</strong> (<code>RMS</code> or{' '}
          <code>AIR</code>). If last year&apos;s expiring deal was priced in the other vendor model (e.g. expiring year
          was priced in <code>AIR</code> while the firm rolls up in <code>RMS</code>), use the{' '}
          <strong>YoY Model Basis</strong> selector on the Rate Change card to switch that programme&apos;s YoY rate
          comparison to <code>AIR</code> or <code>RMS</code> for an apples-to-apples renewal benchmark without altering
          portfolio rollup settings.
        </p>

        <h4>AI Underwriting Notes</h4>
        <p>
          The <strong>Underwriting Notes</strong> generator synthesizes uploaded submission documents alongside live
          system calculations (TIV deltas, OEP/AEP curve movements, RARC, experience burn vs. cat model, and technical
          pricing adequacy) into structured committee sections using whichever LLM provider is configured in Settings.
        </p>
      </>
    ),
  },
  {
    id: 'exposure',
    group: 'Exposure & Weather',
    title: '5. Exposure & Map Workbench, HURDAT2 Physics, Drawn Shapes & Wildfire Radius',
    summary:
      'Geospatial TIV rollups, active-book scoping, coastline-accurate HURDAT2 wind fields, custom polygon stress tests, and Wildfire Radius Clauses.',
    keywords:
      'exposure map tiv edm ert_fast parquet hurricane hurdat2 holland wind diff tornado hail drawn shape region peril wildfire radius clause',
    content: (
      <>
        <p>
          <strong>Exposure &amp; Map</strong> (<code>/exposuremap</code>) renders county choropleths, 3D TIV columns,
          live meteorological feeds, historical storm tracks, and interactive spatial stress-testing tools across the US
          and global territories.
        </p>

        <h4>Scoping &amp; Data Integrity Rules</h4>
        <ul>
          <li>
            <strong>&ldquo;All&rdquo; = Active Assumed Book Only:</strong> Viewing <em>All Programmes</em> automatically
            excludes <code>EXPIRED</code>, <code>DECLINED</code>, and <code>NTU</code> contracts as well as outwards
            retro/ILW hedges so TIV totals reflect live in-force/pipeline exposure.
          </li>
          <li>
            <strong>Strict <code>LOSS_SOURCE</code> Breadcrumb Lineage &amp; Dual-Vendor Deduplication:</strong> Every
            deal&apos;s county choropleth, polygon Drawn-Shape TIV, Wildfire Radius Clause scan, and location-level
            Stress Test traces strictly back to the <strong>ticked model runs</strong> on that deal&apos;s{' '}
            <code>LOSS_SOURCE</code> node—unticked databases never leak onto the map. When both an <code>RMS EDM</code>{' '}
            and an <code>AIR CEDE</code> run are ticked for the same peril, the platform selects your firm-wide{' '}
            <strong>Preferred Exposure Source</strong> (configured in <code>/settings</code> →{' '}
            <em>Cat Model Connections</em>) so TIV is never double-counted; Touchstone Re <code>.clf</code> results-only
            runs are explicitly badged as results-only rather than <code>$0</code> TIV. The active programme card
            and top <strong>Loss → Exposure Lineage</strong> bar always display the exact <code>Database</code> /{' '}
            <code>Map DB</code> currently driving the map, and when no explicit run is saved yet the platform scopes to
            a single preferred database rather than summing multiple stored databases together.
          </li>
          <li>
            <strong>Prior-Year Linkage, Spatial <code>YoY</code> &amp; Map-Driven <code>Compare EDM vs CEDE</code>:</strong>{' '}
            The highlighted programme card displays the linked expiring deal (year, code, prior TIV, and YoY delta).
            Clicking <strong>YoY</strong> paints true per-county and per-state year-over-year changes directly on the
            map (including dropped prior-year counties in crimson at <code>-100%</code>) with a{' '}
            <code>Δ % | Δ $M</code> toggle. Clicking <strong>Compare EDM vs CEDE</strong> switches the map into the
            same diverging spatial diff view (<code>Right − Left</code>) with Left/Right database selectors,{' '}
            <code>⇄</code> swap, Fill / 3D bars, and county/state hover tooltips.
          </li>
          <li>
            <strong>Strict Attribute Slicing:</strong> Filtering by Occupancy, Construction, Year Built, Stories, or
            Coastal Distance sums only stored RMS location slices. Contracts lacking that attribute breakdown are
            excluded from the filtered view (and listed in warnings) rather than fabricated with synthetic weights.
            Seeded demo programmes are explicitly badged as sample exposure rows.
          </li>
          <li>
            <strong>Peril Selector:</strong> Top peril bar switches county TIV between <code>ALL</code> (max across
            modelled perils at each location), <code>WS</code> (Hurricane / Windstorm), <code>EQ</code> (Earthquake),{' '}
            <code>CS</code> (Severe Convective Storm), <code>WF</code> (Wildfire / Fire, matching both <code>WF</code>{' '}
            and <code>FR</code> EDM columns), and <code>WT</code> (Winterstorm).
          </li>
        </ul>

        <h4>HURDAT2 Hurricanes, Wind Physics &amp; Forecast Diffs</h4>
        <ul>
          <li>
            <strong>Polygon Coastline Landfalls:</strong> Landfall detection and peak US Saffir–Simpson categories use
            exact coastline polygon crossings (mainland + territories) rather than rectangular state bounding boxes, so
            offshore recurving storms are never misclassified as US landfalls.
          </li>
          <li>
            <strong>Earth-Relative Holland / Willoughby Wind Field:</strong> <code>holland_wind_kt</code> anchors peak
            right-front eyewall wind to Earth-relative HURDAT2 <code>Vmax</code> (avoiding double-adding storm
            translation speed and applying left-of-track azimuthal decay) while interpolating continuously along 6-hour
            track segments so fast-moving storms never skip counties between fixes.
          </li>
          <li>
            <strong>Live Wind-Diff Lattices &amp; Climatology:</strong> Compare <code>Obs−GFS</code>,{' '}
            <code>Obs−ECMWF</code>, and <code>EC−GFS</code> via bilinear resampling onto a shared coordinate grid, or
            toggle <strong>Tornado</strong> and <strong>Hail</strong> historical risk climatology layers.
          </li>
        </ul>

        <h4>Interactive Spatial Stress Testing</h4>
        <table className="dense-table">
          <thead>
            <tr>
              <th>Tool</th>
              <th>How It Works</th>
              <th>Downstream Structure Routing</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>Draw Shape</strong> (e.g. Tornado Path / Hail Swath / Flood Zone)</td>
              <td>
                Click <strong>Draw Shape</strong> and place 3+ vertices (or click <strong>Load GeoJSON</strong>). The
                polygon <strong>auto-closes</strong> immediately at 3+ points and computes exact <strong>In-Shape TIV</strong>{' '}
                by client using the active top-bar peril filter.
              </td>
              <td>
                Pick any <strong>Simulation Set Region-Peril</strong> from the live catalogue dropdown (or leave{' '}
                <em>Auto</em> to infer from touched states + peril), set Damage Ratio %, and click{' '}
                <strong>Run Shape Through Book Structures →</strong> to push deterministic losses through all wired
                treaty layers and <code>REGION_PERIL_FILTER</code> nodes.
              </td>
            </tr>
            <tr>
              <td><strong>WF Radius</strong> (Wildfire-Only Radius Clause)</td>
              <td>
                Available when <code>WF</code> peril or live Wildfire perimeters are active. Click a map anchor point
                and choose a radius (<code>50 / 100 / 150 / 200 / 250 mi</code> or custom up to <code>1,000 mi</code>).
                Draws an exact geodesic circle on the map and aggregates both <strong>Burning-Fire WF TIV</strong>{' '}
                (exposure inside active fire perimeters within the circle) and <strong>Total Circle WF TIV</strong> by
                cedent.
              </td>
              <td>
                Applies damage ratios to burning-perimeter TIV (plus optional circle-wide smoke/ember factor) and routes{' '}
                <code>eventKind: &quot;WILDFIRE_RADIUS&quot;</code> deterministically through every programme&apos;s
                occurrence, aggregate, and cascading layers.
              </td>
            </tr>
          </tbody>
        </table>
      </>
    ),
  },
  {
    id: 'burn',
    group: 'Structuring & Math',
    title: '6. Burn, Claims & Statistical Tail Fitting (100% Market Basis)',
    summary:
      'Trending historical losses, PCS & hours-clause aggregation, chronological layer burn, and Pareto / GPD / Left-Truncated Lognormal POT curve fitting.',
    keywords:
      'burn claims pcs hours clause pareto mle gpd pwm truncated lognormal pot trending ldf experience rating 100% basis',
    content: (
      <>
        <p>
          The <strong>Burn &amp; Claims</strong> workbench (<code>/burn</code>) evaluates historical cedent claims on a{' '}
          <strong>100% treaty basis</strong>—separated cleanly by peril—so underwriters can compare Cat Model EL,
          Empirical Burn EL, and Parametric Tail EL side-by-side before choosing any credibility blend in Structuring
          Studio.
        </p>

        <h4>1. Event Trending &amp; Hours-Clause Aggregation</h4>
        <div style={formulaBoxStyle}>
          TrendedEventLoss = RawHistoricalLoss × (1 + AnnualSeverityTrend)^(TargetYear − EventYear) × ExposureIndexRatio × LDF × OnLevelFactor
        </div>
        <ul>
          <li>
            <strong>Hours Clause Grouping:</strong> Multi-row claims occurring within the configured treaty hours window
            (e.g. 72, 96, or 168 hours) are combined into a single occurrence when they share the same{' '}
            <strong>PCS Catastrophe Code</strong> (or same peril family when PCS codes are blank; distinct PCS codes are
            never merged together).
          </li>
          <li>
            <strong>Chronological Layer Burn Cost:</strong> Trended occurrences are run chronologically through each
            wired layer—honouring per-event franchises, occurrence limits, annual aggregate attachments/limits, and
            annual reinstatement exhaustions—then divided by the selected historical year span <code>T</code> (never
            inflated or deflated by our share).
          </li>
        </ul>

        <h4>2. Per-Peril Parametric Severity Distributions (Peaks-Over-Threshold)</h4>
        <p>
          Given <code>k</code> trended historical events exceeding threshold <code>u</code> across a <code>T</code>-year
          observation window (arrival rate <code>λ = k / T</code>), Kraken fits three analytical tail distributions per
          peril and plots the fitted exceedance curve directly over the empirical historical points:
        </p>
        <table className="dense-table">
          <thead>
            <tr>
              <th>Distribution</th>
              <th>Parameter Estimation &amp; Tail Behaviour</th>
              <th>Closed-Form / Numerical Layer Expected Loss</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>Pareto (Type I MLE)</strong></td>
              <td>
                Survival <code>S(x) = (u / x)^α</code> for <code>x ≥ u</code>, with closed-form MLE{' '}
                <code>α̂ = k / Σ ln(x_i / u)</code> (optional upper tail cap <code>M</code> supported).
              </td>
              <td>
                For layer <code>L xs A</code> (exhaustion <code>E = A + L</code>, with <code>A ≥ u</code>):<br />
                <code>EL = λ · [ u^α / (α − 1) ] · (A^(1−α) − E^(1−α))</code> when <code>α ≠ 1</code>, or{' '}
                <code>λ · u · ln(E / A)</code> when <code>α = 1</code>.
              </td>
            </tr>
            <tr>
              <td><strong>Generalized Pareto (GPD PWM)</strong></td>
              <td>
                Fits excess <code>Y = X − u</code> via Probability-Weighted Moments (Hosking &amp; Wallis) for scale{' '}
                <code>σ &gt; 0</code> and shape <code>ξ</code>; handles heavy (<code>ξ &gt; 0</code>), exponential (
                <code>ξ = 0</code>), and bounded (<code>ξ &lt; 0</code>) tails reliably on small 6–20 event samples.
              </td>
              <td>
                Integrates survival <code>S_GPD(x − u) = (1 + ξ(x − u)/σ)^(−1/ξ)</code> across <code>[A, A + L]</code>{' '}
                (respecting franchise and optional tail cap <code>M</code>) multiplied by Poisson rate <code>λ</code>.
              </td>
            </tr>
            <tr>
              <td><strong>Left-Truncated Lognormal (POT)</strong></td>
              <td>
                Maximizes conditional log-likelihood above threshold <code>u</code>:{' '}
                <code>f(x | X ≥ u) = φ((ln x − μ)/σ) / [x σ (1 − Φ((ln u − μ)/σ))]</code>.
              </td>
              <td>
                Integrates conditional exceedance probability across the layer corridor <code>[A, A + L]</code> via
                high-precision Simpson/trapezoidal quadrature.
              </td>
            </tr>
          </tbody>
        </table>
      </>
    ),
  },
  {
    id: 'structuring',
    group: 'Structuring & Math',
    title: '7. Structuring Studio: DAG Nodes, Exact Treaty Math & YELT Reshaping',
    summary:
      'Complete mathematical specification of all DAG node types, Layer-vs-Pricing separation, Non-Circular Technical Pricing, and Non-Destructive YELT Reshaping.',
    keywords:
      'structuring studio dag occ_xl agg_xl per_event_cap cascading_tower surplus_share quota_share ilw_option pricing_output technical rol walk away yelt reshaper dispersion seed year block',
    content: (
      <>
        <h4>Architectural Rule: Reusable Layer Geometry vs. Year-Specific Pricing Outputs</h4>
        <p>
          In Structuring Studio (<code>/structuring</code>), <strong>Layer nodes hold zero year-specific commercial line
          or brokerage fields</strong>—they define pure 100% treaty mechanics. Commercial participation terms (Deposit
          Premium / Quoted ROL, Brokerage %, Written Line %, Estimated Signed Line %, Signed Line %, Placed Share %, and
          Per-Peril Experience Blend weights) live on <strong>Pricing Output</strong> nodes. One treaty graph can
          therefore price multiple renewal years or competing quote options without duplicating geometry.
        </p>

        <h4>Exact Treaty Node Equations</h4>
        <table className="dense-table">
          <thead>
            <tr>
              <th>DAG Node</th>
              <th>Exact Payout / Erosion Formula (100% Treaty Basis)</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><code>OCC_XL</code></td>
              <td>
                Per event <code>i</code> in a trial (after franchise check <code>X_i ≥ F</code>):{' '}
                <code>r_i = min(L, max(0, X_i − A))</code>, capped by remaining aggregate annual capacity{' '}
                <code>C_rem = (1 + K) · L − Σ_{'{j<i}'} p_j</code> (or uncapped when{' '}
                <code>reinstatementsUnlimited = true</code>). Pro-rata reinstatement premium per recovery:{' '}
                <code>RIP_i = (p_i / L) · c_k · P_dep</code>.
              </td>
            </tr>
            <tr>
              <td><code>AGG_XL</code></td>
              <td>
                Each qualifying occurrence (<code>X_i ≥ F_event</code>) contributes{' '}
                <code>e_i = min(PerEventCap, max(0, X_i − A_event))</code> (when <code>perEventCap</code> is set, a{' '}
                <code>$50M</code> catastrophe with a <code>$10M</code> per-event cap erodes at most <code>$10M</code> of
                the AAD). Annual recovery on summed contributions <code>S = Σ e_i</code> is{' '}
                <code>min(L_agg, max(0, S − AAD))</code>.
              </td>
            </tr>
            <tr>
              <td><code>CASCADING_TOWER</code></td>
              <td>
                Chronological multi-layer drop-down tower. When underlying layers erode by cumulative amount{' '}
                <code>E_{'{<l}'}</code>, layer <code>l</code>&apos;s effective attachment drops to{' '}
                <code>A_{'{l,eff}'} = max(cursor, A_l − E_{'{<l}'})</code>—preserving any unplaced retained corridors
                between non-contiguous layers and enforcing occurrence franchises cleanly.
              </td>
            </tr>
            <tr>
              <td><code>QUOTA_SHARE</code> / <code>AGG_QUOTA_SHARE</code></td>
              <td>
                Cedes proportional share <code>c · X_i</code> subject to optional per-occurrence cession cap and annual
                aggregate loss-ratio / dollar cap.
              </td>
            </tr>
            <tr>
              <td><code>SURPLUS_SHARE</code></td>
              <td>
                Proportional cession from dollar zero given retained line <code>R</code>, number of lines{' '}
                <code>L</code>, and risk sum insured <code>V</code>: cedes{' '}
                <code>min(L · R, θ · X_i)</code> where ceded proportion{' '}
                <code>θ = min(L / (L + 1), max(0, (V − R) / V))</code>.
              </td>
            </tr>
            <tr>
              <td><code>ILW_OPTION</code></td>
              <td>
                Triggers on industry-index catalogue loss ($B) exceeding strike <code>W</code>: supports{' '}
                <code>BINARY</code> (full limit <code>L</code> on first trigger), <code>PRO_RATA</code> (exhaustion ramp
                with chronological annual limit erosion across events), <code>AGGREGATE</code>, and{' '}
                <code>SECOND_EVENT</code>.
              </td>
            </tr>
            <tr>
              <td><code>REGION_PERIL_FILTER</code> / <code>EVENT_ORDER_FILTER</code> / <code>COMBINATION</code></td>
              <td>
                Filters event streams by region-peril IDs or chronological rank within trial (e.g. 2nd/3rd event covers),
                or sums/nets multiple streams (preserving signed negative hedge recoveries until terminal payout nodes).
              </td>
            </tr>
          </tbody>
        </table>

        <h4>Non-Circular Technical Pricing &amp; Walk-Away ROL</h4>
        <p>
          Because pro-rata reinstatement premium is proportional to deposit premium (<code>E[RIP] = r · P</code>, where{' '}
          <code>r = Σ c_k · E[reinstatement_fraction_k]</code> depends only on loss geometry, not quoted price), Kraken
          solves Technical Premium in closed form—even on unquoted submissions where quoted premium is <code>$0</code>:
        </p>
        <div style={formulaBoxStyle}>
          P_tech = (EL + CapitalCharge) / ((1 − e) + r)
          {'\n'}where:
          {'\n'}  CapitalCharge = max(0, TailCapitalMetric − EL) × TargetRoC
          {'\n'}  e             = Brokerage + FrontingAndTax + OperatingExpense + Margin
          {'\n'}  r             = Expected RIP per $1 of Deposit Premium
          {'\n'}  Technical ROL = P_tech / Limit
          {'\n'}  Walk-Away ROL = (EL + 0.75 × CapitalCharge) / (((1 − (e − Margin)) + r) × Limit)
        </div>
        <p>
          <strong>Worked Example:</strong> On a <code>$20M xs $30M</code> layer (100% basis) with <code>EL = $2.00M</code>{' '}
          (10.0% LOL), 1@100% reinstatement giving <code>r = 0.095</code>, Tail Capital above EL of <code>$16.00M</code>{' '}
          at <code>15%</code> Target RoC (<code>CapitalCharge = $2.40M</code>), and total load{' '}
          <code>e = 10% brok + 2% tax + 4% opex + 5% margin = 21%</code>:{' '}
          <code>P_tech = (2.00 + 2.40) / ((1 − 0.21) + 0.095) = $4.40M / 0.885 = $4.97M</code> →{' '}
          <strong>Technical ROL = 24.86%</strong>.
        </p>

        <h4>Multi-Vendor <code>LOSS_SOURCE</code> Selection, Sub-Portfolio Merging &amp; Missing-Peril Copula Bridging</h4>
        <ul>
          <li>
            <strong>Strictly Driven by Ticked Runs:</strong> Selecting completed <code>RMS</code>, <code>AIR</code>, or{' '}
            <code>KCC</code> jobs in the <em>Loss Source · Model Runs &amp; Job Status</em> drawer drives all downstream
            filters, Review Statistics columns, Experience Mix columns, Deal Analytics, Portfolio Rollups, Optimizer
            runs, and Exposure &amp; Map breadcrumbs. Each run is masked strictly to its own modelled perils before
            entering the graph.
          </li>
          <li>
            <strong>Additive Same-Vendor Runs &amp; Custom Groupings:</strong> Ticking multiple runs for the{' '}
            <em>same</em> vendor (e.g. Personal Lines <code>PORT_1_RES</code> + Commercial Lines <code>PORT_2_COM</code>,
            or separate Hurricane + Convective Storm runs) sums event losses by{' '}
            <code>(trial_id, day_of_year, event_id, rp_id)</code> <em>before</em> layer deductibles and aggregate
            attachments erode. Labelling runs in the <strong>Custom Groupings</strong> column exposes matching chips on
            downstream <code>REGION_PERIL_FILTER</code> nodes to route sub-portfolios into separate layers. If two
            ticked runs overlap on the same Vendor + Portfolio + Peril, an amber <code>!</code> warning alerts the
            underwriter while allowing additive summing when intentional.
          </li>
          <li>
            <strong>Unadjusted vs. Adjusted Multi-Vendor Portfolio Rules:</strong> Your firm-wide{' '}
            <strong>Primary Portfolio Rollup Model</strong> (<code>RMS</code> or <code>AIR</code>, set in{' '}
            <code>/settings</code> → <em>Cat Model Connections</em>) governs all joined portfolio and deal EP curves (
            <code>OEP</code>, <code>AEP</code>, <code>VaR</code>, <code>TVaR</code>, <code>Co-TVaR</code>):{' '}
            <strong>Unadjusted View</strong> uses the unadjusted Primary Rollup Model, and{' '}
            <strong>Adjusted View</strong> risk curves use that same Primary Rollup Model with your House Uplifts /
            curve skews applied. Meanwhile, Adjusted-View <strong>Expected Loss, Expected RIP (scaled proportionally and
            capped at contractual <code>K × ripRate × DepositPremium</code>), Loss Ratio, Adequacy Multiple, Standalone
            RoC, and Expected Profit</strong> honour each deal&apos;s per-layer, per-peril{' '}
            <strong>Experience Mix</strong> weights across <code>RMS</code>, <code>AIR</code>, Historical Burn, and
            Pareto.
          </li>
          <li>
            <strong>Missing-Peril Iman-Conover Copula Bridge (<code>AIR → RMS Equivalent</code>):</strong> When a deal
            has both <code>RMS</code> and <code>AIR</code> ticked, but a peril (e.g. Convective Storm <code>CS</code> or
            Wildfire <code>WF</code>) was modelled <em>only</em> in <code>AIR</code> (no <code>RMS</code> run for that
            peril):
            <ol style={{ marginTop: 4 }}>
              <li>
                <strong>No Rollup Blind Spots or Optimizer Free-Lunch:</strong> In both Unadjusted and Adjusted rollups,
                the missing peril&apos;s standalone distribution from <code>AIR</code> is mapped onto the{' '}
                <code>RMS</code> 100,000-year master clock via an Iman-Conover Gaussian copula (at configured peril-region{' '}
                <code>rho</code>, default <code>0.70</code>, or <code>0.00</code> if absent from master), preserving{' '}
                <code>AIR</code>&apos;s exact standalone AAL/OEP/AEP while preventing <code>$0</code>-tail TVaR exploits
                in the Optimizer. The rank-bridge runs in ~15–40 ms per peril and is persisted once as a content-hashed{' '}
                <code>-b100k</code> Parquet (never recomputed on every click), feeding both Unadjusted and Adjusted
                views. Overlapping perils (e.g. <code>WS</code> present in both) come strictly from <code>RMS</code>{' '}
                with zero double-counting.
              </li>
              <li>
                <strong>Source-Vendor Uplift Preservation:</strong> When <em>Scale models separately</em> is enabled in
                House Uplifts, perils from <code>RMS</code> receive <code>RMS</code> uplift factors while perils bridged
                from <code>AIR</code> receive <code>AIR</code> uplift factors.
              </li>
              <li>
                <strong><code>Not Modelled (—)</code> vs. <code>Modelled $0.00m</code> in Experience Mix:</strong> Any
                peril that <code>RMS</code> did not run displays <code>—</code> (never a misleading <code>$0.00m</code>,
                which is reserved for modelled perils whose events did not breach the layer attachment) and
                automatically defaults its Experience Mix row to <strong>100% AIR Adjusted</strong>. Clicking a{' '}
                <code>100%</code> column-header preset (e.g. <strong>100% AIR Adjusted</strong>) automatically shifts
                unmodelled (<code>—</code>) perils to <code>100%</code> on an available model directly in the UI so
                displayed weights and <em>Mix EL</em> match Deal Analytics to the penny, while still allowing manual
                per-row overrides. Bridged perils are flagged on both the <code>LOSS_SOURCE</code> inspector and Deal
                Analytics notes.
              </li>
              <li>
                <strong>Instant Deal Analytics Re-Projection at Scale:</strong> Because Experience Mix weights only
                affect Adjusted profit/return metrics (never the 100k-trial EP curves or VaR/TVaR), Deal Analytics uses
                a bounded thread-safe structural LRU cache so Experience Mix edits refresh Expected Loss, ELR, Expected
                Profit, and RoC in milliseconds—even across 500-programme books—without re-evaluating the entire book or
                waking Modal.
              </li>
              <li>
                <strong>Region-Peril Experience Mix &amp; Loss-on-Line (<code>% Limit</code>) View:</strong> Expand any
                peril row (<code>▸</code>) or switch between <code>Matrix</code>, <code>By layer</code>,{' '}
                <code>By peril</code>, and <code>By region-peril</code> views to weight individual Region-Perils (e.g.{' '}
                <code>US-FL-WS</code> vs. <code>US-TX-WS</code>), and toggle between <code>$M</code> and{' '}
                <code>% Limit</code> (EL ÷ Layer Limit). When Region-Peril overrides are active, the parent peril row is
                marked overridden so losses are never double-counted; editing the parent peril automatically prunes stale
                child Region-Peril overrides.
              </li>
            </ol>
          </li>
          <li>
            <strong>Model Comparison · Year-over-Year EP &amp; Formula-Driven Excel Tear-Sheet:</strong> At the bottom of
            Structuring Studio, <em>Model Comparison · Year-over-Year EP</em> evaluates raw 100%-basis <code>OEP</code> /{' '}
            <code>AEP</code> <code>VaR</code> and <code>TVaR</code> curves out of any DAG node (defaulting to{' '}
            <code>LOSS_SOURCE</code>, Unadjusted, VaR, High → Low return periods with click-to-reverse sorting and
            inline-editable / custom return periods) across all active vendors and the linked prior-year programme, broken
            down by <em>All Perils</em>, <em>By Peril</em>, and <em>By Region-Peril</em>. Both the printable{' '}
            <strong>Deal Tear-Sheet (PDF)</strong> and the 6-tab <strong>Formula-Driven Excel Tear-Sheet (<code>.xlsx</code>)</strong>{' '}
            include these High → Low YoY EP tables alongside live Excel formulas (<code>SUM</code>, <code>SUMIF</code>,{' '}
            <code>IF</code>, and cross-sheet links) for every ROL, ELR, Profit, Experience Mix blend, Marginal Tail Δ, and
            Portfolio RoC metric.
          </li>
          <li>
            <strong>Collapsible Analysis Panels &amp; Fast Staged DAG Refresh:</strong> All five lower Studio panels (
            <em>House Uplift</em>, <em>Review Statistics</em>, <em>Adjusted View Curve Skew &amp; Experience Blending</em>,{' '}
            <em>Deal Analytics</em>, and <em>Model Comparison · Year-over-Year EP</em>) expand and collapse independently.
            By default, <em>Experience Blending</em> and <em>Deal Analytics</em> start collapsed to keep the canvas clean
            and responsive: whenever you edit layer terms or uplifts, fast DAG node statistics and layer losses paint
            immediately first while <em>Deal Analytics</em> (with/without book marginals) and <em>Model Comparison</em>{' '}
            finish recalculating in the background.
          </li>
        </ul>

        <h4>Deal-Level &amp; Industry Non-Destructive YELT Reshaper</h4>
        <p>
          Accessible both inside <strong>Structuring Studio</strong> (per-programme Adjusted View Shaper) and{' '}
          <strong>Simulation Sets</strong>, the combined Frequency + Severity Reshaper lets underwriters align curves
          with historical experience (especially high-frequency aggregate deals) while keeping full portfolio rollups
          mathematically coherent:
        </p>
        <ul>
          <li>
            <strong>Severity Multiplier &amp; Two-Way OEP Return-Period Targets:</strong> Scales event severities by
            region-peril or fits a smooth monotone power/spline warp matching user-specified return-period OEP anchors
            (e.g. 1-in-10 yr → <code>$30M</code>, 1-in-50 yr → <code>$100M</code>) with live before/after EP curve
            preview before committing.
          </li>
          <li>
            <strong>Frequency Multiplier, Dispersion (Clustering) &amp; Seed:</strong>
            <ul>
              <li>
                <strong>Frequency × (<code>m_f</code>):</strong> Thins (<code>m_f &lt; 1</code>) or clones (
                <code>m_f &gt; 1</code>) real historical/stochastic event occurrences in that region-peril rather than
                merely stretching dollar severities—critical for aggregate AAD erosion accuracy.
              </li>
              <li>
                <strong>Dispersion (<code>d ≥ 0</code>):</strong> Controls negative-binomial intra-year event clustering
                (<code>d = 0</code> = memoryless Poisson arrivals; <code>d &gt; 0</code> = active/quiet multi-event
                cluster years such as active Atlantic hurricane seasons).
              </li>
              <li>
                <strong>Seed:</strong> Deterministic PRNG seed (e.g. <code>2027</code>) ensuring two runs with identical
                inputs produce bit-for-bit identical reshaped YELTs for auditability.
              </li>
            </ul>
          </li>
          <li>
            <strong>Portfolio Rollup Compatibility &amp; Year-Block Resampling:</strong> Standard region-peril reshaping
            preserves original <code>(trial_id, event_id)</code> stamps so reshaped deals roll up automatically alongside
            unmodified deals. Optional <strong>Year-Block Resampling</strong> resamples whole simulation years intact so
            cross-peril and cross-deal co-monotonicity within each resampled year is 100% preserved.
          </li>
        </ul>
      </>
    ),
  },
  {
    id: 'portfolio',
    group: 'Portfolio & Optimizer',
    title: '8. Portfolio Returns, Profit Build-Up, Co-TVaR & Retro Allocation',
    summary:
      'Understanding OEP/AEP rollups, hedge accretion KPIs, Deployed Capital, Acerbi–Tasche Euler Co-TVaR, trapped collateral, and standalone ILW profits.',
    keywords:
      'portfolio returns oep aep tvar cotvar acerbi tasche profit build up deployed capital hedge accretion trapped collateral ilw retro allocation',
    content: (
      <>
        <p>
          <strong>Portfolio Returns</strong> (<code>/portfolio</code>) and <strong>Retro Allocation</strong> (
          <code>/retro</code>) aggregate every active bound layer across all 100,000 trials in real time.
        </p>

        <h4>Key Portfolio Equations &amp; Conventions</h4>
        <ul>
          <li>
            <strong>Event-Grouped Portfolio OEP:</strong> Within each simulation trial, all layer losses and negative
            outwards retro/ILW recoveries sharing the same <code>(trial_id, event_id)</code> are summed into net
            per-occurrence portfolio losses <em>before</em> taking the per-trial annual maximum. AEP sums all net events
            within each trial.
          </li>
          <li>
            <strong>Deployed Capital:</strong>
            <ul>
              <li>
                Assumed / Inwards layers post trust collateral equal to{' '}
                <code>max(0, Limit − NetDepositPremium) × OurShare</code>.
              </li>
              <li>
                Outwards Retro / ILW hedges consume cash premium equal to <code>DepositPremium × CededShare</code>{' '}
                (offset by any contractual <code>retroCollateralCreditPct</code> on rated/collateralized UNL covers).
              </li>
            </ul>
          </li>
          <li>
            <strong>Exact Additive Euler Co-TVaR (Acerbi–Tasche), Programme Collapse &amp; Adjustable Return Period:</strong>{' '}
            At return period <code>RP</code> (tail probability <code>α = 1 / RP</code>, e.g. <code>k = 400</code> worst
            trials out of <code>100,000</code> at 1-in-250), ties at the VaR boundary threshold are split proportionally
            via the exact Acerbi–Tasche fractional weight so individual layer Co-TVaR contributions sum identically to
            Portfolio TVaR (verified live on screen via <strong>Co-TVaR Sum Err ≈ 0</strong>). The{' '}
            <strong>Euler Capital Allocation</strong> table defaults to a clean <strong>Programme-level</strong> summary
            — click any programme row (or use <strong>Expand layers / Collapse layers</strong>) to inspect its underlying
            layers, and use the header <strong>Return period</strong> selector to switch Euler Co-TVaR, Diversification
            %, and Marginal RoC live across <code>1-in-10</code> through <code>1-in-1,000</code> (default{' '}
            <code>1-in-250</code>).
          </li>
          <li>
            <strong>Profit Build-Up Waterfall:</strong> Displayed directly beneath the responsive KPI strip (formatted
            to 2 decimal places), reconciling Net Premium → Brokerage → Expected Reinstatement Premium → Expected Loss →
            Collateral Treasury Yield → Management &amp; Performance Fees → Net Expected Profit.
          </li>
        </ul>

        <h4>Gross-vs-Net Retro Allocation, Trapped Collateral &amp; ILW Basis-Risk Gains</h4>
        <ul>
          <li>
            <strong>Retro Cost Allocation Modes (<code>/retro</code>):</strong> Attribute outwards hedge premium across
            assumed programmes using <strong>Tail Relief (Co-TVaR reduction)</strong>,{' '}
            <strong>Expected Recovery</strong>, or a <strong>50/50 Hybrid</strong> weight.
          </li>
          <li>
            <strong>Trapped Collateral Floor &amp; Standalone ILW Profit:</strong> An industry-indexed ILW can trigger
            in a simulation trial where our own cedents suffer little or no loss, yielding a net cash gain for the
            portfolio in that trial (<code>net_port &lt; 0</code>). Kraken preserves that real positive cash profit in
            trial P&amp;L and return metrics while flooring trapped-collateral lockup at{' '}
            <code>max(net_port, 0) × holdback_buffer_ratio</code> (you never incur negative trapped collateral), and
            restricts overlay recovery-ratio scaling strictly to assumed exposure rows.
          </li>
          <li>
            When the overlay pays more than the assumed layers lose, Gross vs Net shows that surplus on its own line,
            Recovery above layer losses, and hides the line when the surplus is zero.
          </li>
        </ul>
      </>
    ),
  },
  {
    id: 'planning-optimizer',
    group: 'Portfolio & Optimizer',
    title: '9. Business Planning, Variance Bridge & Joint Portfolio Optimizer',
    summary:
      'Pro-forma renewal projections, 5-step Live Drift reconciliation, and full 100k-trial HiGHS LP/MILP/QP inwards + outwards co-optimization.',
    keywords:
      'business planning cohort rules variance bridge live drift optimizer efficient frontier highs lp milp qp sharpe charnes cooper contiguous retro modal',
    content: (
      <>
        <h4>Business Planning &amp; 5-Step Live Drift Variance Bridge (<code>/planning</code>)</h4>
        <p>
          Business Planning snapshots a baseline book and projects it to a target renewal date using filtered{' '}
          <strong>Cohort Rules</strong> (rate change %, line scaling ×, non-renewals) plus{' '}
          <strong>Hypothetical Target Deals</strong> (entered on a clean 100% treaty basis with participation controlled
          solely via <code>signed_line</code>).
        </p>
        <p>
          As live underwriting progresses, the <strong>Live Drift Variance Bridge</strong> reconciles{' '}
          <em>Current Bound</em> → <em>Bound + Active Pipeline</em> → <em>Saved Business Plan</em> across five additive
          steps:
        </p>
        <ol>
          <li><strong>+ Assumed Pipeline:</strong> Open inwards submissions/quotes at our line: the Signed Line, else the Estimated Signed Line, else the Written Line.</li>
          <li><strong>+ Pipeline Outwards Hedges:</strong> Open retro/ILW placements in progress.</li>
          <li><strong>+ Underwriting Drift on Bound Deals:</strong> Actual bound rate/line/EL vs. planned assumptions on renewed deals.</li>
          <li><strong>+ Pipeline Gap:</strong> Expected vs. target signings on in-flight renewals.</li>
          <li><strong>+ Unwritten Plan Deals:</strong> Planned renewals or new-business targets not yet in the live ledger.</li>
        </ol>

        <h4>Joint Inwards &amp; Outwards Portfolio Optimizer (<code>/optimizer</code>)</h4>
        <p>
          Powered by Rust matrix assembly + the <strong>HiGHS</strong> solver (and automatically parallelized across 8
          physical CPU cores / 16 GiB RAM on Modal when configured), the Optimizer solves directly over all{' '}
          <strong>100,000 simulation trials</strong> (no downsampled 3,600-point approximations):
        </p>
        <ul>
          <li>
            <strong>Supported Objectives:</strong>
            <ul>
              <li><em>Maximize Expected Profit</em> / <em>Maximize Return on Deployed Collateral</em> (Rockafellar–Uryasev LP/MILP)</li>
              <li><em>Maximize Return on 1-in-100 / 250 / 1000 TVaR</em> (exact fractional-programming / Dinkelbach + Kelley cutting-plane refinement)</li>
              <li><em>Minimize 1-in-250 TVaR</em> subject to minimum profit/return floor</li>
              <li><em>Minimize Annual P&amp;L Variance</em> (convex QP on net-of-RIP trial P&amp;L covariance <code>Σ</code>)</li>
              <li>
                <em>Maximize Underwriting Sharpe Ratio</em> (exact <strong>Charnes–Cooper homogenized convex QP</strong>{' '}
                minimizing <code>y^T Σ y</code> subject to normalized excess net return <code>μ^T y = 1</code>, then
                recovering weights <code>w = y / κ</code>).
              </li>
            </ul>
          </li>
          <li>
            <strong>Simultaneous Outwards Candidate Menu:</strong> Co-optimizes assumed lines alongside{' '}
            <strong>Contiguous Occurrence Cat XL Towers</strong> (priced off active-book perils with binary adjacency
            constraints preventing gaps, overlaps, or zero-weight ghost bridge layers), <strong>Aggregate XL</strong>,{' '}
            <strong>Whole-Account Quota Share / Sidecars</strong> (releasing proportional trust collateral), and{' '}
            <strong>Multi-Peril Industry ILWs</strong>.
          </li>
          <li>
            <strong>Semi-Continuous Minimum Lines &amp; Cardinality:</strong> Enforces commercial minimum written/signed
            lines (either <code>x_j = 0</code> or <code>x_j ≥ L_min</code>) via MILP binary indicators. Full mathematical
            derivations are documented interactively at <code>/optimizer/method</code>.
          </li>
        </ul>
      </>
    ),
  },
  {
    id: 'data-specs',
    group: 'Data & Governance',
    title: '10. Data Upload Specifications (YELT/ELT CSV & EDM Location Parquet)',
    summary:
      'Exact column schemas, accepted aliases, unit declarations, and validation rules for uploading loss catalogues and location exposure files.',
    keywords:
      'csv parquet upload format schema columns yelt elt num_trials loss_unit loss_m ert_fast explim_net total_tiv geoid fips',
    content: (
      <>
        <h4>A. Stochastic Loss Catalogue CSV Specification (YELT &amp; ELT)</h4>
        <div style={warnCalloutStyle}>
          <strong>Strict Validation Rules (Why Uploads Never Guess Units or Trial Counts):</strong>
          <ul style={{ margin: '6px 0 0', paddingLeft: 18 }}>
            <li>
              <strong>Explicit Loss Units Required:</strong> Declare <code>USD</code>, <code>USD_M</code>, or{' '}
              <code>USD_B</code> in the upload form, via a unit-suffixed column header (<code>loss_m</code>,{' '}
              <code>loss_usd</code>, <code>loss_b</code>), or via a <code>loss_unit</code> column. Cedent catalogues are
              stored internally in <code>$M</code>; industry index catalogues in <code>$B</code>. Conflicting unit
              declarations are rejected.
            </li>
            <li>
              <strong>Explicit <code>num_trials</code> Required for YELTs:</strong> Because YELTs omit zero-loss
              simulation years, the maximum <code>trial_id</code> in a sparse file can be smaller than the catalogue
              length. Declare <code>num_trials</code> (e.g. <code>10000</code> or <code>100000</code>) in the form or in
              a <code>num_trials</code> column unless every integer trial from <code>1..N</code> is present.
            </li>
            <li>
              <strong>Truncation Guard:</strong> Ragged or incomplete final CSV rows are rejected immediately so partial
              exports cannot corrupt AAL or tail TVaR.
            </li>
          </ul>
        </div>
        <table className="dense-table">
          <thead>
            <tr>
              <th>Field</th>
              <th>Accepted CSV Header Aliases</th>
              <th>Required?</th>
              <th>Description / Example</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>Trial / Year ID</strong> (YELT)</td>
              <td><code>trial_id</code>, <code>year_id</code>, <code>year</code>, <code>trial</code>, <code>sim_year</code></td>
              <td>Yes (YELT)</td>
              <td>1-based simulation year integer (<code>1 .. num_trials</code>)</td>
            </tr>
            <tr>
              <td><strong>Event ID</strong></td>
              <td><code>event_id</code>, <code>eventid</code>, <code>event</code></td>
              <td>Yes</td>
              <td>Integer catastrophe event identifier (shared across co-occurring portfolio deals)</td>
            </tr>
            <tr>
              <td><strong>Loss Amount</strong> (YELT)</td>
              <td><code>loss_m</code>, <code>loss_usd</code>, <code>loss_b</code>, <code>loss_amount</code>, <code>loss</code>, <code>gross_loss</code>, <code>ground_up_loss</code></td>
              <td>Yes (YELT)</td>
              <td>Positive occurrence loss in declared unit (prefer <code>loss_m</code> or <code>loss_usd</code>)</td>
            </tr>
            <tr>
              <td><strong>Rate &amp; Mean/SD</strong> (ELT)</td>
              <td><code>rate</code> / <code>annual_rate</code> + <code>mean_loss_m</code> / <code>mean_loss</code> (+ optional <code>sd_independent</code>, <code>sd_correlated</code>, <code>max_loss</code>)</td>
              <td>Yes (ELT)</td>
              <td>Parametric Event Loss Table rows simulated into stochastic trials via Beta/Gamma sampling</td>
            </tr>
            <tr>
              <td><strong>Region-Peril</strong></td>
              <td><code>region_peril</code>, <code>peril_region</code>, <code>peril</code></td>
              <td>Recommended</td>
              <td>Canonical tag such as <code>US-SE-WS</code>, <code>US-CA-EQ</code>, <code>US-MW-CS</code>, <code>US-CA-WF</code></td>
            </tr>
            <tr>
              <td><strong>Day of Year</strong></td>
              <td><code>day_of_year</code>, <code>day</code>, <code>event_day</code></td>
              <td>Optional</td>
              <td><code>1..365</code> for chronological ordering of cascading towers, reinstatements &amp; 2nd-event filters</td>
            </tr>
            <tr>
              <td><strong>Catalogue Metadata</strong></td>
              <td><code>num_trials</code> / <code>simulation_years</code>, <code>loss_unit</code></td>
              <td>Optional cols</td>
              <td>Can be supplied either as CSV columns or in the Simulation Set upload form</td>
            </tr>
          </tbody>
        </table>

        <h4>B. RMS <code>ert_fast</code> Location Exposure Parquet Specification</h4>
        <p>
          Uploaded Location Parquet files are streamed in bounded <code>4,096</code>-row Arrow batches, normalized to
          5-digit county FIPS / GEOID, partitioned on disk by <code>client / EDM / portfolio</code>, and rolled up into
          PostgreSQL county/state summary tables:
        </p>
        <table className="dense-table">
          <thead>
            <tr>
              <th>Column Group</th>
              <th>Accepted Parquet Column Names</th>
              <th>Notes</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>Location &amp; Portfolio IDs</strong></td>
              <td><code>LOCID</code> (or <code>location_id</code>), <code>PORTID</code> / <code>PORTINFOID</code>, <code>PORTNUM</code>, <code>PORTNAME</code></td>
              <td>Preserves multi-portfolio EDM separation (e.g. Portfolio 1 for WS, Portfolio 2 for CS)</td>
            </tr>
            <tr>
              <td><strong>Geography</strong></td>
              <td><code>LATITUDE</code>, <code>LONGITUDE</code>, <code>STATE</code>, <code>STATECODE</code>, <code>COUNTY</code>, <code>COUNTYCODE</code> / <code>GEOID</code></td>
              <td>Full-dollar RMS amounts are automatically converted to platform <code>$M</code></td>
            </tr>
            <tr>
              <td><strong>Peril Net &amp; Gross TIV</strong></td>
              <td>
                <code>{'{PERIL}'}_EXPLIM_NET</code> (net limit/TIV) and <code>{'{PERIL}'}_TOTAL_TIV</code> (gross TIV)
                for core perils <code>WS, EQ, CS, WF, WT</code> and secondary perils <code>FL, FR, TR</code>
              </td>
              <td>
                <code>HU</code> maps to <code>WS</code> (Hurricane/Windstorm); <code>SCS</code> maps to <code>CS</code>;{' '}
                <code>WF</code> queries match both <code>WF</code> and <code>FR</code>; <code>WT</code> is Winterstorm
              </td>
            </tr>
          </tbody>
        </table>
      </>
    ),
  },
  {
    id: 'governance',
    group: 'Data & Governance',
    title: '11. Cat Model Recipes, Audit Lineage & Centralized Settings',
    summary:
      'Recording repeatable EDM/CEDE model settings, SHA-256 audit breadcrumbs, secret-redacted LLM providers, and centralized Fund Assumptions.',
    keywords:
      'cat models edm cede recipe rerun lineage audit sha256 actor name settings directory llm api key redaction fund assumptions',
    content: (
      <>
        <h4>Cat Models &amp; Operations (<code>/models</code> &amp; <code>/models/method</code>)</h4>
        <ul>
          <li>
            <strong>RMS &amp; AIR Loss Table Ingest (ELT, PLT, YELT/YLT):</strong> Upload CSV or Parquet vendor files on
            SimSet Catalog or Submission Drop-in with explicit units (<code>USD</code>, <code>USD_K</code>,{' '}
            <code>USD_M</code> → stored <code>$M</code>) and open region-peril keys (e.g. <code>US-HI-WS</code>). RMS ELTs
            without an inline <code>Rate</code> column pair with an uploaded vendor Event-Rate table for the same
            catalogue ID.
          </li>
          <li>
            <strong>100,000-Year Shared Occurrence Clock, Rust Rayon ELT Simulator &amp; Direct RMS RDM Pull:</strong>{' '}
            Vendor ELTs (including 450k-row nationwide US EQ and multi-million-row SCS catalogues, uploaded via CSV /{' '}
            <code>.csv.gz</code> / Parquet or pulled straight from SQL Server via{' '}
            <strong>Settings → Cat Model Connections → Moody&apos;s RMS RDM</strong> with schema-overrideable table &amp;
            column names) simulate to 100,000 years in the compiled Rust Rayon kernel on a persisted shared catalogue
            occurrence set using bounded Beta severity on <code>[0, Exposure]</code> (<code>StdDevC</code> shared
            across deals and across area/state rows on the same <code>EventId</code>; <code>StdDevI</code> independent
            per deal/area; optional area-to-<code>ALL</code> reconciliation). For non-seasonal perils like Earthquake
            whose RMS event-rate table omits <code>Day</code>, opt into <em>Uniform EQ days if Rate omits Day</em> to
            assign deterministic catalog-seeded <code>1..365</code> days shared across all deals. Shorter uploaded AIR
            YLTs and RMS PLTs keep native length for exact standalone EL, OEP, and AEP, while building a rank-reordered
            100,000-year book view (no raw tiling) for portfolio UNL.
          </li>
          <li>
            <strong>Licensee-Configurable Region Mapping Taxonomy (<code>/settings</code> → <em>Region Mapping</em>):</strong>{' '}
            Store RDM / Touchstone loss tables at native <code>State</code> / <code>Area</code> / <code>CRESTA</code>{' '}
            granularity (e.g. <code>US-TX-WS</code>, <code>US-LA-WS</code>, <code>US-AL-WS</code>) and map them into
            your firm&apos;s Risk Committee regions (e.g. <code>US-GULF</code>) via the visual editor or CSV import/export
            (each area maps to at most one firm region). Raw area files remain untouched on disk so underwriters can
            still exclude individual states in Structuring Studio, multi-state storms sharing an <code>EventId</code>{' '}
            sum into one exact regional occurrence in Portfolio Returns OEP/AEP/TVaR, and redefining regions requires
            zero cat-model reruns.
          </li>
          <li>
            <strong>Dual Vendor Evaluation &amp; Experience Mix beside Adjusted/Unadjusted Uplift:</strong> Ticking{' '}
            <code>RMS</code> and <code>AIR</code> runs on a programme&apos;s <code>LOSS_SOURCE</code> node evaluates each
            vendor cleanly in its own DAG pass (with optional per-vendor House Uplift scaling), displays side-by-side
            Unadjusted and Adjusted ELs in Review Statistics (<em>Our Share Basis</em>) and Experience Mix (
            <em>100% Market Basis</em>), and persists vendor-keyed blend weights that remain attached to their vendor
            even if the firm switches its Primary Portfolio Rollup Model.
          </li>
          <li>
            <strong>Master Catalogue &amp; Cross-Vendor Roll-Up:</strong> Configure the platform&apos;s active 100,000-year
            master vendor (default <code>RMS</code>, switchable to <code>AIR</code>) and editable per-peril-region{' '}
            <code>rho</code> (default <code>0.70</code>; non-overlapping perils map independently at <code>0.00</code>).
            Same-vendor deals match <code>(trial, EventID)</code> directly on the master; single-vendor deals from the
            other vendor roll up via Iman-Conover copula without distorting standalone native EP. See the{' '}
            <strong>Method</strong> tab (<code>/models/method</code>) for full charts and worked diagrams.
          </li>
          <li>
            <strong>EDM / CEDE Model Recipes:</strong> Record which Exposure Database, portfolio numbers, peril mapping
            (across the 5 core perils <code>WS</code>, <code>EQ</code>, <code>CS</code>, <code>WF</code>,{' '}
            <code>WT</code> plus secondary perils), demand surge, storm-surge leakage, and vendor model version were
            used when pricing and binding each deal.
          </li>
          <li>
            <strong>Shadow Model-Update Studies &amp; What-If Portfolio Branches (<code>/operations</code> →{' '}
            <code>/portfolio/compare</code>):</strong> When a vendor releases a new model version (for example, AIR
            Hurricane <code>v12.0 → v13.0</code>), running <strong>Portfolio-Wide Model Update Impact Rerun</strong> on{' '}
            <code>/operations</code> launches isolated <strong>Shadow Cat Model Jobs</strong> (badged{' '}
            <code>SHADOW</code> in the Live Jobs Monitor) that splice only the updated peril&apos;s loss runs into a
            shadow composite Simulation Set per affected deal while leaving official as-bound pricing, other perils,
            ticked <code>LOSS_SOURCE</code> runs, and locked bind snapshots completely untouched. Each study is
            automatically saved as a <strong>What-If Portfolio Branch</strong> so you can click{' '}
            <strong>Compare Full EP Curves in Portfolio Returns →</strong> (or select it under{' '}
            <code>/portfolio/compare</code>) to inspect full 100k-trial OEP, AEP, TVaR, and Peril/Region-Peril deltas
            between the <em>Current As-Bound Book</em> and the updated model view.
          </li>
          <li>
            <strong>Lazy Programme File Buckets &amp; AI Contract Stage Triage (<code>/{'{id}'}/files</code>):</strong>{' '}
            Each programme organizes files on disk under{' '}
            <code>programme_files/&lt;TreatyYear&gt;/&lt;Cedent - Programme&gt;/</code> with four dedicated dropboxes:{' '}
            <code>Submission</code>, <code>Legal Contract</code>, <code>Correspondence</code>, and <code>Pricing</code>.
            Subfolders are created lazily only when a file is dropped into that bucket (and pruned automatically when
            emptied). Dropping a document into <strong>Legal Contract</strong> runs AI contract-stage classification
            (with deterministic keyword fallback) to file it into <code>Legal Contract/Draft</code>,{' '}
            <code>Legal Contract/FOT</code>, or <code>Legal Contract/Final</code>, with 1-click stage override pills and
            bucket move selectors on every attachment.
          </li>
        </ul>

        <h4>Audit Trail, SHA-256 Run Lineage &amp; Enterprise Appliance Governance (<code>/audit</code>)</h4>
        <ul>
          <li>
            Every stochastic run, deterministic stress test, layer bind, programme edit, and fund-assumption update logs
            an immutable database record containing a canonical <strong>SHA-256 input/output manifest hash</strong>,
            timestamp, client IP, and actor identity (verified SSO identity when running behind{' '}
            <code>KRAKEN_AUTH_MODE=trusted_proxy</code>, or optional workstation label <code>X-Kraken-Actor-Name</code>{' '}
            in local dev).
          </li>
          <li>
            <strong>On-Premise &amp; Corporate Cloud Appliances:</strong> Kraken runs identically on dedicated bare-metal
            / internal VMs (<code>KRAKEN_DEPLOYMENT_PROFILE=onprem</code>) and inside AWS / Azure / GCP VPCs (
            <code>KRAKEN_DEPLOYMENT_PROFILE=enterprise_cloud</code> with stateless HMAC-authenticated HTTP compute
            workers — no Modal or Kubernetes required). Compiled customer appliances verify Ed25519 license certificates
            100% offline (enforcing expiry/grace, clock-rollback protection, licensed features, programme caps, and
            rolling 30-day active SSO seats). Operators can inspect live sizing, compute topology, auth posture, and
            redacted license status at <code>GET /api/system/deployment-status</code>.
          </li>
        </ul>

        <h4>Centralized Settings (<code>/settings</code>)</h4>
        <ul>
          <li>
            <strong>Team &amp; Broker Directory:</strong> Single source of truth for Underwriters, Underwriting
            Assistants, Pricing Analysts, and Brokers referenced across dossiers.
          </li>
          <li>
            <strong>LLM-Agnostic AI Provider &amp; Secret Redaction:</strong> Supports Google Gemini, OpenAI, Anthropic
            Claude, and xAI Grok in Co-Pilot or Automated modes. API keys are stored server-side and masked on all GET
            responses—saving other settings never overwrites a stored key with its masked placeholder.
          </li>
          <li>
            <strong>Centralized Fund &amp; Technical Pricing Assumptions:</strong> Nine desk-wide parameters stored in
            PostgreSQL (<em>Collateral Treasury Yield</em>, <em>Management Fee</em>, <em>Performance Fee</em>,{' '}
            <em>Performance Hurdle</em>, <em>Target Return on Capital</em>, <em>Default Brokerage</em>,{' '}
            <em>Fronting &amp; Premium Tax</em>, <em>Operating Expense</em>, and <em>Technical Margin</em>). All nine
            start at <strong>0.00%</strong> on a fresh database until explicitly saved by the desk, with full change
            history logged in <code>fund_assumption_changes</code>.
          </li>
          <li>
            <strong>Cat Model Connections, Primary Rollup Model &amp; Default Exposure Source:</strong> Configure live
            WCF/REST credentials for Verisk AIR Touchstone v13, Touchstone Re, Synergy Studio, and Moody&apos;s RMS IRP
            (stored write-only and secret-masked), alongside two firm-wide governance defaults:{' '}
            <strong>Primary Portfolio Rollup Model</strong> (<code>RMS</code> vs. <code>AIR</code> for book rollups,
            unadjusted views, and joined EP curves) and <strong>Preferred Exposure Source</strong> (<code>RMS EDM</code>{' '}
            vs. <code>AIR CEDE</code> when both exposure databases cover the same peril).
          </li>
        </ul>
      </>
    ),
  },
  {
    id: 'troubleshooting',
    group: 'Reference',
    title: '12. Warning & Error Troubleshooting Matrix + Actuarial Glossary',
    summary:
      'Exact explanation and resolution steps for every platform guardrail message, plus standard reinsurance terminology.',
    keywords:
      'troubleshooting error warning missinglayerterm nolossdata expectedversion 409 conflict unset technical price staleness glossary aep oep tvar cotvar rol lol elr rip aad',
    content: (
      <>
        <h4>Platform Guardrails &amp; Troubleshooting Matrix</h4>
        <table className="dense-table">
          <thead>
            <tr>
              <th>Banner / Error Message</th>
              <th>Why It Appears</th>
              <th>How to Resolve</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>&ldquo;Not a full technical price — fund assumptions unset&rdquo;</strong></td>
              <td>
                Target RoC, Fronting/Tax, Opex, and Margin are still at their initial <code>0%</code> database defaults.
              </td>
              <td>
                Click the banner shortcut (or open <code>/settings</code> → <em>Fund &amp; Technical Pricing</em>) and
                save your desk&apos;s active rates.
              </td>
            </tr>
            <tr>
              <td><strong>&ldquo;Technical price calculated under earlier fund assumptions&rdquo;</strong></td>
              <td>
                Desk fund assumptions were updated in Settings after this layer&apos;s Pricing Output was last evaluated.
              </td>
              <td>
                Open the programme in Structuring Studio and re-run / save the graph to refresh Technical ROL against
                current assumptions.
              </td>
            </tr>
            <tr>
              <td><strong><code>noLossData</code> / &ldquo;Expected loss is unknown and not zero&rdquo;</strong></td>
              <td>
                The layer&apos;s upstream <code>LOSS_SOURCE</code> has no simulation catalogue attached (or references a
                deleted simulation set).
              </td>
              <td>
                Attach a valid Simulation Set on the <code>LOSS_SOURCE</code> node in Structuring Studio or upload the
                deal&apos;s YELT/ELT in <code>/simulations</code>.
              </td>
            </tr>
            <tr>
              <td><strong><code>MissingLayerTerm</code> on Price or Bind</strong></td>
              <td>
                A required contractual field is blank: <code>placedShare</code>, <code>reinstatements</code> (without{' '}
                <em>Unlimited</em> checked), or <code>cessionShare</code> on a proportional node.
              </td>
              <td>
                Populate the explicit term on the layer or Pricing Output node—Kraken never guesses 100% placement or
                free unlimited reinstatements.
              </td>
            </tr>
            <tr>
              <td><strong>&ldquo;Layer cannot be bound&rdquo;</strong></td>
              <td>
                Either the layer is not in <code>AUTHORIZED</code> / <code>FIRM_ORDER</code> status, or no{' '}
                <code>PRICING_OUTPUT</code> on the same deal is wired to it.
              </td>
              <td>
                Advance the layer status to <code>AUTHORIZED</code> or <code>FIRM_ORDER</code>, wire an own-deal{' '}
                <code>PRICING_OUTPUT</code>, and enter final Signed Line %.
              </td>
            </tr>
            <tr>
              <td><strong>HTTP 409 / &ldquo;Outdated programme version&rdquo;</strong></td>
              <td>
                Optimistic concurrency check (<code>expectedVersion</code>) detected a newer save in the database since
                you opened the page.
              </td>
              <td>
                Reload the programme to pull the latest version, re-apply your edit, and save.
              </td>
            </tr>
            <tr>
              <td><strong>Catalogue Upload Rejected (Unit or Trial Count)</strong></td>
              <td>
                Loss unit (<code>USD</code> / <code>USD_M</code> / <code>USD_B</code>) was omitted/conflicting, sparse
                YELT lacked <code>num_trials</code>, or the final CSV line was truncated.
              </td>
              <td>
                Select the explicit unit and total simulation years (e.g. <code>100000</code>) in the upload dialog and
                verify the CSV export completed cleanly.
              </td>
            </tr>
            <tr>
              <td><strong>HTTP 403 — License / Entitlement Blocked</strong> (<code>EXPIRED</code>, <code>FEATURE_NOT_LICENSED</code>, <code>PROGRAMME_CAP_REACHED</code>, <code>SEAT_LIMIT_REACHED</code>, <code>CLOCK_ROLLBACK</code>)</td>
              <td>
                In a licensed enterprise appliance, the offline Ed25519 certificate is missing/expired past grace, the
                requested route feature or programme/30-day-seat cap was reached, or the server clock moved backward
                beyond the 15-minute NTP tolerance.
              </td>
              <td>
                Check <code>GET /api/system/deployment-status</code> for the exact status code, install an updated{' '}
                <code>KRAKEN_LICENSE_KEY</code> from your vendor, or synchronize host NTP time.
              </td>
            </tr>
            <tr>
              <td><strong>HTTP 503 — Enterprise Auth Unconfigured</strong></td>
              <td>
                Every build refuses to serve data until sign-in is set up: corporate SSO reverse-proxy trust (
                <code>KRAKEN_AUTH_MODE=trusted_proxy</code> with a non-placeholder <code>KRAKEN_AUTH_PROXY_SECRET</code>;{' '}
                <code>KRAKEN_TRUSTED_PROXY_CIDRS</code> is an extra check, not a replacement) or headless service API keys (
                <code>KRAKEN_AUTH_MODE=api_key</code> with <code>KRAKEN_API_KEYS_FILE</code> /{' '}
                <code>KRAKEN_API_KEYS_JSON</code>) are configured.
              </td>
              <td>
                Configure your Entra ID / Okta / ALB OIDC proxy settings or scoped service API keys in{' '}
                <code>.env</code> (or set <code>KRAKEN_ALLOW_UNAUTHENTICATED_LAN=1</code> only for isolated single-desk
                evaluations) and restart.
              </td>
            </tr>
          </tbody>
        </table>

        <h4>Actuarial &amp; Treaty Abbreviations</h4>
        <table className="dense-table">
          <thead>
            <tr>
              <th>Term</th>
              <th>Definition</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>OEP / AEP</strong></td>
              <td>
                <strong>Occurrence / Aggregate Exceedance Probability:</strong> Distribution of the single largest net
                event (grouped by <code>event_id</code>) vs. sum of all net events in each simulation year.
              </td>
            </tr>
            <tr>
              <td><strong>VaR / TVaR / Co-TVaR</strong></td>
              <td>
                <strong>Value at Risk</strong> (quantile loss at return period <code>RP</code>),{' '}
                <strong>Tail Value at Risk</strong> (conditional mean loss in the worst <code>1/RP</code> trials), and
                each layer&apos;s exact additive <strong>Euler Co-TVaR</strong> share of portfolio tail risk.
              </td>
            </tr>
            <tr>
              <td><strong>ROL / LOL / ELR</strong></td>
              <td>
                <strong>Rate on Line</strong> (<code>DepositPremium / Limit</code>), <strong>Loss on Line</strong> (
                <code>EL / Limit</code>), and <strong>Expected Loss Ratio</strong> (
                <code>EL / (DepositPremium + ExpectedRIP)</code>).
              </td>
            </tr>
            <tr>
              <td><strong>RIP</strong></td>
              <td>
                <strong>Reinstatement Premium:</strong> Additional premium paid pro-rata as occurrence limit erodes (
                <code>(Recovery / Limit) × ReinstatementPct × DepositPremium</code>); income on assumed layers, cost on
                outwards retro.
              </td>
            </tr>
            <tr>
              <td><strong>AAD / Per-Event Cap</strong></td>
              <td>
                <strong>Annual Aggregate Deductible</strong> (attachment on an <code>AGG_XL</code>) and the maximum loss
                any single catastrophe can contribute toward eroding that AAD.
              </td>
            </tr>
            <tr>
              <td><strong>UNL vs. ILW</strong></td>
              <td>
                <strong>Ultimate Net Loss</strong> (indemnity recovery tied to actual cedent/portfolio losses) vs.{' '}
                <strong>Industry Loss Warranty</strong> (index-triggered recovery tied to PCS/industry loss thresholds,
                carrying basis risk).
              </td>
            </tr>
          </tbody>
        </table>
      </>
    ),
  },
];

export function UserManual() {
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState<'All' | ManualCategory>('All');
  const [activeId, setActiveId] = useState<string>(MANUAL_SECTIONS[0].id);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return MANUAL_SECTIONS.filter((s) => {
      if (category !== 'All' && s.group !== category) return false;
      if (!q) return true;
      return (
        s.title.toLowerCase().includes(q) ||
        s.summary.toLowerCase().includes(q) ||
        s.keywords.toLowerCase().includes(q) ||
        s.group.toLowerCase().includes(q)
      );
    });
  }, [query, category]);

  const jumpTo = (id: string) => {
    setActiveId(id);
    const el = document.getElementById(`manual-sec-${id}`);
    el?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  return (
    <div data-testid="user-manual-page" className="user-manual-root">
      <style>{`
        .user-manual-grid {
          display: grid;
          grid-template-columns: minmax(220px, 270px) minmax(0, 1fr);
          gap: 18px;
          align-items: start;
        }
        @media (max-width: 960px) {
          .user-manual-grid {
            grid-template-columns: minmax(0, 1fr);
          }
          .user-manual-sidebar {
            position: static !important;
          }
        }
        @media print {
          .user-manual-no-print,
          .user-manual-sidebar {
            display: none !important;
          }
          .user-manual-grid {
            display: block !important;
          }
          .user-manual-section {
            break-inside: avoid-page;
            box-shadow: none !important;
            border: 1px solid #cbd5e1 !important;
            margin-bottom: 14px !important;
          }
        }
      `}</style>

      <div
        className="card user-manual-no-print"
        style={{
          marginBottom: 14,
          padding: '12px 16px',
          display: 'flex',
          flexWrap: 'wrap',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 12,
        }}
      >
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
          {CATEGORY_FILTERS.map((cat) => {
            const selected = category === cat;
            return (
              <button
                key={cat}
                type="button"
                onClick={() => setCategory(cat)}
                style={{
                  border: '1px solid var(--border, #cbd5e1)',
                  background: selected ? 'var(--accent, #1d4ed8)' : 'var(--bg-surface, #ffffff)',
                  color: selected ? '#ffffff' : 'var(--text-strong)',
                  fontWeight: selected ? 600 : 500,
                  fontSize: 12,
                  padding: '5px 10px',
                  borderRadius: 999,
                  cursor: 'pointer',
                }}
              >
                {cat}
              </button>
            );
          })}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <span style={{ fontSize: 12, color: 'var(--text-muted)' }}>
            Showing {filtered.length} of {MANUAL_SECTIONS.length} chapters
          </span>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => window.print()}
            title="Print or save the currently filtered User Manual chapters as a PDF"
            style={{ fontSize: 12, padding: '5px 11px' }}
          >
            Print / Save PDF
          </button>
        </div>
      </div>

      <div className="user-manual-grid">
        <aside
          className="card user-manual-sidebar"
          style={{
            position: 'sticky',
            top: 12,
            padding: '14px 12px',
            display: 'flex',
            flexDirection: 'column',
            gap: 10,
            maxHeight: 'calc(100vh - 32px)',
            overflowY: 'auto',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <div style={{ fontWeight: 700, fontSize: 13, color: 'var(--text-strong)' }}>Manual Contents</div>
            {(query || category !== 'All') && (
              <button
                type="button"
                onClick={() => {
                  setQuery('');
                  setCategory('All');
                }}
                style={{
                  border: 'none',
                  background: 'transparent',
                  color: 'var(--accent, #1d4ed8)',
                  fontSize: 11.5,
                  cursor: 'pointer',
                  padding: 0,
                }}
              >
                Reset
              </button>
            )}
          </div>
          <input
            type="search"
            placeholder="Search equations, tools, errors…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            aria-label="Search user manual"
            style={{ width: '100%' }}
          />
          <nav aria-label="User manual sections" style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
            {filtered.map((s) => (
              <button
                key={s.id}
                type="button"
                onClick={() => jumpTo(s.id)}
                style={{
                  textAlign: 'left',
                  border: 'none',
                  background: activeId === s.id ? 'var(--bg-subtle, #eef2ff)' : 'transparent',
                  color: activeId === s.id ? 'var(--accent, #1d4ed8)' : 'var(--text-strong)',
                  fontWeight: activeId === s.id ? 600 : 400,
                  padding: '6px 8px',
                  borderRadius: 6,
                  fontSize: 12.5,
                  cursor: 'pointer',
                }}
              >
                {s.title}
              </button>
            ))}
            {filtered.length === 0 && (
              <div style={{ fontSize: 12, color: 'var(--text-muted)', padding: '6px 4px' }}>
                No matching chapters. Clear search or switch category to &ldquo;All&rdquo;.
              </div>
            )}
          </nav>
        </aside>

        <main style={{ display: 'flex', flexDirection: 'column', gap: 14, minWidth: 0 }}>
          {filtered.map((s) => (
            <section
              key={s.id}
              id={`manual-sec-${s.id}`}
              className="card user-manual-section"
              style={{ scrollMarginTop: 16 }}
              onMouseEnter={() => setActiveId(s.id)}
            >
              <div
                style={{
                  fontSize: 11,
                  fontWeight: 700,
                  textTransform: 'uppercase',
                  letterSpacing: '0.06em',
                  color: 'var(--text-muted)',
                  marginBottom: 4,
                }}
              >
                {s.group}
              </div>
              <h2 style={{ margin: '0 0 6px', fontSize: 19, color: 'var(--text-strong)' }}>{s.title}</h2>
              <p style={{ margin: '0 0 12px', fontSize: 13, color: 'var(--text-muted)' }}>{s.summary}</p>
              <div style={{ fontSize: 13.5, lineHeight: 1.62, color: 'var(--text-strong)' }}>{s.content}</div>
            </section>
          ))}
        </main>
      </div>
    </div>
  );
}
