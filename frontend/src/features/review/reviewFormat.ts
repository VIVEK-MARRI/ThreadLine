/* Fact review formatting and vocabulary (Stage 52).
 *
 * Pure helpers only: no fetching, no React, no side effects.  Everything
 * here mirrors the Stage 51 backend contract, so the workspace never
 * invents a field, a status, or a value the server did not send.
 */

import type { StatusTone } from "../../components/ui/status";
import type { ReviewFact, ReviewStatus } from "../../types/review";

/** Review statuses the Stage 51 API can return. */
export const REVIEW_STATUSES: ReviewStatus[] = [
  "proposed",
  "confirmed",
  "rejected",
  "edited",
];

/** Fact types the Stage 51 extraction model supports. */
export const REVIEW_FACT_TYPES = ["issue", "task", "decision", "risk"] as const;

export type ReviewFactType = (typeof REVIEW_FACT_TYPES)[number];

/** How a field behaves in the edit form. */
export type EditableFieldKind = "text" | "nullable-text";

export interface EditableField {
  /** Field name as the API understands it. */
  name: string;
  /** Human label for the control. */
  label: string;
  kind: EditableFieldKind;
  hint: string;
}

/**
 * The editable field vocabulary, per fact type.
 *
 * This mirrors the backend's EDITABLE_FIELDS exactly: the API rejects a
 * field the fact type does not carry, so the form must not offer one.
 */
const FIELD_VOCABULARY: Record<ReviewFactType, EditableField[]> = {
  issue: [
    {
      name: "description",
      label: "Description",
      kind: "text",
      hint: "What the transcript actually says about this issue.",
    },
  ],
  task: [
    {
      name: "description",
      label: "Description",
      kind: "text",
      hint: "What the transcript actually says about this task.",
    },
    {
      name: "owner",
      label: "Owner",
      kind: "nullable-text",
      hint: "Leave empty when the transcript names no owner.",
    },
    {
      name: "deadline",
      label: "Deadline",
      kind: "nullable-text",
      hint: "Leave empty when the transcript states no deadline.",
    },
  ],
  decision: [
    {
      name: "description",
      label: "Description",
      kind: "text",
      hint: "What the transcript actually says about this decision.",
    },
  ],
  risk: [
    {
      name: "description",
      label: "Description",
      kind: "text",
      hint: "What the transcript actually says about this risk.",
    },
    {
      name: "severity",
      label: "Severity",
      kind: "nullable-text",
      hint: "Leave empty unless the transcript states a severity.",
    },
  ],
};

/** The editable fields for a fact type. Unknown types get description only. */
export function editableFieldsFor(factType: string): EditableField[] {
  const vocabulary = FIELD_VOCABULARY[factType as ReviewFactType];
  return vocabulary ?? FIELD_VOCABULARY.issue;
}

/** A readable label for a review status. */
export function statusLabel(status: string): string {
  switch (status) {
    case "proposed":
      return "Proposed";
    case "confirmed":
      return "Confirmed";
    case "rejected":
      return "Rejected";
    case "edited":
      return "Edited";
    default:
      return status;
  }
}

/** A readable explanation of what a status means. */
export function statusDescription(status: string): string {
  switch (status) {
    case "proposed":
      return "Extracted automatically. No human decision yet.";
    case "confirmed":
      return "A reviewer confirmed this fact as extracted.";
    case "rejected":
      return "A reviewer rejected this fact. It is not an effective fact.";
    case "edited":
      return "A reviewer corrected the structured values of this fact.";
    default:
      return "";
  }
}

/** Tone for a review status. Meaning is always carried by the label too. */
export function statusTone(status: string): StatusTone {
  switch (status) {
    case "proposed":
      return "neutral";
    case "confirmed":
      return "success";
    case "rejected":
      return "danger";
    case "edited":
      return "info";
    default:
      return "neutral";
  }
}

/** A readable label for a fact type. */
export function factTypeLabel(factType: string): string {
  switch (factType) {
    case "issue":
      return "Issue";
    case "task":
      return "Task";
    case "decision":
      return "Decision";
    case "risk":
      return "Risk";
    default:
      return factType;
  }
}

/** True when a value is absent (null, undefined, or only whitespace). */
export function isEmptyValue(value: unknown): boolean {
  if (value === null || value === undefined) return true;
  if (typeof value === "string") return value.trim().length === 0;
  return false;
}

/** Display text for a structured value; absent values read as "Not stated". */
export function formatFactValue(value: unknown): string {
  if (isEmptyValue(value)) return "Not stated";
  return String(value);
}

/** The fields whose current value differs from the machine-extracted one. */
export function correctedFields(fact: ReviewFact): string[] {
  const original = fact.original_values ?? {};
  const current = fact.values ?? {};
  const names = new Set([...Object.keys(original), ...Object.keys(current)]);
  const corrected: string[] = [];
  for (const name of names) {
    const before = original[name];
    const after = current[name];
    if (isEmptyValue(before) && isEmptyValue(after)) continue;
    if (String(before ?? "") !== String(after ?? "")) corrected.push(name);
  }
  return corrected.sort();
}

/** A label for the grounding state of an excerpt. */
export function groundingLabel(fact: ReviewFact): string {
  if (!fact.grounded) {
    return fact.legacy ? "Legacy record (never verified)" : "Not verified against the transcript";
  }
  switch (fact.match_type) {
    case "exact":
      return "Verified — exact match";
    case "normalized":
      return "Verified — formatting normalised";
    case "fuzzy":
      return "Verified — close match";
    default:
      return "Verified against the transcript";
  }
}

/** Tone for the grounding state. The label always carries the meaning. */
export function groundingTone(fact: ReviewFact): StatusTone {
  if (!fact.grounded) return "warning";
  return "success";
}

/** Human label for a grounding match type, without claiming verification. */
export function matchTypeLabel(matchType: string | null): string {
  switch (matchType) {
    case "exact":
      return "Exact match";
    case "normalized":
      return "Normalised match";
    case "fuzzy":
      return "Close match";
    case "unverified":
      return "Not located";
    case "legacy":
      return "Legacy";
    default:
      return "Unknown";
  }
}

/** The transcript span a fact's evidence came from, when the API gave one. */
export function evidenceSpanLabel(fact: ReviewFact): string | null {
  if (fact.transcript_start === null || fact.transcript_end === null) return null;
  return `Characters ${fact.transcript_start}–${fact.transcript_end}`;
}

/** A short, reviewer-facing summary of one fact for the queue row. */
export function factSummary(fact: ReviewFact): string {
  const description = fact.values?.["description"];
  if (!isEmptyValue(description)) return String(description);
  const original = fact.original_values?.["description"];
  if (!isEmptyValue(original)) return String(original);
  return "No description recorded";
}
