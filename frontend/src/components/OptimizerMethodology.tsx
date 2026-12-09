import { useState } from 'react';
import { SortableTh } from './SortableTh';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';

/**
 * Sign-off note for the Frontier Explorer. The text describes the solver,
 * the sweep, and the retro pricing that already run. It does not compute
 * a price, a line, or a metric, and it does not store anything.
 */

const OBJECTIVE_ROWS = [
  {
    dropdown: 'Max expected return',
    maximized: 'Expected underwriting profit, in $m.',
    divided: 'Nothing. It is not divided by trust collateral or by a tail.',
  },
  {
    dropdown: 'Best return per unit of tail',
    maximized: 'The same expected underwriting profit.',
    divided:
      'Full-catalogue TVaR at the tail return period next to the menu: 1-in-100 (the worst 1% of years), 1-in-250 (the worst 0.4%, and the period the screen opens on), or 1-in-1000 (the worst 0.1%).',
  },
  {
    dropdown: 'Sharpe ratio',
    maximized: 'The same expected underwriting profit.',
    divided:
      'The standard deviation of annual profit (√(wᵀΣw)), computed from the exact 100,000-trial loss covariance matrix Σ. For continuous books HiGHS solves this directly as an exact Charnes–Cooper convex quadratic programme (HiGHS QP) and places that true global maximum-Sharpe portfolio on the frontier. For MILP books it picks the highest legal Ret/Std Dev point on the curve.',
  },
  {
    dropdown: 'Return on trust collateral',
    maximized: 'The same expected underwriting profit.',
    divided:
      'Trust collateral. For an assumed deal that is max(0, limit − premium) × line. For a hedge it is premium × line. On a market Cat XL the collateral is the original deposit. The expected reinstatement premium is a cost in the profit, and it is not added to the collateral.',
  },
];

export function OptimizerMethodology() {
  const [objectiveSort, setObjectiveSort] = useState<TableSort | null>(null);
  const onObjectiveSort = (column: string) => setObjectiveSort((current) => toggleSort(current, column));
  const objectiveRows = sortBy(OBJECTIVE_ROWS, objectiveSort, (row, column) => {
    switch (column) {
      case 'dropdown':
        return row.dropdown;
      case 'maximized':
        return row.maximized;
      case 'divided':
        return row.divided;
      default:
        return null;
    }
  });
  return (
    <div className="method-note" data-testid="optimizer-methodology">
      <section className="panel">
        <h2>What this note is</h2>
        <p>
          This is the method the Frontier Explorer runs, written so it can be read and signed off.
          Opening this tab does not change a price, a line, a constraint, or a metric. Inwards
          premium, expected reinstatement premium, and expected loss stay the 1× figures the pricing
          rollup already produced. The solver only chooses a line on each layer and multiplies those
          figures by that line.
        </p>
        <p>
          Market retro is priced by the retro routine already in the optimizer: the saved
          rate-on-line curve, occurrence recovery for Cat XL, and annual recovery for Agg XL. This
          note does not add a charge, a reinstatement, or a curve. Where a figure on the results
          is only a display of a metric the point already has, the last section says so.
        </p>
      </section>

      <section className="panel">
        <h2>The linear programme</h2>
        <p>
          HiGHS is the linear and mixed-integer solver (the highspy build). It does not price a
          layer and it does not run a catastrophe model. The pricing rollup has already turned the
          book’s YELT into one annual loss per trial for each layer. HiGHS only chooses the line
          on each of those stored vectors.
        </p>
        <h3>The YELT and expected loss</h3>
        <p>
          A YELT is a year-event loss table: one loss for each event in each trial. A row carries
          the trial, the event, the day of the year, the region-peril, and the loss. Trials are
          the simulation years, numbered 1 to N. A trial with no events is a year of zero loss.
          The book is priced on the seeded catalogue of 100,000 trials. Every formula below uses
          the trial count of the YELT it is given, and on this book that count is 100,000. An
          uploaded event-loss table is simulated into a YELT before it is priced. This solve does
          not run that simulation again.
        </p>
        <p>
          The layer terms are applied to the events once. Inside a trial the events are taken in
          catalogue order, and the recoveries are summed to one annual amount. Expected loss at a
          100% line is the mean of those annual amounts. The zero years stay in the mean:
        </p>
        <p>
          EL = (1 / N) × Σ<sub>t = 1…N</sub> L<sub>t</sub>, with N = 100,000 on this book.
        </p>
        <p>
          For an assumed layer, L<sub>t</sub> is the year’s loss. For a hedge, L<sub>t</sub> is the
          year’s recovery. The matrix stores a hedge recovery with a minus sign, so the portfolio
          loss in a trial is the net loss.
        </p>
        <h3>1-in-N loss and TVaR</h3>
        <p>
          Sort the N annual portfolio losses from the heaviest year to the lightest,
          L<sub>(1)</sub> ≥ L<sub>(2)</sub> ≥ … ≥ L<sub>(N)</sub>. The tail count is
        </p>
        <p>k = max(1, min(N, round(N / return period))).</p>
        <p>
          The 1-in-N loss is the order statistic L<sub>(k)</sub>, the k-th heaviest year. TVaR is
          the tail average of those k years, not a fitted curve and not an interpolated quantile:
        </p>
        <p>TVaR = (1 / k) × Σ<sub>j = 1…k</sub> L<sub>(j)</sub>.</p>
        <p>
          On the book’s 100,000 trials, round(100,000 / 100) = 1,000 and round(100,000 / 250) =
          400. The 1-in-100 loss is the 1,000th heaviest year, and the 1-in-100 TVaR is the mean
          of those 1,000 years. The 1-in-250 loss is the 400th heaviest year, and the 1-in-250
          TVaR is the mean of those 400 years. The same count gives the 1-in-1000 figure as the
          mean of the 100 heaviest years. This is the statistic printed on the point.
        </p>
        <p>
          The linear programme does not pass HiGHS that sorted list. It writes the tail cap in
          Rockafellar–Uryasev form on a reduced year set, and the TVaR on the point is then
          recomputed with the order statistic above on all 100,000 years.
        </p>
        <h3>Decision variables</h3>
        <p>
          There is one variable for each inwards line and one variable for each retro line. The
          variable is the line w, a share of the 100% loss, premium, and limit already stored on
          that vector. The line sits between a lower bound and an upper bound, and both bounds sit
          inside 0 to 1. A locked hedge has the two bounds equal to the line already held. A retro
          cover’s attachment and its limit are not variables. They are fixed when the cover is
          priced, and the line only scales that priced cover.
        </p>
        <p>
          The portfolio loss in trial t is L<sub>t</sub>(w) = Σ<sub>i</sub> w<sub>i</sub> X<sub>i,t</sub>.
          X<sub>i,t</sub> is the stored annual amount at a 100% line: positive for an assumed
          layer, negative for a hedge recovery.
        </p>
        <h3>The four objectives</h3>
        <p>
          Expected underwriting profit at a 100% line is fixed before the solve. On an assumed
          layer it is premium plus expected reinstatement premium, minus expected loss. On a hedge
          it is expected recovery minus the premium, including reinstatement premium where that
          hedge has one. Portfolio profit multiplies each of those figures by its line:
        </p>
        <p>π(w) = Σ<sub>i</sub> w<sub>i</sub> π<sub>i</sub>.</p>
        <p>
          Max expected profit maximizes π(w). HiGHS minimizes, so the column cost on each line is
          −π<sub>i</sub>. This objective is not divided by collateral or by a tail.
        </p>
        <p>
          Return per unit of tail maximizes π(w) / TVaR<sub>r</sub>(w). The return period r is the
          one next to the menu: 100, 250, or 1,000. TVaR<sub>r</sub> is the full-catalogue tail
          average above. Each pass of the Dinkelbach fractional solve maximizes π(w) − λ × (that
          tail), and λ is the ratio from the pass before, converging superlinearly in 3–5 warm-started
          LP solves.
        </p>
        <p>
          Sharpe ratio maximizes π(w) / √(w<sup>T</sup>Σw), where Σ is the exact (M × M) sample
          covariance matrix of annual layer losses across all 100,000 trials (computed in parallel
          by the Rust Rayon kernel <code>loss_covariance_f32</code>). Using the Charnes–Cooper
          transformation y = κw (κ &gt; 0, π<sup>T</sup>y = 1), this non-linear ratio becomes an
          exact convex quadratic programme: minimize ½ y<sup>T</sup>Σy subject to the homogenized
          linear constraints (capital, cedent, region-peril, retro, and TVaR epigraphs), then
          recover w<sup>*</sup> = y<sup>*</sup> / κ<sup>*</sup>. HiGHS solves this natively via its
          convex QP Hessian engine (<code>HiGHS QP</code>).
        </p>
        <p>
          Return on trust collateral maximizes π(w) / C(w). Trust collateral is linear in the line,
          C(w) = Σ<sub>i</sub> w<sub>i</sub> c<sub>i</sub>. For an assumed deal the 100% collateral
          is max(0, limit − premium), so the cash posted is max(0, limit − premium) × line. For a
          hedge, c<sub>i</sub> = max(0, premium) and the collateral is premium × line (optionally
          offset by Retro Collateral Credit % for rated/collateralized UNL retro). On a market Cat
          XL the premium in that formula is the original deposit. Expected reinstatement premium
          reduces the profit and is not added to the collateral. Fund RoC adds the configurable
          Collateral Yield % (default 3%) on fund capital.
        </p>
        <h3>The constraints</h3>
        <p>
          Line bounds. Every inwards line and every retro line satisfies lower bound ≤ w ≤ upper
          bound, with both bounds between 0 and 1.
        </p>
        <p>
          Tail caps. For a tail probability p the cap HiGHS enforces on the reduced year set is
        </p>
        <p>
          α + (1 / (p × N)) × Σ<sub>s</sub> z<sub>s</sub> ≤ budget, with z<sub>s</sub> ≥ L<sub>s</sub>(w) − α
          and z<sub>s</sub> ≥ 0.
        </p>
        <p>
          On this book N is 100,000. p is 0.01 for the 1-in-100 cap and 0.004 for the 1-in-250
          cap, so those weights are 1 / 1,000 and 1 / 400. A year left out of the reduced set adds
          nothing to the sum. The TVaR printed on the point is still the mean of the k heaviest
          years of all N.
        </p>
        <p>
          Reinstatement cap. This is applied when the annual vector is built, and HiGHS then scales
          that already-capped vector by the line. On an occurrence cover, an event below the
          franchise pays nothing. Otherwise the event pays at most the occurrence limit above its
          attachment, and the events of the trial are applied in catalogue order. When a
          reinstatement count is set, the year stops once payments reach (1 + reinstatement count)
          × the occurrence limit. One reinstatement means the year can pay the occurrence limit
          twice. Zero means one occurrence limit for the year. If an inwards occurrence layer has
          no reinstatement count, the kernel applies no annual cap. Market Cat XL always has a
          count: an omitted count is one reinstatement, so the cap is twice the occurrence limit.
          Aggregate XL does not use this cap. Its limit applies to the year’s sum.
        </p>
        <h3>What HiGHS does with that programme</h3>
        <p>
          While every decision is a line between two bounds, the programme is linear. HiGHS solves
          it by dual simplex. With one core, which is the case when no core count is reserved, that
          is serial dual simplex, the one-thread solve HiGHS keeps by default. When two or more
          cores are reserved, at least two of them are available to the process, and the model is
          still linear, the same dual simplex runs in parallel. The parallel method is dual SIP.
          Each pivot is shared across those cores, the pivot sequence stays the one-thread
          sequence, and the lines do not change. The thread count is the reserved cores, capped by
          the CPUs the process can use.
        </p>
        <p>
          The programme becomes a mixed-integer linear programme, and the point is named HiGHS
          MILP, when a decision has to be on or off. A minimum line above zero adds a 0/1 variable
          on each eligible inwards layer. A minimum or a maximum number of retro layers adds a 0/1
          variable on each market cover. So does a bought retro cover: it is off, or at least the
          minimum line on a bought cover, which opens at 50%. So does Stack retro in a
          non-overlapping tower: two market covers of the same structure whose bands overlap cannot
          both be bought. Inwards lines and those retro covers are one programme. Each node of an
          integer model is serial dual simplex. When cores are reserved, the search across those
          nodes uses that many threads. The parallel simplex option stays off, so the pivot rule
          does not change.
        </p>
        <p>
          This optimizes the existing YELT vectors. It does not rerun a catastrophe model, and it
          does not draw a new set of trials.
        </p>
      </section>

      <section className="panel">
        <h2>What a frontier point is</h2>
        <p>
          A frontier point is one portfolio. It is a line, as a share of 100%, on every layer in the
          book, together with any market retro covers bought on that point. The book is the layers
          in the deal statuses selected on the config tab. The view of risk, adjusted or unadjusted,
          is the loss view the pricing rollup already used for those layers.
        </p>
        <p>
          The point is the portfolio that maximizes expected underwriting profit at one tail budget.
          The budget is a cap on 1-in-250 TVaR for that point. A 1-in-100 row the user set stays at
          that row’s own max. Every other set row stays as written. The point keeps the budget, the
          HiGHS status, the solver name, the portfolio metrics, the layer lines, the constraint
          diagnostics, and, when joint retro is on, the retro stack.
        </p>
        <p>
          Expected underwriting profit on an assumed layer is premium plus expected reinstatement
          premium, minus expected loss, at a 100% line, times the chosen line. On a hedge it is
          expected recovery minus the premium, including reinstatement premium where that hedge has
          one. Assumed losses enter the trial matrix as positive. Hedge recoveries enter as negative,
          so the portfolio loss for a year is the net loss.
        </p>
      </section>

      <section className="panel">
        <h2>How the sweep works</h2>
        <p>
          Every budget on the curve is solved by maximizing expected underwriting profit. The
          dropdown chooses which point is recommended. For the two ratio objectives it also replaces
          one budget with the exact ratio portfolio. For max expected return it can move one other
          budget onto the tail of a 1-in-250 ratio solve, and that budget is then solved for profit
          again. The lines from that ratio solve are not copied onto the curve.
        </p>
        <ol>
          <li>
            The layer economics and the trial-loss matrix are built once, from the pricing rollup.
            Market retro covers, if requested, are added to that same matrix.
          </li>
          <li>
            A probe maximizes profit under the rows that are set. It does not raise a cap. When a
            1-in-250 row is set and that portfolio’s 1-in-250 TVaR is above $5m, the top of the
            curve is the lower of that TVaR and the row. Otherwise the row itself is the top. When
            the 1-in-250 row is empty, the probe is unbounded on that tail, and the top is the
            probed TVaR when it is above $5m, or 1.45 times the current book’s 1-in-250 TVaR
            otherwise. An empty row is not a cap, and the old 1,000,000 figure is not sent.
          </li>
          <li>
            The slider sets how many budgets are placed, from 6 to 18. The screen opens at 12. They
            are spaced evenly from a low budget up to that top. The low budget is 35% of the smaller
            of the anchor, the current book’s 1-in-250 TVaR, and the probed top, and it is not set
            below $15m. The anchor is the 1-in-250 row when that row is set, and the probed top when
            it is not. If that low budget is within $1m of the top, it is reset to 35% of the top
            and not below $5m, and the top is kept at least $5m above it. A set 1-in-250 row is
            pinned onto the nearest budget, and no budget is placed above it.
          </li>
          <li>
            One further solve follows the dropdown. For max expected return, the engine also solves
            profit divided by 1-in-250 TVaR under the same rows. If that portfolio’s 1-in-250 TVaR
            is at or below the top of the curve, and at or below a set 1-in-250 row, the nearest
            budget other than the pinned cap is moved onto that TVaR, and the curve is solved again
            there. The exact lines from that ratio solve are not copied onto the curve. For best
            return per unit of tail, and for return on trust collateral, the fractional programme
            is solved under the same rows, including a layer-count cap if one is set. That exact
            portfolio replaces the nearest budget other than the pinned cap only when the book meets
            every set row.
          </li>
          <li>
            Every other budget is a fresh maximization of expected underwriting profit. The 1-in-250
            cap for that solve is the budget, and it is never looser than a set 1-in-250 row. A set
            1-in-100 row stays at that row’s max. A tail cap the user added for a region, or for
            another return period, stays as written. So do fund capital, EL/capital, return on
            capital, region-peril, single cedent, single deal, mix, and the other rows in Dynamic
            Portfolio Constraints. A removed or empty row adds nothing.
          </li>
          <li>
            The TVaR printed on the point is the full-catalogue TVaR, not the reduced tail the
            solver used internally. It is the mean of the heaviest years, taking round(N ÷ return
            period) of them and at least one. If a profit-sweep point’s full-catalogue tail is over
            its budget or over a set tail row, the missing heavy years are added and those points
            are solved again, up to two further rounds. A book that still breaks any set row is
            marked infeasible. It is not optimal.
          </li>
        </ol>
        <p>
          The recommended point is a point whose status is optimal or feasible, so it met every set
          row. If none did, the run is infeasible and the index is 0. Max expected return uses the
          point on the pinned 1-in-250 budget when that solve is legal. Otherwise it uses the legal
          point with the highest expected profit. Best return per unit of tail uses the legal point
          with the highest profit per unit of the tail the menu has selected, 1-in-100, 1-in-250, or
          1-in-1000. A tie within 0.001 keeps the larger profit. Return on trust collateral uses the
          exact slot from step 4 when that slot is legal. Joint retro can reprice that slot and
          solve it again as a profit maximization at the same budget, still under the set rows. The
          recommendation stays on that slot when the re-solved book is legal. If the slot was not
          placed, or the book breaks a set row, the recommendation is the highest legal collateral
          return, with the same tie rule. Sharpe uses the legal point with the highest Ret/Std Dev
          already computed on that curve. It does not add a fractional solve, a risk-free rate, or
          a new loss model.
        </p>
        <p>
          If a hard conflict makes the model infeasible before any solve, every point is marked
          infeasible and shows the current book. No frontier is invented in its place.
        </p>
      </section>

      <section className="panel">
        <h2>HiGHS, and when the model becomes a MILP</h2>
        <p>
          Each solve is a HiGHS programme. The decision on a layer is its line. A line sits between
          a lower and an upper bound, and those bounds sit inside 0 to 1. The profit objective
          enters HiGHS with the sign flipped, because HiGHS minimizes: maximizing profit is
          minimizing minus profit.
        </p>
        <p>
          The tail caps inside the programme are Rockafellar–Uryasev CVaR on an exact active-set
          year pool that auto-scales to 12,000 years on 8-CPU Modal workers (3,600 on 2 GB hosts),
          or every positive-loss year when “Solve on all positive-loss scenarios” is ticked. Because
          at most 1,000 of 100,000 years exceed the 1-in-100 VaR and at most 400 exceed the 1-in-250
          VaR, the other ~95,000+ years have zero tail slack (z<sub>s</sub> = 0). The active set
          keeps each layer’s own heavy years, the heaviest years of the sum of positive losses, and
          the heaviest years after each layer is scaled by its own maximum, so a small peril is not
          dropped just because the gross sum is dominated by a large one. When no 1-in-100 cap is
          set, the z<sub>100</sub> variables and epigraph rows are omitted entirely, cutting LP size
          nearly in half. For a tail probability p the cap is written
        </p>
        <p>
          α + (1 ÷ (p × N)) × Σ z<sub>s</sub> ≤ budget, with z<sub>s</sub> ≥ loss of year s − α and
          z<sub>s</sub> ≥ 0.
        </p>
        <p>
          N is the full catalogue length. A year left out of the reduced set contributes nothing to
          that sum. p is 0.01 for 1-in-100, 0.004 for 1-in-250, and 0.001 for 1-in-1000. The
          1-in-1000 variables are built when the dropdown is best return per unit of the 1-in-1000
          tail. After the solve, the TVaR on the point is recomputed on every year via the parallel
          Rust kernel (<code>portfolio_tvar_weighted_f32</code>). If any full-catalogue tail exceeds
          its budget or a set Tail VaR row, the missing heavy years are added and those points are
          re-solved for up to 4 active-set enrichment passes, guaranteeing mathematically identical
          100k global optimality. A book that still breaks a set row is marked infeasible.
        </p>
        <h3>Joint inwards + outwards convergence, multi-instrument retro &amp; LP dual hurdle rates</h3>
        <p>
          When market retro is enabled, inwards lines (w<sub>in</sub>) and outwards retro lines
          (w<sub>retro</sub>) are solved simultaneously in the same HiGHS model. Because UNL Cat XL
          and Agg XL recoveries depend on the optimized inwards book, each frontier point runs a
          damped fixed-point convergence loop (up to 5 passes, with 0.7 / 0.3 weight damping from
          pass 2 onward to prevent vertex oscillation, stopping when max |Δw| &lt; 0.5% or retro
          prices stabilize). On the first pass, if the optimized book’s 1-in-10 tail shifted by more
          than 15% from the initial book, UNL attachments are dynamically re-centered onto the
          optimized book’s $5m market grid.
        </p>
        <p>
          Alongside whole-account UNL Cat XL (priced in parallel via the Rust Rayon kernel
          <code>eval_retro_cat_xl_batch</code>) and inuring Agg XL, the outwards menu optionally
          co-optimizes Whole-Account Quota Share / Sidecar cessions, 5 peril-specific industry-index
          binary ILWs (FL WS, TX WS, CA EQ, EU WS, JP EQ — exact linear variables on the 100k YELT),
          and Peril-Carved UNL Retro (US Wind, US Quake, EU Wind, Japan Cat).
        </p>
        <p>
          For every LP frontier point, HiGHS also returns exact dual shadow prices (<code>row_dual</code>)
          on the 1-in-250 TVaR, 1-in-100 TVaR, and Fund Capital constraints. These are displayed as
          <strong>Marginal Hurdle Rates</strong>: e.g., a 1-in-250 TVaR hurdle of 18% means an extra
          $1m of 1-in-250 tail capacity is worth $0.18m of expected profit, so any new inwards layer
          must earn above 18% on its marginal tail footprint—and any outwards retro hedge costing
          less than 18% net per $1m of 1-in-250 relief improves the frontier. On multi-core hosts
          (such as 8-CPU Modal workers), independent frontier segments and per-point retro
          convergence loops run in parallel across CPU cores via <code>ThreadPoolExecutor</code>
          (HiGHS C++ releases the Python GIL during solves).
        </p>
        <p>
          The programme stays linear while every decision is a line between two bounds. A bought
          retro cover is off or at least a minimum line, and the other integer paths below do the
          same. The solver name on the point then says HiGHS MILP. Inwards lines and retro covers
          are decided together.
        </p>
        <ul>
          <li>
            <strong>Bought retro cover.</strong> Min line on a bought cover opens at 50%. Each
            market cover gets a 0/1 variable. Its line is 0, or at least that share and at most
            100%. The profit sweep keeps this floor, so every frontier point uses it. Set the field
            to 0 and the line may be any share. If a minimum number of layers is also set and this
            field is 0, a cover that is counted is still at least a 5% line.
          </li>
          <li>
            <strong>Minimum line.</strong> The field Min Line Share % (MILP &gt; 0) does this when
            it is above zero. Each inwards layer that is not locked, is allowed to be zero, and
            whose upper bound is at least that minimum gets a 0/1 variable. Its line is then either
            0 or at least the minimum, and still at most its upper bound. A hedge does not get this
            variable. A layer that already has a positive lower bound does not get one either: it
            cannot be switched off.
          </li>
          <li>
            <strong>Layer-count cap.</strong> If joint retro is on and a minimum or a maximum number
            of retro layers is filled in, each market cover gets a 0/1 variable. The line cannot
            exceed that variable. When the minimum is at least one, a cover that is counted must
            also take at least the bought-cover minimum, or 5% when that minimum is 0. The sum of
            the variables has to lie between the minimum and the maximum. The profit sweep leaves
            these layer-count integers off. The bought-cover minimum stays on, so the sweep is an
            integer programme while that minimum is above zero. The exact ratio or collateral
            portfolio is solved with the integers on. After a point is repriced, the caps are put
            back and the point is solved again, still maximizing expected underwriting profit at
            that point’s budget, including the slot that held the exact ratio or collateral
            portfolio. The collateral recommendation stays on that slot when the re-solved book
            meets every set row. A re-solved point is named HiGHS MILP. If that second solve is not
            optimal or feasible, the point keeps the lines from the sweep.
          </li>
          <li>
            <strong>Non-overlapping tower.</strong> Stack retro in a non-overlapping tower is off
            until it is ticked. When it is on, each market cover gets a 0/1 variable, and at most
            one of those variables can be on inside any band that two covers of the same structure
            share. A cover that is on takes at least the bought-cover minimum above. These integers stay on for the
            profit sweep, because that is what keeps two covers off the same band.
          </li>
        </ul>
        <p>
          An integer model solves each node by serial dual simplex. When cores are reserved, the
          search across those nodes uses that many threads. A linear model may use more than one
          core, but only in a mode that keeps the same pivot sequence as the one-thread solve, so
          the extra cores do not change the portfolio. A linear solve reports a shadow price on each
          linear row. A return-period minimum-return row has no shadow price on any solve. A
          mixed-integer solve reports none. A linear solve stops at 15 seconds. An integer solve
          stops once the profit still available is within 0.5% of the best portfolio found, or at
          120 seconds. A solve that stops feasible, short of
          proven optimal, is still kept, and the point says Feasible. When the Modal tokens are
          set, the solve, the frontier, and this explore run on a worker with 8 cores and 16 GB.
          That job is allowed two hours. The integer search uses those cores. Without the tokens,
          the same programme runs in this process on one core.
        </p>
        <p>
          A ratio solve is named HiGHS LP (Fractional) or HiGHS MILP (Fractional). A collateral
          solve is named HiGHS LP (Collateral) or HiGHS MILP (Collateral). A sweep point, and a
          point re-solved after repricing, is named HiGHS LP or HiGHS MILP, because that solve
          maximizes profit.
        </p>
      </section>

      <section className="panel">
        <h2>Why the solve takes seconds or minutes</h2>
        <p>
          With the minimum line at 0 and Stack retro in a non-overlapping tower off, and with no
          other on/off decision in the programme, every share is a continuous dial from 0 to 100%.
          HiGHS solves one linear programme, by dual simplex. That finishes in seconds.
        </p>
        <p>
          A minimum line, or a non-overlapping tower, makes it a mixed-integer linear programme.
          HiGHS branch-and-bound tries combinations, and each node is another linear programme. On
          these books that search sits near one core and can take minutes. Extra CPU cores and a
          GPU do not remove that search.
        </p>
        <p>
          Three layers, with every share continuous, are one pass. The solver sets the shares in
          that pass, for example 40%, 30%, and 30%. The same three layers with a 50% minimum are
          different. Each layer is out, or it is at least half, so the solver walks the eight
          combinations from out/out/out through in/in/in. Each combination is its own linear
          solve, and a layer that is in is still a share from that 50% up to 100%. With dozens of
          layers the combinations explode. The solver prunes, and it still walks them one node at
          a time.
        </p>
      </section>

      <section className="panel">
        <h2>The objectives in the dropdown</h2>
        <p>
          The primary objective menu has three choices. Nothing else is offered there. Tail size is
          not one of them.
        </p>
        <div className="table-wrap">
          <table className="method-table">
            <thead>
              <tr>
                <SortableTh column="dropdown" sort={objectiveSort} onSort={onObjectiveSort}>Dropdown</SortableTh>
                <SortableTh column="maximized" sort={objectiveSort} onSort={onObjectiveSort}>What is maximized</SortableTh>
                <SortableTh column="divided" sort={objectiveSort} onSort={onObjectiveSort}>What it is divided by</SortableTh>
              </tr>
            </thead>
            <tbody>
              {objectiveRows.map((row) => (
                <tr key={row.dropdown}>
                  <td>{row.dropdown}</td>
                  <td>{row.maximized}</td>
                  <td>{row.divided}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p>
          The two ratios are fractional programmes, solved by Dinkelbach’s method. The first solve
          maximizes profit. For return on trust collateral, λ is expected underwriting profit
          divided by trust collateral, and every later λ uses that same collateral. For best return
          per unit of tail, the first λ is expected underwriting profit divided by the
          full-catalogue TVaR, and every later λ is expected underwriting profit divided by the
          reduced-set CVaR. Each later solve maximizes profit minus λ times that denominator, which
          is still a linear programme, or the same mixed-integer programme if a minimum line or a
          layer count is on. This repeats up to eight times. One polish solve then maximizes profit
          while holding the ratio at the best ratio found, so a ridge of equal ratios is reported at
          the largest profit rather than at a shrunk portfolio. For the tail ratio, that floor is the
          lower of the latest reduced-set λ and the best full-catalogue ratio. The polished portfolio
          is kept only when its full-catalogue ratio is still at least as good.
        </p>
        <p>
          Return on fund, shown beside trust collateral as a percent, is a different ratio. It is
          (expected underwriting profit + 3% of fund capital) ÷ fund capital. The 3% is not added
          to the profit the dropdown maximizes. The ratios drawn on the results chart, including
          profit divided by 1-in-500 TVaR and profit divided by standard deviation, are the same
          kind of display: the point’s profit divided by a tail statistic the point already has.
          Choosing max expected return does not optimize them. 1-in-500 and standard deviation are
          not in the dropdown.
        </p>
      </section>

      <section className="panel">
        <h2>Tail limits are constraints</h2>
        <p>
          The 1-in-100 and 1-in-250 rows under Dynamic Portfolio Constraints are upper bounds. The
          screen opens with them at $95m and $115m. The run uses whatever is in the rows. They
          limit the tail. They are not the objective, and the dropdown cannot be switched to
          “minimize the tail”.
        </p>
        <p>
          A portfolio-wide 1-in-100 row is the 1-in-100 cap, and a portfolio-wide 1-in-250 row is
          the 1-in-250 cap. If a period has several portfolio-wide rows, the tightest is sent. A row
          with a region, or a row at a return period other than 100 or 250, is an extra cap and is
          not replaced when the sweep moves the two portfolio-wide caps to the point’s budget. If a
          portfolio-wide row is removed, that cap is sent at $1,000,000m, so it does not bind.
        </p>
        <p>
          The other rows in that list are constraints on the same programme: a region-peril limit, a
          cap on expected loss divided by fund capital, a single-cedent limit, and a minimum return
          on fund capital. A return-period version of that minimum is checked on the full catalogue.
          If the solve misses it, a linear cut is added and HiGHS is run again. Deployed trust
          collateral has to stay within fund capital on every point. That is a constraint, not an
          objective.
        </p>
      </section>

      <section className="panel">
        <h2>Joint retro</h2>
        <p>
          Joint retro is off until Optimize retro hedges with the frontier is ticked. The run then
          loads the rate-on-line curves saved on the book. A structure with no saved points uses the
          built-in curve, which is the curve the screen shows before a book curve has loaded. Rate
          on line is linear in loss on line, and the ends of the curve are held flat. Loss on line
          is expected recovery at a 100% line, divided by the limit.
        </p>
        <p>
          The menu is built once, on the current book. It has Aggregate XL and Catastrophe XL, when
          each box is ticked. Attachment and limit are both multiples of $5m. The limit runs from
          $5m to $50m in steps of $5m. A wider limit is not a scaled copy of a narrower one.
          Expected recovery changes with the limit, because years that exhaust the narrow cover
          still pay inside the wide one, so loss on line changes, and the rate is the curve at that
          loss on line. Each width is priced before the solve. The linear programme then chooses
          the line on each of those priced covers. It does not move the limit.
          An attachment is the loss at about 1-in-5 and at about 1-in-10, moved to the nearest
          multiple of $5m. A figure below $5m is quoted at $5m. Two return periods that land on the
          same multiple are kept once. For Cat XL that loss is the largest event in the year. For
          Agg XL it is the annual loss. The subject is the assumed book’s annual loss, net of
          in-force hedges that are kept. Along the curve, those same attachments and limits are
          priced again on each point’s own subject. The curve does not invent a new attachment as
          the lines change.
        </p>
        <h3>Cat XL occurrence limit and reinstatements</h3>
        <p>
          Cat XL is an occurrence cover. The year’s subject is split across catalogue events in
          proportion to event size. Each event pays at most one occurrence limit above its
          attachment. The year pays at most (1 + reinstatements) × the occurrence limit.
        </p>
        <p>
          The screen opens at one reinstatement at 100% of the original premium. One reinstatement
          means the year can pay the occurrence limit twice. The premium is the original premium,
          limit times rate on line, plus expected reinstatement premium. Reinstatement premium is
          charged pro rata on the limit that is used again, at the reinstatement percent, and it
          stops after the number of reinstatements. The last limit is not reinstated, so it adds
          recovery and no further premium. Zero reinstatements means one occurrence limit for the
          year and no reinstatement premium. Aggregate XL does not use these terms.
        </p>
        <h3>Agg XL, annual, inuring after Cat XL</h3>
        <p>
          Agg XL applies its attachment and its limit to the annual loss left after the Cat XL
          recovery on that point has been taken off. Cat XL inures to Agg XL. The premium is limit
          times rate on line. There is no reinstatement premium.
        </p>
        <p>
          Covers of the same structure whose bands overlap cannot add to more than a 100% line on
          the overlap. A cover that is bought is at least the minimum line on a bought cover, which
          opens at 50% and can be changed. At that opening value, two covers that fully share a band
          can both be bought only at 50% each. The results list calls them a tower, in attachment
          order. They are not stacked: both attach at the same loss, and the wider cover also pays
          inside the narrower one. Stack retro in a non-overlapping tower changes that. The menu
          then also starts a cover where a layer on the $5m grid, from $5m wide to $50m wide, would
          exhaust. That step is not repeated, so the menu can place a second layer on the first and
          does not add a third attachment above that exhaust. Two covers of the same structure whose
          bands overlap cannot both be bought.
          Touching at the exhaust point is allowed, so $10m xs $10m can sit under a cover that
          attaches at $20m. The bought-cover minimum is on with the toggle off as well, so the
          programme is a mixed-integer programme on every frontier point while that minimum is above
          zero. The overlap rule itself, the sum of lines on a shared band, stays linear. A minimum
          or maximum premium spend is also linear. A minimum or maximum number of layers is the
          mixed-integer layer-count path above. Hedge
          premium the solver is still free to choose is also capped at 25% of gross assumed premium.
          Premium on a hedge whose line is locked does not count toward that 25%, because it is
          already bought.
        </p>
        <p>
          Each point is repriced from the original menu, not from the point before it, because the
          subject follows that point’s lines and the Cat XL recovery changes the Agg XL subject. If
          the premium, the expected recovery, or the recovery by year moves, or the layer count is
          outside its cap, the point is solved again at the same profit objective and the same tail
          budget, with the layer-count caps restored.
        </p>
        <h3>In-force hedges stay locked</h3>
        <p>
          Keep in-force hedges in the portfolio is on when the screen opens. A hedge already in the
          book, with status BOUND or BOUND_FOR_OPS and a current line above zero, is locked: its
          lower line and its upper line are both its current line. The solver cannot drop it or
          resize it. Market ideas are sized on the loss those hedges leave. Unticking the box lets
          the solver drop or resize those hedges, between a zero line and a 100% line. A hedge
          locked or excluded by hand follows that instruction either way. A cover whose rate on line
          is outside the band is left off the menu. If a later reprice puts a cover that is already
          on the menu outside the band, or finds no price, that cover is fixed at a zero line for
          that point.
        </p>
        <p>
          The stack on the results tab is a display of covers that point already bought. Premium,
          expected recovery, net cost, and 1-in-250 relief are read off those covers. Relief is the
          change in full-catalogue 1-in-250 TVaR as the bought covers are applied in order, Cat XL
          before Agg XL, then by attachment. It is not a second pricing model.
        </p>
      </section>

      <section className="panel">
        <h2>Figures that display an existing metric</h2>
        <p>
          These numbers are already on the frontier point, or on the current-book readout. The
          screen formats them. It does not reprice the layer underneath.
        </p>
        <ul>
          <li>
            Expected underwriting profit is the profit the solver maximizes for a sweep point.
          </li>
          <li>
            Trust collateral, and its share of fund capital, is the capital sum the deployed-capital
            constraint already uses. Return on collateral is expected underwriting profit divided by
            that trust collateral, shown as a percent. It is 0 when no collateral is posted.
          </li>
          <li>
            Return on fund is expected underwriting profit plus 3% of fund capital, divided by fund
            capital. The 3% is not underwriting profit.
          </li>
          <li>
            1-in-100, 1-in-250, 1-in-500 and 1-in-1000 TVaR, and the VaR beside them, are the
            full-catalogue tail statistics already computed for the point. TVaR is the mean of the
            worst round(N ÷ return period) years. VaR is the loss at the edge of that tail.
          </li>
          <li>
            Profit per unit of tail, and profit per unit of standard deviation, are that profit
            divided by those statistics. The chart can mark the peak of the ratio on its axis. That
            mark is a reading of the curve, not a change to the objective, except where the dropdown
            itself selected that ratio.
          </li>
          <li>
            Co-TVaR by layer, and the return-period stack, are the Euler allocation of that TVaR.
            The layer contributions add up to the portfolio TVaR. Co-VaR at 1-in-250 is the mean
            layer loss in a band of 200 years centered on the 1-in-250 VaR rank, scaled so the layers
            add up to the portfolio VaR.
          </li>
        </ul>
      </section>
    </div>
  );
}
