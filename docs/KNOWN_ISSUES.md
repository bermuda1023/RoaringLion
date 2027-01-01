# Known issues

What is still wrong, limited or not decided in the modelling and portfolio code, as of 1 January 2027.
Each item was seen in a test, unless it says otherwise. Written rules are in `docs/CONTRACTS.md`.

## 1. Can give a wrong number

> **Note on standard state-level cat modeling:** Normal single-vendor state/area runs with real `EventID`s aggregate cleanly on `(trial_id, event_id)` before layer terms, filters, and OEP, with Moody's RMS `sqrt(sum StdDevI^2) + sum StdDevC` secondary uncertainty and water-filling Exposure caps. The first four rows below apply only to **cross-vendor / non-100k YLT** book mapping or files with synthetic sequential event IDs.

| What | When it happens | Effect |
|---|---|---|
| Two deals on one event catalogue are treated as two catalogues | Their event ids are only the year and a number (for example `year * 1000 + k`), their days say nothing (all day 1), and their losses differ. Nothing in the files shows they belong together | Combined 1-in-250 tail 13% to 22% too low. The Master Catalogue card on the Cat Models page names these tables. Load both with real event ids or real days |
| A deal's main region gets no tie to the master table | A book of about 15 deals or more whose main regions are all different. Seen for one deal in two of three test books | Tail of that region with the master about 6% too low. `achievedRho` shows the tie reached |
| Two unrelated event catalogues are treated as one | The year in the event ids is mixed in another way than in decimal digits (for example `year * 64 + k`) | Combined tail too low |
| Small side regions of a deal move less with the master table than the setting asks | The deal has one large region and several small ones | Main regions are kept first. A region with 18% of a deal's loss reached 0.48 to 0.55 where 0.70 was asked |
| `US-ALL-WS` leaves out a US region without notice | The region map gives that region a placeholder country of three letters or fewer, such as `N/A` or `TBD` | Industry loss cover priced too low (6.3 instead of 9.5 in one test). A blank country is refused correctly |
| Industry loss covers booked from a quote before this update keep the wrong trigger type | Only deals made by a direct API call to `/api/ilw/promote`; no screen calls it | Recovery overstated. Book the deal again |
| Saved uplifts from before this update | They were fitted with the old rules | Recalibrate them |
| Claims typed before this update on a deal not in dollars | They were stored as dollars | Type them again |
| Aggregate layers in the layer-loss calibration | Always | The fit does not reach its target. The note on screen says so |
| `limit`, `attachment`, `depositPremium` or `rol` changed on the contract | Only a direct API call to `PUT /api/contracts/{id}`; no screen sends them | The contract shows the new terms and the layers keep the old ones, so loss and premium do not move. Change the terms on the layers |
| A renewal that asks for a new limit, attachment, rate on line or signed line | Only a direct API call to `/renew`; the Renew button sends no terms | The new contract shows the new terms and its layers keep last year's. Change the terms on the layers |
| A layer's own line is lost when the contract line passes through it | Direct API call only: a layer typed at 35%, the contract set to 35% and then to 20% | The layer ends at 20%. A layer at the contract's line follows it, and the platform cannot tell a typed 35% from an inherited one. Set the layer's line again |
| Structure changed from ILW back to an excess of loss on a deal with one layer | Programs page, Structure / Basis | The layer stays an industry loss layer on the industry table. In one test the loss came out 46% too low. Make the deal again with the right structure |
| Structure changed to ILW on a deal with several layers | Programs page | The layers keep their own terms but read the industry losses. Losses came out about 85% too low in one test. Do not switch such a deal |
| Structure changed to ILW on a bound deal with one layer | Programs page | The deal stays bound but its layer goes back to quoted, and its estimated line and rate change are lost |
| A layer changed on a deal whose saved mix uses a Pareto or burn loss | Layers & Lines | The model part of the mix is updated at once. The Pareto and burn parts are for the old terms until the mix panel in the Studio is opened, because only the screen works them out |
| A model view sent with a loss table that does not exist | Direct API call only | It is accepted |
| A frontier point can buy more retro layers than the cap | The server is very busy. Seen once in a test run with the cap at 2 and 3 layers bought; the same test passed on a quieter machine | The solve probably ran out of its time limit and kept an answer worked out without the cap. Count the layers, or run it again |
| An unsigned deal set to Planned, Declined, NTU or Expired shows our share as 0 | The deal never had a signed line | Those statuses use the signed line only. Enter the signed line first |
| Deals and waiting submissions saved before the estimated line counted, with no line stated, still say "signed 100%" | Always | An estimate typed on them does not count. Clear the signed line of each layer; 0 would mean signed at 0% |
| Open deals saved with a signed line of 0 before 0% and "not signed" were kept apart now count as signed at 0% | A deal that was waiting for its signed line then | Our share shows 0. Clear the signed line |
| A rate, attachment or limit change in the business plan does not reach the steps of a tower | Always. Read from the code | The plan row shows the new premium, and the loss is for the old terms |
| The average rate change of an open deal leaves out estimated lines | A deal with no signed line and an estimate | It weighs the layers by written line |
| Optimizer run by deal instead of by layer, bound deal with one layer signed at 0% | Direct API call only; the screen runs by layer. Read from the code | Our premium too low for the loss |
| Collateral stored on a deal does not follow a new estimate | An estimate typed on a deal that is not signed | It is worked out again at the next change of a layer, limit or line |
| A slip with no line stated, added to a bound deal, is filed as signed 100% | The layer can then be bound without a warning | Enter the signed line before binding |
| A slip that says "signed 20%" or "written 40%" without the word line or share, or "signed line (est.) 20%", is filed at written 100% | Text slips. A bare "signed 100%" can mean the whole placement, so it is not read as our line | Type the line on the review card |
| A slip row that names another share before ours, such as "loss share 50% line 10%", is filed at the first one | Text slips | Correct the line on the review card |
| Optimizer run by deal, open surplus deal with two layers that state no limit | Direct API call only; the screen runs by layer | The deal's limit is counted once per layer, 160 where 80 is right |
| Reverse stress and backtest count no premium | The premium is typed on the contract and every layer has a premium of 0 | The storm needed comes out too small. Type the premium on the layers |
| Collateral moves slightly when a contract limit or premium is sent again unchanged | Direct API call on an open deal whose layers have different lines and different premium rates | It is then worked out on the deal's average line, 11.0 where the layers give 10.8 in one example. The next layer change puts it right |

## 2. Can block a page

| What | When it happens | Way round |
|---|---|---|
| An industry loss cover on its own loss table is saved, and the portfolio pages then refuse to run. The message does not name the deal | Structure set to ILW on a bound deal that has its own table | Use the industry table for that deal |
| The same, for a pro-rata cover whose exhaustion is below its trigger | Direct API call to promote | Correct the exhaustion |
| A retro cover on a state the book really holds is refused | The deals in the book have an empty region list | Fill in the region list on those deals |
| A layer with no reinstatements stops the optimizer and deal analytics for the whole book | A layer saved that way from the Studio or by a direct API call; the add-layer form now asks for it | Enter a count, or mark the layer Unlimited. The message names the layer but not the deal |
| The "Prior Year Link" choice is refused | Always, on the Programs page | None yet: the page leaves out the version number the server asks for |
| A region filter that matches no loss stops the book run | The region map or a loss table changed after the filter was saved | The message names the deals. This is on purpose: the other choice is a silent zero |
| Comparing deals in different currencies is refused | Slice and compare screens | None yet |

## 3. Speed and memory

- Uploading many deals on one event catalogue: about 0.6 seconds each when the deals cover the same regions. When every deal brings new regions, an upload that changes the shared year order takes about 3.5 to 5.5 seconds; others take about 0.3 seconds.
- After the last upload, the shared year order can settle for up to about 10 seconds. Until then all deals use the older order together.
- Saving a layer or the Programs page on a deal with a saved mix takes about 0.2 to 0.3 seconds longer, and up to about 1 second for a hedge of the book, because the mix is worked out again.
- After this update every stored book view is built again once, on first use.
- Portfolio pages on a book of 30 deals, each with its own loss table, peak at about 1.8 GB. Deal analytics peaks at about 2.4 GB, which is above the 2 GB of the default server.
- One retro calculation in the kernel is 10% to 18% slower than before the checks on bad input were added.

## 4. Limits of the method

- Five region groups tied to one master region at a correlation of 0.90 to 0.95 give a tail 5% to 11% too low at 1-in-250, and up to 15% at 1-in-1000.
- When many deals hold different events tied to one master region, they cannot all reach the tie that was asked for. The report shows the tie that was reached.
- When a file has no dates and the platform fills them in, two hits of one event in one year are counted as one.
- A vendor event list with no day on a row is accepted, with a warning.
- When a layer is priced on another programme, the owner's page shows its own figures or a note, and the book uses the other programme's loss. The two can differ when the loss tables differ.

## 5. Waiting for a decision

- **Screens that still print `$` for any currency:** saved optimizer runs and optimizer conflicts.
