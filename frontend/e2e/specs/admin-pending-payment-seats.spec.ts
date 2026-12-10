import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * Pay-first roster adds hold a seat until the family pays the first month.
 * Staff see who the held seats are for and can cancel a mistaken link.
 */

const ACADEMY = "academy-e2e";
const SESSION_ID = "sess-pay-first";
const HOLD_ID = "hold-1";

const HOLD = {
  hold_id: HOLD_ID,
  session_id: SESSION_ID,
  student_id: "stu-held",
  student_name: "Hana Held",
  parent_id: "parent-held",
  source: "roster_add",
  status: "pending",
  invoice_id: "inv-1",
  amount_cents: 7500,
  period: "2026-12",
  expires_at: new Date(Date.now() + 40 * 3600000).toISOString(),
  created_at: new Date().toISOString(),
};

function fulfillJson(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

async function stub(page: Page, cancel: { status: number; body: unknown }) {
  let held = [HOLD];
  const cancelCalls: string[] = [];
  await page.route("**/api/v2/me", (route) =>
    fulfillJson(route, {
      user_id: "user-admin-e2e",
      email: "admin@example.com",
      academy_id: ACADEMY,
      roles: ["admin", "owner"],
    }),
  );
  await page.route("**/api/v2/me/memberships", (route) =>
    fulfillJson(route, {
      memberships: [
        {
          academy_id: ACADEMY,
          academy_name: "Academy E2E",
          academy_slug: ACADEMY,
          roles: ["admin", "owner"],
          status: "active",
          is_default: true,
        },
      ],
      active_academy_id: ACADEMY,
    }),
  );
  await page.route("**/api/v2/admin/**", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.startsWith("/api/v2/admin/messages")) {
      return fulfillJson(route, { messages: [], unread_count: 0 });
    }
    if (request.method() === "POST" && path === `/api/v2/admin/pending-seats/${HOLD_ID}/cancel`) {
      cancelCalls.push(path);
      if (cancel.status === 200) held = [];
      return fulfillJson(route, cancel.body, cancel.status);
    }
    if (request.method() !== "GET") return route.fallback();
    if (path === `/api/v2/admin/sessions/${SESSION_ID}`) {
      const start = new Date(Date.now() + 7 * 86400000).toISOString();
      return fulfillJson(route, {
        session_id: SESSION_ID,
        coach_id: "coach-1",
        coach_name: "Coach One",
        title: "Tuesday 6:00 PM Beginner",
        location: "Court 1",
        start_at: start,
        end_at: start,
        days_of_week: ["Tue"],
        start_time: "18:00",
        end_time: "18:45",
        timezone: "America/Chicago",
        capacity: 12,
        amount_cents: 7500,
        status: "scheduled",
        enrolled_count: 0,
        waitlist_count: 0,
      });
    }
    if (path === `/api/v2/admin/sessions/${SESSION_ID}/pending-seats`) {
      return fulfillJson(route, { pending: held });
    }
    if (path === `/api/v2/admin/sessions/${SESSION_ID}/enrollments`) {
      return fulfillJson(route, { enrollments: [] });
    }
    if (path === `/api/v2/admin/sessions/${SESSION_ID}/occurrences`) {
      return fulfillJson(route, { occurrences: [] });
    }
    if (path === `/api/v2/admin/sessions/${SESSION_ID}/waitlist`) {
      return fulfillJson(route, { waitlist: [] });
    }
    if (path === "/api/v2/admin/users") return fulfillJson(route, { users: [] });
    return fulfillJson(route, {});
  });
  return cancelCalls;
}

test.describe("roster seats waiting on payment", () => {
  test("a held seat is listed and staff can cancel its payment link", async ({ page }) => {
    const calls = await stub(page, { status: 200, body: { pending: [] } });
    await page.goto(`/admin/sessions/${SESSION_ID}`);

    const section = page.getByTestId("pending-payment-seats");
    await expect(section).toContainText("Waiting on payment");
    await expect(section).toContainText("Hana Held");
    await expect(section).toContainText("$75");

    await section.getByRole("button", { name: "Cancel link" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toContainText("Cancel this payment link and free the seat?");
    await dialog.getByRole("button", { name: "Cancel link" }).click();

    await expect(page.getByTestId("pending-payment-seats")).toHaveCount(0);
    expect(calls).toHaveLength(1);
  });

  test("a refused cancel explains why and keeps the seat", async ({ page }) => {
    const reason =
      "The family has paid or is paying right now, so the link stays. Check again in a few minutes.";
    await stub(page, { status: 409, body: { detail: reason } });
    await page.goto(`/admin/sessions/${SESSION_ID}`);

    await page.getByTestId("pending-payment-seats").getByRole("button", { name: "Cancel link" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("button", { name: "Cancel link" }).click();

    await expect(dialog).toContainText("paying right now");
    await expect(page.getByTestId(`pending-seat-row-${HOLD_ID}`)).toBeVisible();
  });
});
