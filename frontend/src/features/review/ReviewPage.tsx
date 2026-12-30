import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useOrganisation } from "../../auth/OrganisationContext";
import { canReviewFacts } from "../../auth/permissions";
import { useDocumentTitle } from "../../hooks/useDocumentTitle";
import { ApiError, userFacingMessage } from "../../types/api";
import { Alert } from "../../components/ui/Alert";
import { Badge, StatusBadge } from "../../components/ui/Badge";
import { Button } from "../../components/ui/Button";
import { Select } from "../../components/ui/Input";
import { PageHeader } from "../../components/layout/PageHeader";
import { EmptyState, ErrorState, Skeleton } from "../../components/feedback/States";
import { ReviewDetail } from "./ReviewDetail";
import {
  REVIEW_FACT_TYPES,
  REVIEW_STATUSES,
  factSummary,
  factTypeLabel,
  statusLabel,
  statusTone,
} from "./reviewFormat";
import {
  useBulkConfirm,
  useConfirmFact,
  useEditFact,
  useRejectFact,
  useReviewFact,
  useReviewQueue,
} from "./useReview";
import "./review.css";

/* Fact review workspace.
 *
 * The backend lists reviewable facts per meeting, so the queue lives inside
 * the meeting workflow: the reviewer opens a meeting, then its review queue.
 * There is deliberately no global cross-meeting queue.
 */

const PAGE_SIZE = 25;

export function ReviewPage(): React.JSX.Element {
  const { meetingId = "" } = useParams();
  const { role } = useOrganisation();
  const [status, setStatus] = useState<string>("");
  const [factType, setFactType] = useState<string>("");
  const [offset, setOffset] = useState(0);
  const [selectedFactId, setSelectedFactId] = useState<string | null>(null);
  const [checked, setChecked] = useState<string[]>([]);
  const [bulkResult, setBulkResult] = useState<{
    affected: number;
    skipped: Array<{ fact_id: string; reason: string }>;
  } | null>(null);
  const [conflict, setConflict] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const filters = useMemo(
    () => ({
      status: status || null,
      fact_type: factType || null,
      limit: PAGE_SIZE,
      offset,
    }),
    [status, factType, offset],
  );

  const queue = useReviewQueue(meetingId, filters);
  const detail = useReviewFact(selectedFactId);
  const confirm = useConfirmFact(meetingId);
  const reject = useRejectFact(meetingId);
  const edit = useEditFact(meetingId);
  const bulk = useBulkConfirm(meetingId);

  const mayReview = canReviewFacts(role);
  const pending = confirm.isPending || reject.isPending || edit.isPending || bulk.isPending;

  useDocumentTitle("Fact review");

  // The first fact of the page is selected by default so the reviewer lands
  // on something actionable rather than an empty detail pane.
  useEffect(() => {
    const facts = queue.data?.facts ?? [];
    if (facts.length === 0) {
      setSelectedFactId(null);
      return;
    }
    if (selectedFactId && facts.some((fact) => fact.fact_id === selectedFactId)) return;
    setSelectedFactId(facts[0].fact_id);
  }, [queue.data, selectedFactId]);

  function handleFilterChange(setter: (value: string) => void): (value: string) => void {
    return (value: string) => {
      setter(value);
      setOffset(0);
      setChecked([]);
    };
  }

  function toggleChecked(factId: string): void {
    setChecked((current) =>
      current.includes(factId)
        ? current.filter((id) => id !== factId)
        : [...current, factId],
    );
  }

  function handleFailure(failure: unknown): void {
    if (failure instanceof ApiError && failure.kind === "conflict") {
      // A stale write is never retried automatically.  The authoritative
      // fact and its history were refetched by the hook; the reviewer
      // decides what to do next.
      setConflict(
        "Another reviewer or operation changed this fact. The latest version is shown below. Review it before deciding again.",
      );
      setActionError(null);
      return;
    }
    setActionError(userFacingMessage(failure));
  }

  const facts = queue.data?.facts ?? [];
  const total = queue.data?.total_count ?? 0;
  const returned = queue.data?.returned_count ?? 0;

  return (
    <div className="tl-page">
      <PageHeader
        title="Fact review"
        description="Inspect the facts extracted from a meeting, check them against the source evidence, and record a human decision."
        crumbs={[
          { label: "Meetings", to: "/app/meetings" },
          { label: meetingId, to: `/app/meetings/${encodeURIComponent(meetingId)}` },
          { label: "Fact review" },
        ]}
      />

      <Alert tone="info" title="What a review decision changes today">
        A review decision is recorded against the extracted fact and its evidence. By
        default, insights, attention, timelines, and answers remain derived from meeting
        observations, not extracted facts. When reviewed-fact retrieval is explicitly
        enabled, eligible facts can also appear in answers with their review and grounding
        status shown.
      </Alert>

      {actionError ? (
        <Alert tone="danger" title="That action did not complete">
          {actionError}
        </Alert>
      ) : null}

      <div className="tl-review-layout">
        {/* Queue */}
        <div className="tl-review-queue">
          <div className="tl-review-filters">
            <label className="tl-label" htmlFor="tl-review-status">
              Status
            </label>
            <Select
              id="tl-review-status"
              value={status}
              onChange={(event) => handleFilterChange(setStatus)(event.target.value)}
            >
              <option value="">All statuses</option>
              {REVIEW_STATUSES.map((value) => (
                <option key={value} value={value}>
                  {statusLabel(value)}
                </option>
              ))}
            </Select>

            <label className="tl-label" htmlFor="tl-review-type">
              Fact type
            </label>
            <Select
              id="tl-review-type"
              value={factType}
              onChange={(event) => handleFilterChange(setFactType)(event.target.value)}
            >
              <option value="">All types</option>
              {REVIEW_FACT_TYPES.map((value) => (
                <option key={value} value={value}>
                  {factTypeLabel(value)}
                </option>
              ))}
            </Select>
          </div>

          <p className="tl-review-count" aria-live="polite">
            {queue.isLoading
              ? "Loading reviewable facts…"
              : `${returned} of ${total} reviewable ${total === 1 ? "fact" : "facts"}`}
          </p>

          {queue.isLoading ? (
            <Skeleton lines={4} label="Loading reviewable facts" />
          ) : null}
          {queue.isError ? (
            <ErrorState
              title="Couldn't load the review queue"
              error={queue.error}
              onRetry={() => void queue.refetch()}
            />
          ) : null}
          {!queue.isLoading && !queue.isError && facts.length === 0 ? (
            <EmptyState
              title="Nothing to review here"
              body={
                offset > 0
                  ? "There are no facts on this page. Go back to the first page to continue."
                  : "This meeting has no reviewable facts yet. Facts appear after extraction succeeds."
              }
              action={
                offset > 0 ? (
                  <Button variant="secondary" onClick={() => setOffset(0)}>
                    Back to first page
                  </Button>
                ) : (
                  <Link className="tl-btn tl-btn-secondary" to={`/app/meetings/${encodeURIComponent(meetingId)}`}>
                    Back to meeting
                  </Link>
                )
              }
            />
          ) : null}

          {facts.length > 0 ? (
            <ul className="tl-review-queue-list" aria-label="Reviewable facts">
              {facts.map((fact) => (
                <li key={fact.fact_id}>
                  <div
                    className={[
                      "tl-review-queue-item",
                      selectedFactId === fact.fact_id ? "tl-review-queue-item-active" : "",
                    ]
                      .filter(Boolean)
                      .join(" ")}
                  >
                    {mayReview ? (
                      <input
                        type="checkbox"
                        className="tl-check"
                        aria-label={`Select ${factTypeLabel(fact.fact_type)} fact ${fact.fact_id} for bulk confirmation`}
                        checked={checked.includes(fact.fact_id)}
                        disabled={pending}
                        onChange={() => toggleChecked(fact.fact_id)}
                      />
                    ) : null}
                    <button
                      type="button"
                      className="tl-review-queue-button"
                      aria-current={selectedFactId === fact.fact_id ? "true" : undefined}
                      onClick={() => {
                        setSelectedFactId(fact.fact_id);
                        setConflict(null);
                        setActionError(null);
                      }}
                    >
                      <span className="tl-review-queue-badges">
                        <Badge tone="teal">{factTypeLabel(fact.fact_type)}</Badge>
                        <StatusBadge tone={statusTone(fact.status)} label={statusLabel(fact.status)} />
                        {fact.legacy ? <Badge tone="warning">Legacy</Badge> : null}
                      </span>
                      <span className="tl-review-queue-summary">{factSummary(fact)}</span>
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          ) : null}

          {total > PAGE_SIZE ? (
            <div className="tl-review-pagination">
              <Button
                variant="secondary"
                size="sm"
                disabled={offset === 0 || queue.isLoading}
                onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
              >
                Previous
              </Button>
              <span className="tl-meta">
                Page {Math.floor(offset / PAGE_SIZE) + 1} of {Math.ceil(total / PAGE_SIZE)}
              </span>
              <Button
                variant="secondary"
                size="sm"
                disabled={offset + PAGE_SIZE >= total || queue.isLoading}
                onClick={() => setOffset(offset + PAGE_SIZE)}
              >
                Next
              </Button>
            </div>
          ) : null}

          {mayReview && checked.length > 0 ? (
            <div className="tl-review-bulk">
              <p className="tl-body-secondary">
                {checked.length} fact{checked.length === 1 ? "" : "s"} selected for confirmation.
              </p>
              <Button
                variant="primary"
                size="sm"
                loading={bulk.isPending}
                disabled={pending}
                onClick={() => {
                  setBulkResult(null);
                  setActionError(null);
                  // Concurrency is per selected fact: the version each
                  // queue row showed.  If a row is no longer in the loaded
                  // page it cannot carry a version, so it is not submitted
                  // (the backend rejects versionless facts anyway).
                  const expectedVersions: Record<string, number> = {};
                  for (const factId of checked) {
                    const row = facts.find((fact) => fact.fact_id === factId);
                    if (row) expectedVersions[factId] = row.revision_version;
                  }
                  const selected = Object.keys(expectedVersions);
                  if (selected.length === 0) return;
                  bulk.mutate(
                    { expectedVersions },
                    {
                      onSuccess: (result) => {
                        setBulkResult({
                          affected: result.affected,
                          skipped: result.skipped ?? [],
                        });
                        setChecked([]);
                      },
                      onError: handleFailure,
                    },
                  );
                }}
              >
                Confirm selected
              </Button>
            </div>
          ) : null}

          {bulkResult ? (
            <Alert tone={bulkResult.affected > 0 ? "success" : "warning"} title="Bulk confirmation">
              {bulkResult.affected} fact{bulkResult.affected === 1 ? "" : "s"} confirmed.
              {bulkResult.skipped.length > 0 ? (
                <>
                  {" "}
                  {bulkResult.skipped.length} skipped:{" "}
                  {bulkResult.skipped
                    .map((entry) => `${entry.fact_id} (${entry.reason})`)
                    .join(", ")}
                </>
              ) : null}
            </Alert>
          ) : null}
        </div>

        {/* Detail */}
        <div className="tl-review-detail-pane">
          {!selectedFactId ? (
            <EmptyState
              title="Select a fact"
              body="Choose a fact from the queue to see its evidence, values, and history."
            />
          ) : detail.isLoading ? (
            <Skeleton lines={6} label="Loading fact detail" />
          ) : detail.isError ? (
            <ErrorState
              title="Couldn't load this fact"
              error={detail.error}
              onRetry={() => void detail.refetch()}
            />
          ) : detail.data ? (
            <ReviewDetail
              fact={detail.data}
              history={detail.data.history ?? []}
              canReview={mayReview}
              pending={pending}
              conflict={conflict}
              errorMessage={null}
              onDismissConflict={() => setConflict(null)}
              onConfirm={(reason, onSuccess) =>
                confirm.mutate(
                  {
                    factId: detail.data.fact_id,
                    expectedVersion: detail.data.revision_version,
                    reason,
                  },
                  {
                    onSuccess: () => {
                      setConflict(null);
                      onSuccess();
                    },
                    onError: handleFailure,
                  },
                )
              }
              onReject={(reason, onSuccess) =>
                reject.mutate(
                  {
                    factId: detail.data.fact_id,
                    expectedVersion: detail.data.revision_version,
                    reason,
                  },
                  {
                    onSuccess: () => {
                      setConflict(null);
                      onSuccess();
                    },
                    onError: handleFailure,
                  },
                )
              }
              onEdit={(patch, onSuccess) =>
                edit.mutate(
                  {
                    factId: detail.data.fact_id,
                    expectedVersion: detail.data.revision_version,
                    patch,
                  },
                  {
                    onSuccess: () => {
                      setConflict(null);
                      onSuccess();
                    },
                    onError: handleFailure,
                  },
                )
              }
            />
          ) : null}
        </div>
      </div>
    </div>
  );
}
