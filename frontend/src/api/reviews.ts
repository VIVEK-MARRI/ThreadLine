/* Fact review API (Stage 52).
 *
 * Contract only: the review UI is this stage, and the backend is the
 * source of truth for the domain rules (Stage 51).
 *
 * Every decision request carries the `expected_revision_version` the
 * fact showed the reviewer (Stage 53B audit follow-up).  The backend
 * refuses a decision made against a stale version with 409, so one
 * reviewer's old view can never overwrite another reviewer's newer
 * decision.
 *
 * The edit call preserves the distinction the backend relies on:
 *   - a field that is *omitted* is not changed;
 *   - a field explicitly set to `null` clears it.
 * `JSON.stringify` drops `undefined` values and keeps `null`, so callers
 * pass only the keys they mean to change.
 */

import { request } from "./client";
import type {
  ReviewActionResponse,
  ReviewBulkConfirmResponse,
  ReviewFactDetail,
  ReviewListResponse,
} from "../types/review";

/** Filters the review queue supports, mirroring the API's query contract. */
export interface ReviewFactFilters {
  status?: string | null;
  fact_type?: string | null;
  limit?: number;
  offset?: number;
}

/** A structured-value correction. `null` clears the field explicitly. */
export interface ReviewEditPatch {
  description?: string | null;
  owner?: string | null;
  deadline?: string | null;
  severity?: string | null;
  reason?: string | null;
}

export const reviewsApi = {
  listFacts(
    meetingId: string,
    filters: ReviewFactFilters = {},
  ): Promise<ReviewListResponse> {
    return request<ReviewListResponse>(
      `/api/v1/reviews/meetings/${encodeURIComponent(meetingId)}/facts`,
      { query: { ...filters } },
    );
  },

  detail(factId: string): Promise<ReviewFactDetail> {
    return request<ReviewFactDetail>(
      `/api/v1/reviews/facts/${encodeURIComponent(factId)}`,
    );
  },

  confirm(
    factId: string,
    expectedRevisionVersion: number,
    reason?: string | null,
  ): Promise<ReviewActionResponse> {
    return request<ReviewActionResponse>(
      `/api/v1/reviews/facts/${encodeURIComponent(factId)}/confirm`,
      {
        method: "POST",
        body: {
          expected_revision_version: expectedRevisionVersion,
          reason: reason ?? null,
        },
      },
    );
  },

  reject(
    factId: string,
    expectedRevisionVersion: number,
    reason?: string | null,
  ): Promise<ReviewActionResponse> {
    return request<ReviewActionResponse>(
      `/api/v1/reviews/facts/${encodeURIComponent(factId)}/reject`,
      {
        method: "POST",
        body: {
          expected_revision_version: expectedRevisionVersion,
          reason: reason ?? null,
        },
      },
    );
  },

  edit(
    factId: string,
    expectedRevisionVersion: number,
    patch: ReviewEditPatch,
  ): Promise<ReviewActionResponse> {
    return request<ReviewActionResponse>(
      `/api/v1/reviews/facts/${encodeURIComponent(factId)}/edit`,
      {
        method: "POST",
        body: {
          expected_revision_version: expectedRevisionVersion,
          ...patch,
        },
      },
    );
  },

  bulkConfirm(
    meetingId: string,
    expectedVersions: Record<string, number>,
    reason?: string | null,
  ): Promise<ReviewBulkConfirmResponse> {
    return request<ReviewBulkConfirmResponse>(
      `/api/v1/reviews/meetings/${encodeURIComponent(meetingId)}/confirm`,
      {
        method: "POST",
        body: {
          fact_ids: Object.keys(expectedVersions),
          expected_versions: expectedVersions,
          reason: reason ?? null,
        },
      },
    );
  },
};
