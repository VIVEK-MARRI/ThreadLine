import { useState } from "react";
import type { ReviewEditPatch } from "../../api/reviews";
import type { ReviewFact } from "../../types/review";
import { Button } from "../../components/ui/Button";
import { Field, Input } from "../../components/ui/Input";
import { editableFieldsFor, isEmptyValue } from "./reviewFormat";

/* Type-aware correction form.
 *
 * The form only offers the fields the fact type actually carries, and it
 * preserves the distinction the API relies on:
 *   - a field the reviewer did not touch is omitted from the payload;
 *   - a field the reviewer cleared is sent as an explicit `null`.
 *
 * The draft lives here, so a failed save (including a 409 stale write)
 * leaves the reviewer's unsaved input untouched.
 */

export function ReviewEditForm({
  fact,
  pending,
  disabled,
  onSubmit,
  onCancel,
}: {
  fact: ReviewFact;
  pending: boolean;
  disabled: boolean;
  onSubmit: (patch: ReviewEditPatch) => void;
  onCancel: () => void;
}): React.JSX.Element {
  const fields = editableFieldsFor(fact.fact_type);
  const [draft, setDraft] = useState<Record<string, string>>(() => {
    const initial: Record<string, string> = {};
    for (const field of fields) {
      const value = fact.values?.[field.name];
      initial[field.name] = isEmptyValue(value) ? "" : String(value);
    }
    return initial;
  });
  const [error, setError] = useState<string | null>(null);
  const [reason, setReason] = useState("");

  function currentValue(name: string): string {
    const value = fact.values?.[name];
    return isEmptyValue(value) ? "" : String(value);
  }

  function changedFields(): string[] {
    return fields
      .filter((field) => (draft[field.name] ?? "").trim() !== currentValue(field.name).trim())
      .map((field) => field.name);
  }

  function handleSubmit(event: React.FormEvent): void {
    event.preventDefault();
    const changed = changedFields();
    if (changed.length === 0) {
      setError("Nothing has changed yet.");
      return;
    }
    const patch: ReviewEditPatch = {};
    for (const field of fields) {
      if (!changed.includes(field.name)) continue;
      const value = (draft[field.name] ?? "").trim();
      if (field.kind === "text") {
        if (!value) {
          setError("A description is required.");
          return;
        }
        patch.description = value;
      } else if (field.name === "owner") {
        // An explicit empty value clears a nullable field.
        patch.owner = value === "" ? null : value;
      } else if (field.name === "deadline") {
        patch.deadline = value === "" ? null : value;
      } else if (field.name === "severity") {
        patch.severity = value === "" ? null : value;
      }
    }
    if (reason.trim()) patch.reason = reason.trim();
    setError(null);
    onSubmit(patch);
  }

  return (
    <form onSubmit={handleSubmit} className="tl-review-form">
      {fields.map((field) => {
        const inputId = `tl-review-edit-${field.name}`;
        return (
          <Field
            key={field.name}
            label={field.label}
            htmlFor={inputId}
            hint={field.hint}
            required={field.kind === "text"}
          >
            <Input
              id={inputId}
              value={draft[field.name] ?? ""}
              onChange={(event) =>
                setDraft((current) => ({ ...current, [field.name]: event.target.value }))
              }
              disabled={disabled || pending}
            />
          </Field>
        );
      })}
      <Field
        label="Reason (optional)"
        htmlFor="tl-review-edit-reason"
        hint="Recorded with the revision so the history explains the change."
      >
        <Input
          id="tl-review-edit-reason"
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          disabled={disabled || pending}
        />
      </Field>
      {error ? (
        <p className="tl-error-text" role="alert">
          {error}
        </p>
      ) : null}
      <div className="tl-review-form-actions">
        <Button type="submit" variant="primary" loading={pending} disabled={disabled}>
          Save corrections
        </Button>
        <Button variant="ghost" onClick={onCancel} disabled={pending}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
