/** Human-in-the-Loop fact review contracts (Stage 51). */

/** The current review state of one extracted fact. */
export type ReviewStatus = "proposed" | "confirmed" | "rejected" | "edited";

/** The decision an append-only revision records. */
export type ReviewAction = "proposed" | "confirmed" | "rejected" | "edited";

/** One reviewable extracted fact. */
export interface ReviewFact {
  fact_id: string;
  meeting_id: string;
  fact_type: string;
  status: ReviewStatus;
  /** The current structured values of the fact. */
  values: Record<string, unknown>;
  /** The machine-extracted values, preserved unchanged. */
  original_values: Record<string, unknown>;
  evidence_excerpt: string;
  transcript_start: number | null;
  transcript_end: number | null;
  match_type: string | null;
  match_score: number | null;
  speaker: string | null;
  grounded: boolean;
  /** True when the record predates the review workflow. */
  legacy: boolean;
  reviewer_user_id: string | null;
  reviewed_at: string | null;
  reason: string | null;
  revision_version: number;
  source_revision: number;
}

/** One entry in a fact's append-only review history. */
export interface ReviewRevision {
  revision_id: string;
  fact_id: string;
  sequence: number;
  action: ReviewAction;
  resulting_status: ReviewStatus;
  reviewer_user_id: string | null;
  reviewed_at: string;
  reason: string | null;
  previous_values: Record<string, unknown>;
  resulting_values: Record<string, unknown>;
}

/** A fact with its complete revision history. */
export interface ReviewFactDetail extends ReviewFact {
  history: ReviewRevision[];
}

/** Response body for listing reviewable facts. */
export interface ReviewListResponse {
  meeting_id: string;
  facts: ReviewFact[];
  returned_count: number;
  total_count: number;
  limit: number;
  offset: number;
}

/** Response body for a single review decision. */
export interface ReviewActionResponse {
  fact: ReviewFact;
  revision: ReviewRevision;
}

/** Response body for a bulk confirmation. */
export interface ReviewBulkConfirmResponse {
  affected: number;
  fact_ids: string[];
  skipped: Array<{ fact_id: string; reason: string }>;
}
