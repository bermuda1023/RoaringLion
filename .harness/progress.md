# Progress

Harness installed in observe mode. Features start failing until verify.py proves them.

## 2026-12-31 - audit session (no feature worked)
- Did: read-only audit of commercial readiness, math and design at 9ba1abb; no application code or tests changed.
- Broke: nothing. The report is kept out of the repo on purpose because this repository is public.
- Next: F-001 is still the next failing feature; owner to pick fixes from the audit report first.

## 2026-12-31 - F-025 security hardening
- Did: API refuses data until sign-in is set (KRAKEN_DEV_NO_AUTH=1 for local and the open demo); signed-in name is the audit actor; file ids, outbound addresses, exports and chart text made safe; deploy files hardened; two review rounds applied.
- Broke: nothing in the suites. Behaviour changes: trusted_proxy now needs the proxy secret; rate-table catalogue ids and programme ids must be plain file-safe names; web image listens on 8080.
- Next: owner decisions (12-character mask rule vs new test, wasm in CSP, roles, stored-credential encryption); then F-001, and the math fixes from the audit.

## 2026-12-31 - F-025 follow-up: 12-character mask rule
- Did: secrets of 12 characters or fewer are fully masked, matching the owner's commit b9c070d; one new test line changed with the owner's approval.
- Broke: nothing; 363 masking-related tests and the F-025 proof pass.
- Next: F-001, then the math fixes from the audit; open owner decisions are wasm in the CSP, roles and stored-credential encryption.

## 2026-12-31 - math audit fixes (6 actuarial & engine findings)
- Did: fixed all 6 math audit bugs across Rust (`engine/src/`) and Python (`backend/app/`): (1) per-event `(trial_id, event_id)` aggregation across all treaty terms, filters, ILWs, retro, and OEP; (2) Moody's RMS linear-sum `StdDevI + StdDevC` in ELT Beta simulation; (3) event-connected multi-region book-view mapping and independent non-100k permutation without spurious correlation; (4) `rp_keys_for(yelt)` resolution & metadata preservation across reshaper, calibrator, deal analytics, ILW, FX, retro, and YELT export; (5) explicit `FX_CONVERSION` DAG node + automatic `FX-2027-PLAN` conversion on `programme.currency != yelt.currency` with manifest lineage; (6) unified contract-fallback brokerage across Pricing Output, Dossier, Portfolio Rollup, Optimizer, Deal Analytics, and HTML/Excel tear-sheets; updated `docs/CONTRACTS.md` and added `backend/tests/test_math_audit_six_fixes.py`.
- Broke: nothing in existing tests (zero existing test files edited; ORM table count remains 50 and Alembic head remains 0008); passed two adversarial static reviews for Rust and Python/Excel (local host lacks `cargo` and `.venv` pytest — verify on CI upon push).
- Next: push to trigger full Rust + SQLite/Postgres pytest CI verification, then proceed to F-001 or owner-prioritized items.

## 2026-12-31 - F-027: simple password box on the website
- Did: the whole site (marketing page and workbench) now sits behind one password box; password 1023, text "Ask James for password", remembered in the browser after the first entry. Owner asked for this as a courtesy gate, not as security: the password is in the public source.
- Broke: nothing; 579 frontend tests and the type check pass, and the box was tried in a real browser (wrong password stays shut, right one opens and stays open after reload).
- Next: finish the gaps in the six math fixes (F-026, in progress on side branches), then F-001.

## 2027-01-01 - F-026: gaps in the six math fixes
- Did: closed the confirmed gaps in layer terms, calibration, region filters, currency, brokerage and cached results; fixed a start-up step that locked its own SQLite file; corrected 20 existing tests with the owner's OK; wrote `docs/KNOWN_ISSUES.md`.
- Broke: nothing found. Full backend run 2,171 passed, 3 failed: one test asks about "last year" and fails from 2027, two fail only after certain other tests leave deals behind (same on the earlier main).
- Next: the book-view repair (tails for deals with small side regions, catalogues with the year in the event id, slow uploads of regional deals) is on a side branch; then F-001.

## 2027-01-01 - F-026: fixes from the final reviews
- Did: the book-view repair; a new contract line now reaches its layers, their names and the money; every page follows a saved deal, blend or plan; a saved blend follows new layer terms; a save the book could not read back is refused.
- Broke: nothing. Full runs: 2,262 backend and 613 frontend tests passed. The reviewer confirmed the maths but has not passed step 3: a quoted deal with both a signed and an estimated line still shows two losses, which waits for the owner.
- Next: the owner's answer on that line, then changing a deal to or from ILW (`docs/KNOWN_ISSUES.md`), then F-001.

## 2027-01-01 - F-026: leftovers from the last review
- Did: a saved blend follows a hedge's new terms and a new loss table; a page that asked before a save was done asks again; graph, layer, uplift and renewal saves also refuse what the deal list cannot read; plain renewals hold collateral layer by layer.
- Broke: the first version ignored new terms asked for on a renewal; an existing test caught it and it was put right before `main`. Full runs: 2,267 backend and 619 frontend tests passed.
- Next: the owner's answer on quoted deals with a signed and an estimated line, then changing a deal to or from ILW, then F-001.

## 2027-01-01 - F-026: the Optimizer after a renewal
- Did: a late answer is now kept and asked for once more instead of dropped, and the deal-count check in the header acts once per difference (`frontend/src/utils/bookCountSync.ts`).
- Broke: the version before this left the Optimizer on "Loading deals" for up to 30 seconds after a renewal; the reviewer found it. In a real browser it now takes 3.3 seconds with one request.
- Next: the owner's answer on quoted deals with a signed and an estimated line, then changing a deal to or from ILW, then F-001.

## 2027-01-01 - F-026: one order for our line
- Did: an open deal uses its signed line, else the estimated one, else the written one (the owner's rule), in one function for every page. A 0% signed line counts as "not signed" until the deal is signed somewhere. New tests: `backend/tests/test_line_order.py`, `frontend/src/utils/ourShare.lineOrder.test.ts`.
- Broke: eight existing tests hold the old order or the old solver revision (8) and fail until the owner agrees to edit them: one in `test_variance_bridge.py`, five in `test_math_round3_n4.py`, one each in `test_technical_fund_settings.py` and `test_math_audit_batch2.py`. So this is on the working branch, not on `main`. With the proposed edits 2,289 backend tests passed; one solver test failed once on a busy machine and passes alone.
- Next: the owner's yes on those edits and the reviewer's verdict, then `main`, then changing a deal to or from ILW.

## 2027-01-01 - F-026: the same line everywhere
- Did: the business plan, the assistant, the exposure pages, the deal-level optimizer and open towers now ask the one rule. A line nobody stated is stored as "not signed yet", not as signed 100%. An unsigned layer beside a signed one uses its estimate, else its own written line. A layer signed at 0% cannot be bound. The owner agreed to the edits of eight existing tests.
- Broke: one existing test binds a deal that never had a line (`test_layer_no_loss_data.py::test_bind_warns_and_records_a_layer_bound_without_loss_data`). It fails until the owner agrees to give that test deal a signed line. Full run: 2,367 backend and 644 frontend tests passed; one test that counts background work failed on the busy machine and passes alone.
- Next: the second review, the owner's yes on that one test, then `main`.

## 2027-01-01 - F-026: line order, final
- Did: a renewal keeps the estimated line, open mixed towers have one premium everywhere, the submission review shows written, estimated and signed lines, and slips are read line by line in bounded time. The owner agreed to the bind test's signed line. The reviewer passed it at the fifth look. Full runs: 2,393 backend and 645 frontend tests passed.
- Broke: three first versions of the slip reading (slow on long spaces, lost long decimals, read "signed 100%" as our line); the reviewer found each before `main`. What is still open is in `docs/KNOWN_ISSUES.md`.
- Next: changing a deal to or from ILW gives wrong losses, then F-001.

## 2027-01-01 - math & logic audit 5caf43b (Rules 1-5 + C-01..C-10 / H-01..H-15)
- Did: fixed all verified Rust, backend, and frontend actuarial-math/logic defects from the 5caf43b audit and implemented all 5 owner rules (explicit 0% vs null signed line, `(trial_id, event_id)` multi-day occurrences + bit-62 repeat event IDs + `DateWindowFilter` `min_day`, Option 3A cross-vendor peak-event OEP/UNL pairing, annual vs multi-year deterministic replay reset, and reporting-currency USD `totalCapital` FX conversion); updated `docs/CONTRACTS.md`, `docs/KNOWN_ISSUES.md`, 24 owner-approved tests, and added `backend/tests/test_math_audit_5caf43b.py` + `frontend/src/utils/audit5caf43b.test.ts`.
- Broke: nothing in the frontend suite (full Vitest suite passing 100%); passed three parallel static reviews (Rust compiler & math, Python/pytest CI regression, and `.claude/agents/evaluator.md` QA review); ORM table count stays at 50 and Alembic head stays at `0008`.
- Next: verify full Rust + SQLite/Postgres pytest matrix on CI upon push, then continue with F-001 or owner-prioritized work.

## 2027-01-01 - F-026: unsigned lines read the same everywhere, 0% layers count in the deal line
- Did: a deal marked "not signed" now uses its estimated or written line in collateral and renewal history too, a cleared signed line goes back to "not signed", the deal line is weighted by limit over all layers, 0% ones included, and a replay with no layer linked to pricing says so. The reviewer passed it at the second look.
- Broke: my first version crashed when a signed line was cleared on a layer with a rate change, and used the estimate for collateral on signed layers after a premium edit; the reviewer found both. 60 existing backend tests still fail because they were written for older rules (71 before this change); they wait for the owner's yes.
- Next: the owner's yes on those tests, then `main`, then F-001.

## 2027-01-01 - F-026: the 60 old tests follow the current rules
- Did: the owner approved it; 16 test files now expect one storm per (year, event id), the new tie rule, the deal line over all layers and "not signed". Storm tests compare with plain references again instead of stopping early. `docs/CONTRACTS.md` no longer says two days are two storms.
- Broke: two updated tests were too weak at first (premium of an unsigned layer, reverse stress without premium); the reviewer found both and they now catch those faults.
- Next: `main` when the owner says so, then F-001. Reverse stress still counts no premium when it is typed only on the contract (`docs/KNOWN_ISSUES.md`).

## 2027-01-01 - F-026: closed-source build compiles again
- Did: rewrote one line in `backend/app/engine/optimizer.py` (`_highest_line`) that Cython cannot compile; same result. The reviewer passed it, with the last test fixes of the note above.
- Broke: that line, from the "not signed" change, made the closed-source build on `main` fail. The normal test suites cannot see this; run `backend/scripts/compile_appliance.py` on a copy before a push to `main`.
- Next: `main` when the owner says so, then reverse stress premium or F-001. Some code comments still say a storm is one day.
