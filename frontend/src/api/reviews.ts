/* Fact review API (Stage 52).
 *
 * Contract only: the review UI is this stage, and the backend is the
 * source of truth for the domain rules (Stage 51).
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

  confirm(factId: string, reason?: string | null): Promise<ReviewActionResponse> {
    return request<ReviewActionResponse>(
      `/api/v1/reviews/facts/${encodeURIComponent(factId)}/confirm`,
      { method: "POST", body: { reason: reason ?? null } },
    );
  },

  reject(factId: string, reason?: string | null): Promise<ReviewActionResponse> {
    return request<ReviewActionResponse>(
      `/api/v1/reviews/facts/${encodeURIComponent(factId)}/reject`,
      { method: "POST", body: { reason: reason ?? null } },
    );
  },

  edit(factId: string, patch: ReviewEditPatch): Promise<ReviewActionResponse> {
    return request<ReviewActionResponse>(
      `/api/v1/reviews/facts/${encodeURIComponent(factId)}/edit`,
      { method: "POST", body: patch },
    );
  },

  bulkConfirm(
    meetingId: string,
    factIds: string[],
    reason?: string | null,
  ): Promise<ReviewBulkConfirmResponse> {
    return request<ReviewBulkConfirmResponse>(
      `/api/v1/reviews/meetings/${encodeURIComponent(meetingId)}/confirm`,
      { method: "POST", body: { fact_ids: factIds, reason: reason ?? null } },
    );
  },
};
