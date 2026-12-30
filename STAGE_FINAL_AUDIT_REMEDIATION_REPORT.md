# Final Audit Remediation Report

Status: complete. A commit and push were created (see git log).

## Remediation

| Issue | Fix | Regression coverage |
|---|---|---|
| SPA fallback and asset mount | Preserved assets-only mounting and exact/prefix backend path classification; unknown API/static paths remain JSON or 404 without index fallback. | `tests/test_audit_remediation_final.py` SPA fallback cases |
| Auth singleton locking | Added RLock-protected lazy repository and service construction. | `tests/test_audit_remediation_final.py` singleton locking cases |
| Bearer challenge on 401 | Login and review anonymous failures use the shared Bearer challenge helper. | `tests/test_audit_remediation_final.py` WWW-Authenticate cases |
| Organisation route reach-through | Replaced direct route/service `_repo` access with `AuthService` lookup and rename helpers. | `tests/test_audit_remediation_final.py` organisation helper cases |
| Review unexpected failures | `_translate` logs only error type/count identifiers and returns generic 500. | `tests/test_audit_remediation_final.py` review logging cases |
| Exact review counts | Added count methods to abstract, in-memory, SQLite, scoped, and service review boundaries. | `tests/test_audit_remediation_final.py` exact count cases |
| Suspended organisation oracle | Existing membership/status resolution keeps missing and suspended organisations indistinguishable to unauthorized callers. | `tests/test_audit_remediation_final.py` suspended-org oracle case |
| Composite review FK integrity | Added migration v10 with composite meeting/review constraints and safe existing-row normalisation. | `tests/test_audit_remediation_final.py` migration cases; migration compatibility suites |
| Strict review sync cursors | Added canonical base64, canonical JSON, exact ISO date, and key-shape validation. | `tests/test_audit_remediation_final.py` cursor cases |
| Meeting-less reviewed-fact cleanup | Cleanup now discovers meeting-less records only for the fact being reconciled and removes inactive desired records. | `tests/test_audit_remediation_final.py` meeting-less cleanup case |
| Session/security-event retention | Conservatively retained existing in-memory/SQLite pruning implementations and configuration; added/verified bounded pruning coverage. | `tests/test_audit_remediation_final.py` retention cases |
| Eval honesty | Ran all four fake-provider dev/test runners, validated `banner` and report structure, and removed generated reports. | `tests/test_eval_dataset.py` and eval metric/report tests |
| Correction export and smoke script | Verified org-scoped export CLI and portable Stage 32 uvicorn smoke run. | Export `--help`; real Stage 32 smoke run |
| README, AGENTS, ruff policy | Corrected FastAPI badge/default quick-start, documented fact review, corrected formatting note, and documented eval lint coverage. | Documentation review |
| Evaluation workflow | Kept `RUN_LIVE_OPENAI_TESTS` because repository live tests and judge code read it; it is wired as an explicit opt-in. | Live-test code search |
| Landing CSS | Added a purpose note for restrained tonal gradients; no genuinely unused API wrapper was removed without evidence. | Landing/unit/E2E accessibility checks |
| OpenAI base URL (OPENAI_BASE_URL) | Extraction, NL, and embedding clients now honour `settings.openai_base_url` (default `https://api.openai.com/v1`), enabling OpenAI-compatible endpoints (OpenRouter, Ollama, LM Studio, vLLM). | `tests/test_openai_base_url.py` |

## Verification

| Gate | Result |
|---|---|
| Python lint | `python -m ruff check app scripts tests evals`: passed |
| Backend suite | `python -m pytest -q`: 1408 passed, 6 skipped |
| Frontend typecheck | `npm --prefix frontend run typecheck`: passed |
| Frontend unit tests | `npm --prefix frontend test`: 247 passed |
| Frontend build | `npm --prefix frontend run build`: passed |
| Browser E2E | `npm run test:e2e` from `frontend/`: 55 passed |
| Stage 32 smoke | Fresh database, bootstrap, login, worker, query, restart durability: passed |
| Fake extraction eval | Dev/test: plumbing-only, headline unavailable for extraction draft labels; reports validated before cleanup |
| Fake QA eval | Dev/test: plumbing-only, headline/diagnostics and citation validity reported; reports validated before cleanup |
