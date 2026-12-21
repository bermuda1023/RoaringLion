/**
 * Sign-off note for the Frontier Explorer, written as a short lecture.
 * The text describes the solver, the sweep, and the retro pricing that
 * already run. It does not compute a price, a line, or a metric, and it
 * does not store anything.
 */

const TAIL_YEARS = [50, 30, 20, 10, 8, 6, 4, 2, 0, 0] as const;

function TailAverageChart() {
  const max = 50;
  const padL = 36;
  const padT = 18;
  const padB = 14;
  const width = 440;
  const height = 188;
  const gap = 8;
  const plotH = height - padT - padB;
  const plotW = width - padL - 12;
  const barW = (plotW - gap * (TAIL_YEARS.length - 1)) / TAIL_YEARS.length;
  const baseline = padT + plotH;
  const yOf = (value: number) => padT + (1 - value / max) * plotH;
  const xOf = (index: number) => padL + index * (barW + gap);
  const avgY = yOf(40);
  const type = { fill: '#0f172a', fontSize: 13, fontFamily: 'IBM Plex Sans, system-ui, sans-serif' };

  return (
    <figure className="method-figure">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="Ten years of loss sorted from 50 down to 0. The two heaviest years, 50 and 30, are marked. The dashed line at 40 is their average."
      >
        <line x1={padL} y1={baseline} x2={width - 12} y2={baseline} stroke="#c5d1e0" strokeWidth="1" />
        <line
          x1={padL - 4}
          y1={avgY}
          x2={width - 12}
          y2={avgY}
          stroke="#0f172a"
          strokeWidth="1.25"
          strokeDasharray="3 3"
        />
        <text x="0" y={yOf(50) + 4} {...type}>50</text>
        <text x="0" y={avgY + 4} {...type} fontWeight="650">40</text>
        <text x="4" y={baseline + 4} {...type}>0</text>
        {TAIL_YEARS.map((loss, index) => {
          const tail = index < 2;
          const barH = loss === 0 ? 2 : (loss / max) * plotH;
          const y = baseline - barH;
          return (
            <rect
              key={`${loss}-${index}`}
              x={xOf(index)}
              y={y}
              width={barW}
              height={barH}
              fill={tail ? '#115e59' : '#173762'}
            />
          );
        })}
      </svg>
      <figcaption>
        Ten years, heaviest first: 50, 30, 20, 10, 8, 6, 4, 2, 0, 0. A 1-in-5 tail keeps two years.
        The loss at the edge of that tail is 30. The dashed line is their average, 40. It cuts the
        year of 50 and sits above the year of 30.
      </figcaption>
    </figure>
  );
}

export function OptimizerMethodology() {
  return (
    <div className="method-note" data-testid="optimizer-methodology">
      <section className="method-lecture">
        <h2>The solver only chooses lines</h2>
        <p>
          Opening this note leaves every price, line, constraint, and metric as it is.
          Inwards premium, expected reinstatement premium, and expected loss stay the 1× figures
          the pricing rollup already produced.
        </p>
        <p>
          HiGHS chooses a line on each layer and multiplies those figures by that line.
          It does not price a layer, and it does not run a catastrophe model.
        </p>
        <p>
          Market retro uses the retro routine already in the optimizer. That routine has the saved
          rate-on-line curve, occurrence recovery for Cat XL, and annual recovery for Agg XL.
          This note adds no charge, no reinstatement, and no curve.
        </p>
      </section>

      <section className="method-lecture">
        <h2>The years are already priced</h2>
        <p>
          A YELT is a year-event loss table. One row is one event in one trial. The row carries the
          trial, the event, the day, the region-peril, and the loss.
        </p>
        <p>
          Trials are the simulation years, numbered 1 to N. A trial with no events is a year of zero
          loss. This book uses the seeded catalogue of 100,000 trials. Every formula below uses the
          trial count of the YELT it is given, and on this book that count is 100,000.
        </p>
        <p>
          An uploaded event-loss table is simulated into a YELT before it is priced. This solve does
          not run that simulation again.
        </p>
        <p>
          The layer terms are applied once. Inside a trial the events run in catalogue order, and the
          recoveries sum to one annual amount. Expected loss at a 100% line is the mean of those
          annual amounts. The zero years stay in the mean.
        </p>
        <p className="method-formula">EL = (1 / N) × Σ Lₜ, with N = 100,000 on this book.</p>
        <p>
          For an assumed layer, Lₜ is the year’s loss. For a hedge, Lₜ is the year’s recovery. The
          matrix stores a hedge recovery with a minus sign, so the portfolio loss in a trial is the
          net loss.
        </p>
      </section>

      <section className="method-lecture">
        <h2>A line is a share of a priced layer</h2>
        <p>
          There is one variable for each inwards line and one for each retro line. The variable is
          the line w, a share of the 100% loss, premium, and limit already stored on that vector.
        </p>
        <p>
          The line sits between a lower bound and an upper bound. Both bounds sit inside 0 to 1.
          A locked hedge has the two bounds equal to the line already held.
        </p>
        <p>
          A retro cover’s attachment and its limit are fixed when the cover is priced. The line only
          scales that priced cover.
        </p>
        <p className="method-formula">Lₜ(w) = Σ wᵢ Xᵢ,ₜ</p>
        <p>
          Xᵢ,ₜ is the stored annual amount at a 100% line. It is positive for an assumed layer and
          negative for a hedge recovery.
        </p>
        <p>
          Expected underwriting profit at a 100% line is fixed before the solve. On an assumed layer
          it is premium plus expected reinstatement premium, minus expected loss. On a hedge it is
          expected recovery minus the premium, including reinstatement premium where that hedge has one.
        </p>
        <p className="method-formula">π(w) = Σ wᵢ πᵢ</p>
        <p>
          Take three layers whose profit at a 100% line is 4, 3, and 2. At lines of 40%, 30%, and
          30%, portfolio profit is 0.4×4 + 0.3×3 + 0.3×2 = 3.1. Hold that 3.1. The four scores below
          all start from it.
        </p>
      </section>

      <section className="method-lecture">
        <h2>The tail is a count of heavy years</h2>
        <p>
          Sort the N annual portfolio losses from the heaviest year to the lightest. The tail count is
          k = max(1, min(N, round(N / return period))). The 1-in-N loss is the k-th heaviest year.
          TVaR is the mean of those k years. It is an order statistic, not a fitted curve.
        </p>
        <TailAverageChart />
        <p>
          On those ten years the mean loss is 13, and the two zero years stay in that mean. The same
          count on this book’s 100,000 trials gives round(100,000 / 100) = 1,000 and round(100,000 / 250)
          = 400. The 1-in-100 loss is the 1,000th heaviest year, and the 1-in-100 TVaR is the mean of
          those 1,000 years. The 1-in-250 loss is the 400th heaviest year, and the 1-in-250 TVaR is the
          mean of those 400 years. The 1-in-1000 TVaR is the mean of the 100 heaviest years.
        </p>
        <p className="method-formula">TVaR = (1 / k) × Σ of the k heaviest years.</p>
        <p>
          The linear programme does not pass HiGHS that sorted list. It writes the tail cap in
          Rockafellar-Uryasev form on a reduced year set. The TVaR printed on the point is then
          recomputed with the order statistic above, on all 100,000 years, by the parallel kernel
          <code>portfolio_tvar_weighted_f32</code>.
        </p>
      </section>

      <section className="method-lecture">
        <h2>Four scores of the same profit</h2>
        <p>
          The primary objective menu has four choices. Each one maximizes the same expected
          underwriting profit. They differ in the denominator. Tail size is not a choice. The menu
          cannot be switched to minimize the tail.
        </p>
        <h3>Max expected return</h3>
        <p>
          This score is the profit itself. On the portfolio above it is 3.1. Nothing divides it.
          HiGHS minimizes, so the column cost on each line is minus that line’s profit.
        </p>
        <h3>Best return per unit of tail</h3>
        <p>
          This score divides the profit by full-catalogue TVaR. If that tail is 20, the score is
          3.1 / 20 = 0.155. The return period is the one next to the menu: 1-in-100, the worst 1% of
          years; 1-in-250, the worst 0.4%, which is the period the screen opens on; or 1-in-1000, the
          worst 0.1%.
        </p>
        <h3>Sharpe ratio</h3>
        <p>
          This score divides the profit by the standard deviation of annual profit, √(wᵀΣw). If that
          standard deviation is 5, the score is 3.1 / 5 = 0.62. Σ is the exact covariance of annual
          layer losses across all 100,000 trials, from the kernel <code>loss_covariance_f32</code>.
        </p>
        <p>
          On a continuous book, the Charnes–Cooper change of variables turns the ratio into a convex
          quadratic programme. HiGHS solves that programme directly in the layer weights with full-catalogue
          Euler Co-TVaR cutting planes enforcing every tail and return-period cap. The frontier itself is the
          Markowitz mean-variance curve: minimise the variance of annual profit subject to expected
          profit at least μ, at N profits spaced evenly from the global minimum-variance portfolio to
          the maximum-profit portfolio. The Charnes–Cooper portfolio is placed on that curve, replacing
          the nearest interior profit target (or an endpoint when tangency lies at an anchor), and the
          points stay sorted by the standard deviation of annual profit. There is no risk-free rate and
          no new loss model.
        </p>
        <p>
          On a book with an on/off decision, Charnes–Cooper is not used, because those binaries are not
          a cone. Each slice is a mixed-integer quadratic programme with the same on/off rules as the
          linear programme. If this HiGHS build does not solve that programme, every point is marked
          infeasible and the solver name is HiGHS MIQP unavailable. The continuous relaxation is not
          returned in its place. The recommended point is the legal point with the highest profit per
          unit of standard deviation.
        </p>
        <h3>Return on trust collateral</h3>
        <p>
          This score divides the profit by trust collateral. If collateral is 10, the score is
          3.1 / 10 = 31%. Trust collateral is linear in the line.
        </p>
        <p>
          For an assumed deal the collateral is max(0, limit − premium) × line. Limit 10 and premium 2
          at a 50% line post max(0, 8) × 0.5 = 4. For a hedge the collateral is premium × line. On a
          market Cat XL that premium is the original deposit.
        </p>
        <p>
          Expected reinstatement premium is a cost in the profit. It is not added to the collateral.
        </p>
        <p>
          The tail ratio and the collateral ratio are fractional programmes, solved by Dinkelbach’s method.
          The first pass maximizes profit. Each later pass maximizes profit minus λ times the denominator,
          and λ is the ratio from the pass before. The tail ratio usually settles in three to five
          warm-started solves. Either ratio stops by eight. One polish solve then maximizes profit while
          holding the best ratio, so a ridge of equal ratios is reported at the larger profit. For the
          tail, the first λ uses full-catalogue TVaR and later passes use the reduced-set tail. The floor
          in the polish is the lower of those two. The polished portfolio is kept only when its
          full-catalogue ratio is still at least as good.
        </p>
        <p>
          Return on fund, shown beside trust collateral, is a different ratio. It is (expected
          underwriting profit + the net collateral yield on fund capital) ÷ fund capital. Net yield
          is the saved gross yield less the saved management fee, and both are 0% until saved in
          Settings. That yield is not added to the profit the dropdown maximizes. Profit divided
          by 1-in-500 TVaR, and profit divided by standard deviation on the results chart, are the same
          kind of display. Choosing max expected return does not optimize them.
        </p>
      </section>

      <section className="method-lecture">
        <h2>Tail rows cap the book</h2>
        <p>
          The 1-in-100 and 1-in-250 rows under Dynamic Portfolio Constraints are upper bounds. The
          screen opens with them at $95m and $115m. The run uses whatever is in the rows.
        </p>
        <p>
          A portfolio-wide 1-in-100 row is the 1-in-100 cap, and a portfolio-wide 1-in-250 row is the
          1-in-250 cap. If a period has several portfolio-wide rows, the tightest is sent. A row with
          a region, or a row at another return period, is an extra cap. The sweep does not replace
          that extra cap when it moves the two portfolio-wide caps to the point’s budget.
        </p>
        <p>
          An empty or removed tail row is not a cap. The old 1,000,000 figure is not sent.
        </p>
        <p>
          The other rows are constraints on the same programme: a region-peril limit, a cap on
          expected loss divided by fund capital, a single-cedent limit, a single-deal limit, a mix
          limit, and a minimum return on fund capital. A return-period version of that minimum is
          checked on the full catalogue. If the solve misses it, a linear cut is added and HiGHS runs
          again. Deployed trust collateral has to stay within fund capital. That is a constraint.
        </p>
        <p>
          For a tail probability p and tail count k = max(1, min(N, round(p × N))), the cap HiGHS
          enforces on the reduced year set is
        </p>
        <p className="method-formula">α + (1 / k) × Σ zₛ ≤ budget, with zₛ ≥ Lₛ(w) − α and zₛ ≥ 0.</p>
        <p>
          N is 100,000. p is 0.01 for 1-in-100, 0.004 for 1-in-250, and 0.001 for 1-in-1000, so the
          weights 1/k are 1/1,000, 1/400, and 1/100 (and still match the order-statistic count k
          exactly when p × N is not an integer). The 1-in-100 variables are built when that row is set
          or the frontier is stepped on 1-in-100 TVaR. The 1-in-1000 variables are built when the
          dropdown is best return per unit of the 1-in-1000 tail, or the frontier is stepped on that
          tail. A year left out of the reduced set adds nothing to the sum. When neither a 1-in-100
          cap nor a 1-in-100 sweep is active, those variables are omitted, and the programme is nearly
          half the size.
        </p>
        <p>
          The reduced set is an active set of years. It scales to 12,000 years on an 8-CPU Modal
          worker and to 3,600 years on a 2 GB host, or to every positive-loss year when “Solve on all
          positive-loss scenarios” is ticked. At most 1,000 of 100,000 years exceed the 1-in-100 VaR,
          and at most 400 exceed the 1-in-250 VaR, so the other years have zero tail slack. The active
          set keeps each layer’s own heavy years, the heaviest years of the sum of positive losses,
          and the heaviest years after each layer is scaled by its own maximum. A small peril stays
          in the set when a large one dominates the gross sum.
        </p>
        <p>
          After the solve, if a full-catalogue tail is over its budget or over a set tail row, the
          missing heavy years are added and those points are solved again, for up to four passes.
          A book that still breaks a set row is marked infeasible.
        </p>
        <h3>The reinstatement cap is applied before HiGHS</h3>
        <p>
          The annual vector is built first. HiGHS then scales that already-capped vector by the line.
          On an occurrence cover, an event below the franchise pays nothing. Otherwise the event pays
          at most the occurrence limit above its attachment. The events of the trial are applied in
          catalogue order.
        </p>
        <p>
          When a reinstatement count is set, the year stops once payments reach (1 + that count) × the
          occurrence limit. One reinstatement means the year can pay the occurrence limit twice. With
          a limit of 10, the year can pay 20. Zero means one occurrence limit for the year.
        </p>
        <p>
          If an inwards occurrence layer has no reinstatement count, the kernel applies no annual cap.
          Market Cat XL always has a count. An omitted count is one reinstatement, so the cap is twice
          the occurrence limit. Aggregate XL does not use this cap. Its limit applies to the year’s sum.
        </p>
      </section>

      <section className="method-lecture">
        <h2>How the curve is drawn</h2>
        <p>
          A frontier point is one portfolio. It is a line, as a share of 100%, on every layer in the
          selected deal statuses, together with any market retro covers bought on that point. The view
          of risk, adjusted or unadjusted, is the loss view the pricing rollup already used.
        </p>
        <p>
          The swept axis follows the objective. Best return per unit of the 1-in-100 tail steps
          1-in-100 AEP TVaR. The 1-in-250 and 1-in-1000 menus step those tails. Return on trust
          collateral steps deployed trust collateral. Max expected return, and the two objectives the
          menu does not show, step 1-in-250 AEP TVaR. Sharpe steps the standard deviation of annual
          profit, by the mean-variance programme above. Every other set row stays a hard ceiling on
          every slice. The point keeps the budget, the HiGHS status, the solver name, the portfolio
          metrics, the layer lines, the constraint diagnostics, and, when joint retro is on, the retro stack.
        </p>
        <p>
          There is no floor at a fraction of the top. The two ends are solved, and the slider’s N
          budgets, from 6 to 18 and opening at 12, are spaced evenly between them, including both ends.
        </p>
        <ol>
          <li>
            The layer economics and the trial-loss matrix are built once, from the pricing rollup.
            Market retro covers, if requested, are added to that same matrix.
          </li>
          <li>
            The low end minimises the swept risk under every set row. For a tail that is the
            Rockafellar–Uryasev linear programme. For collateral it is the linear collateral objective.
            For Sharpe it is the global minimum-variance portfolio. If that solve is infeasible, the
            constraint set is infeasible. Every point is marked infeasible and the diagnostic says so.
            No frontier is invented in its place.
          </li>
          <li>
            The high end maximises expected underwriting profit under the same rows, and the curve
            reads that portfolio’s realised value of the swept risk. A set ceiling on that risk is
            already a constraint, so the high end is never above it. For Sharpe the high end is the
            minimum-variance portfolio that still earns that maximum profit.
          </li>
          <li>
            When the two ends differ by more than the solver’s tolerance, N budgets are spaced evenly
            from the low end to the high end. A tail or collateral slice maximises expected profit
            subject to the swept risk at most that budget, plus every other set row. A Sharpe slice
            minimises variance subject to expected profit at least μ. The two ends are the anchor
            solutions themselves, so a rounding tolerance cannot mark an end infeasible after it has
            already passed. A span inside that tolerance is one portfolio, repeated, and every slot
            stays feasible.
          </li>
          <li>
            For a tail ratio or for return on trust collateral, Dinkelbach’s method solves the exact
            tangency under the same rows. When that book is legal it replaces the nearest interior
            budget. The ends stay the anchors when there are at least three points. For Sharpe on a
            continuous book, the Charnes–Cooper portfolio is inserted the same way. The curve is then
            sorted by the realised swept risk, so the segments stay in order.
          </li>
        </ol>
        <p>
          The recommended point has status optimal or feasible, so it met every set row. If none did,
          the run is infeasible and the index is 0.
        </p>
        <p>
          Max expected return uses the high-end portfolio when that solve is legal. Otherwise it uses
          the legal point with the highest expected profit.
        </p>
        <p>
          Best return per unit of tail uses the legal point with the highest profit per unit of the
          tail the menu has selected. The exact Dinkelbach portfolio is on the curve, and a tie within
          0.001 keeps the larger profit.
        </p>
        <p>
          Return on trust collateral uses the exact Dinkelbach slot when that slot is legal. Joint
          retro can reprice that slot and solve it again at the same collateral budget, still under
          the set rows. The recommendation stays on that slot when the re-solved book is legal.
          Otherwise it is the highest legal collateral return, with the same tie rule.
        </p>
        <p>
          Sharpe uses the legal point with the highest profit per unit of standard deviation. On a
          continuous book that point is the Charnes–Cooper portfolio when its catalogue ratio wins.
        </p>
        <p>
          If a hard conflict makes the model infeasible before any solve, every point is marked
          infeasible and shows the current book. No frontier is invented in its place.
        </p>
      </section>

      <section className="method-lecture">
        <h2>Why the solve takes seconds or minutes</h2>
        <p>
          While every decision is a line between two bounds, the programme is linear. With the minimum
          line at 0 and Stack retro in a non-overlapping tower off, and with no other on/off decision,
          every share is a continuous dial from 0 to 100%. HiGHS solves one linear programme, by dual
          simplex. That finishes in seconds.
        </p>
        <p>
          With one core, which is the case when no core count is reserved, that is serial dual simplex.
          When two or more cores are reserved and the model is still linear, the same dual simplex runs
          in parallel. The parallel method is dual SIP. Each pivot is shared across those cores, the
          pivot sequence stays the one-thread sequence, and the lines do not change.
        </p>
        <p>
          A minimum line, or a non-overlapping tower, makes it a mixed-integer linear programme.
          HiGHS branch-and-bound tries combinations, and each node is another linear programme. On
          these books that search sits near one core and can take minutes. Extra CPU cores and a GPU
          do not remove that search.
        </p>
        <p>
          Three layers, with every share continuous, are one pass. The solver sets the shares in that
          pass, for example 40%, 30%, and 30%. The same three layers with a 50% minimum are different.
          Each layer is out, or it is at least half, so the solver walks the eight combinations from
          out/out/out through in/in/in. Each combination is its own linear solve, and a layer that is
          in is still a share from that 50% up to 100%. With dozens of layers the combinations explode.
          The solver prunes, and it still walks them one node at a time.
        </p>
        <p>The programme is named HiGHS MILP when a decision has to be on or off. Four paths do that.</p>
        <p>
          A bought retro cover is off, or at least the minimum line on a bought cover. That minimum
          opens at 50%. Each market cover gets a 0/1 variable. The profit sweep keeps this floor, so
          every frontier point uses it. Set the field to 0 and the line may be any share. If a minimum
          number of layers is also set and this field is 0, a cover that is counted is still at least
          a 5% line.
        </p>
        <p>
          Min Line Share % does this when it is above zero. Each inwards layer that is not locked, is
          allowed to be zero, and whose upper bound is at least that minimum gets a 0/1 variable. Its
          line is then 0 or at least the minimum, and still at most its upper bound. A hedge does not
          get this variable. A layer that already has a positive lower bound does not get one either.
        </p>
        <p>
          If joint retro is on and a minimum or a maximum number of retro layers is filled in, each
          market cover gets a 0/1 variable. The sum of those variables has to lie between the minimum
          and the maximum. The frontier leaves these layer-count integers off while it steps the curve.
          The bought-cover minimum stays on, so the sweep is still an integer programme while that
          minimum is above zero. The exact ratio or collateral portfolio is solved with the integers on.
          After a point is repriced, the caps are put back and the point is solved again at that
          point’s budget. A profit sweep maximises expected underwriting profit. A Sharpe sweep
          minimises variance at the same profit floor.
        </p>
        <p>
          Stack retro in a non-overlapping tower is off until it is ticked. When it is on, each market
          cover gets a 0/1 variable, and at most one of those variables can be on inside any band that
          two covers of the same structure share. A cover that is on takes at least the bought-cover
          minimum. These integers stay on for the profit sweep.
        </p>
        <p>
          An integer model solves each node by serial dual simplex. When cores are reserved, the search
          across those nodes uses that many threads. The parallel simplex option stays off, so the pivot
          rule does not change. A linear solve may use more than one core only in the mode that keeps
          the one-thread pivot sequence.
        </p>
        <p>
          A linear solve reports a shadow price on each linear row. A return-period minimum-return row
          has no shadow price. A mixed-integer solve reports none. A linear or convex quadratic solve
          stops at 60 seconds.
          An integer solve stops once the profit still available is within 0.5% of the best portfolio
          found, or at 120 seconds. A solve that stops feasible, short of proven optimal, is still kept,
          and the point says Feasible.
        </p>
        <p>
          When the Modal tokens are set, the solve runs on a worker with 8 cores and 16 GB. That job is
          allowed two hours. Without the tokens, the same programme runs in this process on one core.
          On several cores, independent frontier segments run in parallel. HiGHS releases the Python
          lock during the solve.
        </p>
        <p>
          A ratio solve is named HiGHS LP (Fractional) or HiGHS MILP (Fractional). A collateral solve
          is named HiGHS LP (Collateral) or HiGHS MILP (Collateral). A sweep point that maximises
          profit, and a profit point re-solved after repricing, is named HiGHS LP or HiGHS MILP. A
          Sharpe slice that minimises variance is named HiGHS QP, or HiGHS MIQP when the book has an
          on/off decision. If that mixed-integer quadratic programme is not available, the name is
          HiGHS MIQP unavailable and the point is infeasible.
        </p>
        <p>
          For every LP frontier point, the duals on the 1-in-250 TVaR row, the 1-in-100 TVaR row, and
          the fund-capital row are the marginal hurdle rates. A 1-in-250 hurdle of 18% means an extra
          $1m of 1-in-250 tail capacity is worth $0.18m of expected profit. A new inwards layer has to
          clear that rate on its own tail. An outwards hedge that costs less than $0.18m per $1m of
          1-in-250 relief improves the frontier.
        </p>
      </section>

      <section className="method-lecture">
        <h2>Retro is priced, then the line scales it</h2>
        <p>
          Joint retro is off until Optimize retro hedges with the frontier is ticked. Inwards lines and
          retro lines are then decided in the same programme. The run loads the rate-on-line curves
          saved on the book. A structure with no saved points uses the built-in curve, the one the
          screen shows before a book curve has loaded.
        </p>
        <p>
          Rate on line is linear in loss on line, and the ends of the curve are held flat. Loss on line
          is expected recovery at a 100% line, divided by the limit.
        </p>
        <p>
          The menu is built once, on the current book. It has Aggregate XL and Catastrophe XL when each
          box is ticked. Attachment and limit are both multiples of $5m. The limit runs from $5m to $50m
          in steps of $5m. A wider limit is not a scaled copy of a narrower one. Years that exhaust the
          narrow cover still pay inside the wide one, so loss on line changes, and the rate is the curve
          at that loss on line. Each width is priced before the solve. The programme then chooses the line.
          It does not move the limit.
        </p>
        <p>
          An attachment is the loss at about 1-in-5 and at about 1-in-10, moved to the nearest multiple
          of $5m. A figure below $5m is quoted at $5m. Two return periods that land on the same multiple
          are kept once. For Cat XL that loss is the largest event in the year. For Agg XL it is the
          annual loss. The subject is the assumed book’s annual loss, net of in-force hedges that are kept.
          Along the curve, those same attachments and limits are priced again on each point’s own subject.
          The curve does not invent a new attachment as the lines change.
        </p>
        <p>
          Recoveries depend on the inwards book, so each point runs a damped loop of up to five passes.
          From the second pass the weights are 0.7 on the new lines and 0.3 on the previous lines. The
          loop stops when the largest line change is under 0.5%, or when retro prices stabilize. If the
          first pass moves the book’s 1-in-10 tail by more than 15%, UNL attachments are re-centered onto
          the optimized book’s $5m grid.
        </p>
        <p>
          Beside whole-account UNL Cat XL and inuring Agg XL, the outwards menu can add a whole-account
          quota share, five industry-index binary ILWs (Florida wind, Texas wind, California quake,
          Europe wind, Japan quake), and peril-carved UNL retro (US wind, US quake, Europe wind, Japan cat).
          Cat XL covers are priced in parallel by <code>eval_retro_cat_xl_batch</code>. The ILWs are linear
          variables on the 100,000-year YELT.
        </p>
        <h3>Catastrophe XL</h3>
        <p>
          Cat XL is an occurrence cover. The year’s subject is split across catalogue events in proportion
          to event size. Each event pays at most one occurrence limit above its attachment. The year pays
          at most (1 + reinstatements) × the occurrence limit.
        </p>
        <p>
          The screen opens at one reinstatement at 100% of the original premium. One reinstatement means
          the year can pay the occurrence limit twice. The premium is limit times rate on line, plus
          expected reinstatement premium. Reinstatement premium is charged pro rata on the limit that is
          used again, at the reinstatement percent, and it stops after the number of reinstatements. The
          last limit is not reinstated, so it adds recovery and no further premium. Zero reinstatements
          means one occurrence limit for the year and no reinstatement premium.
        </p>
        <h3>Aggregate XL</h3>
        <p>
          Agg XL applies its attachment and its limit to the annual loss left after the Cat XL recovery
          on that point. Cat XL inures to Agg XL. The premium is limit times rate on line. There is no
          reinstatement premium. Aggregate XL does not use the occurrence terms above.
        </p>
        <p>
          Covers of the same structure whose bands overlap cannot add to more than a 100% line on the
          overlap. At the opening 50% minimum, two covers that fully share a band can both be bought only
          at 50% each. The results list calls them a tower, in attachment order. They are not stacked.
          Both attach at the same loss, and the wider cover also pays inside the narrower one.
        </p>
        <p>
          Stack retro in a non-overlapping tower changes that. The menu then also starts a cover where a
          layer on the $5m grid, from $5m wide to $50m wide, would exhaust. That step is not repeated, so
          the menu can place a second layer on the first and does not add a third attachment above that
          exhaust. Two covers of the same structure whose bands overlap cannot both be bought. Touching
          at the exhaust point is allowed, so $10m xs $10m can sit under a cover that attaches at $20m.
          The overlap rule itself, the sum of lines on a shared band, stays linear. A minimum or maximum
          premium spend is also linear. A minimum or maximum number of layers is the integer path above.
        </p>
        <p>
          Hedge premium the solver is still free to choose is capped at 25% of gross assumed premium.
          Premium on a hedge whose line is locked does not count toward that 25%, because it is already bought.
        </p>
        <p>
          Each point is repriced from the original menu, not from the point before it, because the subject
          follows that point’s lines and the Cat XL recovery changes the Agg XL subject. If the premium,
          the expected recovery, or the recovery by year moves, or the layer count is outside its cap,
          the point is solved again at the same profit objective and the same tail budget.
        </p>
        <h3>In-force hedges stay locked</h3>
        <p>
          Keep in-force hedges in the portfolio is on when the screen opens. A hedge already in the book,
          with status BOUND or BOUND_FOR_OPS and a current line above zero, is locked. Its lower line and
          its upper line are both its current line. The solver cannot drop it or resize it. Market ideas
          are sized on the loss those hedges leave.
        </p>
        <p>
          Unticking the box lets the solver drop or resize those hedges, between a zero line and a 100%
          line. A hedge locked or excluded by hand follows that instruction either way. A cover whose rate
          on line is outside the band is left off the menu. If a later reprice puts a cover that is already
          on the menu outside the band, or finds no price, that cover is fixed at a zero line for that point.
        </p>
        <p>
          The stack on the results tab is a display of covers that point already bought. Premium, expected
          recovery, net cost, and 1-in-250 relief are read off those covers. Relief is the change in
          full-catalogue 1-in-250 TVaR as the bought covers are applied in order, Cat XL before Agg XL,
          then by attachment. It is not a second pricing model.
        </p>
      </section>

      <section className="method-lecture">
        <h2>Figures the screen only formats</h2>
        <p>
          These numbers are already on the frontier point, or on the current-book readout. The screen
          formats them. It does not reprice the layer underneath.
        </p>
        <ul>
          <li>Expected underwriting profit is the profit a sweep point maximizes.</li>
          <li>
            Trust collateral, and its share of fund capital, is the capital sum the deployed-capital
            constraint already uses. Return on collateral is expected underwriting profit divided by
            that trust collateral, shown as a percent. It is 0 when no collateral is posted.
          </li>
          <li>
            Return on fund is expected underwriting profit plus the saved net yield on fund capital,
            divided by fund capital. Net yield is gross yield less the management fee, and it is 0%
            until someone saves a rate in Settings. That yield is not underwriting profit.
          </li>
          <li>
            1-in-100, 1-in-250, 1-in-500, and 1-in-1000 TVaR, and the VaR beside them, are the
            full-catalogue tail statistics already computed for the point. TVaR is the mean of the worst
            round(N / return period) years. VaR is the loss at the edge of that tail.
          </li>
          <li>
            Profit per unit of tail, and profit per unit of standard deviation, are that profit divided
            by those statistics. The chart can mark the peak of a ratio. That mark is a reading of the
            curve, unless the dropdown itself selected that ratio.
          </li>
          <li>
            Co-TVaR by layer, and the return-period stack, are the Euler allocation of that TVaR. The
            layer contributions add up to the portfolio TVaR. Co-VaR at 1-in-250 is the mean layer loss
            in a band of 200 years centered on the 1-in-250 VaR rank, scaled so the layers add up to the
            portfolio VaR.
          </li>
        </ul>
      </section>
    </div>
  );
}
