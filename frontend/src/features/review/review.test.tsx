import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { jsonResponse, renderAtRoute } from "../../test/harness";

/* Fact review workspace tests (Stage 52).
 *
 * Every case stubs the real backend contract: the queue, the fact detail,
 * and the decision endpoints.  No production mock data beyond what the API
 * actually returns.
 */

const WAIT = { timeout: 15000 } as const;

type Stub = (
  method: string,
  pathname: string,
  init: RequestInit,
  query?: string,
) => Response | Promise<Response> | null;

function membership(orgId: string, name: string, role: string) {
  return {
    organisation: {
      organisation_id: orgId,
      name,
      slug: name.toLowerCase(),
      status: "ACTIVE",
      created_at: "2026-01-01T00:00:00Z",
    },
    role,
    status: "ACTIVE",
  };
}

function mePayload(email: string, memberships: ReturnType<typeof membership>[]) {
  return {
    user: { user_id: "u-12", email, status: "ACTIVE", created_at: "2026-01-01T00:00:00Z" },
    memberships,
  };
}

const EXCERPT = "We are still blocked on the payment gateway.";

function fact(overrides: Record<string, unknown> = {}) {
  return {
    fact_id: "fact-1",
    meeting_id: "m-1",
    fact_type: "issue",
    status: "proposed",
    values: { description: "The payment gateway is blocked." },
    original_values: { description: "The payment gateway is blocked." },
    evidence_excerpt: EXCERPT,
    transcript_start: 0,
    transcript_end: 38,
    match_type: "exact",
    match_score: 1,
    speaker: "Rahul",
    grounded: true,
    legacy: false,
    reviewer_user_id: null,
    reviewed_at: null,
    reason: null,
    revision_version: 1,
    source_revision: 1,
    ...overrides,
  };
}

function revision(overrides: Record<string, unknown> = {}) {
  return {
    revision_id: "rev-1",
    fact_id: "fact-1",
    sequence: 1,
    action: "proposed",
    resulting_status: "proposed",
    reviewer_user_id: null,
    reviewed_at: "2026-08-23T22:05:00Z",
    reason: null,
    previous_values: {},
    resulting_values: { description: "The payment gateway is blocked." },
    ...overrides,
  };
}

function detail(overrides: Record<string, unknown> = {}) {
  return { ...fact(), history: [revision()], ...overrides };
}

function queueResponse(facts: unknown[], overrides: Record<string, unknown> = {}) {
  return {
    meeting_id: "m-1",
    facts,
    returned_count: facts.length,
    total_count: facts.length,
    limit: 25,
    offset: 0,
    ...overrides,
  };
}

function sessionStub(role: string): Stub {
  return (_method, pathname) => {
    if (pathname === "/api/v1/auth/me") {
      return jsonResponse(200, mePayload("sam@example.com", [membership("org-a", "Alpha", role)]));
    }
    return null;
  };
}

function baseStub(role: string, facts: unknown[] = [fact()]): Stub {
  return (method, pathname, init, query) => {
    const session = sessionStub(role)(method, pathname, init, query);
    if (session) return session;
    if (method === "GET" && pathname === "/api/v1/reviews/meetings/m-1/facts") {
      if (query && query.includes("status=confirmed")) {
        const confirmed = facts.filter(
          (entry) => (entry as { status: string }).status === "confirmed",
        );
        return jsonResponse(200, queueResponse(confirmed));
      }
      return jsonResponse(200, queueResponse(facts));
    }
    if (method === "GET" && pathname === "/api/v1/reviews/facts/fact-1") {
      return jsonResponse(200, detail());
    }
    return null;
  };
}

function renderReview(stub: Stub) {
  sessionStorage.setItem("tl.session.token", "good-token");
  // The shared harness types its stub as returning a Response, while its
  // fetch mock is async — so a stub that returns a promise (a deliberately
  // gated request) resolves correctly at runtime.  The cast is local to this
  // test file.
  return renderAtRoute(
    "/app/meetings/m-1/review",
    stub as unknown as Parameters<typeof renderAtRoute>[1],
  );
}

describe("fact review workspace", () => {
  it("lists reviewable facts with their type and status", async () => {
    renderReview(
      baseStub("ADMIN", [
        fact(),
        fact({ fact_id: "fact-2", fact_type: "task", status: "confirmed" }),
      ]),
    );

    await waitFor(() => {
      expect(screen.getByText(/of \d+ reviewable facts/)).toBeInTheDocument();
    }, WAIT);
    const queue = within(screen.getByRole("list", { name: "Reviewable facts" }));
    expect(queue.getByText("Issue")).toBeInTheDocument();
    expect(queue.getByText("Task")).toBeInTheDocument();
    expect(queue.getByText("Proposed")).toBeInTheDocument();
    expect(queue.getByText("Confirmed")).toBeInTheDocument();
  });

  it("filters the queue by review status", async () => {
    const calls: string[] = [];
    const inner = baseStub("ADMIN");
    const stub: Stub = (method, pathname, init, query) => {
      if (pathname.startsWith("/api/v1/reviews/meetings")) {
        calls.push(query ?? "");
      }
      return inner(method, pathname, init, query);
    };
    renderReview(stub);

    await waitFor(() => {
      expect(screen.getByLabelText("Status")).toBeInTheDocument();
    }, WAIT);
    await userEvent.selectOptions(screen.getByLabelText("Status"), "confirmed");

    await waitFor(() => {
      expect(calls.some((entry) => entry.includes("status=confirmed"))).toBe(true);
    }, WAIT);
  });

  it("shows an empty state when the meeting has no reviewable facts", async () => {
    renderReview(baseStub("ADMIN", []));

    await waitFor(() => {
      expect(screen.getByText("Nothing to review here")).toBeInTheDocument();
    }, WAIT);
    expect(screen.getByText(/no reviewable facts yet/i)).toBeInTheDocument();
  });

  it("shows an error state and retries when the queue fails", async () => {
    let attempts = 0;
    const inner = baseStub("ADMIN");
    const stub: Stub = (method, pathname, init, query) => {
      if (pathname === "/api/v1/reviews/meetings/m-1/facts" && method === "GET") {
        attempts += 1;
        // The query client retries once, so the error state is only visible
        // after both automatic attempts fail.
        if (attempts <= 2) return jsonResponse(500, { detail: "boom" });
      }
      return inner(method, pathname, init, query);
    };
    renderReview(stub);

    await waitFor(() => {
      expect(screen.getByText("Couldn't load the review queue")).toBeInTheDocument();
    }, WAIT);
    await userEvent.click(screen.getByRole("button", { name: /try again/i }));

    await waitFor(() => {
      expect(screen.getByText("The payment gateway is blocked.")).toBeInTheDocument();
    }, WAIT);
  });

  it("renders the fact detail with its evidence and provenance", async () => {
    renderReview(baseStub("ADMIN"));

    await waitFor(() => {
      expect(screen.getByText("Source evidence")).toBeInTheDocument();
    }, WAIT);
    expect(screen.getByText(EXCERPT)).toBeInTheDocument();
    expect(screen.getByText("Verified — exact match")).toBeInTheDocument();
    expect(screen.getByText("Characters 0–38")).toBeInTheDocument();
    expect(screen.getByText("Rahul")).toBeInTheDocument();
    expect(screen.getByText("Exact match")).toBeInTheDocument();
    // The history is shown, oldest first.
    expect(screen.getByText("Revision history")).toBeInTheDocument();
    expect(screen.getByText("#1")).toBeInTheDocument();
  });

  it("offers only the fields the fact type supports", async () => {
    const taskFact = fact({
      fact_id: "fact-task",
      fact_type: "task",
      values: { description: "Chase the vendor.", owner: "Ravi", deadline: "Friday" },
      original_values: { description: "Chase the vendor.", owner: "Ravi", deadline: "Friday" },
    });
    const inner = baseStub("ADMIN");
    const stub: Stub = (method, pathname, init, query) => {
      if (method === "GET" && pathname === "/api/v1/reviews/meetings/m-1/facts") {
        return jsonResponse(200, queueResponse([taskFact]));
      }
      if (method === "GET" && pathname === "/api/v1/reviews/facts/fact-task") {
        return jsonResponse(
          200,
          detail({
            fact_id: "fact-task",
            fact_type: "task",
            values: { description: "Chase the vendor.", owner: "Ravi", deadline: "Friday" },
            original_values: {
              description: "Chase the vendor.",
              owner: "Ravi",
              deadline: "Friday",
            },
          }),
        );
      }
      return inner(method, pathname, init, query);
    };
    renderReview(stub);

    await waitFor(() => {
      expect(screen.getByText("Source evidence")).toBeInTheDocument();
    }, WAIT);
    await userEvent.click(screen.getByRole("button", { name: /correct values/i }));

    await waitFor(() => {
      expect(screen.getByLabelText("Owner")).toBeInTheDocument();
    }, WAIT);
    expect(screen.getByLabelText("Deadline")).toBeInTheDocument();
    // A task carries no severity, so no severity control is offered.
    expect(screen.queryByLabelText("Severity")).not.toBeInTheDocument();
  });

  it("sends an explicit null when a nullable field is cleared", async () => {
    const bodies: string[] = [];
    const taskFact = fact({
      fact_type: "task",
      values: { description: "Chase the vendor.", owner: "Ravi", deadline: "Friday" },
      original_values: { description: "Chase the vendor.", owner: "Ravi", deadline: "Friday" },
    });
    const inner = baseStub("ADMIN");
    const stub: Stub = (method, pathname, init, query) => {
      if (method === "GET" && pathname === "/api/v1/reviews/meetings/m-1/facts") {
        return jsonResponse(200, queueResponse([taskFact]));
      }
      if (method === "GET" && pathname === "/api/v1/reviews/facts/fact-1") {
        return jsonResponse(
          200,
          detail({
            fact_type: "task",
            values: { description: "Chase the vendor.", owner: "Ravi", deadline: "Friday" },
            original_values: {
              description: "Chase the vendor.",
              owner: "Ravi",
              deadline: "Friday",
            },
          }),
        );
      }
      if (method === "POST" && pathname === "/api/v1/reviews/facts/fact-1/edit") {
        bodies.push(String(init.body ?? ""));
        return jsonResponse(200, {
          fact: fact({ status: "edited" }),
          revision: revision({ revision_id: "rev-2", sequence: 2, action: "edited", resulting_status: "edited" }),
        });
      }
      return inner(method, pathname, init, query);
    };
    renderReview(stub);

    await waitFor(() => {
      expect(screen.getByText("Source evidence")).toBeInTheDocument();
    }, WAIT);
    await userEvent.click(screen.getByRole("button", { name: /correct values/i }));

    const owner = await screen.findByLabelText("Owner");
    await userEvent.clear(owner);
    await userEvent.click(screen.getByRole("button", { name: /save corrections/i }));

    await waitFor(() => {
      expect(bodies.length).toBe(1);
    }, WAIT);
    const payload = JSON.parse(bodies[0]) as Record<string, unknown>;
    // The cleared field is sent as an explicit null; the untouched deadline
    // is not sent at all.
    expect(payload.owner).toBeNull();
    expect("deadline" in payload).toBe(false);
  });

  it("confirms a fact", async () => {
    let confirmed = false;
    const inner = baseStub("ADMIN");
    const stub: Stub = (method, pathname, init, query) => {
      if (method === "POST" && pathname === "/api/v1/reviews/facts/fact-1/confirm") {
        confirmed = true;
        return jsonResponse(200, {
          fact: fact({ status: "confirmed", reviewer_user_id: "u-12" }),
          revision: revision({
            revision_id: "rev-2",
            sequence: 2,
            action: "confirmed",
            resulting_status: "confirmed",
            reviewer_user_id: "u-12",
          }),
        });
      }
      return inner(method, pathname, init, query);
    };
    renderReview(stub);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /confirm fact/i })).toBeInTheDocument();
    }, WAIT);
    await userEvent.click(screen.getByRole("button", { name: /confirm fact/i }));

    await waitFor(() => {
      expect(confirmed).toBe(true);
    }, WAIT);
  });

  // Finding 1 (Stage 53B audit follow-up): every decision request carries
  // the revision version the reviewer actually loaded, so a second client's
  // change cannot be silently overwritten.
  it("sends the loaded revision version when confirming", async () => {
    const bodies: string[] = [];
    const inner = baseStub("ADMIN");
    const stub: Stub = (method, pathname, init, query) => {
      if (method === "GET" && pathname === "/api/v1/reviews/facts/fact-1") {
        return jsonResponse(200, detail({ revision_version: 7 }));
      }
      if (method === "POST" && pathname === "/api/v1/reviews/facts/fact-1/confirm") {
        bodies.push(String(init.body ?? ""));
        return jsonResponse(200, {
          fact: fact({ status: "confirmed", revision_version: 8 }),
          revision: revision({
            revision_id: "rev-2",
            sequence: 2,
            action: "confirmed",
            resulting_status: "confirmed",
          }),
        });
      }
      return inner(method, pathname, init, query);
    };
    renderReview(stub);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /confirm fact/i })).toBeInTheDocument();
    }, WAIT);
    await userEvent.click(screen.getByRole("button", { name: /confirm fact/i }));

    await waitFor(() => {
      expect(bodies.length).toBe(1);
    }, WAIT);
    const payload = JSON.parse(bodies[0]) as Record<string, unknown>;
    expect(payload.expected_revision_version).toBe(7);
  });

  it("sends the loaded revision version when rejecting", async () => {
    const bodies: string[] = [];
    const inner = baseStub("ADMIN");
    const stub: Stub = (method, pathname, init, query) => {
      if (method === "GET" && pathname === "/api/v1/reviews/facts/fact-1") {
        return jsonResponse(200, detail({ revision_version: 7 }));
      }
      if (method === "POST" && pathname === "/api/v1/reviews/facts/fact-1/reject") {
        bodies.push(String(init.body ?? ""));
        return jsonResponse(200, {
          fact: fact({ status: "rejected", revision_version: 8 }),
          revision: revision({
            revision_id: "rev-2",
            sequence: 2,
            action: "rejected",
            resulting_status: "rejected",
          }),
        });
      }
      return inner(method, pathname, init, query);
    };
    renderReview(stub);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /reject fact/i })).toBeInTheDocument();
    }, WAIT);
    await userEvent.click(screen.getByRole("button", { name: /reject fact/i }));
    const dialog = screen.getByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Reject fact" }));

    await waitFor(() => {
      expect(bodies.length).toBe(1);
    }, WAIT);
    const payload = JSON.parse(bodies[0]) as Record<string, unknown>;
    expect(payload.expected_revision_version).toBe(7);
  });

  it("sends the loaded revision version when correcting values", async () => {
    const bodies: string[] = [];
    const inner = baseStub("ADMIN");
    const stub: Stub = (method, pathname, init, query) => {
      if (method === "GET" && pathname === "/api/v1/reviews/facts/fact-1") {
        return jsonResponse(
          200,
          detail({
            revision_version: 7,
            fact_type: "task",
            values: { description: "Chase the vendor.", owner: "Ravi", deadline: "Friday" },
            original_values: { description: "Chase the vendor.", owner: "Ravi", deadline: "Friday" },
          }),
        );
      }
      if (method === "POST" && pathname === "/api/v1/reviews/facts/fact-1/edit") {
        bodies.push(String(init.body ?? ""));
        return jsonResponse(200, {
          fact: fact({
            status: "edited",
            revision_version: 8,
            values: { description: "Chase the vendor.", owner: null, deadline: "Friday" },
          }),
          revision: revision({
            revision_id: "rev-2",
            sequence: 2,
            action: "edited",
            resulting_status: "edited",
          }),
        });
      }
      return inner(method, pathname, init, query);
    };
    renderReview(stub);

    await waitFor(() => {
      expect(screen.getByText("Source evidence")).toBeInTheDocument();
    }, WAIT);
    await userEvent.click(screen.getByRole("button", { name: /correct values/i }));
    const owner = await screen.findByLabelText("Owner");
    await userEvent.clear(owner);
    await userEvent.click(screen.getByRole("button", { name: /save corrections/i }));

    await waitFor(() => {
      expect(bodies.length).toBe(1);
    }, WAIT);
    const payload = JSON.parse(bodies[0]) as Record<string, unknown>;
    expect(payload.expected_revision_version).toBe(7);
  });

  it("rejects a fact with a reason", async () => {
    const bodies: string[] = [];
    const inner = baseStub("ADMIN");
    const stub: Stub = (method, pathname, init, query) => {
      if (method === "POST" && pathname === "/api/v1/reviews/facts/fact-1/reject") {
        bodies.push(String(init.body ?? ""));
        return jsonResponse(200, {
          fact: fact({ status: "rejected", reason: "never decided" }),
          revision: revision({
            revision_id: "rev-2",
            sequence: 2,
            action: "rejected",
            resulting_status: "rejected",
            reviewer_user_id: "u-12",
            reason: "never decided",
          }),
        });
      }
      return inner(method, pathname, init, query);
    };
    renderReview(stub);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /reject fact/i })).toBeInTheDocument();
    }, WAIT);
    await userEvent.click(screen.getByRole("button", { name: /reject fact/i }));

    const reason = await screen.findByLabelText("Reason (optional)");
    await userEvent.type(reason, "never decided");
    const dialog = screen.getByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Reject fact" }));

    await waitFor(() => {
      expect(bodies.length).toBe(1);
    }, WAIT);
    expect((JSON.parse(bodies[0]) as { reason: string }).reason).toBe("never decided");
  });

  it("does not claim that rejecting a fact changes current intelligence", async () => {
    renderReview(baseStub("ADMIN"));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /reject fact/i })).toBeInTheDocument();
    }, WAIT);
    await userEvent.click(screen.getByRole("button", { name: /reject fact/i }));

    const dialog = screen.getByRole("dialog");
    // The guarantee is stated accurately: rejection removes the fact from
    // the effective-fact set under the review inclusion policies.
    expect(dialog).toHaveTextContent(/excluded from the effective-fact set/i);
    // The copy is honest about the default: intelligence surfaces remain
    // observation-derived unless reviewed-fact retrieval is enabled.
    expect(dialog).not.toHaveTextContent(/excluded from intelligence/i);
    expect(dialog).toHaveTextContent(/by default, reviewed extraction facts are not connected/i);
  });

  it("prevents a duplicate confirmation while the request is in flight", async () => {
    let posts = 0;
    let release = (): void => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const inner = baseStub("ADMIN");
    const stub: Stub = (method, pathname, init, query) => {
      if (method === "POST" && pathname === "/api/v1/reviews/facts/fact-1/confirm") {
        posts += 1;
        return gate.then(() =>
          jsonResponse(200, {
            fact: fact({ status: "confirmed" }),
            revision: revision({
              revision_id: "rev-2",
              sequence: 2,
              action: "confirmed",
              resulting_status: "confirmed",
              reviewer_user_id: "u-12",
            }),
          }),
        );
      }
      return inner(method, pathname, init, query);
    };
    renderReview(stub);

    const button = await screen.findByRole("button", { name: /confirm fact/i });
    await userEvent.click(button);
    await waitFor(() => {
      expect(posts).toBe(1);
    }, WAIT);
    // The control is disabled while the decision is in flight.
    expect(button).toBeDisabled();
    await userEvent.click(button);
    expect(posts).toBe(1);
    release();
  });

  it("refetches and does not retry automatically after a 409 stale write", async () => {
    let posts = 0;
    let detailReads = 0;
    const inner = baseStub("ADMIN");
    const stub: Stub = (method, pathname, init, query) => {
      if (method === "POST" && pathname === "/api/v1/reviews/facts/fact-1/confirm") {
        posts += 1;
        return jsonResponse(409, { detail: "fact 'fact-1' was modified concurrently" });
      }
      if (method === "GET" && pathname === "/api/v1/reviews/facts/fact-1") {
        detailReads += 1;
        return jsonResponse(200, detail());
      }
      return inner(method, pathname, init, query);
    };
    renderReview(stub);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /confirm fact/i })).toBeInTheDocument();
    }, WAIT);
    const readsBefore = detailReads;
    await userEvent.click(screen.getByRole("button", { name: /confirm fact/i }));

    await waitFor(() => {
      expect(screen.getByText("This fact changed while you were working")).toBeInTheDocument();
    }, WAIT);
    // The decision was not retried.
    expect(posts).toBe(1);
    // The authoritative fact and its history were refetched.
    await waitFor(() => {
      expect(detailReads).toBeGreaterThan(readsBefore);
    }, WAIT);
  });

  it("hides review actions from a member and explains why", async () => {
    renderReview(baseStub("MEMBER"));

    await waitFor(() => {
      expect(screen.getByText("Source evidence")).toBeInTheDocument();
    }, WAIT);
    expect(screen.queryByRole("button", { name: /confirm fact/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /reject fact/i })).not.toBeInTheDocument();
    expect(screen.getByText("Reviewing is not available for your role")).toBeInTheDocument();
  });

  it("surfaces a permission denial from the backend", async () => {
    const inner = baseStub("ADMIN");
    const stub: Stub = (method, pathname, init, query) => {
      if (method === "POST" && pathname === "/api/v1/reviews/facts/fact-1/confirm") {
        return jsonResponse(403, { detail: "role 'MEMBER' lacks permission 'FACT_REVIEW'" });
      }
      return inner(method, pathname, init, query);
    };
    renderReview(stub);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /confirm fact/i })).toBeInTheDocument();
    }, WAIT);
    await userEvent.click(screen.getByRole("button", { name: /confirm fact/i }));

    await waitFor(() => {
      expect(screen.getByText("That action did not complete")).toBeInTheDocument();
    }, WAIT);
  });

  it("reports partial bulk confirmation results and skipped reasons", async () => {
    const bodies: string[] = [];
    const inner = baseStub("ADMIN");
    const stub: Stub = (method, pathname, init, query) => {
      if (method === "POST" && pathname === "/api/v1/reviews/meetings/m-1/confirm") {
        bodies.push(String(init.body ?? ""));
        return jsonResponse(200, {
          affected: 1,
          fact_ids: ["fact-1"],
          skipped: [{ fact_id: "fact-2", reason: "already confirmed" }],
        });
      }
      if (method === "GET" && pathname === "/api/v1/reviews/meetings/m-1/facts") {
        return jsonResponse(
          200,
          queueResponse([fact(), fact({ fact_id: "fact-2", status: "confirmed" })]),
        );
      }
      return inner(method, pathname, init, query);
    };
    renderReview(stub);

    await waitFor(() => {
      expect(screen.getByLabelText(/select issue fact fact-1 for bulk confirmation/i)).toBeInTheDocument();
    }, WAIT);
    await userEvent.click(screen.getByLabelText(/select issue fact fact-1 for bulk confirmation/i));
    await userEvent.click(screen.getByRole("button", { name: /confirm selected/i }));

    await waitFor(() => {
      expect(screen.getByText("Bulk confirmation")).toBeInTheDocument();
    }, WAIT);
    expect(screen.getByText(/1 fact confirmed/)).toBeInTheDocument();
    expect(screen.getByText(/fact-2 \(already confirmed\)/)).toBeInTheDocument();
    // The bulk request carries the version of every selected fact.
    await waitFor(() => {
      expect(bodies.length).toBe(1);
    }, WAIT);
    const bulkPayload = JSON.parse(bodies[0]) as Record<string, unknown>;
    expect(bulkPayload.expected_versions).toEqual({ "fact-1": 1 });
  });

  it("refreshes the queue after a successful decision", async () => {
    let queueReads = 0;
    const inner = baseStub("ADMIN");
    const stub: Stub = (method, pathname, init, query) => {
      if (method === "GET" && pathname === "/api/v1/reviews/meetings/m-1/facts") {
        queueReads += 1;
        return jsonResponse(200, queueResponse([fact()]));
      }
      if (method === "POST" && pathname === "/api/v1/reviews/facts/fact-1/confirm") {
        return jsonResponse(200, {
          fact: fact({ status: "confirmed" }),
          revision: revision({
            revision_id: "rev-2",
            sequence: 2,
            action: "confirmed",
            resulting_status: "confirmed",
            reviewer_user_id: "u-12",
          }),
        });
      }
      return inner(method, pathname, init, query);
    };
    renderReview(stub);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /confirm fact/i })).toBeInTheDocument();
    }, WAIT);
    const readsBefore = queueReads;
    await userEvent.click(screen.getByRole("button", { name: /confirm fact/i }));

    await waitFor(() => {
      expect(queueReads).toBeGreaterThan(readsBefore);
    }, WAIT);
  });

  it("keeps the review workspace keyboard reachable", async () => {
    renderReview(baseStub("ADMIN"));

    await waitFor(() => {
      expect(screen.getByText("Source evidence")).toBeInTheDocument();
    }, WAIT);
    const queueButton = screen.getByRole("button", { name: /Issue/ });
    queueButton.focus();
    expect(queueButton).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(queueButton).toHaveAttribute("aria-current", "true");
  });

  it("keeps focus in the reject reason input while typing", async () => {
    renderReview(baseStub("ADMIN"));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /reject fact/i })).toBeInTheDocument();
    }, WAIT);
    await userEvent.click(screen.getByRole("button", { name: /reject fact/i }));
    const input = screen.getByLabelText(/reason \(optional\)/i);
    await userEvent.type(input, "wrong owner");
    expect(input).toHaveFocus();
    expect(input).toHaveValue("wrong owner");
  });

  it("leaves the reject dialog and its reason intact after a 409 stale write", async () => {
    const inner = baseStub("ADMIN");
    const stub: Stub = (method, pathname, init, query) => {
      if (method === "POST" && pathname === "/api/v1/reviews/facts/fact-1/reject") {
        return jsonResponse(409, { detail: "fact 'fact-1' was modified concurrently" });
      }
      return inner(method, pathname, init, query);
    };
    renderReview(stub);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /reject fact/i })).toBeInTheDocument();
    }, WAIT);
    await userEvent.click(screen.getByRole("button", { name: /reject fact/i }));
    await userEvent.type(screen.getByLabelText(/reason \(optional\)/i), "checked by someone else");
    await userEvent.click(screen.getByRole("dialog").querySelector("button.tl-btn-danger") as HTMLElement);

    await waitFor(() => {
      expect(screen.getByText("This fact changed while you were working")).toBeInTheDocument();
    }, WAIT);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByLabelText(/reason \(optional\)/i)).toHaveValue("checked by someone else");
  });

  it("keeps the correction form and draft after a 409 stale write", async () => {
    const inner = baseStub("ADMIN");
    const stub: Stub = (method, pathname, init, query) => {
      if (method === "POST" && pathname === "/api/v1/reviews/facts/fact-1/edit") {
        return jsonResponse(409, { detail: "fact 'fact-1' was modified concurrently" });
      }
      return inner(method, pathname, init, query);
    };
    renderReview(stub);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /correct values/i })).toBeInTheDocument();
    }, WAIT);
    await userEvent.click(screen.getByRole("button", { name: /correct values/i }));
    const description = screen.getByLabelText(/description/i);
    await userEvent.clear(description);
    await userEvent.type(description, "Gateway blocked after deploy");
    await userEvent.click(screen.getByRole("button", { name: /save correction/i }));

    await waitFor(() => {
      expect(screen.getByText("This fact changed while you were working")).toBeInTheDocument();
    }, WAIT);
    expect(screen.getByLabelText(/description/i)).toHaveValue("Gateway blocked after deploy");
  });
});
