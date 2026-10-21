# ThreadLine — agent working notes

## Instruction Precedence

1. Actual repository behavior and backend contracts
2. ThreadLine product semantics and architecture
3. ThreadLine design system and project-wide rules
4. Task-specific implementation brief
5. Installed design/testing skills
6. Generic framework conventions

Skills are advisory implementation/design knowledge. They must NOT override ThreadLine's product semantics, backend contracts, design system, accessibility requirements, security rules, or architectural constraints.

## Evidence Grounding (Stage 37)

Extracted excerpts are model-generated *claims* about a transcript. ThreadLine
verifies every excerpt against the original transcript before trusting it.

- **Algorithm** — `app/extraction/grounding.py`. Pure, deterministic,
  standard-library only. `locate_excerpt(transcript, excerpt)` returns the
  span in the *original* transcript: `exact` first, then `normalized` (case,
  whitespace, quotation/dash variants, surrounding punctuation — with an index
  map back to original offsets), then `fuzzy` (`difflib` over deterministic
  line/sentence candidate windows). A repeated excerpt resolves to its
  **first** occurrence.
- **Enforcement** — `ExtractionService` is the single choke point. It grounds
  the output of *every* provider, so a provider can never bypass the policy.
- **Policy** — `EVIDENCE_GROUNDING_MODE=strict|flag` (default `strict`).
  `strict` drops an excerpt that cannot be located; `flag` keeps it for
  review with `grounded=false`. `EVIDENCE_FUZZY_THRESHOLD` (default `0.85`,
  valid range `0.5`–`1.0`) sets the fuzzy acceptance bar.
- **Provenance** — `Evidence` carries `transcript_start`, `transcript_end`,
  `match_type`, `match_score`, `speaker` and `grounded`. Records that predate
  grounding are labelled `match_type='legacy'` with null offsets and are
  never presented as verified.
- **Never** fabricate offsets, mark legacy evidence as verified, or log
  transcript or excerpt text. Grounding logs counts and match types only.

## Answer Integrity (Stage 38)

A generated answer is only presented as evidence-backed when its citations
actually refer to evidence that was supplied for that request.

- **One boundary** — `app/services/answer_integrity.py`. Every generated
  answer is validated there exactly once. The regular intent-routed path and
  the lexical fallback path both flow through it, so one policy governs both.
- **Allowed set** — the evidence IDs present in *that request's* context, and
  nothing else. An ID that exists elsewhere in the organisation, in another
  meeting, or in another tenant is invalid here: it was never supplied to the
  model. The allowed set is never widened to make an answer pass.
- **Withholding** — when the provider did not mark the response insufficient
  and no valid citation remains, the answer is withheld and replaced by
  `UNCITED_ANSWER_MESSAGE`; the retrieved evidence stays in the response.
  Invalid citation IDs are counted, never echoed.
- **Markers** — only tokens shaped like a ThreadLine evidence ID (12 lowercase
  hex characters) are treated as citation markers, so ordinary bracketed
  prose is never damaged.
- **Abstention reason** — optional, closed vocabulary on the answer:
  `no_evidence`, `unclear_intent`, `uncited_answer`,
  `provider_marked_insufficient`. Absent means "answered" or an abstention
  that does not fit the vocabulary (an unresolved entity, for example).
- **Privacy** — never log question text, answer text, transcript excerpts or
  evidence content. Only counts, reason codes and identifiers.

## Evaluation Harness (Stage 44)

`evals/` measures ThreadLine's AI behaviour instead of merely confirming that
the code runs. It sits outside `app/` on purpose: **no evaluation code is
imported by the backend, the frontend or the API.**

- **Pure metrics** — `evals/metrics.py`: token-set Jaccard, evidence-span
  IoU, deterministic greedy one-to-one matching, precision/recall/F1, field
  and null-handling accuracy, grounding classification. Every function is
  side-effect free, so the same inputs always give the same numbers.
- **Honest separation** — a report's `headline` block is computed from
  human-verified gold only; `diagnostics` holds the same computations over
  every label loaded, marked `DRAFT-LABEL DIAGNOSTIC — NOT A QUALITY METRIC`.
  With unverified labels the headline block is **empty** and the run reports
  `headline quality metrics: UNAVAILABLE`.
- **Grounding is measured before the filter** — the harness classifies the
  *raw* provider output with the production grounding module, so the Stage 37
  rejection filter cannot hide a hallucination.
- **One boundary** — the Q&A harness drives the real HTTP API, including the
  Stage 38 citation gate and the organisation-scoped repositories. Tenant
  isolation is never simulated by a side-channel evaluator.
- **No invented baselines** — `evals/baseline.json` is written by the
  maintainer from an archived **live** run. A missing baseline makes the
  regression comparison *not applicable*; it is never treated as a pass.
- **Runners** — `python -m evals.run_extraction --provider fake --split dev`
  and `python -m evals.run_qa --provider fake --split dev` (also `test`).
  A fake-provider run is labelled `PLUMBING ONLY — NOT A MODEL-QUALITY
  RESULT` and may never become a baseline.
- Lint covers `evals` as well: `python -m ruff check app scripts tests evals`.

## Fact Review (Stage 51)

Human-in-the-Loop review over the stored extraction facts.  The original
extraction is never modified: a review decision is recorded beside it, and
the evidence is immutable.

- **Domain** — `app/models/review.py`.  States: `proposed`, `confirmed`,
  `rejected`, `edited`.  A fact's identity is derived from the stored
  extraction content (`compute_fact_id`), so it is stable across repeated
  reads; the organisation is part of the identity.
- **Choke point** — `app/services/review_service.py` owns the state
  machine; `app/services/effective_facts_service.py` is the ONE place that
  produces policy-filtered effective facts.
- **Policy** — `INTELLIGENCE_INCLUDE=confirmed_and_proposed|confirmed_only`
  (default `confirmed_and_proposed`).  Rejected facts are never effective.
  Grounding stays authoritative: human review cannot make an ungrounded
  excerpt look verified.
- **Permissions** — `Permission.FACT_REVIEW`.  The grant table gives it to
  OWNER and ADMIN; MEMBER does not receive it.  Enforced at the API
  boundary, not in the client.
- **History** — append-only revisions in `fact_review_revisions`; the
  current state is `fact_reviews`.  Both are written in one transaction and
  guarded by an optimistic `revision_version` check.
- **Export** — `scripts/export_corrections.py` turns human decisions into
  evaluation material.  It never writes into `evals/data/gold/`, never
  marks a label verified, and never turns a rejection into a positive fact.

## Backend (`app/`)

- FastAPI + SQLite + Pydantic. Run the full suite:

  `python -m pytest` (everything, incl. security contract tests)

- Fast special-case runs that gate a stage:

  `python -m pytest tests/test_stage_24_security.py tests/test_frontend_contracts.py -q`

- Boot for manual QA:

  `python -m uvicorn app.main:app --port 8000`

- All API paths are versioned under `/api/v1`. Remote first-run is open
  (`/api/v1/auth/bootstrap`); after an owner exists the server is locked.

## Verified Baseline

Last verified: Stage 35.5 (baseline recovery) on Windows, Python 3.13.5 venv,
Node 22.13.1. Re-run these before claiming a stage is green; do not assume a
previous run's numbers still hold.

| Check | Command | Verified result |
|---|---|---|
| Backend suite | `python -m pytest -q` | 1002 passed, 4 skipped |
| Backend coverage | `python -m pytest -q --cov=app --cov-report=term` | 90% (8085 statements, 788 missed) |
| Frontend typecheck | `cd frontend && npx tsc --noEmit` | clean, exit 0 |
| Frontend unit tests | `cd frontend && npm test` | 216 passed (26 files) |
| Frontend build | `cd frontend && npm run build` | clean, exit 0 |
| Browser E2E | `cd frontend && npm run test:e2e` | 51 passed (Chromium) |
| Lint | `python -m ruff check app scripts tests evals` | clean, exit 0 |

Environment notes that affect how these commands run:

- `python` is not on PATH in this checkout. Use the repo venv interpreter
  directly: `.venv\Scripts\python.exe -m pytest -q` (Windows) or
  `.venv/bin/python -m pytest -q` (POSIX). The commands above assume an
  activated venv.
- Coverage needs `pytest-cov`, which is NOT in `requirements.txt` (it is a
  measurement tool, and adding it would pull a test dependency into the
  production image). Install it on demand: `pip install pytest-cov`.

## Lint Policy (Stage 36)

Python lint is enforced in CI by the `Lint (ruff)` job. The policy lives in
`ruff.toml` at the repository root — it is the single source of truth for
which rules apply.

- Pinned ruff version: **0.16.7**. CI installs it explicitly
  (`pip install ruff==0.16.7`); use the same version locally
  (`pip install ruff==0.16.7`) so local and CI results agree.
- Selected rules: `E9` (syntax/IO errors), `F` (pyflakes: unused
  imports/variables, redefinitions, undefined names), `B` (flake8-bugbear:
  missing exception chaining, `zip()` without `strict=`, blind excepts,
  mutable defaults).
- `B008` is ignored: FastAPI's `Depends(...)` defaults are the framework's
  documented dependency-injection idiom, not an accidental mutable default.
- The policy is deliberately small. Style, import ordering, modernization and
  formatting rules are intentionally NOT selected — they would require
  repository-wide churn for no correctness benefit.
- Standard local command: `python -m ruff check app scripts tests evals`.
- Ruff is not listed in `requirements.txt`: it is a development tool, not a
  runtime dependency, and adding it would install it into the production
  Docker image. The CI job installs it directly.
- `ruff format --check` is NOT part of the gate. It currently crashes (ruff
  0.16.7 panic, exit 101) on four files that contain stray lone-CR line
  endings: `app/models/correlation.py` (line 130), `app/schemas/correlation.py`
  (line 167), `app/services/correlation_service.py` (line 180),
  `tests/test_correlation.py` (lines 141, 289, 589, 744). Normalising those
  line endings resolves the crash. Formatting is out of scope until then.
- The venv runs Python 3.13.5 while CI pins 3.12. Both are supported; note
  the difference when a check behaves differently across environments.


## Frontend (`frontend/`)
- Vite + React 19 + TypeScript. All commands run inside `frontend/`.
  - Dev server: `npm run dev` (proxies `/api` and `/health` to backend on port 8000)
  - Typecheck: `npm run typecheck` (alias `npx tsc --noEmit`)
  - Unit/route tests: `npm test` (vitest, jsdom)
  - Production build: `npm run build` (typecheck + `vite build`)
- Tests: `src/**/*.test.{ts,tsx}`. No production mock data; integration-style
  route tests use `src/test/harness.tsx` to stub fetch against real backend
  contracts.
- The API client in `src/api/client.ts` is the only place that calls fetch.

## Process conventions
- Verify a stage with the typecheck + `npm test` / `pytest` that gated it, then
  write a `STAGE_NN_FINAL_REPORT.md` at the repo root, commit, and push only
  when the user asks.
- Never stage or commit unrelated files.

## ThreadLine Product Truth

ThreadLine is currently:
- a modular monolith
- FastAPI backend
- React + TypeScript frontend
- durable SQLite source of truth
- tenant-scoped repository architecture
- durable background jobs
- process-local worker
- deterministic domain intelligence
- semantic retrieval
- natural-language query
- evidence-backed intelligence
- proactive intelligence scanning
- single-node deployment

Do not describe ThreadLine as microservices, cloud-native distributed system, horizontally scalable, Kubernetes-based, Redis-based, Kafka-based, or graph-database based unless those things actually exist in the repository later.

## Source-of-Truth Rule

The repository is the source of truth.
Agents must inspect existing implementation before proposing or inventing features.

Never invent:
- backend fields
- endpoints
- API responses
- entity types
- intelligence semantics
- causal relationships
- evidence
- metrics
- permissions
- product capabilities

Semantic similarity does not establish identity, dependency, or causation.
LLM output does not become organisational truth merely because a model generated it.

## Design System Rules

ThreadLine should feel:
- calm
- intelligent
- precise
- warm
- editorial
- trustworthy
- human
- technically credible

Prefer:
- strong typography
- deliberate whitespace
- clear hierarchy
- restrained color
- subtle borders
- controlled elevation
- custom SVG
- meaningful diagrams
- purposeful interaction
- refined motion

Avoid:
- generic AI SaaS styling
- excessive gradients
- purple/blue AI gradients
- glassmorphism
- decorative blobs
- neon effects
- fake dashboard decoration
- excessive rounded containers
- stock AI illustrations
- generic robot imagery
- gradient headlines
- excessive eyebrow labels
- arrow-suffixed CTA text
- decorative metric cards
- unnecessary animation

## No Emojis

ThreadLine does not use emojis in product UI, product copy, documentation,
README files, marketing pages, or generated interface content unless the user
explicitly requests emojis for a specific task.

This applies especially to:

- README
- AGENTS.md
- design documentation
- product copy
- UI text
- landing-page content

Use SVG, typography, CSS, layout, diagrams, and normal text for visual
communication instead.

Do not use emoji characters as decorative bullets or headings.

## Typography Rules

- use a consistent type hierarchy
- body text should remain comfortably readable
- avoid overly wide text blocks
- target approximately 65–75 characters for long-form reading text
- use restrained heading sizes
- do not use enormous hero typography merely for visual impact

Use 1.25 / 1.333 as the default typographic-ratio reference when constructing scales. These are guidelines, not absolute mathematical constraints. Deliberate exceptions are allowed when they improve hierarchy or responsiveness.

## Spacing Rules

Use an 8px base spacing rhythm for new design work.
Prefer values derived from the system. Do not introduce arbitrary spacing everywhere.
Existing ThreadLine spacing tokens remain authoritative. If the existing implementation already uses a tokenized system, reuse it instead of creating a parallel spacing scale.

## Accessibility Rules

Permanent minimum:
- WCAG-oriented contrast
- 4.5:1 minimum for normal text
- visible keyboard focus
- semantic HTML
- real links/buttons
- accessible forms
- meaningful headings
- color is never the sole carrier of meaning
- reduced-motion support where animation exists

Use the existing ThreadLine accessibility standards. Do not add ARIA just to satisfy a checker when native semantics are sufficient.

## Motion Rules

Motion is allowed and encouraged when it communicates: connection, chronology, evidence, discovery, transformation, continuity.

Good motion:
- SVG line drawing
- node reveal
- subtle section reveal
- small scale/opacity changes
- evidence tracing
- intentional hover state
- restrained scroll choreography

Bad motion:
- constant floating
- excessive bounce
- animated gradients
- particle fields
- cursor trails
- aggressive parallax
- endless pulsing
- animation for decoration alone

Every animation should have a reason. Respect prefers-reduced-motion.

## Landing-Page-Specific Visual Principle

The future ThreadLine landing page should use: HIGH CRAFT + LOW NOISE.

The page may contain:
- custom SVG
- subtle animation
- product illustrations
- real screenshots
- visual storytelling
- diagrams
- timeline motifs

But visual effects should explain ThreadLine.
The recurring visual metaphor is:
Meeting → Observation → Entity → Memory → Change → Intelligence → Evidence → Follow-up

The thread itself can become part of ThreadLine's visual identity.

## Anti-AI-Slop Rule

The project must avoid looking like a generic AI-generated website.

Reject designs that rely on:
- giant gradients
- floating cards everywhere
- fake glass panels
- generic "AI" blobs
- stock corporate photography
- random 3D objects
- excessive pills
- repeated card grids
- huge meaningless statistics
- buzzword-heavy copy
- visual effects without product meaning

Prefer:
- specificity
- restraint
- visual continuity
- editorial composition
- authentic product UI
- custom diagrams
- real product concepts
- meaningful interaction

## UX Pro Max Role

UI/UX Pro Max may be used for:
- design exploration
- typography
- layout
- visual hierarchy
- interaction ideas
- UX heuristics
- responsive recommendations

But existing ThreadLine design tokens and product semantics remain authoritative.

## Frontend-Design Role

The frontend-design skill may be used for:
- frontend composition
- visual craftsmanship
- anti-template design
- subject-specific visual language
- component design
- polished UI implementation

It must not override:
- ThreadLine architecture
- existing design tokens
- accessibility rules
- product semantics
- backend contracts

## Webapp-Testing Role

The webapp-testing skill may be used for:
- browser automation
- E2E testing
- interaction testing
- responsive checks
- accessibility checks
- console/network checks
- screenshots

Do not use browser tests to justify fabricated product behavior. Tests must verify actual behavior.

## Real Data Rule

Production UI must not use permanent fake data.
Illustrative content is allowed in clearly identified marketing contexts, such as a landing page.
When examples are illustrative, do not make them appear to be real tenant data, real customer metrics, or real evidence.

## Security Rule

Frontend permissions are display hints only. Backend authorization is authoritative.
Never implement a frontend-only security boundary.

Never log:
- passwords
- session tokens
- API keys
- authorization headers
- private transcripts
- sensitive evidence

## Performance Rule

Prefer:
- existing dependencies
- CSS
- SVG
- lightweight browser APIs
- existing React Query architecture

Avoid adding large libraries merely for visual effects.
Do not add Three.js, GSAP, Lottie, or particle libraries unless there is a strong repository-specific reason and the user explicitly approves scope expansion.

## Code Quality Rule

Prefer:
- small cohesive components
- clear responsibility boundaries
- typed interfaces
- existing abstractions
- reuse over duplication

Do not perform massive refactors without a clear reason. Do not solve cosmetic issues by rewriting working architecture.

## Testing Rule

Every meaningful new feature should have appropriate coverage.

Prefer:
- unit tests for deterministic logic
- integration tests for API/data flow
- Playwright for critical user journeys
- accessibility testing where applicable

Never inflate test counts with meaningless assertions.

## Documentation Rule

- Root README: concise public-facing product/engineering introduction.
- AGENTS.md: project-wide implementation and design rules.
- DEPLOYMENT.md: deployment/operator instructions.
- Stage reports: historical implementation records.

Do not turn README into a stage history dump.

## Git Rule

Do not commit, push, or tag unless the user explicitly requests it.
Never claim a commit or push happened unless it actually happened.