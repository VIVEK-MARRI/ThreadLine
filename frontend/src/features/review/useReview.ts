/* Fact review data layer (Stage 52).
 *
 * Every read is tenant-scoped and backed by the central API client.  The
 * review queue is keyed by meeting, because the backend lists reviewable
 * facts per meeting: there is deliberately no global cross-meeting queue.
 *
 * Mutation behaviour
 * ------------------
 * - A successful decision invalidates the review namespace for the
 *   organisation, so the queue, the fact and its history all refresh.
 * - A 409 (stale write) is NOT retried.  The authoritative fact and its
 *   history are refetched, and the failure is surfaced so the reviewer can
 *   decide what to do against the current state.
 * - Mutations never retry (the app's QueryClient disables mutation retry),
 *   so a double submission is prevented by the pending state, not by a
 *   silent second attempt.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { reviewsApi, type ReviewFactFilters, type ReviewEditPatch } from "../../api/reviews";
import { queryKeys } from "../../api/keys";
import { useOrganisation } from "../../auth/OrganisationContext";
import type { ReviewActionResponse, ReviewFactDetail, ReviewListResponse } from "../../types/review";

/** The review queue for one meeting. */
export function useReviewQueue(
  meetingId: string,
  filters: ReviewFactFilters,
): ReturnType<typeof useQuery<ReviewListResponse>> {
  const { organisationId } = useOrganisation();
  return useQuery<ReviewListResponse>({
    queryKey: queryKeys.reviewFacts(organisationId ?? "", meetingId, {
      status: filters.status ?? null,
      fact_type: filters.fact_type ?? null,
      limit: filters.limit ?? 25,
      offset: filters.offset ?? 0,
    }),
    queryFn: () => reviewsApi.listFacts(meetingId, filters),
    enabled: Boolean(organisationId && meetingId),
    staleTime: 10_000,
  });
}

/** One fact with its full revision history. */
export function useReviewFact(
  factId: string | null,
): ReturnType<typeof useQuery<ReviewFactDetail>> {
  const { organisationId } = useOrganisation();
  return useQuery<ReviewFactDetail>({
    queryKey: queryKeys.reviewFact(organisationId ?? "", factId ?? ""),
    queryFn: () => reviewsApi.detail(factId as string),
    enabled: Boolean(organisationId && factId),
    staleTime: 5_000,
  });
}

/** Invalidate every review read for the organisation. */
function useReviewInvalidation(): (meetingId?: string) => void {
  const queryClient = useQueryClient();
  const { organisationId } = useOrganisation();
  return (meetingId?: string) => {
    if (!organisationId) return;
    void queryClient.invalidateQueries({
      queryKey: ["tl", organisationId, "review"],
    });
    if (meetingId) {
      void queryClient.invalidateQueries({
        queryKey: queryKeys.meetingSection(organisationId, meetingId, "extraction"),
      });
    }
  };
}

export function useConfirmFact(meetingId: string) {
  const invalidate = useReviewInvalidation();
  return useMutation<
    ReviewActionResponse,
    unknown,
    { factId: string; expectedVersion: number; reason?: string | null }
  >({
    mutationFn: ({ factId, expectedVersion, reason }) =>
      reviewsApi.confirm(factId, expectedVersion, reason),
    onSuccess: () => invalidate(meetingId),
    onError: () => invalidate(meetingId),
  });
}

export function useRejectFact(meetingId: string) {
  const invalidate = useReviewInvalidation();
  return useMutation<
    ReviewActionResponse,
    unknown,
    { factId: string; expectedVersion: number; reason?: string | null }
  >({
    mutationFn: ({ factId, expectedVersion, reason }) =>
      reviewsApi.reject(factId, expectedVersion, reason),
    onSuccess: () => invalidate(meetingId),
    onError: () => invalidate(meetingId),
  });
}

export function useEditFact(meetingId: string) {
  const invalidate = useReviewInvalidation();
  return useMutation<
    ReviewActionResponse,
    unknown,
    { factId: string; expectedVersion: number; patch: ReviewEditPatch }
  >({
    mutationFn: ({ factId, expectedVersion, patch }) =>
      reviewsApi.edit(factId, expectedVersion, patch),
    onSuccess: () => invalidate(meetingId),
    onError: () => invalidate(meetingId),
  });
}

export function useBulkConfirm(meetingId: string) {
  const invalidate = useReviewInvalidation();
  return useMutation<
    import("../../types/review").ReviewBulkConfirmResponse,
    unknown,
    { expectedVersions: Record<string, number>; reason?: string | null }
  >({
    mutationFn: ({ expectedVersions, reason }) =>
      reviewsApi.bulkConfirm(meetingId, expectedVersions, reason),
    onSuccess: () => invalidate(meetingId),
    onError: () => invalidate(meetingId),
  });
}
