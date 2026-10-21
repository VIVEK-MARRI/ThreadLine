# Stage 35.5 — Baseline Recovery (Final Report)

Goal: establish the real, reproducible development baseline for the current
checkout. No application behaviour changed. No dependency manifest, lockfile,
CI file, or test was modified. Nothing was committed, pushed, tagged, or
deployed.

## 1. Repository and starting state

| Item | Value |
|---|---|
| Repository root | `C:\vivek\ThreadLine` (`git rev-parse --show-toplevel`) |
| Branch | `main`, tracking `origin/main`, in sync at `2bcccd4` |
| Working tree at start | **clean** — `git status --porcelain` empty |
| Uncommitted user work | none to preserve; nothing was stashed, reset, or reverted |
| Python (venv) | 3.13.5 — `python` is **not on PATH**; use `.venv\Scripts\python.exe` |
| Node / npm | 22.13.1 / 10.9.2 |
| Backend manifest | `requirements.txt` (no lockfile) |
| Frontend manifest | `frontend/package.json` + `frontend/package-lock.json` (lockfile present) |
| CI | `.github/workflows/ci.yml` — Frontend, Backend, Browser (Chromium) jobs |
| Config files | **no** `pyproject.toml`, `pytest.ini`, `setup.cfg`, `ruff.toml`, `.coveragerc` anywhere in the repo |

Toolchain present in the venv but absent from `requirements.txt`: `ruff==0.16.7`.
Absent from the venv at start: `coverage`, `pytest-cov`.

## 2. Files changed, and why

| File | Change | Reason |
|---|---|---|
| `AGENTS.md` | **Added** a "Verified Baseline" section (table of commands + verified results, and an "Environment notes" list of environment-specific caveats) | Agents were previously told `python -m pytest`, which fails in this checkout because `python` is not on PATH; and nothing recorded the ruff/coverage reality. All pre-existing rules are unchanged — the new section is purely additive. |
| `README.md` | Added the coverage, lint, and "what CI actually runs" notes to the **Testing** section | Ruff was listed in the tech-stack table with no documented command, and the coverage figure was not reproducible because no command was given. |
| `STAGE_35_5_FINAL_REPORT.md` | New file (this report) | The process convention in `AGENTS.md` requires a stage report at the repo root. |

Deliberately **not** changed:

- `requirements.txt` — adding `pytest-cov` would pull a test-only dependency
  into the production Docker image (the `Dockerfile` installs this file).
- `frontend/package-lock.json`, `frontend/package.json` — no dependency change
  was needed; the lockfile is intact and `npm ci` was not required.
- `.github/workflows/ci.yml` — CI was verified as-is, not modified.
- All `app/`, `tests/`, and `frontend/src/` source — see §5 and §6. Fixing the
  lint findings and the formatter crash would require rewriting application and
  test source, which this stage explicitly forbids.

Environment-only change (not a repository change): `pytest-cov==7.1.0` and
`coverage==7.16.2` were installed into the local `.venv` to make the previously
reported coverage metric measurable. No manifest was edited.

## 3. Commands run and actual results

### Backend — PASS

| Command | Result |
|---|---|
| `.venv\Scripts\python.exe -m pytest -q` | **1002 passed, 4 skipped** in 175.61s — exit 0 |
| `.venv\Scripts\python.exe -m pytest tests/test_stage_24_security.py tests/test_frontend_contracts.py -q` | **32 passed** in 61.79s — exit 0 |
| `.venv\Scripts\python.exe -m pytest -q --cov=app --cov-report=term` | **1002 passed, 4 skipped**, coverage **90%** (8085 statements, 788 missed) — exit 0 |

The previously reported backend figures reproduce exactly.

### Frontend — PASS

| Command | Result |
|---|---|
| `npx tsc --noEmit` | exit 0, no diagnostics |
| `npm test` | **216 passed** across 26 files, 93.93s — exit 0 |
| `npm run build` | exit 0 — `tsc --noEmit && vite build`, 279ms build; landing chunk 29.02 kB (7.60 kB gzip) |

### Browser E2E — PASS

| Command | Result |
|---|---|
| `npm run test:e2e` (build + Playwright) | **51 passed** in 1.2m — exit 0 |

Runs against the real FastAPI backend and the production `vite preview` build
with Chromium; axe, overflow, console/network, mobile-menu and reduced-motion
checks all included.

### Ruff lint — FAIL (known, version-dependent, not fixed here)

| Command | Result |
|---|---|
| `python -m ruff check .` | **1041 errors**, 726 auto-fixable — exit 1 |
| `python -m ruff check . --statistics` | Top codes: `UP045` 438, `B008` 161, `I001` 143, `F401` 96, `BLE001` 36, `RUF059` 25, `UP035` 23, `F841` 22, `UP006` 15, `S110` 15, `SIM117` 10 |
| `python -m ruff format --check .` | **crash** — ruff 0.16.7 panic, exit 101 |

Root cause of the lint result, established by experiment rather than assumption:

- The repository contains **no ruff configuration** (no `ruff.toml`,
  `.ruff.toml`, or `pyproject.toml`), and none exists in any parent directory
  or in the user profile. `ruff check . --show-settings` confirms no external
  configuration is discovered.
- A probe file in an isolated temp directory, with **no config present at all**,
  still produced 5 findings. Therefore the broad rule set is the **built-in
  default of ruff 0.16.7** (the historical default was `E4,E7,E9,F`).
- Consequence: **the lint baseline is a function of the unpinned ruff version**,
  not of anything in the repository. It cannot be reproduced across ruff
  versions, and it is not run in CI. This is why the previous run could not
  reproduce it.

Fixing these findings would mean rewriting application and test source, which
this stage forbids. They are recorded, not fixed.

### Ruff formatter crash — FAIL (tool defect, cause identified)

`ruff format --check` aborts with a panic ("Annotation range beyond the end of
buffer") on exactly four files. Cause: **seven stray lone-CR line endings** in
otherwise-LF files.

| File | Lone CR at line |
|---|---|
| `app/models/correlation.py` | 130 |
| `app/schemas/correlation.py` | 167 |
| `app/services/correlation_service.py` | 180 |
| `tests/test_correlation.py` | 141, 289, 589, 744 |

Normalising those line endings resolves the crash. It is a whitespace-only
change, but it touches application and test source, so it is recorded here for
an explicit decision rather than made unilaterally. `ruff format` is not part
of CI, so nothing is currently gated on it.

## 4. Coverage, typecheck, lint and E2E status summary

| Check | Status | Verified result |
|---|---|---|
| Backend test suite | **PASS** | 1002 passed, 4 skipped |
| Backend coverage | **PASS** | 90% (8085 statements, 788 missed) |
| Frontend typecheck | **PASS** | exit 0 |
| Frontend unit tests | **PASS** | 216 passed (26 files) |
| Frontend production build | **PASS** | exit 0 |
| Browser E2E (Playwright) | **PASS** | 51 passed |
| Ruff lint | **FAIL** | 1041 findings — unpinned version, no repo config, not in CI |
| Ruff format check | **FAIL** | formatter crash on 4 files (7 lone-CR line endings) |
| CI workflow parity | **PASS** | the three CI jobs map exactly onto the passing checks above |

## 5. Blockers and skipped checks

- **No blocker for the test baseline.** Every CI-gated check reproduced and
  passed.
- **Ruff lint is not a usable gate as the repository stands.** It needs either
  a pinned ruff version plus a recorded target rule set, or an explicit
  decision that lint is advisory. Not decided here, because either route
  changes what future stages must satisfy.
- **Ruff format cannot be run at all** until the seven lone-CR line endings
  are normalised.
- **Coverage is not reproducible from a clean checkout**, because `pytest-cov`
  is not in `requirements.txt` and is intentionally not added there (it would
  enter the production image). The install command is now documented in
  `AGENTS.md` and `README.md`.
- **`python` is not on PATH** in this environment, so the `python -m pytest`
  form documented in the original `AGENTS.md` fails here; the venv interpreter
  path is now documented alongside it.
- **Python version drift:** the local venv is 3.13.5 while CI pins 3.12 and the
  README states 3.12+. Both run green, but a check that behaves differently
  across versions must be judged against the CI version.
- **The "ThreadLine Senior Engineer Prompt Pack" was not available.** No pack
  file exists in the repository, the workspace temp directory, or anywhere else
  on the machine, and a content search for "Global Execution Contract" and
  "Stage 35.5" found nothing. This stage therefore executed the ten
  requirements stated in the request itself; if the pack contains additional
  checks, they were not run.
- **Not run:** live-provider OpenAI tests (require `RUN_LIVE_OPENAI_TESTS=true`
  and a real `OPENAI_API_KEY`; no live-provider CI job exists by design).

## 6. Is the baseline sufficiently verified to proceed to Stage 36?

**Yes, for application work — with two named caveats.**

The baseline that gates Stage 36 is fully reproduced and green: 1002 backend
tests, 90% coverage, clean typecheck, 216 frontend tests, clean production
build, and 51 Playwright E2E checks, with the CI workflow mapping exactly onto
those checks. A Stage 36 change can be gated on `pytest` + `tsc` + `npm test`
+ `npm run test:e2e` with confidence, and the exact commands and counts are now
written into `AGENTS.md` so the next agent does not have to rediscover them.

The two caveats are lint-tooling decisions rather than unknown product state:
1041 ruff findings and a formatter crash on four files. Neither is enforced by
CI, so neither blocks Stage 36, and both are recorded with root causes. If
Stage 36 is expected to leave the repository lint-clean, the ruff version and
target rule set need to be decided first — that is a separate, deliberate
decision, not part of baseline recovery.

## 7. Final repository state

The working tree is **not clean**. Stage 35.5 produced three changed files that
remain uncommitted, as required by the stage instruction not to commit.

`git status --short --untracked-files=all`:

```
 M AGENTS.md
 M README.md
?? STAGE_35_5_FINAL_REPORT.md
```

Two kinds of change are present, and they are different in kind:

- **Tracked but modified (unstaged)** — `AGENTS.md` and `README.md`. Both are
  existing tracked files with additive edits: 43 added lines in `AGENTS.md`
  (the new "Verified Baseline" section) and 12 added lines in `README.md` (the
  coverage/lint commands and the CI note). No existing line in either file was
  removed or altered.
- **Untracked, and not gitignored** — `STAGE_35_5_FINAL_REPORT.md` (this
  report). It is a new file that Git does not track and does not ignore, so
  `git add` would stage it. It is listed separately from the modified files
  above because `git diff` does not show untracked paths.

Nothing is staged: `git diff --cached --stat` and
`git diff --cached -- AGENTS.md README.md` are both empty.

`git diff --stat` (tracked modifications only — the untracked report is not
included, since `git diff` does not report untracked paths):

```
 AGENTS.md | 43 +++++++++++++++++++++++++++++++++++++++++++
 README.md | 12 ++++++++++++++
 2 files changed, 55 insertions(+)
```

Git state:

| Item | Value |
|---|---|
| Repository root | `C:\vivek\ThreadLine` |
| Branch | `main` |
| HEAD | `2bcccd4073d411e0c72629d2daf4469f6d70fde6` (`2bcccd4`) |
| HEAD vs `origin/main` | `0  0` — in sync; nothing pending on the remote |
| Staged changes | none |
| Commits created | none |

Gitignored test/cache artefacts may also exist in the working tree (for
example `.coverage`, `.pytest_cache/`, `.ruff_cache/`). They are ignored, so
they do not appear in `git status --short --untracked-files=all` and are not
part of the three entries listed above.

No commit, push, tag, deployment, reset, restore, or clean was performed, per
instructions.

> Correction note: an earlier revision of this section stated that the working
> tree was clean and showed an empty status block. That was the state at the
> **start** of Stage 35.5, not the final state. The final state is the one
> recorded above.
