/* Fact review API (Stage 51).  Contract only: the review UI is Stage 52. */

import { request } from "./client";
import type {
  ReviewActionResponse,
  ReviewBulkConfirmResponse,
  ReviewFactDetail,
  ReviewListResponse,
} from "../types/review";

export const reviewsApi = {
  listFacts(
    meetingId: string,
    params?: {
      status?: string;
      fact_type?: string;
      limit?: number;
      offset?: number;
    },
  ): Promise<ReviewListResponse> {
    return request<ReviewListResponse>(
      `/api/v1/reviews/meetings/${encodeURIComponent(meetingId)}/facts`,
      { query: params },
    );
  },

  detail(factId: string): Promise<ReviewFactDetail> {
    return request<ReviewFactDetail>(
      `/api/v1/reviews/facts/${encodeURIComponent(factId)}`,
    );
  },

  confirm(factId: string, reason?: string): Promise<ReviewActionResponse> {
    return request<ReviewActionResponse>(
      `/api/v1/reviews/facts/${encodeURIComponent(factId)}/confirm`,
      { method: "POST", body: { reason: reason ?? null } },
    );
  },

  reject(factId: string, reason?: string): Promise<ReviewActionResponse> {
    return request<ReviewActionResponse>(
      `/api/v1/reviews/facts/${encodeURIComponent(factId)}/reject`,
      { method: "POST", body: { reason: reason ?? null } },
    );
  },

  edit(
    factId: string,
    patch: {
      description?: string | null;
      owner?: string | null;
      deadline?: string | null;
      severity?: string | null;
      reason?: string | null;
    },
  ): Promise<ReviewActionResponse> {
    return request<ReviewActionResponse>(
      `/api/v1/reviews/facts/${encodeURIComponent(factId)}/edit`,
      { method: "POST", body: patch },
    );
  },

  bulkConfirm(
    meetingId: string,
    factIds: string[],
    reason?: string,
  ): Promise<ReviewBulkConfirmResponse> {
    return request<ReviewBulkConfirmResponse>(
      `/api/v1/reviews/meetings/${encodeURIComponent(meetingId)}/confirm`,
      { method: "POST", body: { fact_ids: factIds, reason: reason ?? null } },
    );
  },
};
