import { test, expect } from "@playwright/test";

import {
  collectConsoleErrors,
  installTenantGuard,
} from "../fixtures/tenant-isolation";
import {
  ACADEMY_A,
  ADMIN_USER_A,
  PARENT_USER,
  fulfillJson,
  stubAcademy,
  stubMe,
  stubMemberships,
  stubParentAcademy,
  stubParentMessages,
  stubParentProfile,
} from "../fixtures/saas-stubs";

test.describe("billing trust and recovery surfaces", () => {
  test("parent payments are ledger-driven and expose invoice recovery actions", async ({
    page,
  }) => {
    const guard = installTenantGuard(page);
    const errors = collectConsoleErrors(page);
    const retryRequests: Array<Record<string, unknown>> = [];

    await stubMe(page, PARENT_USER);
    await stubMemberships(page, [
      { academy_id: ACADEMY_A, academy_name: "Aces Academy", role: "parent" },
    ]);
    // The parent layout fetches this on every /parent/* page (issue #380).
    await stubParentProfile(page);
    await stubParentMessages(page);
    await stubParentAcademy(page);

    await page.route("**/api/v2/parent/payments", (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      return fulfillJson(route, {
        payments: [
          {
            payment_id: "lp_ledger_1",
            amount_cents: 4500,
            currency: "usd",
            status: "paid",
            refunded_cents: 0,
            created_at: "2026-06-01T12:00:00Z",
            session_id: null,
            stripe_invoice_id: "in_test_paid_1",
            stripe_payment_intent_id: "pi_test_paid_1",
          },
        ],
      });
    });
    await page.route("**/api/v2/parent/invoices", (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      return fulfillJson(route, {
        invoices: [
          {
            invoice_id: "inv-open",
            period: "2026-06",
            status: "open",
            total_cents: 9000,
            balance_due_cents: 4500,
            currency: "usd",
            due_date: "2026-06-15",
            pdf_url: null,
            created_at: "2026-06-01T00:00:00Z",
          },
          {
            // Final invoice of a cancelled enrollment (#651): the ledger keeps
            // the historical balance, but the parent owes nothing and must
            // not be offered a Pay button or an autopay opt-in for it.
            invoice_id: "inv-void",
            period: "2026-07",
            status: "void",
            total_cents: 9000,
            balance_due_cents: 9000,
            currency: "usd",
            due_date: "2026-07-15",
            pdf_url: null,
            created_at: "2026-07-01T00:00:00Z",
            enrollment_id: "enr-gone",
            void_reason: "enrollment_cancelled",
          },
        ],
      });
    });
    // S57: the one figure is the backend's, never a client sum of invoices.
    await page.route("**/api/v2/parent/money-summary", (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      return fulfillJson(route, {
        currency: "usd",
        amount_due_cents: 4500,
        due_date: "2026-06-15",
        overdue: false,
        days_overdue: 0,
        multiple_due_dates: false,
        can_pay_online: true,
        lines: [
          { kind: "child", student_id: "stu-1", label: "Alice Chen", detail: "Junior Badminton · June", amount_cents: 9000 },
          { kind: "paid", label: "Already paid", amount_cents: -4500 },
        ],
        periods: [],
        last_payment: null,
      });
    });
    await page.route("**/api/v2/parent/invoices/inv-open", (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      return fulfillJson(route, {
        invoice_id: "inv-open",
        period: "2026-06",
        status: "open",
        total_cents: 9000,
        balance_due_cents: 4500,
        currency: "usd",
        due_date: "2026-06-15",
        pdf_url: null,
        created_at: "2026-06-01T00:00:00Z",
        lines: [
          {
            description: "Alice Chen monthly tuition",
            quantity: 1,
            unit_amount_cents: 9000,
            amount_cents: 9000,
          },
        ],
      });
    });
    await page.route("**/api/v2/parent/invoices/inv-open/pay", async (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      retryRequests.push(JSON.parse(route.request().postData() ?? "{}"));
      return fulfillJson(route, {
        invoice_id: "inv-open",
        redirect_url: "http://localhost:3001/parent/payments?invoice=paid",
      });
    });
    await page.route("**/api/v2/parent/enrollments", (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      return fulfillJson(route, {
        enrollments: [
          {
            enrollment_id: "enr-1",
            student_id: "stu-1",
            student_name: "Alice Chen",
            session_id: "sess-1",
            session_title: "Junior Badminton",
            status: "active",
            payment_mode: "monthly",
            subscription_status: "past_due",
            autopay_enrollment_status: "active",
            last_attempt_outcome: "declined",
          },
        ],
        // Autopay is on, so the parent has a Stripe customer and a portal.
        billing_portal_available: true,
      });
    });
    await page.route("**/api/v2/parent/pause-requests", (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      return fulfillJson(route, { requests: [] });
    });
    await page.route("**/api/v2/parent/credits", (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      return fulfillJson(route, { balance_cents: 0, credits: [] });
    });
    await page.route("**/api/v2/parent/billing/portal", (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      return fulfillJson(route, {
        redirect_url: "http://localhost:3001/stripe-portal-stub",
      });
    });

    await page.goto("/parent/payments");

    await expect(page.getByTestId("parent-payments")).toBeVisible();
    await expect(page.getByTestId("money-summary")).toContainText("You owe");
    await expect(page.getByTestId("money-summary-amount")).toHaveText("$45.00");
    await expect(page.getByText("open", { exact: true })).toBeVisible();
    await expect(page.getByText("$45.00").first()).toBeVisible();
    await expect(page.getByTestId("pay-invoice-inv-open")).toHaveText("Pay $45.00");
    // Voided invoice renders $0 / Cancelled with its reason, and no Pay button
    // or autopay opt-in — the stale $90.00 ledger balance never surfaces.
    await expect(page.getByText("Cancelled", { exact: true })).toBeVisible();
    await expect(page.getByText("Enrollment cancelled")).toBeVisible();
    await expect(page.getByText("$0.00").first()).toBeVisible();
    // S57: the only $90.00 is the open invoice's per-child charge line.
    await expect(page.getByTestId("money-summary-lines")).toContainText("$90.00");
    await expect(page.getByText("$90.00")).toHaveCount(1);
    await expect(page.getByRole("button", { name: /^Pay \$90/ })).toHaveCount(0);
    await expect(page.getByTestId("invoice-autopay-optin-inv-void")).toHaveCount(0);
    // The summary figure excludes the voided invoice.
    await expect(page.getByTestId("pay-balance")).toHaveText("Pay $45.00");
    await expect(page.getByRole("button", { name: "Billing portal" })).toBeVisible();
    await expect(page.getByText("Autopay active, payment issue")).toBeVisible();
    await expect(
      page.getByText("The latest autopay attempt failed."),
    ).toBeVisible();
    await page.getByRole("button", { name: "Payment history" }).click();
    // S57: plain status words, and no Stripe ids in the parent view.
    await expect(page.getByTestId("payment-lp_ledger_1")).toContainText("Paid");
    await expect(page.getByText("in_test_paid_1")).toHaveCount(0);

    await page.getByRole("button", { name: "View", exact: true }).click();
    await expect(page.getByText("Alice Chen monthly tuition × 1")).toBeVisible();

    await page.getByTestId("pay-invoice-inv-open").click();
    await expect.poll(() => retryRequests.length).toBe(1);
    expect(retryRequests[0]).toMatchObject({
      success_url: expect.stringContaining("/parent/payments?invoice=paid"),
      cancel_url: expect.stringContaining("/parent/payments?invoice=cancelled"),
    });

    guard.assertNoLegacyApiCalls();
    expect(errors, `Console errors: ${errors.join("\n")}`).toEqual([]);
  });

  test("admin All invoices tab exposes webhook, Stripe, and reconciliation evidence", async ({
    page,
  }) => {
    const guard = installTenantGuard(page);
    const errors = collectConsoleErrors(page);

    await stubMe(page, ADMIN_USER_A);
    await stubMemberships(page, [
      { academy_id: ACADEMY_A, academy_name: "Aces Academy", role: "admin" },
    ]);
    await stubAcademy(page, ACADEMY_A);
    // Issue #842: AdminLayout now feeds the Inbox nav badge from this
    // endpoint on every admin page, so every shell stub must cover it.
    await page.route("**/api/v2/admin/inbox/counts", (route) =>
      fulfillJson(route, { counts: {}, total: 0 }),
    );
    // The All invoices tab names each class from the all-classes list.
    await page.route("**/api/v2/admin/sessions?window=all", (route) =>
      fulfillJson(route, { sessions: [] }),
    );

    await page.route("**/api/v2/admin/payments*", (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      return fulfillJson(route, {
        payments: [
          {
            payment_id: "pmt_failed_1",
            parent_id: "parent-1",
            parent_name: "Parent Example",
            student_id: "stu-1",
            student_name: "Alice Chen",
            enrollment_id: "enr-1",
            session_id: "sess-1",
            period: "2026-06",
            amount_cents: 9000,
            discount_cents: 0,
            final_amount_cents: 9000,
            amount_received_cents: 0,
            paid_amount_cents: 0,
            balance_due_cents: 9000,
            overpayment_credit_cents: 0,
            currency: "usd",
            status: "failed",
            refunded_cents: 0,
            invoice_number: "INV-2026-06-001",
            payment_method: "stripe",
            stripe_linked: true,
            stripe_customer_id: "cus_test_1",
            stripe_checkout_session_id: "cs_test_1",
            stripe_subscription_id: null,
            stripe_invoice_id: "in_test_failed_1",
            stripe_payment_intent_id: "pi_test_failed_1",
            reconciliation_status: "missing_allocation",
            created_at: "2026-06-02T12:00:00Z",
          },
        ],
      });
    });
    await page.route("**/api/v2/admin/billing/webhooks**", (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      return fulfillJson(route, {
        events: [
          {
            event_id: "evt_failed_1",
            event_type: "invoice.payment_failed",
            status: "failed",
            object_id: "in_test_failed_1",
            object_type: "invoice",
            received_at: "2026-06-02T12:01:00Z",
            last_attempt_at: "2026-06-02T12:02:00Z",
            retry_count: 2,
            error_message: "card_declined",
          },
          {
            event_id: "evt_quarantine_1",
            event_type: "invoice.paid",
            status: "quarantined",
            object_id: "in_duplicate",
            object_type: "invoice",
            received_at: "2026-06-02T12:03:00Z",
            last_attempt_at: "2026-06-02T12:04:00Z",
            retry_count: 1,
            error_message: "duplicate obligation",
          },
        ],
      });
    });
    await page.route("**/api/v2/admin/billing/reconciliation**", (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      return fulfillJson(route, {
        result: "MISSING_ALLOCATION",
        stripe_invoice_id: "in_test_failed_1",
        payment_intent_id: "pi_test_failed_1",
        stripe_customer_id: "cus_test_1",
        local_invoice_id: "inv-open",
        ledger_payment_id: "lp_ledger_1",
        payment_allocation_id: null,
        checked_at: "2026-06-02T12:05:00Z",
        mismatches: [
          {
            code: "MISSING_ALLOCATION",
            message: "Ledger payment exists without payment allocation.",
            stripe_value: "paid",
            local_value: null,
          },
        ],
      });
    });

    // The Collections tab is the default; the table and the webhook queue
    // live under the All invoices tab. The reconciliation lookup moved to
    // Billing Health with the trim (spec 2026-09-07 §6), so All invoices now
    // only points at it.
    await page.goto("/admin/payments?tab=invoices");

    await expect(page.getByTestId("admin-payments")).toBeVisible();
    await expect(page.getByTestId("payments-all-invoices")).toBeVisible();
    // S29: the stuck-update queue moved to Payment system status with the rest
    // of the Stripe plumbing; All invoices only points there.
    await expect(page.getByText("Failed webhook queue")).toHaveCount(0);
    // #892: the reconciliation trail stays on the row, but the raw Stripe ids
    // are no longer the first thing the row says — they sit behind a
    // disclosure. The note an admin has to act on stays visible.
    // UI-5: the note is a sentence with a next step, not the backend code.
    await expect(page.getByTestId("payment-row-pmt_failed_1")).toContainText(
      "Payment received but not matched to this invoice. Check Payment system status.",
    );
    await expect(page.getByTestId("payment-row-pmt_failed_1")).not.toContainText(
      "missing allocation",
    );
    const stripeIds = page.getByTestId("stripe-ids-pmt_failed_1");
    await expect(stripeIds).toBeVisible();
    // Closed disclosure: the ids are in the DOM (and in the trail) but nothing
    // on the row renders them until an admin asks for them.
    await expect(stripeIds).toContainText("in_test_failed_1");
    await expect(stripeIds).toContainText("pi_test_failed_1");
    await expect(stripeIds.getByText("in_test_failed_1")).toBeHidden();
    await expect(stripeIds.getByText("pi_test_failed_1")).toBeHidden();

    await stripeIds.getByText("Stripe details").click();
    await expect(stripeIds.getByText("in_test_failed_1")).toBeVisible();
    await expect(stripeIds.getByText("pi_test_failed_1")).toBeVisible();

    // Payments points at Billing Health rather than carrying the lookup.
    await expect(page.getByTestId("billing-health-pointer")).toBeVisible();

    // The lookup itself moved to Billing Health (spec 2026-09-07 §6).
    await page.route("**/api/v2/admin/billing/connect-readiness", (route) =>
      fulfillJson(route, {
        connected_account: {
          configured: true,
          status: "active",
          charges_enabled: true,
          payouts_enabled: true,
          ready_for_charges: true,
          account_id_masked: "acct...6f21",
        },
        allow_platform_charge_fallback: false,
        payments_possible: true,
        funds_route_to_academy: true,
        webhook_events: { quarantined: 0, failed: 0 },
        autopay_disable_failures: { count: 0, rows: [], truncated: false },
        health: { state: "ok", headline: "Stripe is healthy", reasons: [] },
      }),
    );
    await page.route("**/api/v2/admin/billing/reconciliation-runs", (route) =>
      fulfillJson(route, { runs: [] }),
    );
    await page.route("**/api/v2/admin/billing/ledger-integrity", (route) =>
      fulfillJson(route, { count: 0, rows: [], truncated: false }),
    );
    await page.goto("/admin/billing-health");
    await expect(page.getByTestId("reconciliation-lookup")).toBeVisible();

    await page.getByPlaceholder("in_...").fill("in_test_failed_1");
    await page.getByPlaceholder("pi_...").first().fill("pi_test_failed_1");
    await page.getByRole("button", { name: "Run report" }).click();
    await expect(page.getByText("MISSING ALLOCATION", { exact: true })).toBeVisible();
    await expect(page.getByText("Ledger payment exists without payment allocation.")).toBeVisible();
    await expect(page.getByText("Ledger payment", { exact: true })).toBeVisible();
    await expect(page.getByText("Payment allocation", { exact: true })).toBeVisible();

    guard.assertNoLegacyApiCalls();
    expect(errors, `Console errors: ${errors.join("\n")}`).toEqual([]);
  });
});
