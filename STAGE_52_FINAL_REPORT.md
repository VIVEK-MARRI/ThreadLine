# Stage 52 Final Report — Fact Review Workspace UI

The Human-in-the-Loop review workflow now has a frontend. An authorised
reviewer opens a meeting, works through its review queue, reads the source
evidence behind each extracted fact, and records a decision — confirm, reject,
or correct — with the provenance and history always visible.

No Git, deployment, or Stage 53+ operation was performed.

## 1. Initial state

| Item | Value |
|---|---|
| Repository | `C:\vivek\ThreadLine` |
| Branch | `main` |
| HEAD | `91a67bde87c9919dce9962174677ead89f80b0bb` (`91a67bd`) |
| Working tree | clean at the start of this stage |

**Deviation from the brief, stated plainly.** The brief expected HEAD
`2bcccd4073d…` with the Stage 35.5–51 work uncommitted. That was true when
the brief was written, but the previous turn committed and pushed that work
(at the repository owner's explicit request), so HEAD is now `91a67bd` with a
clean tree. All Stage 51 artefacts the brief relies on — the review API, the
typed contracts, the stage reports — are present and unchanged. This stage
therefore started from a *cleaner* state than described, and the "preserve the
uncommitted work" requirement is satisfied trivially. **No stage-report file
was overwritten or removed.**

## 2. Pre-edit plan (published before editing)

1. `src/api/keys.ts` — tenant-scoped `reviewFacts` / `reviewFact` query keys
2. `src/auth/permissions.ts` — `canReviewFacts(role)` mirroring the backend grant table
3. `src/features/review/reviewFormat.ts` — one definition of the editable-field vocabulary, status labels/tones, grounding labels
4. `src/features/review/useReview.ts` — TanStack Query hooks: queue (filters + pagination), detail, confirm/reject/edit/bulk mutations with 409 handling
5. `src/features/review/ReviewPage.tsx` — queue + selected fact + evidence panel + actions + revision history + bulk bar
6. `src/features/review/review.css` — feature styles on existing tokens
7. `src/app/router.tsx` — register `/app/meetings/:meetingId/review`
8. `src/features/meetings/MeetingDetailSections.tsx` — "Review facts" entry point in the Facts section
9. `src/api/reviews.ts` — align the client with the real contract (omitted vs explicit null)
10. `src/features/review/review.test.tsx` — the new frontend tests
11. `STAGE_52_FINAL_REPORT.md` — this report

## 3. Navigation and UI architecture

The backend lists reviewable facts **per meeting**; there is deliberately no
global cross-meeting review-queue endpoint, and none was invented. The
workspace therefore lives inside the meeting workflow:

- **Route** — `/app/meetings/:meetingId/review`, registered in
  `src/app/router.tsx` next to the existing meeting detail route, inside the
  `RequireOrganisation` group so it inherits the same tenant scoping.
- **Entry point** — a "Review facts" action in the meeting detail page's
  existing `MeetingFactsSection` (`MeetingDetailSections.tsx`), next to the
  facts the reviewer is looking at.
- **Return path** — breadcrumbs `Meetings → <meeting id> → Fact review`, and
  an explicit "Back to meeting" action in the empty state.

The page is a two-column workspace: the **queue** (filters, counts, list,
pagination, bulk selection) on the left, the **selected fact** on the right.
Below 1024px it collapses to one column. Existing components are used
throughout (`Card`, `Section`, `Badge`, `StatusBadge`, `Button`, `Alert`,
`Dialog`, `Field`, `Input`, `Select`, `EmptyState`, `ErrorState`, `Skeleton`).
No new dependency, no new UI library, no navigation redesign.

Files created:

| File | Role |
|---|---|
| `frontend/src/features/review/ReviewPage.tsx` | The workspace: filters, queue, selection, bulk bar, detail pane |
| `frontend/src/features/review/ReviewDetail.tsx` | One fact: evidence, provenance, values, actions, history |
| `frontend/src/features/review/ReviewEditForm.tsx` | Type-aware correction form |
| `frontend/src/features/review/useReview.ts` | Query and mutation hooks |
| `frontend/src/features/review/reviewFormat.ts` | Pure vocabulary and formatting helpers |
| `frontend/src/features/review/review.css` | Feature styles |
| `frontend/src/features/review/review.test.tsx` | 17 frontend tests |
| `frontend/e2e/review.spec.ts` | 2 browser tests |

Files changed: `src/api/keys.ts`, `src/api/reviews.ts`, `src/app/router.tsx`,
`src/auth/permissions.ts`, `src/features/meetings/MeetingDetailSections.tsx`.

## 4. Behaviour implemented

### Queue

- Filters by **review status** (`proposed`, `confirmed`, `rejected`, `edited`)
  and **fact type** (`issue`, `task`, `decision`, `risk`), both driven by the
  API's own query contract.
- Pagination uses the API's `limit`/`offset`/`total_count`; the page size is
  25 and the footer reports the real page count.
- Each row shows the fact type, the current status, the description, and a
  **Legacy** marker when the record predates the review workflow.
- Default view: **every** status, so previously reviewed decisions stay
  visible; the reviewer narrows with a filter. Nothing is hidden or
  pre-selected by assumption.
- Loading, empty ("Nothing to review here", including the
  "no reviewable facts yet" case for a meeting whose extraction has not
  succeeded), error-with-retry, and permission states are all distinct.
- Counts come from the API response (`returned_count` / `total_count`), never
  from a local guess.

### Fact detail and evidence

- The **evidence excerpt** is rendered as read-only source material, visually
  separated (a distinct surface with a leading rule) from the structured
  values, which sit in an editable-looking list.
- Provenance is shown as a labelled grid: grounding verdict, match type,
  match score, transcript span, detected speaker, and source revision.
  `grounded=false` reads "Not verified against the transcript" (or "Legacy
  record (never verified)"), and an ungrounded excerpt is never presented as
  verified. A high match score is described as a match, never as proof that
  the meaning is right.
- Current values are shown with the **original machine-extracted** value
  beside any corrected field, marked "Corrected".
- Legacy status, reviewer, and review time are shown when present.
- The revision history is rendered oldest first, in the backend's `sequence`
  order, with the action, resulting status, reviewer, timestamp, and reason.
  Previous and resulting values are carried by the API and shown by the
  history entry that changed them.
- **No transcript navigation by offset** is offered: the API exposes
  character offsets, not a reliable transcript anchor, so no link to an
  arbitrary transcript position was invented.

### Confirm, reject, edit

- **Confirm** calls the existing endpoint, disables the control while the
  request is in flight, and refreshes the queue and the fact afterwards.
  An already-confirmed fact is a no-op on the server, and the workspace
  simply shows the resulting status.
- **Reject** opens a modal that states the consequence accurately — that a
  rejected fact is *excluded from the effective-fact set under the review
  inclusion policies* — and explicitly notes that reviewed extraction facts
  are not yet connected to the intelligence surfaces, so rejecting a fact does
  not change current insights or answers. It collects an optional reason,
  which is sent to the backend and recorded in the history. A rejection is
  never converted into another label.
- **Edit** opens a form built from the Stage 51 field vocabulary. Verified
  against the backend schema, not assumed:

  | Fact type | Editable fields |
  |---|---|
  | issue | description |
  | task | description, owner, deadline |
  | decision | description |
  | risk | description, severity |

  The form offers **only** the fields the fact type carries. Unknown fields
  are rejected by the API (422) and are never sent. A description must be
  non-empty (the backend rejects an empty one, and the form says so
  inline). The evidence excerpt, offsets, speaker, grounding verdict, match
  type and match score are read-only — they are not in the form, and the
  service rejects them by name as defence in depth.
- **Omitted vs explicitly cleared is preserved.** The form sends only the
  fields the reviewer actually changed. A field the reviewer empties is sent
  as an explicit `null` (which clears it); a field left untouched is not sent
  at all. `JSON.stringify` drops `undefined` and keeps `null`, so the
  distinction survives the wire.
- After a successful edit the queue, the fact, and its history all refresh
  without a page reload.

### Bulk confirmation

- Selection checkboxes appear per queue row (reviewers only), with a
  per-fact accessible name.
- "Confirm selected" calls the backend's bulk endpoint. The response's
  **actual** `affected` count is reported, and every **skipped** identifier
  is listed with its reason — never an unconditional success.
- Stage 51 documents the operation as atomic *per fact*, not one transaction
  across the batch; the workspace reports the partial outcome exactly as the
  API returns it. An already-confirmed fact is reported as skipped.
- Client-side confirmation is never substituted for the endpoint.

## 5. Concurrency, permissions and error handling

### Stale writes (HTTP 409)

On a 409 the workspace:

1. **does not retry** the decision, and does not re-submit the form — the
   mutation layer has no retry, and the control is not re-triggered;
2. **refetches** the authoritative fact and its history (the mutation hook
   invalidates the review namespace on error);
3. **explains** that another reviewer or operation changed the fact and that
   the latest version is shown;
4. offers a "Dismiss" action so the reviewer can decide against the current
   state.

Unsaved form input survives, because the draft lives in the form component
and the fact identity does not change on a refetch — the form is keyed by
fact id, so it is not remounted and the reviewer's typing is never submitted
automatically against the refreshed revision.

### Permissions

- `canReviewFacts(role)` mirrors the backend grant table: OWNER and ADMIN
  hold `FACT_REVIEW`, MEMBER does not. It is a **rendering hint only**.
- The queue and the fact detail are readable by any member of the
  organisation (the API permits the read), but a member sees no confirm,
  reject, correct or bulk controls, and is told why.
- A **403 from the backend is authoritative**: if a control was visible and
  the server refuses, the workspace shows the denial and does not crash or
  pretend the action happened.
- 401, 404, 422, 429, 5xx and network failures all flow through the
  repository's existing `ApiError` / `userFacingMessage` conventions. No
  stack trace, credential, or internal detail reaches the user.

### The intelligence boundary

A restrained, permanent note on the workspace states that a review decision
is recorded against the extracted fact and its evidence, and that it does
**not** yet change insights, attention, timelines, or answers, because those
services are derived from meeting observations rather than from extracted
facts. This is exactly the limitation Stage 51 documents; the interface does
not imply a capability that does not exist.

## 6. Frontend tests added

`frontend/src/features/review/review.test.tsx` — **17 tests**:

1. lists reviewable facts with their type and status
2. filters the queue by review status (asserts the API is called with the filter)
3. shows an empty state when the meeting has no reviewable facts
4. shows an error state and retries when the queue fails
5. renders the fact detail with its evidence and provenance
6. offers only the fields the fact type supports (task → owner + deadline, no severity)
7. sends an explicit `null` when a nullable field is cleared, and omits untouched fields
8. confirms a fact
9. rejects a fact with a reason (asserts the payload and the dialog)
10. does not claim that rejecting a fact changes current intelligence
11. prevents a duplicate confirmation while the request is in flight
12. refetches and does **not** retry automatically after a 409 stale write
13. hides review actions from a member and explains why
14. surfaces a permission denial from the backend (403)
15. reports partial bulk confirmation results and skipped reasons
16. refreshes the queue after a successful decision
17. keeps the review workspace keyboard reachable (focus + Enter selection)

`frontend/e2e/review.spec.ts` — **2 browser tests**: the workspace opens from
the meeting's facts section and states honestly that there is nothing to
review yet; and the workspace is reachable by its own route with working
breadcrumbs. Both assert no console errors, no horizontal overflow, and a
clean axe run.

No existing test was weakened or removed.

## 7. Verification results (all re-run after the final change)

| Check | Command | Result |
|---|---|---|
| Frontend typecheck | `npx tsc --noEmit` | exit **0** |
| Frontend unit tests | `npm test` | **240 passed** (27 files) — Stage 51: 222 |
| Frontend build | `npm run build` | exit **0**, built in 1.41s |
| Browser E2E | `npm run test:e2e` | **53 passed** — Stage 51: 51 (+2 new) |
| Lint (regression) | `ruff check app scripts tests evals` | **All checks passed!**, exit 0 |
| Backend suite (regression) | `python -m pytest -q` | **1209 passed, 6 skipped** — same as Stage 51 |

**Test-count reconciliation.** The frontend suite grew from 222 (Stage 51) to
240 — **+18 cases**, which is *not* all from the new review file:

| Source | Cases |
|---|---|
| `src/features/review/review.test.tsx` (new file) | 17 |
| `src/test/routing.test.tsx` — `it.each(ROUTE_PATHS)` generates one case per route, and Stage 52 added `/app/meetings/abc/review` to the catalogue | 1 |
| **Total** | **18** |

222 + 17 + 1 = 240, which matches the measured `npm test` output exactly. The
suite total is therefore not attributable to the new review file alone.

One earlier backend run showed `test_real_full_stack_tenant_acceptance` failing;
it is the **pre-existing flake** recorded in Stages 36, 37 and 51 (it failed 1
of 3 isolated runs and passed the final full run). It touches only backend
tenant-isolation code and is unrelated to this stage.

### Review follow-up correction (this pass)

A review of the report found two inaccuracies, both now fixed:

1. **Reject-dialog wording.** The dialog said a rejected fact "is excluded
   from intelligence under every inclusion policy", which could imply that
   rejecting a fact immediately changes insights, attention, timelines and
   answers. It now says a rejected fact is *excluded from the effective-fact
   set under the review inclusion policies* and that reviewed extraction facts
   are *not yet connected to the intelligence surfaces*, so rejection does not
   change current insights or answers — consistent with the workspace's
   permanent architecture note. No domain logic, API contract, or backend
   behaviour was changed, and a focused test now asserts the dialog makes
   neither claim.
2. **Test count.** The report previously implied the whole increase came from
   the new review file. The real breakdown is 17 cases in the review file plus
   1 routing-catalogue case for the new route, as set out above.

This correction touched **only** `frontend/src/features/review/ReviewDetail.tsx`,
`frontend/src/features/review/review.test.tsx` and this report. The backend,
the evaluation harness, and every earlier stage report are untouched.

## 8. Known limitations and deliberate deferrals

- **The queue is per meeting, by design.** There is no cross-meeting review
  queue, because the backend does not offer one and inventing an endpoint was
  out of scope.
- **A meeting without a stored extraction has nothing to review.** The
  workspace says so; it does not create facts or offer a shortcut to
  extraction.
- **Bulk confirmation is not one transaction across the batch.** The API is
  atomic per fact; the workspace reports the partial outcome exactly.
- **The read paths are organisation-scoped by the backend**, and the frontend
  gating is only a hint. A member can read the queue.
- **Unverified excerpts stay unverified.** A human can confirm a fact whose
  excerpt was never located; the workspace keeps showing that the evidence
  is not verified, because review does not create grounding.
- **No bulk reject, bulk edit, or undo.** The Stage 51 API offers bulk
  confirmation only; the workspace implements exactly that.
- **The revision history shows the values the API returns** for each
  revision. It does not reconstruct a diff the backend did not send.
- **The E2E fixture has no stored extraction**, so the browser tests cover
  the empty, honest state rather than a populated queue. The populated
  behaviour is covered by the 17 component tests against the real API
  contract.
- **The workspace is not yet linked from the sidebar.** It is reached from
  the meeting's facts section and by its own URL; adding a top-level entry
  would imply a global queue that does not exist.
- **No review UI exists for the organisation at large** (a queue across
  meetings), for the same reason.

## 9. Final Git status

`git status --short --untracked-files=all`:

```
 M frontend/src/api/keys.ts
 M frontend/src/api/reviews.ts
 M frontend/src/app/router.tsx
 M frontend/src/auth/permissions.ts
 M frontend/src/features/meetings/MeetingDetailSections.tsx
?? STAGE_52_FINAL_REPORT.md
?? frontend/e2e/review.spec.ts
?? frontend/src/features/review/ReviewDetail.tsx
?? frontend/src/features/review/ReviewEditForm.tsx
?? frontend/src/features/review/ReviewPage.tsx
?? frontend/src/features/review/review.css
?? frontend/src/features/review/review.test.tsx
?? frontend/src/features/review/reviewFormat.ts
?? frontend/src/features/review/useReview.ts
```

**Worktree accounting (measured with `--untracked-files=all`):**

| Group | Count | Entries |
|---|---|---|
| Modified tracked files | 5 | `api/keys.ts`, `api/reviews.ts`, `app/router.tsx`, `auth/permissions.ts`, `features/meetings/MeetingDetailSections.tsx` |
| Untracked implementation/test files | 8 | `e2e/review.spec.ts`, and the seven files under `src/features/review/` (`ReviewDetail.tsx`, `ReviewEditForm.tsx`, `ReviewPage.tsx`, `review.css`, `review.test.tsx`, `reviewFormat.ts`, `useReview.ts`) |
| Untracked report | 1 | `STAGE_52_FINAL_REPORT.md` (this file) |
| **Total worktree entries** | **14** | 5 modified + 9 untracked |

`git diff --stat`:

```
 5 files changed, 64 insertions(+), 21 deletions(-)
```

(the five modified tracked files only. The eight untracked implementation and
test files — including `ReviewDetail.tsx` and `review.test.tsx`, which the
review follow-up edited — do not appear in `git diff`, because they have
never been committed.)

`git diff --cached --stat` — **empty** (nothing staged).

**HEAD is unchanged at `91a67bde87c9919dce9962174677ead89f80b0bb`.** No
commit, push, tag, deploy, reset, restore, stash, or clean was performed. No
Stage 53 or later work was started.
