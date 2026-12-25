# AGENTS.md - a map, not a manual
# Read by Claude Code (through CLAUDE.md) and by Grok Build (directly).

## Start of every session
1. Read the HARNESS lines at the top of your context. No HARNESS lines? Run: python3 .harness/check.py --status
2. Run ./init.sh. If it fails, fixing it is the job for this session.
3. Pick ONE failing feature from .harness/features.json. Only that one.

## While you work
- Prove a feature with: python3 .harness/verify.py. Only that script marks it passing.
- Never edit an existing test under backend/tests/ or an existing frontend *.test.ts / *.test.tsx file. If a test looks wrong, stop and say so.
- In features.json you may only add features. Never remove one or reword one.
- Do not change application code unless the current feature requires it.

## Before you stop
- Hand the feature to a reviewer subagent with the prompt in .claude/agents/evaluator.md.
- Add 3 lines to .harness/progress.md: what you did, what broke, what is next.
- Commit everything. The message names the feature id.
- Run python3 .harness/check.py. You are done when it prints SHIFT OK.

## Where things are
- README.md local install, start, and test commands
- docs/CONTRACTS.md canonical enums, schemas, currency, lineage, and DAG rules
- engine/ Rust PyO3 + Rayon simulation kernel
- backend/ FastAPI API, solver, exposure, and pytest suite
- frontend/ React workbench on Vite
- .cursor/agents/work-checker.md review checklist for engine, backend, and frontend
