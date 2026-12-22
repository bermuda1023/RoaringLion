import { useMemo, useState } from 'react';

interface ManualSection {
  id: string;
  group: string;
  title: string;
  summary: string;
  keywords: string;
  content: JSX.Element;
}

const MANUAL_SECTIONS: ManualSection[] = [
  {
    id: 'overview',
    group: 'Getting Started',
    title: '1. Platform Overview & Navigation',
    summary: 'End-to-end reinsurance underwriting workflow, deep-linkable URLs, and database-backed state.',
    keywords: 'overview workflow url routing navigation deep link sidebar keyboard ask kraken',
    content: (
      <>
        <p>
          <strong>Kraken (RoaringLion)</strong> is an integrated catastrophe reinsurance underwriting,
          exposure analytics, experience rating, structuring, portfolio optimization, and business planning
          platform powered by a Rust simulation kernel and a HiGHS LP/MILP/QP solver.
        </p>
        <h4>Typical Underwriting Workflow</h4>
        <ol>
          <li><strong>Submissions</strong> — Ingest broker slips, emails, and attachments into structured drafts before creating a programme.</li>
          <li><strong>Programs (CMS)</strong> — Manage the programme ledger, dossier metadata, layer lines, renewal history, AI underwriting notes, and workflow stages.</li>
          <li><strong>Exposure &amp; Map</strong> — Inspect TIV concentration, run live/historical HURDAT2 hurricane impacts, draw custom shapes (e.g. tornado paths), and run Wildfire Radius Clauses.</li>
          <li><strong>Burn &amp; Claims</strong> — Match historical claims to PCS codes, apply exposure/severity trending and hours clauses, and fit per-peril Pareto / GPD / Lognormal tail curves.</li>
          <li><strong>Structuring Studio</strong> — Build visual DAG structures separating reusable <em>layer geometry</em> from year-specific <em>Pricing Output</em> nodes, optionally blend experience EL, and reshape YELTs.</li>
          <li><strong>Portfolio Returns &amp; Deal Analytics</strong> — Evaluate EP curves, Co-TVaR, Deployed Capital, Profit Build-Up, and side-by-side hedge accretion.</li>
          <li><strong>Business Planning</strong> — Project snapshots forward to pro-forma target dates with rate changes, line scaling, non-renewals, and live drift variance bridges.</li>
          <li><strong>Optimizer &amp; Retro</strong> — Jointly co-optimize inwards lines and outwards retro/ILW towers across the full 100,000-trial catalogue.</li>
        </ol>
        <h4>Shareable Deep-Link URLs</h4>
        <p>Every major view encodes its location directly in the browser URL so you can share links with colleagues:</p>
        <table className="dense-table">
          <thead>
            <tr>
              <th>URL Pattern</th>
              <th>Opens</th>
            </tr>
          </thead>
          <tbody>
            <tr><td><code>/contracts</code> · <code>/contracts/{'{id}'}/layers</code></td><td>Programs ledger or a specific programme dossier tab</td></tr>
            <tr><td><code>/submissions</code></td><td>Submissions intake inbox</td></tr>
            <tr><td><code>/exposuremap</code> · <code>/exposuremap/portfolio</code></td><td>Deal or portfolio Exposure &amp; Map workbench</td></tr>
            <tr><td><code>/burn</code> · <code>/{'{id}'}/burn</code></td><td>Burn, Claims &amp; Experience Rating workbench</td></tr>
            <tr><td><code>/structuring</code> · <code>/{'{id}'}/structuring</code></td><td>Structuring Studio DAG canvas</td></tr>
            <tr><td><code>/portfolio</code> · <code>/portfolio/compare</code></td><td>Portfolio Returns &amp; hedge comparison</td></tr>
            <tr><td><code>/planning</code></td><td>Business Planning pro-forma &amp; variance bridge</td></tr>
            <tr><td><code>/optimizer</code> · <code>/optimizer/method</code></td><td>Portfolio Optimizer &amp; Math Methodology page</td></tr>
            <tr><td><code>/retro</code></td><td>Gross-vs-Net Retro Allocation &amp; Scenarios</td></tr>
            <tr><td><code>/simulations</code> · <code>/models</code> · <code>/audit</code></td><td>Simulation Sets, Cat Models &amp; Ops, Audit Trail</td></tr>
            <tr><td><code>/settings</code> · <code>/manual</code></td><td>Settings (Directory, AI, Fund) and this User Manual</td></tr>
          </tbody>
        </table>
      </>
    ),
  },
  {
    id: 'submissions',
    group: 'Underwriting',
    title: '2. Submissions Inbox & Intake',
    summary: 'Turning broker emails, slips, and attachments into structured programme drafts.',
    keywords: 'submissions intake email draft attachment slip parse programme create',
    content: (
      <>
        <p>
          The <strong>Submissions</strong> tab collects incoming submissions (manual uploads, watched folders, or
          email intake) into reviewable drafts before writing any data into the live programme ledger.
        </p>
        <ul>
          <li><strong>Draft Grouping:</strong> Attachments belonging to the same submission email stay grouped, while distinct emails sharing an attachment name keep separate drafts.</li>
          <li><strong>Program Matching:</strong> Each draft is matched against existing programmes to flag renewals vs. new business and link prior-year chains.</li>
          <li><strong>Source Preservation:</strong> Uploaded files and parsed fields persist in the backend database so underwriting notes and AI summaries can cite exact source documents.</li>
          <li><strong>Promote to Program:</strong> Once reviewed, promote a draft into a new (unbound) programme. By design, new programmes cannot start directly in <code>BOUND</code> status—you bind specific authorized layers after pricing is attached.</li>
        </ul>
      </>
    ),
  },
  {
    id: 'programs',
    group: 'Underwriting',
    title: '3. Programs (CMS), Layer Binding & RARC',
    summary: 'Managing dossiers, per-layer statuses, optimistic concurrency, brokerage, and rate changes.',
    keywords: 'programs cms contracts dossier layers binding status rarc power curve concurrency version broker',
    content: (
      <>
        <p>
          The <strong>Programs</strong> tab (canonical route <code>/contracts</code>) is the system of record for
          all Assumed treaties, Inwards Retro, External Retro hedges, and ILWs.
        </p>
        <h4>Core Dossier Fields &amp; Workflow Stages</h4>
        <ul>
          <li><strong>Programme Broker:</strong> Stored in one canonical field (legacy broker names remain searchable and intact on save).</li>
          <li><strong>Workflow Stage:</strong> Tracks operational progress separately from legal status (e.g. <em>Submission In</em>, <em>Exposure QC</em>, <em>Modeling Sent</em>, <em>Modeling Back</em>, <em>Burn/Pareto Ready</em>, <em>Pricing Complete</em>, <em>Notes Done</em>, <em>Waiting for FOT</em>, <em>FOT Received</em>, <em>Ready to Bind</em>, <em>Bound &amp; Booked</em>).</li>
          <li><strong>Optimistic Concurrency (<code>expectedVersion</code>):</strong> Every programme save sends the version loaded by your browser. If a colleague saved a newer version while you were editing, your save is safely refused instead of silently overwriting their changes.</li>
        </ul>
        <h4>Layer-Level Binding Rules</h4>
        <p>Each layer node carries its own status on the graph (<code>params.status</code>). Changing a programme&apos;s header status <strong>never</strong> implicitly binds a layer:</p>
        <ul>
          <li>Only layers in <code>AUTHORIZED</code> or <code>FIRM_ORDER</code> status can be bound.</li>
          <li>Every layer being bound must have complete priced terms (placed share, reinstatement count or explicit <em>Unlimited</em>, and cession share for proportional layers) and a <strong>Pricing Output</strong> on the same deal pricing that exact layer.</li>
          <li>On a <code>BOUND</code> programme, only <strong>Bound</strong> layers count toward bound portfolio totals, UNL retro snapshots, and optimizer bound books.</li>
          <li>Layers without an attached loss catalogue are explicitly flagged <code>noLossData</code>—their expected loss is treated as <strong>unknown</strong>, never as a modelled <code>$0</code>.</li>
        </ul>
        <h4>Risk-Adjusted Rate Change (RARC)</h4>
        <p>
          When a prior-year contract is linked, Kraken computes four RARC estimators: <strong>Exposure-band ROL</strong>,
          <strong>Power Curve</strong> (log EL% vs. log ROL%, default headline), <strong>Nearest-EL% match</strong>, and
          <strong>Same-Attachment Premium on Line</strong> (uplift-independent).
        </p>
        <p><strong>Tip:</strong> All underwriting ratios in the Layers table display on a consistent share basis (Signed Line when bound; Estimated Signed Line → Signed Line → Written Line when unbound).</p>
      </>
    ),
  },
  {
    id: 'exposure',
    group: 'Underwriting',
    title: '4. Exposure & Map Workbench',
    summary: 'EDM Parquet rollups, active book scope, HURDAT2 wind fields, Drawn Shapes, and Wildfire Radius Clauses.',
    keywords: 'exposure map tiv edm parquet hurricane hurdat2 wind diff tornado drawn shape region peril wildfire radius clause',
    content: (
      <>
        <p>
          The <strong>Exposure &amp; Map</strong> tab (<code>/exposuremap</code>) swaps into a full-viewport geospatial
          workbench with live weather overlays, county/state choropleths, 3D TIV bars, and deterministic event stress testing.
        </p>
        <h4>Active Book Scope &amp; Real Attributes</h4>
        <ul>
          <li><strong>&ldquo;All&rdquo; = Active Deals Only:</strong> Selecting <em>All</em> excludes <code>EXPIRED</code>, <code>DECLINED</code>, and <code>NTU</code> deals as well as outwards hedges so Exposure TIV always represents active assumed exposure.</li>
          <li><strong>Real Attributes Only:</strong> Attribute filters (occupancy, construction, year built, stories, coastal band) sum only stored location slices. Deals missing a filtered attribute are excluded rather than estimated via synthetic ratios.</li>
          <li><strong>EDM Location Parquet Ingest:</strong> Large RMS/location Parquet files are scanned in batches, normalized to FIPS/GEOID, partitioned by client/EDM/portfolio, and rolled up to SQL county/state tables so the map stays fast without reading raw location rows.</li>
          <li><strong>Top Peril Filter:</strong> Supports <code>ALL</code>, <code>WS</code>, <code>EQ</code>, <code>CS</code>, and <code>WF</code> (Cyber is intentionally excluded from the cat exposure map).</li>
        </ul>
        <h4>HURDAT2 Hurricanes, Coastlines &amp; Live Weather</h4>
        <ul>
          <li>Historical and synthetic tracks use actual US coastline polygon crossings (not state bounding boxes) to classify mainland/territory landfalls and peak categories.</li>
          <li><code>holland_wind_kt</code> anchors right-front eyewall wind at Earth-relative HURDAT2 <code>Vmax</code> and interpolates along 6-hour track segments so fast-moving storms never tunnel between fixes.</li>
          <li><strong>Risk Climatology Bar:</strong> Displays <strong>Tornado</strong> and <strong>Hail</strong> climatology overlays.</li>
          <li><strong>Wind Diff Overlays:</strong> Bilinearly resamples GFS/ECMWF onto the Obs IDW lattice for <code>Obs−GFS</code>, <code>Obs−ECMWF</code>, and <code>EC−GFS</code> comparisons.</li>
        </ul>
        <h4>Custom Drawn Shape (e.g. Tornado Path)</h4>
        <ol>
          <li>Click <strong>Draw Shape</strong> in the toolbar and click 3 or more points on the map (or click <strong>Load GeoJSON</strong> to upload a polygon).</li>
          <li>The shape <strong>automatically closes</strong> once 3+ vertices are placed and immediately previews <strong>In-Shape TIV</strong> by client, latched to the top-of-page peril filter (<code>ALL</code> = max across perils).</li>
          <li>Optionally pick a <strong>Simulation Set Region-Peril</strong> from the live dropdown (populated from the platform&apos;s full simulation catalogue) and enter a Damage Ratio (%).</li>
          <li>Click <strong>Run Shape Through Book Structures →</strong> to push in-shape TIV deterministically through every programme&apos;s wired layers and <code>REGION_PERIL_FILTER</code> nodes.</li>
        </ol>
        <h4>Wildfire-Only Radius Clause (WF Radius)</h4>
        <p>
          Available whenever <strong>Wildfire (live)</strong> or the <code>WF</code> peril filter is active. Models reinsurance
          radius clauses (e.g. &ldquo;all fires burning within 150 miles of a chosen point&rdquo;):
        </p>
        <ol>
          <li>Click <strong>WF Radius</strong> and click any center point on the map. The geodesic circle renders immediately on the map.</li>
          <li>Pick a preset (<code>50 / 100 / 150 / 200 / 250 mi</code>) or enter a custom radius up to 1,000 miles.</li>
          <li>Review both <strong>Burning-Fire WF TIV</strong> (exposure inside active fire perimeters within the radius) and <strong>Total Circle WF TIV</strong> (all WF exposure inside the circle) aggregated by client.</li>
          <li>Click <strong>Push Radius Losses Through Structures →</strong> to run the aggregated losses deterministically through book layers.</li>
        </ol>
      </>
    ),
  },
  {
    id: 'burn',
    group: 'Underwriting',
    title: '5. Burn, Claims & Experience Rating',
    summary: 'Historical event trending, PCS matching, hours clause, and per-peril Pareto / GPD / Lognormal tail fitting.',
    keywords: 'burn claims pcs hours clause pareto gpd lognormal trending experience rating 100% basis',
    content: (
      <>
        <p>
          The <strong>Burn &amp; Claims</strong> workbench (<code>/burn</code>) compares historical loss experience
          side-by-side against cat-model EL on a like-for-like <strong>100% market basis</strong>, separated by peril.
        </p>
        <ul>
          <li><strong>Hours Clause Grouping:</strong> Combines multi-state impacts of the same catastrophe within the treaty hours window (matching by shared PCS ID first, or peril family when PCS IDs are absent).</li>
          <li><strong>Exposure &amp; Severity Trending:</strong> Compounds annual severity trend, exposure multipliers, LDFs, and on-level factors cleanly inside the selected burn window.</li>
          <li><strong>Historical Burn EL:</strong> Passes actual trended historical events chronologically through wired layers (respecting annual reinstatement caps when event years are provided) and averages over the selected year span.</li>
          <li><strong>By-Peril Curve Fitting:</strong> Supports <strong>Pareto (Type I MLE)</strong>, <strong>Generalized Pareto (GPD PWM)</strong>, and <strong>Left-Truncated Lognormal POT</strong>. Visualizes trended historical events against the fitted severity curve and layer attachments.</li>
          <li><strong>Recommended Technical ROL:</strong> Uses the exact same <code>compute_technical_pricing</code> formula as Structuring Studio, substituting only the credibility-blended EL.</li>
        </ul>
      </>
    ),
  },
  {
    id: 'structuring',
    group: 'Underwriting',
    title: '6. Structuring Studio (DAG, Blending & YELT Reshaping)',
    summary: 'Building reusable treaty graphs, separating layer geometry from Pricing Outputs, and reshaping deal curves.',
    keywords: 'structuring studio dag node occ_xl agg_xl cascading surplus ilw pricing output experience blend yelt reshape frequency severity',
    content: (
      <>
        <p>
          <strong>Structuring Studio</strong> (<code>/structuring</code>) is a directed acyclic graph (DAG) canvas. Use the
          fuzzy search bar to load any programme instantly.
        </p>
        <h4>Core Design Principle: Layers vs. Pricing Outputs</h4>
        <p>
          Financial layer nodes define <strong>treaty mechanics</strong> (attachment, limit, franchise, per-event cap,
          reinstatements). <strong>Pricing Output</strong> nodes bind a modelled layer to a specific contract/year&apos;s
          financial terms (deposit premium, brokerage, written/signed line, estimated signed line). This lets one clean
          structure serve multiple renewal years seamlessly.
        </p>
        <h4>Supported Node Types</h4>
        <table className="dense-table">
          <thead>
            <tr>
              <th>Node Type</th>
              <th>Key Mechanics</th>
            </tr>
          </thead>
          <tbody>
            <tr><td><code>LOSS_SOURCE</code> / <code>INDUSTRY_INDEX_SOURCE</code></td><td>Reads the programme YELT or industry-loss catalogue ($B)</td></tr>
            <tr><td><code>PORTFOLIO_ROLLUP</code></td><td>Aggregates an exact UNL portfolio snapshot for inwards/outwards retro evaluation</td></tr>
            <tr><td><code>REGION_PERIL_FILTER</code> / <code>EVENT_ORDER_FILTER</code></td><td>Restricts events by region-peril key or chronological event rank (e.g. 2nd-event covers)</td></tr>
            <tr><td><code>COMBINATION</code></td><td>Combines/nets streams (retains negative basis-risk offsets until downstream term nodes)</td></tr>
            <tr><td><code>OCC_XL</code></td><td>Occurrence XL with franchise, finite/unlimited reinstatements, and pro-rata RIP</td></tr>
            <tr><td><code>AGG_XL</code></td><td>Aggregate XL with per-event franchise, <strong>per-event cap</strong> (caps contribution to AAD/limit), and aggregate attachment/limit</td></tr>
            <tr><td><code>CASCADING_TOWER</code></td><td>Drop-down tower preserving retained corridors between non-contiguous layers and dropping only by eroded underlying limit</td></tr>
            <tr><td><code>QUOTA_SHARE</code> / <code>AGG_QUOTA_SHARE</code></td><td>Proportional cession with optional per-event and aggregate caps</td></tr>
            <tr><td><code>SURPLUS_SHARE</code></td><td>Proportional surplus cession from dollar zero: <code>min(L×R, θ×X)</code> where <code>θ = min(L/(L+1), max(0, (V−R)/V))</code></td></tr>
            <tr><td><code>ILW_OPTION</code></td><td>Binary, Pro-Rata (chronological limit erosion), Aggregate, or Second-Event industry-index payout</td></tr>
            <tr><td><code>PRICING_OUTPUT</code></td><td>Binds modelled layer to contract terms, computes EL, ELR, RIP, Brokerage, Technical ROL, and Rate Adequacy</td></tr>
          </tbody>
        </table>
        <h4>Experience Blending &amp; Non-Destructive YELT Reshaping</h4>
        <ul>
          <li><strong>Per-Peril Experience Blend:</strong> Blend Cat Model EL, Historical Burn EL, and Fitted Pareto EL on the Pricing Output node.</li>
          <li><strong>Deal-Level YELT Reshaper:</strong> Clone/thin real events by region-peril (frequency), scale severities, or target specific return-period OEP losses with full before/after EP graph preview. Saves as a <em>new</em> simulation set so vendor catalogues are never mutated.</li>
          <li><strong>Year-Block Resampling:</strong> Preserves whole-trial <code>event_id</code> co-monotonicity so reshaped deals roll up cleanly with the rest of the portfolio.</li>
        </ul>
      </>
    ),
  },
  {
    id: 'portfolio',
    group: 'Portfolio',
    title: '7. Portfolio Returns & Retro Allocation',
    summary: 'Side-by-side hedge accretion, Profit Build-Up, Co-TVaR, trapped collateral, and ILW profit mechanics.',
    keywords: 'portfolio returns ep curve oep aep tvar cotvar profit build up trapped collateral ilw hedge accretion',
    content: (
      <>
        <p>
          <strong>Portfolio Returns</strong> (<code>/portfolio</code>) aggregates all active bound layers across the
          entire 100,000-trial simulation catalogue using the Rust metrics engine.
        </p>
        <ul>
          <li><strong>Hedge Modes:</strong> Toggle <em>Side-by-Side</em>, <em>With Hedges</em>, or <em>Without Hedges</em> to inspect TVaR 250 savings, net hedge cost, cents per dollar of TVaR saved, and Mean ROC delta.</li>
          <li><strong>Profit Build-Up:</strong> Full waterfall below the KPI strip reconciling Net Premium, Brokerage, Expected RIP, Expected Loss, Net Yield, Management Fee, and Expected Profit.</li>
          <li><strong>Deployed Capital:</strong> Assumed layers post <code>max(0, limit − premium) × line</code>; outwards hedges post <code>premium × line</code>.</li>
          <li><strong>Exact Euler Co-TVaR:</strong> Uses Acerbi–Tasche tied-quantile conditional expectation so layer contributions sum exactly to Portfolio TVaR (verify via <em>Co-TVaR Sum Err</em>).</li>
          <li><strong>OEP Event Grouping:</strong> Sums losses sharing <code>(trial_id, event_id)</code> (including negative retro recoveries and reshaped YELTs) before taking per-trial occurrence max.</li>
          <li><strong>Gross-vs-Net Retro Allocation (<code>/retro</code>):</strong> Allocates retro premium via Tail Relief Co-TVaR, Expected Recovery, or Hybrid weighting. Standalone ILW basis-risk gains (<code>net_port &lt; 0</code>) contribute real positive cash profit while trapping <code>$0</code> collateral (never negative trapped collateral).</li>
        </ul>
      </>
    ),
  },
  {
    id: 'planning',
    group: 'Portfolio',
    title: '8. Business Planning & Live Drift',
    summary: 'Projecting a point-in-time book snapshot forward with cohort rules and tracking actual vs. plan variance.',
    keywords: 'business planning proforma cohort rate change line scaling variance bridge live drift',
    content: (
      <>
        <p>
          <strong>Business Planning</strong> (<code>/planning</code>) takes a snapshot of your book and projects it
          to a future target date (e.g. 1/1 or 7/1 renewal book).
        </p>
        <ul>
          <li><strong>Cohort Rules:</strong> Apply market rate changes, line scaling factors, renewals, and non-renewals across filtered cohorts of deals.</li>
          <li><strong>Hypothetical Deals &amp; Layer Edits:</strong> Model new target programmes on a clean 100% treaty basis (our share lives on <code>signed_line</code> / <code>placedShare</code>).</li>
          <li><strong>Live Drift Variance Bridge:</strong> Decomposes the exact gap between <em>Current Bound</em>, <em>Bound + Pipeline</em>, and <em>Planned Target</em> across five steps: Assumed Pipeline, Pipeline Outwards Hedges, Underwriting Drift on Bound Deals, Pipeline Gap, and Unwritten Plan Deals.</li>
        </ul>
      </>
    ),
  },
  {
    id: 'optimizer',
    group: 'Portfolio',
    title: '9. Portfolio Optimizer & Efficient Frontier',
    summary: 'Co-optimizing inwards lines and outwards retro towers using HiGHS LP/MILP/QP across all 100k trials.',
    keywords: 'optimizer efficient frontier sharpe qp min variance tvar retro tower contiguous collateral credit modal',
    content: (
      <>
        <p>
          The <strong>Optimizer</strong> (<code>/optimizer</code>) jointly optimizes assumed participation lines and
          outwards retro/ILW hedges directly on the full trial catalogue (offloaded to 8-CPU / 16 GB Modal workers when configured).
        </p>
        <ul>
          <li><strong>Objectives:</strong> Maximize Expected Profit, Return on Collateral, Return on 1-in-100 / 250 / 1000 TVaR, Minimize 1-in-250 TVaR, Minimize Variance, or Maximize Underwriting Sharpe Ratio (exact Charnes–Cooper convex QP using net-of-RIP trial P&amp;L covariance).</li>
          <li><strong>Joint Outwards Co-Optimization:</strong> Evaluates Aggregate XL, Occurrence Cat XL (priced off active-book perils, not unfiltered global catalog events), Whole-Account Quota Share / Sidecars (releasing proportional trust collateral), and Multi-Peril Industry ILWs.</li>
          <li><strong>Contiguous Retro Towers:</strong> Binary linking enforces clean contiguous tower stacking with zero overlaps, zero gaps, and no zero-weight ghost bridge layers.</li>
          <li><strong>Collateral Credit:</strong> When <code>retroCollateralCreditPct &gt; 0</code>, rated/collateralized UNL retro reduces net capital consistently in the solver matrix, snapshots, and post-solve feasibility guards.</li>
          <li><strong>Detailed Math:</strong> See <code>/optimizer/method</code> for full equations, Kelley cutting-plane convergence, and resampling explanations.</li>
        </ul>
      </>
    ),
  },
  {
    id: 'models-audit-settings',
    group: 'Data, Governance & Platform',
    title: '10. Models, Audit Trail & Settings',
    summary: 'Cat model recipes, immutable lineage breadcrumbs, centralized fund assumptions, and security defaults.',
    keywords: 'models operations edm cede recipe lineage audit trail actor name settings fund assumptions technical pricing ai llm secret redaction',
    content: (
      <>
        <h4>Cat Models &amp; Operations (<code>/models</code>)</h4>
        <p>
          Stores repeatable <strong>EDM / CEDE model recipes</strong> per programme (database name, portfolio IDs,
          perils, and settings) so future vendor model updates can re-run the entire book with full repeatability.
        </p>
        <h4>Audit Trail &amp; Lineage (<code>/audit</code>)</h4>
        <p>
          Records SHA-256 content-hashed run manifests, business events (binds, setting changes, saves), caller address,
          and optional sidebar actor name (<code>X-Kraken-Actor-Name</code>).
        </p>
        <h4>Settings (<code>/settings</code>)</h4>
        <ul>
          <li><strong>Directory:</strong> Manage underwriters, assistants, pricing analysts, and brokers.</li>
          <li><strong>AI / LLM Provider:</strong> LLM-agnostic configuration (Gemini, OpenAI, Anthropic, xAI) with automatic server-side secret redaction—stored API keys are never returned in plaintext by the API.</li>
          <li><strong>Fund &amp; Technical Pricing Assumptions:</strong> One centralized database record for Collateral Yield, Management Fee, Performance Fee, Hurdle, Target RoC, Default Brokerage, Fronting &amp; Tax, Operating Expense, and Margin. All default to <strong>0%</strong> until explicitly saved, and technical prices display an amber incomplete notice when unset.</li>
        </ul>
        <p><em>Technical Pricing Formula (non-circular, works even when unquoted):</em></p>
        <p><code>P_tech = (EL + CapitalCharge) / ((1 − e) + r)</code>, where <code>e</code> is the expense + margin load and <code>r</code> is expected reinstatement premium per dollar of deposit premium.</p>
      </>
    ),
  },
  {
    id: 'faq',
    group: 'Reference',
    title: '11. Glossary & Troubleshooting',
    summary: 'Common terms, warning messages, and quick answers.',
    keywords: 'glossary faq troubleshooting stale save missing loss data assumptions unset rol lol elr tvar aep oep rip',
    content: (
      <>
        <table className="dense-table">
          <thead>
            <tr>
              <th>Term / Warning</th>
              <th>Meaning</th>
            </tr>
          </thead>
          <tbody>
            <tr><td><strong>AEP / OEP</strong></td><td>Aggregate / Occurrence Exceedance Probability — annual sum vs. single largest event (grouped by <code>event_id</code>) in each trial.</td></tr>
            <tr><td><strong>TVaR / Co-TVaR</strong></td><td>Tail Value at Risk (average loss in the worst <code>1/RP</code> trials) and each layer&apos;s exact additive Euler share of that tail.</td></tr>
            <tr><td><strong>ROL / LOL / ELR</strong></td><td>Rate on Line (Premium / Limit), Loss on Line (EL / Limit), Expected Loss Ratio (EL / [Premium + Expected RIP]).</td></tr>
            <tr><td><strong>&ldquo;No loss data&rdquo;</strong></td><td>The layer&apos;s upstream source has no stored simulation catalogue; EL is unknown rather than modelled <code>$0</code>.</td></tr>
            <tr><td><strong>&ldquo;Outdated version&rdquo; save error</strong></td><td>Another user saved the programme after you loaded it. Reload the latest version before saving again.</td></tr>
            <tr><td><strong>&ldquo;Not a full technical price&rdquo;</strong></td><td>Target RoC, fronting/tax, opex, and margin have not been saved in Settings → Fund yet.</td></tr>
          </tbody>
        </table>
      </>
    ),
  },
];

export function UserManual() {
  const [query, setQuery] = useState('');
  const [activeId, setActiveId] = useState<string>(MANUAL_SECTIONS[0].id);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return MANUAL_SECTIONS;
    return MANUAL_SECTIONS.filter(
      (s) =>
        s.title.toLowerCase().includes(q) ||
        s.summary.toLowerCase().includes(q) ||
        s.keywords.toLowerCase().includes(q) ||
        s.group.toLowerCase().includes(q),
    );
  }, [query]);

  const jumpTo = (id: string) => {
    setActiveId(id);
    const el = document.getElementById(`manual-sec-${id}`);
    el?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  return (
    <div data-testid="user-manual-page" style={{ display: 'grid', gridTemplateColumns: 'minmax(220px, 260px) minmax(0, 1fr)', gap: 18, alignItems: 'start' }}>
      <aside
        className="card"
        style={{ position: 'sticky', top: 12, padding: '14px 12px', display: 'flex', flexDirection: 'column', gap: 10 }}
      >
        <div style={{ fontWeight: 700, fontSize: 13, color: 'var(--text-strong)' }}>Contents</div>
        <input
          type="search"
          placeholder="Search manual…"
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
              No matching sections.
            </div>
          )}
        </nav>
      </aside>

      <main style={{ display: 'flex', flexDirection: 'column', gap: 14, minWidth: 0 }}>
        {filtered.map((s) => (
          <section
            key={s.id}
            id={`manual-sec-${s.id}`}
            className="card"
            style={{ scrollMarginTop: 16 }}
            onMouseEnter={() => setActiveId(s.id)}
          >
            <div style={{ fontSize: 11, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--text-muted)', marginBottom: 4 }}>
              {s.group}
            </div>
            <h2 style={{ margin: '0 0 6px', fontSize: 19, color: 'var(--text-strong)' }}>{s.title}</h2>
            <p style={{ margin: '0 0 12px', fontSize: 13, color: 'var(--text-muted)' }}>{s.summary}</p>
            <div style={{ fontSize: 13.5, lineHeight: 1.6, color: 'var(--text-strong)' }}>{s.content}</div>
          </section>
        ))}
      </main>
    </div>
  );
}
