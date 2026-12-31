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
