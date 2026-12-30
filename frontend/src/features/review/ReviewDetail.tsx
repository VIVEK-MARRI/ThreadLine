import { useState } from "react";
import type { ReviewEditPatch } from "../../api/reviews";
import type { ReviewFact } from "../../types/review";
import { Alert } from "../../components/ui/Alert";
import { Badge, StatusBadge } from "../../components/ui/Badge";
import { Button } from "../../components/ui/Button";
import { Card, Section } from "../../components/ui/Card";
import { Dialog } from "../../components/ui/Dialog";
import { Field, Input } from "../../components/ui/Input";
import { ReviewEditForm } from "./ReviewEditForm";
import {
  correctedFields,
  evidenceSpanLabel,
  factTypeLabel,
  formatFactValue,
  groundingLabel,
  groundingTone,
  matchTypeLabel,
  statusDescription,
  statusLabel,
  statusTone,
} from "./reviewFormat";

/* One fact in detail: what the transcript supports, what the current
 * effective values are, what the machine originally extracted, and the
 * append-only history of human decisions.
 *
 * The evidence excerpt is presented as read-only source material, visually
 * distinct from the editable structured values: a reviewer must always be
 * able to tell what the transcript says from what a person changed.
 */

export function ReviewDetail({
  fact,
  history,
  canReview,
  pending,
  conflict,
  errorMessage,
  onConfirm,
  onReject,
  onEdit,
  onDismissConflict,
}: {
  fact: ReviewFact;
  history: Array<{
    revision_id: string;
    sequence: number;
    action: string;
    resulting_status: string;
    reviewer_user_id: string | null;
    reviewed_at: string;
    reason: string | null;
    previous_values: Record<string, unknown>;
    resulting_values: Record<string, unknown>;
  }>;
  canReview: boolean;
  pending: boolean;
  conflict: string | null;
  errorMessage: string | null;
  onConfirm: (reason: string | null, onSuccess: () => void) => void;
  onReject: (reason: string | null, onSuccess: () => void) => void;
  onEdit: (patch: ReviewEditPatch, onSuccess: () => void) => void;
  onDismissConflict: () => void;
}): React.JSX.Element {
  const [editing, setEditing] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [reason, setReason] = useState("");

  const corrected = correctedFields(fact);
  const original = fact.original_values ?? {};

  return (
    <div className="tl-review-detail">
      <div className="tl-review-detail-head">
        <div>
          <div className="tl-review-detail-badges">
            <Badge tone="teal">{factTypeLabel(fact.fact_type)}</Badge>
            <StatusBadge tone={statusTone(fact.status)} label={statusLabel(fact.status)} />
            {fact.legacy ? <Badge tone="warning">Legacy</Badge> : null}
          </div>
          <p className="tl-body-secondary">{statusDescription(fact.status)}</p>
        </div>
        <p className="tl-meta tl-review-fact-id">Fact {fact.fact_id}</p>
      </div>

      {conflict ? (
        <Alert tone="warning" title="This fact changed while you were working">
          <p>{conflict}</p>
          <Button variant="ghost" size="sm" onClick={onDismissConflict}>
            Dismiss
          </Button>
        </Alert>
      ) : null}
      {errorMessage ? (
        <Alert tone="danger" title="That action did not complete">
          {errorMessage}
        </Alert>
      ) : null}

      {/* Source evidence: read-only, and visually separate from the values. */}
      <Section
        title="Source evidence"
        description="What the transcript actually says. Evidence and provenance cannot be edited."
      >
        <Card className="tl-review-evidence">
          {fact.evidence_excerpt ? (
            <blockquote className="tl-review-excerpt">{fact.evidence_excerpt}</blockquote>
          ) : (
            <p className="tl-body-secondary">No excerpt is recorded for this fact.</p>
          )}
          <dl className="tl-review-provenance">
            <div>
              <dt>Grounding</dt>
              <dd>
                <Badge tone={groundingTone(fact)}>{groundingLabel(fact)}</Badge>
              </dd>
            </div>
            <div>
              <dt>Match</dt>
              <dd>{matchTypeLabel(fact.match_type)}</dd>
            </div>
            <div>
              <dt>Match score</dt>
              <dd>{fact.match_score === null ? "Not recorded" : fact.match_score.toFixed(2)}</dd>
            </div>
            <div>
              <dt>Transcript span</dt>
              <dd>{evidenceSpanLabel(fact) ?? "Not recorded"}</dd>
            </div>
            <div>
              <dt>Speaker</dt>
              <dd>{fact.speaker ?? "Not detected"}</dd>
            </div>
            <div>
              <dt>Source revision</dt>
              <dd>{fact.source_revision}</dd>
            </div>
          </dl>
        </Card>
      </Section>

      {/* Effective values, and the machine values they came from. */}
      <Section
        title="Current values"
        description="The values in effect now, with the original machine extraction where it differs."
      >
        <Card>
          <dl className="tl-review-values">
            {Object.keys(fact.values ?? {}).length === 0 ? (
              <div>
                <dt>Values</dt>
                <dd>No structured values are recorded for this fact.</dd>
              </div>
            ) : (
              Object.entries(fact.values ?? {}).map(([name, value]) => {
                const was = original[name];
                const changed = corrected.includes(name);
                return (
                  <div key={name} className={changed ? "tl-review-value-corrected" : ""}>
                    <dt>
                      {name}
                      {changed ? (
                        <Badge tone="info" className="tl-review-corrected-badge">
                          Corrected
                        </Badge>
                      ) : null}
                    </dt>
                    <dd>{formatFactValue(value)}</dd>
                    {changed ? (
                      <p className="tl-review-original">
                        Originally extracted: {formatFactValue(was)}
                      </p>
                    ) : null}
                  </div>
                );
              })
            )}
          </dl>
        </Card>
      </Section>

      {canReview ? (
        <Section
          title="Review actions"
          description="Confirm the fact as extracted, reject it, or correct its structured values."
        >
          {editing ? (
            <Card>
              <ReviewEditForm
                fact={fact}
                pending={pending}
                disabled={false}
                onSubmit={(patch) => onEdit(patch, () => setEditing(false))}
                onCancel={() => setEditing(false)}
              />
            </Card>
          ) : (
            <div className="tl-review-actions">
              <Button
                variant="primary"
                loading={pending}
                disabled={pending}
                onClick={() => onConfirm(null, () => undefined)}
              >
                Confirm fact
              </Button>
              <Button
                variant="secondary"
                disabled={pending}
                onClick={() => {
                  setReason("");
                  setRejecting(true);
                }}
              >
                Reject fact
              </Button>
              <Button
                variant="ghost"
                disabled={pending}
                onClick={() => {
                  setReason("");
                  setEditing(true);
                }}
              >
                Correct values
              </Button>
            </div>
          )}
        </Section>
      ) : (
        <Alert tone="info" title="Reviewing is not available for your role">
          You can read the review queue, but confirming, rejecting, and correcting facts is
          reserved for owners and administrators.
        </Alert>
      )}

      {/* Append-only history, oldest first, as the API orders it. */}
      <Section
        title="Revision history"
        description="Every human decision, oldest first. History is append-only."
      >
        {history.length === 0 ? (
          <p className="tl-body-secondary">No revisions have been recorded yet.</p>
        ) : (
          <ol className="tl-review-history">
            {history.map((revision) => (
              <li key={revision.revision_id} className="tl-review-revision">
                <div className="tl-review-revision-head">
                  <span className="tl-review-revision-sequence">
                    #{revision.sequence}
                  </span>
                  <Badge tone={statusTone(revision.resulting_status)}>
                    {statusLabel(revision.action)}
                  </Badge>
                  <span className="tl-meta">
                    {revision.reviewed_at
                      ? new Date(revision.reviewed_at).toLocaleString()
                      : "No timestamp"}
                  </span>
                </div>
                {revision.reason ? (
                  <p className="tl-review-revision-reason">Reason: {revision.reason}</p>
                ) : null}
                <p className="tl-meta">
                  Reviewer: {revision.reviewer_user_id ?? "Automatic proposal"}
                </p>
              </li>
            ))}
          </ol>
        )}
      </Section>

      {rejecting ? (
        <Dialog
          title="Reject this fact?"
          description="A rejected fact is excluded from the effective-fact set under the review inclusion policies. The original extraction is kept as history. By default, reviewed extraction facts are not connected to the intelligence surfaces; when reviewed-fact retrieval is enabled, rejecting a fact removes it from future answers."
          onClose={() => setRejecting(false)}
          footer={
            <>
              <Button
                variant="danger"
                loading={pending}
                onClick={() =>
                  onReject(reason.trim() ? reason.trim() : null, () => setRejecting(false))
                }
              >
                Reject fact
              </Button>
              <Button variant="ghost" onClick={() => setRejecting(false)}>
                Cancel
              </Button>
            </>
          }
        >
          <Field
            label="Reason (optional)"
            htmlFor="tl-review-reject-reason"
            hint="Recorded with the rejection so the history explains it."
          >
            <Input
              id="tl-review-reject-reason"
              value={reason}
              onChange={(event) => setReason(event.target.value)}
            />
          </Field>
        </Dialog>
      ) : null}
    </div>
  );
}
