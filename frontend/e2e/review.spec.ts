import { expect, test } from "@playwright/test";
import {
  expectNoAxeViolations,
  expectNoHorizontalOverflow,
  expectNoSevereBrowserIssues,
  loginViaApi,
  selectOrganisation,
  trackBrowserIssues,
} from "./helpers";

/* Fact review workspace in a real browser (Stage 52).
 *
 * The seeded backend has no stored extraction, so the queue is legitimately
 * empty.  What this test protects is the part that must always hold: the
 * workspace loads inside the meeting workflow, states honestly that there is
 * nothing to review yet, stays accessible, and breaks nothing on the way.
 */

test("the fact review workspace opens from a meeting and behaves honestly", async ({
  page,
  request,
}) => {
  const issues = trackBrowserIssues(page);
  await loginViaApi(page, request);
  await page.goto("/app/meetings");
  await expect(page.getByRole("heading", { name: "Meetings", exact: true })).toBeVisible();
  await selectOrganisation(page, "E2E Alpha Org");

  await page.getByRole("link", { name: "E2E Alpha Launch Review" }).click();
  await expect(page.getByRole("heading", { name: "E2E Alpha Launch Review" })).toBeVisible();

  // The review queue is reachable from the meeting's facts section.
  await page.getByRole("link", { name: "Review facts" }).click();
  await expect(page.getByRole("heading", { name: "Fact review" })).toBeVisible();

  // The limitation is stated, not hidden.
  await expect(page.getByText("What a review decision changes today")).toBeVisible();

  // With no stored extraction the queue is honestly empty.
  await expect(page.getByText("Nothing to review here")).toBeVisible();

  await expectNoHorizontalOverflow(page);
  await expectNoAxeViolations(page);
  expectNoSevereBrowserIssues(issues);
});

test("the fact review workspace is reachable by its own route", async ({
  page,
  request,
}) => {
  const issues = trackBrowserIssues(page);
  await loginViaApi(page, request);
  // The organisation switcher lives in the application shell, so the
  // organisation is selected from inside the app before navigating.
  await page.goto("/app/meetings");
  await expect(page.getByRole("heading", { name: "Meetings", exact: true })).toBeVisible();
  await selectOrganisation(page, "E2E Alpha Org");

  await page.goto("/app/meetings/e2e-alpha-launch/review");
  await expect(page.getByRole("heading", { name: "Fact review" })).toBeVisible();
  // The breadcrumb trail leads back into the meeting workflow.
  const breadcrumb = page.getByRole("navigation", { name: "Breadcrumb" });
  await expect(breadcrumb.getByRole("link", { name: "Meetings" })).toBeVisible();
  await expect(breadcrumb.getByRole("link", { name: "e2e-alpha-launch" })).toBeVisible();

  await expectNoHorizontalOverflow(page);
  await expectNoAxeViolations(page);
  expectNoSevereBrowserIssues(issues);
});
