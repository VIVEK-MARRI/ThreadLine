# Stage 36 Final Report — Ruff Configuration, Targeted Cleanup, CI Lint Gate

Goal: establish a small, explicit, reproducible lint policy for Python code,
fix every finding under that policy without blanket suppressions, and enforce
the policy in CI. One stage only. Nothing was committed, pushed, tagged, or
deployed.

## 1. Initial repository state

| Item | Value |
|---|---|
| Repository root | `C:\vivek\ThreadLine` |
| Branch | `main` |
| HEAD at start | `2bcccd4073d411e0c72629d2daf4469f6d70fde6` (`2bcccd4`) |
| Pre-existing uncommitted work | `M AGENTS.md`, `M README.md`, `?? STAGE_35_5_FINAL_REPORT.md` (Stage 35.5, intentional, preserved) |
| Ruff installed | 0.16.7 in the repo venv (not in `requirements.txt`) |
| Ruff configuration | none — no `ruff.toml`, `.ruff.toml`, or `pyproject.toml` anywhere |
| Python / Node | 3.13.5 venv (`python` not on PATH) / 22.13.1 |

The Stage 35.5 work was recorded before any edit (patch saved to
`$TEMP/tl-prior-work.patch`, SHA-256 `CA270AFC879CF6232F61738507C851B5E74E0A6C1948DBB4D1E31FF75C4C67BC`)
and verified again at the end of this stage.

## 2. Pre-edit plan (as published before editing)

1. `ruff.toml` (new) — the targeted policy
2. `.github/workflows/ci.yml` — new isolated `lint` job, pinned `ruff==0.16.7`
3. `app/api/auth.py`, `app/api/entities.py`, `app/api/organisations.py`,
   `app/api/attention.py`, `app/api/jobs.py` — F811 / F401 / B904
4. `app/providers/`, `app/schemas/`, `app/models/`, `app/repositories/`,
   `app/services/`, `app/dependency_extraction/`, `app/entity_resolution/` — F401 / B904 / B905 / B007
5. `scripts/stage32_smoke.py` — F401
6. `tests/*.py` — F401 / F841 / B905 / B017 / F811 / F541
7. `AGENTS.md`, `README.md` — additive documentation of the policy
8. `STAGE_36_FINAL_REPORT.md` (new) — this report

Explicitly out of scope: `pyproject.toml`, dependency-manifest changes,
unrelated refactors, reformatting, and the `ruff format` gate.

## 3. Ruff version, rules, and rationale

- **Pinned version: 0.16.7** — the same version that produced the Stage 35.5
  baseline, so the pre-edit and post-edit numbers are directly comparable.
  CI installs it explicitly with `pip install ruff==0.16.7`; the same pin is
  documented for local use.
- **Selected rules: `E9`, `F`, `B`**
  - `E9` — syntax and IO errors that break execution.
  - `F` — pyflakes: unused imports and variables, redefinitions, undefined names.
  - `B` — flake8-bugbear: missing exception chaining, `zip()` without
    `strict=`, blind excepts, mutable defaults.
- **Ignored: `B008` only** — FastAPI's `Depends(...)` defaults are the
  framework's documented dependency-injection idiom, not an accidental mutable
  default. The ignore carries a comment explaining exactly that.
- **Deliberately not selected:** import ordering (`I`), modernisation (`UP`),
  style (`SIM`), security (`S`), and every other rule family. Selecting them
  would mean repository-wide churn for no correctness benefit, which is the
  opposite of a small explicit policy.
- **No per-file ignores** were needed. Every finding in the selected set was
  fixed at its source, so no exception had to be justified.
- **No blanket suppression.** No `# noqa` was added anywhere, and no rule was
  silenced to make a count look green. The one pre-existing `# noqa: ANN` in
  `tests/test_extraction.py:413` was left untouched — it targets a rule that
  is not in the policy, so it suppresses nothing here.

Standard local command (also the CI command):

```
python -m ruff check app scripts tests
```

## 4. Initial targeted finding counts

The pre-edit run used exactly the command named in the brief:

```
ruff check app scripts tests --select E9,F,B --ignore B008
```

Result: **163 findings** (exit 1).

| Rule | Count | Category |
|---|---|---|
| F401 | 96 | unused import |
| B904 | 30 | raise without `from` inside `except` |
| F841 | 22 | unused local variable |
| B905 | 7 | `zip()` without explicit `strict=` |
| F811 | 4 | redefinition while unused |
| B017 | 2 | blind `pytest.raises(Exception)` |
| F541 | 1 | f-string without placeholders |
| B007 | 1 | unused loop control variable |

These are the numbers under the **targeted policy**, not the 1,041 findings
reported by the unpinned default rule set in Stage 35.5. The two are not
comparable: the 1,041 figure came from ruff 0.16.7's broad built-in defaults
with no repository configuration, which is precisely what this stage replaced.

Final state: **0 findings, exit 0.**

## 5. Fixes applied

### F401 — unused imports (96)

Every unused import was inspected before removal. Findings:

- 66 in `tests/`, 24 in `app/`, 1 in `scripts/`.
- All were named-symbol imports (`from x import Y`) with no registration side
  effect. `app.main` already imports `app.api.query`, so removing the unused
  alias in `tests/test_stage_34_part_f.py` does not change module load order.
- `app/schemas/actions.py` imported `ActionType` / `ActionPriority` but
  defines its own `ActionTypeSchema` / `ActionPrioritySchema`; nothing imports
  the enums from that module, so the import was dead. The now-misleading
  "Re-exported enums for API schema use" comment above it was removed with it.
- `app/api/entities.py` had three dead *local* imports (`EntityCandidate`,
  `ScoredEntityCandidate`, `EntityImpact`) inside response-mapping helpers
  that build `*Schema` objects instead. `app.models.entity` was already
  imported at module level, so the local imports were both unused and
  redundant.
- One import is a deliberate re-export and was left alone:
  `app/api/auth.py:42` `from app.auth.passwords import hash_token` already
  carries an explicit `# noqa: F401` with a reason.

### B904 — exception chaining (30)

Applied `raise ... from <cause>` at every site. HTTP status codes and
response bodies are unchanged: the existing `detail=str(exc)` strings are
untouched, and `__cause__` is not serialised into responses.

- 26 sites in `app/api/auth.py` and `app/api/organisations.py` convert a
  domain error to an `HTTPException` — now chained with `from exc`.
- 4 sites in `app/providers/openai_embedding_provider.py` — now `from e` /
  `from exc`.
- The three generic-401 handlers in `app/api/auth.py` originally used
  `except InvalidCredentialsError:` with no binding. They were changed to
  `except InvalidCredentialsError as exc:` and chained with `from exc`, so
  the cause survives in server logs while the client still receives only the
  generic `"invalid or expired session"` message. `from None` was used
  nowhere in the final result.

### B905 — `zip()` strictness (7)

`strict=True` was added only after confirming an equal-length invariant at
each site:

- `app/repositories/semantic_index_repository.py:26` and
  `app/services/semantic_evidence_retrieval_service.py:92` both return early
  when `len(vec_a) != len(vec_b)`, so lengths are equal at the `zip()`.
- The five test sites each assert `len(A) == len(B)` on the line immediately
  before the `zip()`.

### F811 — redefinitions (4)

- `app/api/auth.py`: a function-local `from app.auth.service import
  RateLimitedError` shadowed the module-level import. The module-level import
  was restored to use and the local one removed, so the name resolves once.
- `app/api/entities.py`: two different route handlers were both named
  `get_entity_timeline` — `GET /{entity_id}/timeline` (unified) and
  `GET /{entity_id}/temporal` (temporal lifecycle). Both are registered by
  their decorators before the shadowing, so routing, paths, methods,
  dependencies and response models were never affected. The second handler
  was renamed to `get_entity_temporal_timeline`, which also matches its
  `/{entity_id}/temporal` path. No reference to either name exists outside
  the module, and no test or frontend code depends on the generated
  `operationId`.
- `tests/test_stage_23_4_hardening.py`: two function-local
  `BackgroundJobType` imports shadowed the module-level one; the locals were
  removed.

### F841 — unused locals (22)

Each was read in context before deciding between removal and de-binding:

- **De-bound, call kept (9)** — the call has an intended side effect:
  `register_mention`, `ingest_meeting`, `claim`, `enqueue`, `clock.advance`,
  `_wait_for_succeeded`. The binding was removed; the call remains.
- **Line removed (13)** — pure computations or side-effect-free constructors
  that nothing observed (`severities`, `entity_ids`, `meeting_id_holder`,
  `e_m`, `entity_repo`, `t`, `failed_index`, `scheduler`, `seeded_calls`,
  `entity_ids_new`, `searcher`, and the `order` / `jobs` locals that only
  existed to feed the removed lines).
- Deleting those lines unmasked four further findings that had been hidden
  behind them (`order`, `jobs`, a second vestigial `t`, and an unused local
  import). Those were resolved in a second pass rather than left failing.
- One case is worth recording honestly:
  `tests/test_stage_23_3_final.py` contained a comment claiming "Corpus-wide
  search still sees existing evidence" above a `searcher` object that was
  never used, i.e. a documented-but-unasserted expectation. The dead
  construction and its unused import were removed. **No new assertion was
  written** — the test would have required retaining and re-hydrating the
  whole seeded corpus, which is a test-design change beyond a lint cleanup.
  The gap is disclosed here rather than papered over.

### B017 — blind exception assertions (2)

- `tests/test_stage_23_3_audit.py`: `pytest.raises(Exception)` around
  `Settings(**{field: value})` for invalid configuration values. `Settings` is
  a pydantic model whose constraints are enforced by field validators, so the
  precise type is `pydantic.ValidationError`.
- `tests/test_temporal.py`: `pytest.raises(Exception)` around mutating a
  frozen dataclass; the existing comment already named the type. It now
  asserts `dataclasses.FrozenInstanceError`.

### F541 / B007 (2)

- `tests/test_stage_23_3_audit.py`: dropped the useless `f` prefix from an
  f-string with no placeholders.
- `app/services/query_entity_resolver.py`: the tuple element `form` was
  unused in the loop body; it is now `_form`, keeping the tuple shape
  (entity_id, canonical_name, form) intact.

## 6. Proof the gate rejects a violation

A uniquely named temporary probe was created, used, and deleted. No
pre-existing file was modified or removed.

1. `tests/zz_stage36_lint_probe.py` did not exist before the check
   (`Test-Path` → `False`).
2. The probe contained exactly one deliberate violation — an unused `import os`.
3. `ruff check app scripts tests` reported it and exited non-zero:

   ```
   F401 [*] `os` imported but unused
    --> tests\zz_stage36_lint_probe.py:3:8
   Found 1 error.
   ```

   Exit code: **1** (the same non-zero code a CI job will fail on).
4. The probe file was then deleted with `Remove-Item -LiteralPath` against that
   exact path. `Test-Path` → `False`.
5. `ruff check app scripts tests` → `All checks passed!`, exit **0**.
6. A repository-wide search for leftover probe files found only the
   pre-existing `frontend/src/test/search-probe.test.tsx`, which was not
   created, modified, or removed by this stage.

## 7. CI implementation

`.github/workflows/ci.yml` gains one new job, inserted between the existing
backend and browser jobs:

```yaml
  lint:
    name: Lint (ruff)
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
          cache: pip
      - name: Install pinned ruff
        run: pip install ruff==0.16.7
      - name: Ruff check (app scripts tests)
        run: ruff check app scripts tests
```

- The pinned version is installed explicitly, so CI and local runs agree.
- The command uses the repository configuration in `ruff.toml` and the same
  path list as the local command.
- A non-zero exit fails the job — demonstrated above with exit code 1.
- It follows the workflow's existing conventions: `actions/checkout@v4`,
  `actions/setup-python@v5`, `python-version: "3.12"`, `cache: pip`.
- The existing `Frontend`, `Backend` and `Browser (Chromium)` jobs are
  untouched, including the browser job's `needs: [frontend, backend]`. The
  lint job is independent and does not alter their behaviour.
- **No format-check gate was added.** `ruff format --check` is out of scope
  for this stage and still crashes; see §10.

## 8. Verification results

| Check | Command | Result |
|---|---|---|
| Lint | `python -m ruff check app scripts tests` | **All checks passed!**, exit 0 |
| Ruff version | `python -m ruff --version` | `ruff 0.16.7` |
| Backend suite | `.venv\Scripts\python.exe -m pytest -q` | **1002 passed, 4 skipped** in 119.46s — identical to the Stage 35.5 baseline |
| Frontend typecheck | `npx tsc --noEmit` | exit 0 |
| Frontend unit tests | `npm test` | **216 passed** (26 files) — identical to baseline |
| Frontend build | `npm run build` | exit 0, built in 1.20s |
| Browser E2E | `npm run test:e2e` | **51 passed** in 1.1m — identical to baseline |

No test was weakened, deleted, or skipped by this stage. The four skipped
backend tests are the same four that were skipped before it.

Not run in this stage (unchanged from Stage 35.5 and out of scope): live
OpenAI provider tests, which require `RUN_LIVE_OPENAI_TESTS=true` and a real
`OPENAI_API_KEY`; no live-provider CI job exists by design.

## 9. Files changed

| Area | Files | Change |
|---|---|---|
| Policy | `ruff.toml` | **new** — the selected rules, the single justified ignore, and the pinned version |
| CI | `.github/workflows/ci.yml` | one new isolated `lint` job |
| Docs | `AGENTS.md`, `README.md` | additive: lint policy section, pinned version, corrected lint command, updated lint row in the baseline table |
| Application | 26 files under `app/`, 1 under `scripts/` | lint fixes only (see §5) — no behaviour change |
| Tests | 38 files under `tests/` | lint fixes only — no assertion weakened |
| Report | `STAGE_36_FINAL_REPORT.md` | **new** — this report |

Totals: **68 files changed, 166 insertions(+), 162 deletions(-)** plus two new
untracked files (`ruff.toml`, this report).

Two incidents occurred during the work and are recorded for transparency:

1. An editor-level string replacement re-indented two blocks (a `try` block
   in `app/providers/openai_embedding_provider.py` and a handler in
   `app/api/auth.py`), producing a syntax error. Both were detected
   immediately by `ruff`/`py_compile` and restored to their original
   indentation with byte-exact replacements. Final diffs for both files were
   re-inspected line by line and contain only the intended `from exc` /
   `from e` additions and the intended import removals.
2. A first attempt at the bulk B904 transformation aborted on a multi-line
   `raise` statement without writing any file; it was rewritten to balance
   parentheses and then verified against ruff's own JSON output.

## 10. Known limitations

- **`ruff format --check` still crashes** (ruff 0.16.7 panic, exit 101) on
  `app/models/correlation.py` (line 130), `app/schemas/correlation.py` (line
  167), `app/services/correlation_service.py` (line 180) and
  `tests/test_correlation.py` (lines 141, 289, 589, 744). Cause: seven stray
  lone-CR line endings in otherwise-LF files. This is **not** fixed in this
  stage — normalising them touches application and test source for formatting
  reasons only, which is explicitly out of scope, and no format gate was
  added. The cause and the fix are recorded in `AGENTS.md`.
- **Lint covers `app`, `scripts` and `tests` only.** The repository has no
  other Python source outside those directories, so the path list matches the
  brief exactly and was not adapted.
- **Ruff is not in `requirements.txt`.** It is a development tool; adding it
  would install it into the production Docker image, which installs that
  file. The CI job installs the pinned version directly and `AGENTS.md`
  documents the local install command.
- **The lint result depends on the pinned ruff version.** The policy is
  narrow enough that it is stable in practice, but a future ruff release
  could add rules to the selected families. The pin in CI and in
  `AGENTS.md` makes that a deliberate decision rather than a surprise.
- **One pre-existing invalid `# noqa: ANN` directive** in
  `tests/test_extraction.py:413` makes ruff print a warning about that
  directive. It suppresses no rule in the current policy and was left
  untouched rather than silently reformatted.
- **`tests/test_stage_23_3_final.py` retains a documented-but-unasserted
  expectation** about corpus-wide search (see §5, F841).

## 11. Intentionally unclaimed

No capability, metric, endpoint or behaviour was added or implied. The stage
changed lint configuration, lint defects, CI, and documentation only.

## 12. Prior user changes preserved

- `STAGE_35_5_FINAL_REPORT.md` — present and **not modified** by this stage
  (SHA-256 `0ED69DB8A1B88B3008EFD9695249E34FACB45E40744F2C852C477271D895C84F`).
- The Stage 35.5 additions to `AGENTS.md` are all still present: the
  `## Verified Baseline` section, the backend/coverage/frontend/E2E rows
  (`1002 passed, 4 skipped`, `90% (8085 statements, 788 missed)`,
  `216 passed (26 files)`, `51 passed (Chromium)`), the "`python` is not on
  PATH" note and the `pytest-cov` note.
- The Stage 35.5 additions to `README.md` are all still present: the coverage
  command block and the `--cov=app --cov-report=term` line.
- Two Stage 35.5 lines were **intentionally updated** because they documented
  the pre-Stage-36 state and would otherwise be false: the baseline table's
  lint row (now `clean, exit 0` with the new command) and the "Ruff is NOT in
  `requirements.txt` and NOT run in CI" bullet, which is superseded by the new
  `## Lint Policy (Stage 36)` section. No other Stage 35.5 content was
  changed.
- No unrelated user change was removed. No temporary probe or unexpected
  generated file remains.
- No application change is included beyond the targeted lint fixes.

## 13. Final Git state

`git status --short --untracked-files=all` — 68 modified files (2
documentation, 1 CI, 26 application, 1 script, 38 test) plus three untracked
files:

```
?? STAGE_35_5_FINAL_REPORT.md
?? STAGE_36_FINAL_REPORT.md
?? ruff.toml
```

`git diff --stat`:

```
 68 files changed, 166 insertions(+), 162 deletions(-)
```

`git diff --cached --stat` — **empty** (nothing staged).

```
 git status --short --untracked-files=all
 M .github/workflows/ci.yml
 M AGENTS.md
 M README.md
 M app/api/attention.py
 M app/api/auth.py
 M app/api/entities.py
 M app/api/jobs.py
 M app/api/organisations.py
 M app/dependency_extraction/keyword_extractor.py
 M app/entity_resolution/lexical_candidate_scorer.py
 M app/models/dependency.py
 M app/models/natural_language.py
 M app/providers/fake_embedding_provider.py
 M app/providers/fake_provider.py
 M app/providers/openai_embedding_provider.py
 M app/providers/openai_provider.py
 M app/repositories/background_job_repository.py
 M app/repositories/semantic_index_repository.py
 M app/schemas/actions.py
 M app/schemas/query.py
 M app/services/action_recommendation_service.py
 M app/services/attention_service.py
 M app/services/dependency_graph_service.py
 M app/services/evidence_retrieval_service.py
 M app/services/extraction_service.py
 M app/services/hybrid_evidence_retrieval_service.py
 M app/services/insight_service.py
 M app/services/query_entity_resolver.py
 M app/services/semantic_evidence_retrieval_service.py
 M scripts/stage32_smoke.py
 M tests/test_attention.py
 M tests/test_background_worker.py
 M tests/test_candidates.py
 M tests/test_changes.py
 M tests/test_changes_hardening.py
 M tests/test_correlation.py
 M tests/test_dependency_extraction.py
 M tests/test_dependency_impact.py
 M tests/test_dependency_relationships.py
 M tests/test_dependency_resolution.py
 M tests/test_entities.py
 M tests/test_extraction.py
 M tests/test_hybrid_retrieval.py
 M tests/test_impact.py
 M tests/test_ingestion_persistence.py
 M tests/test_insights.py
 M tests/test_job_recovery.py
 M tests/test_memory.py
 M tests/test_natural_language.py
 M tests/test_natural_language_hardening.py
 M tests/test_persistent_mentions.py
 M tests/test_pipeline_correctness.py
 M tests/test_portfolio.py
 M tests/test_relationships.py
 M tests/test_resolution.py
 M tests/test_scoring.py
 M tests/test_semantic_index_persistence.py
 M tests/test_semantic_indexing_service.py
 M tests/test_stage_23_3_audit.py
 M tests/test_stage_23_3_final.py
 M tests/test_stage_23_3_final_e2e.py
 M tests/test_stage_23_3_worker_safety.py
 M tests/test_stage_23_4_hardening.py
 M tests/test_stage_34_part_e.py
 M tests/test_stage_34_part_f.py
 M tests/test_stage_34_part_g.py
 M tests/test_stage_34_part_h.py
 M tests/test_temporal.py
?? STAGE_35_5_FINAL_REPORT.md
?? STAGE_36_FINAL_REPORT.md
?? ruff.toml
```

HEAD remains `2bcccd4073d411e0c72629d2daf4469f6d70fde6`. Nothing was staged,
committed, pushed, tagged, deployed, reset, restored, or cleaned. No Stage 37
or later work was started.
