import { test, expect, type Page } from "@playwright/test";

import { rowActionControl } from "../helpers/row-actions";
import { collectConsoleErrors, installTenantGuard } from "../fixtures/tenant-isolation";
import {
  ACADEMY_A,
  ADMIN_USER_A,
  fulfillJson,
  stubAcademy,
  stubMe,
  stubFamilySiblingDiscount,
  stubMemberships,
} from "../fixtures/saas-stubs";
import { familyIndexRow, stubFamilyIndex } from "../fixtures/family-index";

/** Family billing page (spec 2026-09-05-family-billing §6, §8) with a stubbed family. */

const FAMILY = {
  generated_at: "2026-09-10T15:00:00Z",
  timezone: "America/Chicago",
  today: "2026-09-10",
  parent: { parent_id: "parent-1", name: "Test Parent One", email: "parent.one@example.test", phone: null },
  header: {
    balance_cents: 7000,
    open_invoice_count: 1,
    available_credit_cents: 0,
    last_payment: {
      amount_cents: 6000,
      method: "card",
      paid_at: "2026-08-04T14:00:00Z",
      invoice_ids: ["inv-aug"],
    },
    autopay: {
      state: "on",
      active_count: 1,
      total_count: 1,
      card_last4: "4242",
      card_label: "Visa",
      next_charge_on: "2026-09-08",
      next_charge_invoice_id: "inv-sep",
      last_failure: null,
    },
    registration: { state: "registered", card_on_file: true, last_invited_at: null },
    enrollment_counts: { active: 1, paused: 1, cancelled: 0 },
  },
  students: [
    {
      student_id: "stu-hannah",
      name: "Hannah",
      status: "active",
      enrollments: [
        {
          enrollment_id: "enr-hannah",
          session_id: "sess-wed",
          session_title: "Wed 6:15 Intermediate",
          schedule: "Wed 18:15",
          status: "paused",
          monthly_price_cents: 7000,
          override_price_cents: null,
          autopay_status: "paused",
          recurring_discount: null,
          resume_on: "2026-10-01",
          enrolled_on: "2025-03-02",
          billing_start_on: "2025-03-02",
          actions: ["recurring_discount"],
        },
      ],
    },
    {
      student_id: "stu-arjun",
      name: "Arjun",
      status: "active",
      enrollments: [
        {
          enrollment_id: "enr-arjun",
          session_id: "sess-sat",
          session_title: "Sat 9:00 Beginners",
          schedule: "Sat 09:00",
          status: "active",
          monthly_price_cents: 6000,
          override_price_cents: null,
          autopay_status: "active",
          recurring_discount: null,
          resume_on: null,
          enrolled_on: "2026-09-03",
          billing_start_on: "2026-10-01",
          actions: ["recurring_discount"],
        },
        {
          enrollment_id: "enr-arjun-old",
          session_id: "sess-tue",
          session_title: "Tue 5:00 Starters",
          schedule: "Tue 17:00",
          status: "withdrawn",
          monthly_price_cents: 5000,
          override_price_cents: null,
          autopay_status: null,
          recurring_discount: null,
          resume_on: null,
          enrolled_on: "2026-01-05",
          billing_start_on: "2026-02-01",
          ended_on: "2026-08-20",
          actions: [],
        },
      ],
    },
  ],
  invoices: [
    {
      invoice_id: "inv-sep",
      invoice_number: "INV-2026-09-003",
      period: "2026-09",
      student_id: "stu-arjun",
      student_name: "Arjun",
      enrollment_id: "enr-arjun",
      status: "open",
      total_cents: 7000,
      paid_cents: 0,
      balance_due_cents: 7000,
      due_date: "2026-09-08",
      created_at: "2026-09-01T06:00:00Z",
      paid_at: null,
      voided_at: null,
      void_reason: null,
      settlement_unlinked: false,
      delivery: { status: "sent", last_sent_at: "2026-09-01T06:05:00Z", kind: "autopay_notice" },
      allocations: [],
      credits: [],
      chargeable: true,
      actions: ["send", "record_payment", "charge_card", "void", "discount_once"],
    },
    {
      invoice_id: "inv-aug",
      invoice_number: "INV-2026-08-001",
      period: "2026-08",
      student_id: "stu-arjun",
      student_name: "Arjun",
      enrollment_id: "enr-arjun",
      status: "paid",
      total_cents: 6000,
      paid_cents: 6000,
      balance_due_cents: 0,
      due_date: "2026-08-08",
      created_at: "2026-08-01T06:00:00Z",
      paid_at: "2026-08-04T14:00:00Z",
      voided_at: null,
      void_reason: null,
      settlement_unlinked: false,
      delivery: { status: "sent", last_sent_at: "2026-08-01T06:05:00Z", kind: "autopay_notice" },
      allocations: [
        {
          payment_id: "pay-aug",
          amount_cents: 6000,
          method: "card",
          paid_at: "2026-08-04T14:00:00Z",
          stripe_payment_intent_id: "pi_aug",
        },
      ],
      credits: [],
      chargeable: false,
      actions: ["refund"],
    },
  ],
  timeline: [
    {
      at: "2026-09-04T20:00:00Z",
      kind: "money",
      code: "invoice_voided",
      summary: "Sep 2026 invoice voided · Hannah · enrollment paused",
      invoice_id: "inv-h",
      invoice_ids: ["inv-h"],
      enrollment_id: null,
      student_name: "Hannah",
      actor_id: null,
      reason: "enrollment paused",
      amount_cents: null,
      muted: false,
    },
    {
      at: "2026-09-01T06:05:00Z",
      kind: "comms",
      code: "autopay_notice_emailed",
      summary: "Autopay notice emailed · Sep 2026 · Arjun",
      invoice_id: "inv-sep",
      invoice_ids: ["inv-sep"],
      enrollment_id: null,
      student_name: "Arjun",
      actor_id: null,
      reason: null,
      amount_cents: null,
      muted: true,
    },
    {
      at: "2026-08-04T14:00:00Z",
      kind: "money",
      code: "payment_received",
      summary: "$60 received · card ••4242",
      invoice_id: null,
      invoice_ids: ["inv-aug"],
      enrollment_id: null,
      student_name: null,
      actor_id: null,
      reason: "pay-aug",
      amount_cents: 6000,
      muted: false,
    },
  ],
  actions: ["autopay_off", "send_invoice", "record_payment"],
  warnings: [],
};

/**
 * A $0 draft with no class behind it — what "Create invoice" leaves on the
 * page before any charge is added.
 */
const DRAFT_UNTIED = {
  invoice_id: "inv-draft",
  invoice_number: null,
  period: "2026-09",
  student_id: "stu-arjun",
  student_name: "Arjun",
  enrollment_id: null,
  status: "draft",
  total_cents: 0,
  paid_cents: 0,
  balance_due_cents: 0,
  due_date: "2026-09-30",
  created_at: "2026-09-10T16:00:00Z",
  paid_at: null,
  voided_at: null,
  void_reason: null,
  settlement_unlinked: false,
  delivery: { status: "not_sent", last_sent_at: null, kind: "invoice" },
  allocations: [],
  credits: [],
  chargeable: false,
  actions: ["send", "void"],
};

/** What the ledger returns from the two draft-making POSTs. */
function ledgerInvoice(over: Record<string, unknown>) {
  return {
    invoice_id: "inv-draft",
    academy_id: ACADEMY_A,
    parent_id: "parent-1",
    student_id: "stu-arjun",
    enrollment_id: null,
    period: "2026-09",
    status: "draft",
    subtotal_cents: 0,
    discount_cents: 0,
    total_cents: 0,
    balance_due_cents: 0,
    currency: "usd",
    due_date: "2026-09-30",
    pdf_artifact_id: null,
    delivery_status: "not_sent",
    sent_at: null,
    last_sent_at: null,
    finalized_at: null,
    created_at: "2026-09-10T16:00:00Z",
    updated_at: "2026-09-10T16:00:00Z",
    ...over,
  };
}

async function stubShell(page: Page, owner: boolean): Promise<void> {
  await stubMe(page, owner ? ADMIN_USER_A : { ...ADMIN_USER_A, roles: ["admin"] });
  await stubMemberships(page, [
    { academy_id: ACADEMY_A, academy_name: "Aces Academy", role: owner ? "owner" : "admin" },
  ]);
  await stubAcademy(page, ACADEMY_A);
  await page.route("**/api/v2/admin/messages/**", (route) => fulfillJson(route, { messages: [] }));
  // Issue #842: AdminLayout now feeds the Inbox nav badge from this endpoint
  // on every admin page, so every shell stub must cover it.
  await page.route("**/api/v2/admin/inbox/counts", (route) =>
    fulfillJson(route, { counts: {}, total: 0 }),
  );
}

async function setup(
  page: Page,
  opts: {
    owner: boolean;
    view?: unknown;
    invoiceDueDays?: number;
    sibling?: unknown;
    record?: Record<string, unknown>;
  },
) {
  const errors = collectConsoleErrors(page);
  installTenantGuard(page);
  await stubShell(page, opts.owner);
  const posts: { url: string; body: unknown }[] = [];
  // Swappable so a test can say what the page refetches after a write.
  let view: unknown = opts.view ?? FAMILY;
  await page.route("**/api/v2/admin/families/**", (route) => {
    const req = route.request();
    // The family record shell (People CRM A4) also reads the index row.
    if (req.method() === "GET" && new URL(req.url()).pathname.endsWith("/record")) {
      return fulfillJson(route, {
        generated_at: "2026-09-10T15:00:00Z",
        family: familyIndexRow({
          family_id: "parent-1",
          parent_name: "Test Parent One",
          ...opts.record,
        }),
        money_visible: true,
        warnings: [],
      });
    }
    // People CRM Phase 5: the Timeline tab reads the unified feed, which
    // carries billing's own timeline as one source.
    if (req.method() === "GET" && new URL(req.url()).pathname.endsWith("/timeline")) {
      const billingView = view as { timeline?: Array<Record<string, unknown>> };
      return fulfillJson(route, {
        family_id: "parent-1",
        entries: (billingView.timeline ?? []).map((e, i) => ({
          entry_id: `billing:${i}`,
          source: "billing",
          detail: null,
          student_id: null,
          actor_name: null,
          collapsed_codes: [],
          ...e,
        })),
        next_cursor: null,
        money_visible: true,
        warnings: [],
      });
    }
    if (req.method() === "POST") {
      posts.push({ url: req.url(), body: req.postDataJSON() });
      return fulfillJson(route, { paused_count: 1, active_count_before: 1, warnings: [] });
    }
    return fulfillJson(route, view);
  });
  await stubFamilySiblingDiscount(page, opts.sibling);
  // The hand-billing dialogs date their invoice from this Billing rule (#739).
  await page.route("**/api/v2/admin/billing/settings/invoice-schedule", (route) =>
    fulfillJson(route, { billing_day: 1, invoice_due_days: opts.invoiceDueDays ?? 7 }),
  );
  // Also catches the Add charge line POST (.../invoices/{id}/lines).
  await page.route("**/api/v2/admin/billing/invoices/**", (route) => {
    const req = route.request();
    if (req.method() === "POST") {
      posts.push({ url: req.url(), body: req.postDataJSON() });
      return fulfillJson(route, { ok: true });
    }
    return fulfillJson(route, {
      entries: [{ action: "manual_payment_recorded", actor_id: "admin-1" }],
    });
  });
  // The draft-making routes echo the request back, so a wrong period or
  // enrollment in the payload shows up in what the page does next.
  await page.route("**/api/v2/admin/students/*/invoices", (route) => {
    const req = route.request();
    const body = req.postDataJSON() as Record<string, unknown>;
    posts.push({ url: req.url(), body });
    return fulfillJson(
      route,
      ledgerInvoice({
        student_id: body.student_id,
        enrollment_id: body.enrollment_id ?? null,
        period: body.period,
        due_date: body.due_date,
      }),
    );
  });
  await page.route("**/api/v2/admin/enrollments/*/invoices/bill-period", (route) => {
    const req = route.request();
    const body = req.postDataJSON() as Record<string, unknown>;
    posts.push({ url: req.url(), body });
    return fulfillJson(
      route,
      ledgerInvoice({
        enrollment_id: "enr-arjun",
        period: body.period,
        due_date: body.due_date,
        // The backend prices the month off the session, so the toast must
        // echo the ledger's number rather than anything the client held.
        subtotal_cents: 7000,
        total_cents: 7000,
        balance_due_cents: 7000,
      }),
    );
  });
  // The billing page is now the family record's Billing tab (People CRM A4).
  await page.goto("/admin/families/parent-1?tab=billing");
  await expect(page.getByTestId("admin-family-billing")).toBeVisible();
  return {
    errors,
    posts,
    setView: (next: unknown) => {
      view = next;
    },
  };
}

test.describe("Family billing", () => {
  test("an invoice link opens the matching payment and leaves other invoices collapsed", async ({
    page,
  }) => {
    await setup(page, { owner: true });
    await page.goto("/admin/families/parent-1?tab=billing&invoice=inv-aug");
    await expect(page.getByTestId("invoice-expand-inv-aug")).toHaveAttribute("aria-expanded", "true");
    await expect(page.getByTestId("invoice-allocations-inv-aug")).toContainText("pi_aug");
    await expect(page.getByTestId("invoice-expand-inv-sep")).toHaveAttribute("aria-expanded", "false");
  });

  test("header, students, invoices and timeline render from one response", async ({ page }) => {
    const { errors } = await setup(page, { owner: true });
    await expect(page.getByTestId("family-balance")).toContainText("$70");
    await expect(page.getByTestId("family-autopay-hint")).toContainText(
      "Visa ••4242 · next charge Sep 8",
    );
    await expect(page.getByTestId("family-last-payment")).toContainText("$60");
    await expect(page.getByTestId("family-registration-chip")).toContainText("Card on file");
    await expect(page.getByTestId("enrollment-row-enr-hannah")).toContainText("resumes Oct 1");
    await expect(page.getByTestId("invoice-row-inv-sep")).toContainText("Sep 2026 · Arjun");
    await page.getByTestId("invoice-expand-inv-aug").click();
    await expect(page.getByTestId("invoice-allocations-inv-aug")).toContainText("pi_aug");
    // The timeline has its own tab; billing's rows arrive through the unified feed.
    await page.getByTestId("family-tab-timeline").click();
    await expect(page).toHaveURL(/\?tab=timeline$/);
    await expect(page.getByTestId("timeline-entry-autopay_notice_emailed")).toHaveAttribute(
      "data-tone",
      "muted",
    );
    await expect(page.getByTestId("timeline-entry-payment_received")).toContainText(
      "$60 received",
    );
    expect(errors, `App console errors: ${errors.join("\n")}`).toEqual([]);
  });

  test("each class shows when the child joined, started billing and left", async ({ page }) => {
    const { errors } = await setup(page, { owner: true });
    await expect(page.getByTestId("family-header-summary")).toHaveText(
      "2 students · Family since Mar 2025",
    );
    await expect(page.getByTestId("enrollment-dates-enr-arjun")).toHaveText(
      "Joined Sep 3 · Billing from Oct 1",
    );
    await expect(page.getByTestId("enrollment-dates-enr-hannah")).toHaveText("Joined Mar 2, 2025");
    await expect(page.getByTestId("enrollment-dates-enr-arjun-old")).toHaveText(
      "Joined Jan 5 · Left Aug 20",
    );
    await expect(
      page.getByTestId("enrollment-dates-enr-arjun").locator("time").first(),
    ).toHaveAttribute("datetime", "2026-09-03");
    const old = page.getByTestId("enrollment-row-enr-arjun-old");
    await expect(old).toContainText("was $50.00/mo");
    // Ended classes sort after the child's live ones.
    const rows = page.locator('[data-testid^="enrollment-row-enr-arjun"]');
    await expect(rows).toHaveCount(2);
    await expect(rows.last()).toHaveAttribute("data-testid", "enrollment-row-enr-arjun-old");
    expect(errors, `App console errors: ${errors.join("\n")}`).toEqual([]);
  });

  test("the sibling discount line says who pays full price and who is discounted", async ({
    page,
  }) => {
    const row = (enrollment_id: string, student_id: string, status: string) => ({
      enrollment_id,
      student_id,
      session_id: "sess-1",
      status,
      reason: status === "discounted" ? "sibling_discount" : "full_price_child",
      percent_bps: status === "discounted" ? 1000 : null,
    });
    const { errors } = await setup(page, {
      owner: true,
      sibling: {
        period: "2026-09",
        enabled: true,
        percent_bps: 1000,
        enrollments: [
          row("enr-arjun", "stu-arjun", "full_price"),
          row("enr-hannah", "stu-hannah", "discounted"),
        ],
      },
    });
    await expect(page.getByTestId("admin-family-sibling-summary")).toHaveText(
      "Sibling discount this month: Arjun pays full price; Hannah gets 10% off.",
    );
    expect(errors, `App console errors: ${errors.join("\n")}`).toEqual([]);
  });

  test("credits list why, who, what is left and where each went (#1207)", async ({ page }) => {
    const credit = (over: Record<string, unknown>) => ({
      credit_id: "cr-1",
      type: "CLASS_CANCELLATION_CREDIT",
      status: "APPROVED",
      amount_cents: 1750,
      remaining_amount_cents: 1750,
      reason: "Class cancelled on 2026-09-24: Gym closed",
      created_at: "2026-09-25T15:00:00Z",
      approved_by_name: "Owner Pat",
      applied_invoices: [],
      ...over,
    });
    const { errors } = await setup(page, {
      owner: true,
      view: {
        ...FAMILY,
        header: { ...FAMILY.header, available_credit_cents: 1750 },
        credits: [
          credit({}),
          credit({ credit_id: "cr-2", remaining_amount_cents: 0, applied_invoices: ["INV-2026-09-002"] }),
          credit({ credit_id: "cr-3", status: "PENDING" }),
        ],
      },
    });
    await expect(page.getByTestId("family-credit-balance")).toContainText("$17.50");
    await expect(page.getByTestId("family-credit-cr-1")).toContainText("Gym closed");
    await expect(page.getByTestId("family-credit-cr-1")).toContainText("Owner Pat");
    await expect(page.getByTestId("family-credit-cr-2")).toContainText("INV-2026-09-002");
    await expect(page.getByTestId("family-credit-cr-3")).toContainText("Waiting for approval");
    await expect(page.getByTestId("family-credit-cr-3")).not.toContainText("left");
    expect(errors, `App console errors: ${errors.join("\n")}`).toEqual([]);
  });

  test("a sibling family is marked, and a month billed before the setting says what comes next", async ({
    page,
  }) => {
    const row = (enrollment_id: string, student_id: string, over: Record<string, unknown>) => ({
      enrollment_id,
      student_id,
      session_id: "sess-1",
      status: "not_eligible",
      reason: "already_invoiced",
      percent_bps: null,
      exclusion: null,
      billing_type: null,
      ...over,
    });
    const kid = (student_id: string, name: string) => ({
      student_id,
      name,
      lifecycle: "active",
      lifecycle_as_of: null,
      classes: [],
      matched: false,
    });
    const { errors } = await setup(page, {
      owner: true,
      record: {
        children: [kid("stu-hannah", "Hannah"), kid("stu-arjun", "Arjun")],
        sibling_student_ids: ["stu-hannah", "stu-arjun"],
      },
      sibling: {
        period: "2026-09",
        enabled: true,
        percent_bps: 1000,
        enrollments: [
          row("enr-arjun", "stu-arjun", {}),
          row("enr-hannah", "stu-hannah", {
            reason: "not_billed_this_month",
            exclusion: "billing_type",
            billing_type: "NoCharge",
          }),
        ],
        next_period: { period: "2026-10", enrollments: [] },
      },
    });
    await expect(page.getByTestId("family-siblings-parent-1")).toHaveText("Siblings · 2");
    await expect(page.getByTestId("admin-family-sibling-summary")).toHaveText(
      "September was already invoiced without the sibling discount. Hannah: not on monthly invoices (not billed), so no sibling discount.",
    );
    expect(errors, `App console errors: ${errors.join("\n")}`).toEqual([]);
  });

  test("turning autopay off asks for a reason and posts to the pause route", async ({ page }) => {
    const { posts } = await setup(page, { owner: true });
    await page.getByTestId("family-autopay-toggle").click();
    await expect(page.getByTestId("reason-dialog")).toBeVisible();
    await expect(page.getByRole("button", { name: "Turn off" })).toBeDisabled();
    await page.getByTestId("reason-input").fill("parent asked to pause");
    await page.getByRole("button", { name: "Turn off" }).click();
    await expect.poll(() => posts.length).toBe(1);
    expect(posts[0].url).toContain("/admin/families/parent-1/autopay/pause");
    expect(posts[0].body).toMatchObject({ reason: "parent asked to pause" });
    expect((posts[0].body as { request_id: string }).request_id).toBeTruthy();
  });

  test("needs_consent disables the toggle and offers the invite", async ({ page }) => {
    const view = {
      ...FAMILY,
      actions: ["send_invite"],
      header: {
        ...FAMILY.header,
        autopay: {
          ...FAMILY.header.autopay,
          state: "needs_consent",
          card_last4: null,
          card_label: null,
          next_charge_on: null,
        },
        registration: { state: "not_invited", card_on_file: false, last_invited_at: null },
      },
    };
    await setup(page, { owner: true, view });
    await expect(page.getByTestId("family-autopay-toggle")).toBeDisabled();
    await expect(page.getByTestId("family-autopay-hint")).toContainText("Needs parent consent");
    await expect(page.getByTestId("family-send-invite")).toBeVisible();
  });

  // #890: void, refund, one-time discount and charge-card-now used to render
  // BOTH as invoice-row buttons and inside "Fix something". The Fix panel is
  // now their single home, so the row never offers them.
  test("each money action has exactly one home", async ({ page }) => {
    await setup(page, { owner: true });
    for (const testId of [
      "invoice-action-void-inv-sep",
      "invoice-action-discount_once-inv-sep",
      "invoice-action-charge_card-inv-sep",
      "invoice-action-refund-inv-aug",
    ]) {
      await expect(page.getByTestId(testId)).toHaveCount(0);
    }
    for (const testId of [
      "fix-void-inv-sep",
      "fix-discount_once-inv-sep",
      "fix-charge_card-inv-sep",
      "fix-refund-inv-aug",
    ]) {
      await expect(page.getByTestId(testId)).toBeVisible();
    }
    // The two row-specific actions stay on the row.
    await expect(page.getByTestId("invoice-action-record_payment-inv-sep")).toBeVisible();
    await expect(page.getByTestId("invoice-action-send-inv-sep")).toBeVisible();
  });

  // #890: the autopay-failure card carried a second "Record payment" wired to
  // the same handler as the header's, so the page offered it three times.
  test("Record payment is offered once in the header and once per invoice", async ({ page }) => {
    const view = {
      ...FAMILY,
      header: {
        ...FAMILY.header,
        autopay: {
          ...FAMILY.header.autopay,
          last_failure: { code: "card_declined", at: "2026-09-08T06:00:00Z" },
        },
      },
    };
    await setup(page, { owner: true, view });
    await expect(page.getByTestId("family-autopay-failure")).toBeVisible();
    await expect(page.getByTestId("family-failure-resend-invite")).toBeVisible();
    await expect(page.getByTestId("family-failure-record-payment")).toHaveCount(0);
    await expect(page.getByTestId("family-record-payment")).toBeVisible();
    await expect(page.getByTestId("invoice-action-record_payment-inv-sep")).toBeVisible();
  });

  // #890: the Fix panel advertised two actions that do not exist yet.
  test("Fix something has no coming-later placeholders", async ({ page }) => {
    await setup(page, { owner: true });
    await expect(page.getByTestId("family-fix")).toBeVisible();
    await expect(page.getByTestId("family-fix")).not.toContainText("coming later");
    await expect(page.getByTestId("family-fix")).not.toContainText("Account credit");
    await expect(page.getByTestId("family-fix")).not.toContainText("Undo manual payment");
  });

  // #890: Add charge is row-specific, so it moves behind the row's More menu
  // rather than sitting on the row as a third direct button.
  test("Add charge lives behind the invoice row's More menu", async ({ page }) => {
    const view = { ...FAMILY, invoices: [DRAFT_UNTIED, ...FAMILY.invoices] };
    await setup(page, { owner: true, view });
    await expect(page.getByTestId("invoice-add-charge-inv-draft")).toHaveCount(0);
    const addCharge = await rowActionControl(page, {
      rowTestId: "invoice-row-inv-draft",
      actionsTestId: "invoice-more-inv-draft",
      label: "Add charge",
    });
    await addCharge.click();
    await expect(page.getByTestId("add-charge-dialog")).toBeVisible();
  });

  test("void requires a reason and posts it; refund hidden for a plain admin", async ({ page }) => {
    const { posts } = await setup(page, { owner: true });
    await page.getByTestId("fix-void-inv-sep").click();
    await expect(page.getByRole("button", { name: "Void invoice" }).last()).toBeDisabled();
    await page.getByTestId("reason-input").fill("duplicate invoice");
    await page.getByRole("button", { name: "Void invoice" }).last().click();
    await expect.poll(() => posts.length).toBe(1);
    expect(posts[0].url).toContain("/admin/billing/invoices/inv-sep/void");
    expect(posts[0].body).toEqual({ reason: "duplicate invoice" });
  });

  // A $300 Zelle recorded on one $60 invoice: voiding the PAYMENT (not the
  // invoice) is how it comes off the books.
  test("owner voids a mistaken manual payment with a reason", async ({ page }) => {
    const zelle = {
      payment_id: "manual-k1",
      method: "zelle",
      amount_cents: 30000,
      paid_at: "2026-09-08T15:00:00Z",
      allocations: [{ invoice_id: "inv-sep", amount_cents: 6000 }],
      credit_cents: 24000,
      credit_spent_cents: 0,
      void_blocked_reason: null,
    };
    const { setView } = await setup(page, {
      owner: true,
      view: { ...FAMILY, manual_payments: [zelle] },
    });
    const voids: { url: string; body: unknown }[] = [];
    await page.route("**/api/v2/admin/payments/*/void", (route) => {
      voids.push({ url: route.request().url(), body: route.request().postDataJSON() });
      return fulfillJson(route, { ok: true });
    });
    const row = page.getByTestId("manual-payment-manual-k1");
    await expect(row).toContainText("Zelle $300.00");
    await expect(row).toContainText("$240.00 account credit");
    await page.getByTestId("void-payment-manual-k1").click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toContainText("voids the payment, not an invoice");
    await expect(dialog).toContainText("$240.00 account credit it created is cancelled");
    setView({ ...FAMILY, manual_payments: [] });
    await page.getByTestId("void-payment-reason").fill("entered on the wrong invoice");
    await dialog.getByRole("button", { name: "Void payment" }).click();
    await expect.poll(() => voids.length).toBe(1);
    expect(voids[0].url).toContain("/admin/payments/manual-k1/void");
    expect(voids[0].body).toEqual({ reason: "entered on the wrong invoice" });
    await expect(page.getByTestId("manual-payment-manual-k1")).toHaveCount(0);
  });

  test("admin without owner scope sees no owner-only buttons", async ({ page }) => {
    const view = {
      ...FAMILY,
      invoices: FAMILY.invoices.map((i) => ({
        ...i,
        // Mirrors the backend's strip for a non-owner (#928 added charge_card).
        actions: i.actions.filter(
          (a) => !["void", "refund", "discount_once", "charge_card"].includes(a),
        ),
      })),
    };
    await setup(page, { owner: false, view });
    await expect(page.getByTestId("invoice-action-void-inv-sep")).toHaveCount(0);
    await expect(page.getByTestId("invoice-action-refund-inv-aug")).toHaveCount(0);
    // #928: every Fix-something action moves money, card charges included, so
    // a plain admin gets no Fix panel at all.
    await expect(page.getByTestId("fix-charge_card-inv-sep")).toHaveCount(0);
    await expect(page.getByTestId("family-fix")).toHaveCount(0);
    // #890: the owner-only actions live only in the Fix panel now, so what a
    // plain admin still gets on the row is the two row-specific actions.
    await expect(page.getByTestId("invoice-action-record_payment-inv-sep")).toBeVisible();
    await expect(page.getByTestId("invoice-action-send-inv-sep")).toBeVisible();
  });

  test("full audit calls the audit route", async ({ page }) => {
    await setup(page, { owner: true });
    await page.getByTestId("invoice-expand-inv-aug").click();
    await page.getByTestId("invoice-audit-inv-aug").click();
    await expect(page.getByTestId("invoice-audit-drawer")).toContainText("manual_payment_recorded");
  });

  test("billing-setup redirects to families and the list links to a family", async ({ page }) => {
    installTenantGuard(page);
    await stubShell(page, true);
    await page.route("**/api/v2/admin/billing/setup*", (route) =>
      fulfillJson(route, {
        rows: [
          {
            parent_id: "parent-1",
            parent_name: "Test Parent One",
            parent_email: "parent.one@example.test",
            students: [{ student_id: "stu-arjun", full_name: "Arjun" }],
            registration_state: "card_on_file",
            card_label: "Visa",
            card_last4: "4242",
            autopay_active_count: 1,
            autopay_eligible_count: 0,
            outstanding_balance_cents: 7000,
            charge_invoice_id: null,
            charge_amount_cents: 0,
            charge_autopay_eligible: false,
            last_invited_at: null,
          },
        ],
        summary: {
          families_total: 1,
          families_registered: 1,
          families_no_card: 0,
          outstanding_total_cents: 7000,
        },
        next_cursor: null,
      }),
    );
    // The Families view lists the family index; Billing Setup (stubbed
    // above) now only feeds its bulk invite.
    await stubFamilyIndex(page, {
      families: [familyIndexRow({ family_id: "parent-1", parent_name: "Test Parent One" })],
    });
    await page.goto("/admin/billing-setup");
    // Mobile redirects are slow under load in this suite (the same 5s
    // toHaveURL flake the /admin/parents and /admin/coaches redirect tests
    // hit); give the navigation the longer budget used elsewhere.
    await expect(page).toHaveURL(/\/admin\/families$/, { timeout: 30_000 });
    await expect(page.getByTestId("admin-families")).toBeVisible();
    await expect(page.getByTestId("family-link-parent-1")).toHaveAttribute(
      "href",
      "/admin/families/parent-1",
    );
  });

  test("both hand-billing dialogs default their due date to the Billing rule", async ({
    page,
  }) => {
    // #739: the dialogs used to hard-code a week, so an academy on 10 days got
    // manual and generated invoices for the same month on different due dates.
    await setup(page, { owner: true, invoiceDueDays: 10 });
    const expected = new Date();
    expected.setDate(expected.getDate() + 10);
    const iso = `${expected.getFullYear()}-${String(expected.getMonth() + 1).padStart(2, "0")}-${String(expected.getDate()).padStart(2, "0")}`;

    await page.getByTestId("family-create-invoice").click();
    await expect(page.getByTestId("create-invoice-due-date")).toHaveValue(iso);
    await page.keyboard.press("Escape");

    await page.getByTestId("enrollment-bill-period-enr-arjun").click();
    await expect(page.getByTestId("bill-period-due-date")).toHaveValue(iso);
  });

  // #728: the three draft-invoice controls were covered only by unit tests, so
  // a break in the dialog wiring (the prefill, the Create -> Add charge
  // handoff, the posted payload) could ship unseen.
  test("Create invoice posts the draft and hands off to a prefilled Add charge", async ({
    page,
  }) => {
    const { posts, setView, errors } = await setup(page, { owner: true });
    setView({ ...FAMILY, invoices: [DRAFT_UNTIED, ...FAMILY.invoices] });

    await page.getByTestId("family-create-invoice").click();
    await expect(page.getByTestId("create-invoice-dialog")).toBeVisible();
    await page.getByTestId("create-invoice-student").selectOption("stu-arjun");
    await page.getByTestId("create-invoice-enrollment").selectOption("enr-arjun");
    await page.getByTestId("create-invoice-period").fill("2026-09");
    await page.getByTestId("create-invoice-due-date").fill("2026-09-30");
    await page.getByTestId("create-invoice-submit").click();

    await expect.poll(() => posts.length).toBe(1);
    expect(posts[0].url).toContain("/admin/students/stu-arjun/invoices");
    // #727: the dialog mints one request_id per open so a double-submit
    // cannot create two blank drafts; its value is random, so match its shape.
    expect(posts[0].body).toEqual({
      student_id: "stu-arjun",
      parent_id: "parent-1",
      period: "2026-09",
      due_date: "2026-09-30",
      enrollment_id: "enr-arjun",
      request_id: expect.stringMatching(/^[0-9a-f-]{36}$/),
    });

    // The draft lands on the page and Add charge opens on top of it, holding
    // the tuition line the monthly generator would have written.
    await expect(page.getByTestId("invoice-row-inv-draft")).toBeVisible();
    await expect(page.getByTestId("add-charge-dialog")).toBeVisible();
    await expect(page.getByTestId("add-charge-description")).toHaveValue(
      "Monthly tuition 2026-09",
    );
    await expect(page.getByTestId("add-charge-type")).toHaveValue("tuition");
    await expect(page.getByTestId("add-charge-amount")).toHaveValue("60.00");

    await page.getByTestId("add-charge-submit").click();
    await expect.poll(() => posts.length).toBe(2);
    expect(posts[1].url).toContain("/admin/billing/invoices/inv-draft/lines");
    expect(posts[1].body).toEqual({
      description: "Monthly tuition 2026-09",
      line_type: "tuition",
      quantity: 1,
      unit_amount_cents: 6000,
    });
    await expect(page.getByTestId("add-charge-dialog")).toHaveCount(0);
    expect(errors, `App console errors: ${errors.join("\n")}`).toEqual([]);
  });

  test("Add charge on an untied draft needs a description and posts the line", async ({
    page,
  }) => {
    const view = { ...FAMILY, invoices: [DRAFT_UNTIED, ...FAMILY.invoices] };
    const { posts } = await setup(page, { owner: true, view });

    // #890: reached through the row's More menu on both layouts.
    const addCharge = await rowActionControl(page, {
      rowTestId: "invoice-row-inv-draft",
      actionsTestId: "invoice-more-inv-draft",
      label: "Add charge",
    });
    await addCharge.click();
    await expect(page.getByTestId("add-charge-subject")).toHaveText("Sep 2026 · Arjun · $0.00");
    // No class behind this draft, so there is nothing to prefill and the
    // submit stays shut until the admin says what the charge is.
    await expect(page.getByTestId("add-charge-description")).toHaveValue("");
    await expect(page.getByTestId("add-charge-type")).toHaveValue("fee");
    await expect(page.getByTestId("add-charge-submit")).toBeDisabled();

    await page.getByTestId("add-charge-description").fill("Racquet restring");
    await page.getByTestId("add-charge-type").selectOption("equipment");
    await page.getByTestId("add-charge-quantity").fill("2");
    await page.getByTestId("add-charge-amount").fill("12.50");
    await page.getByTestId("add-charge-submit").click();

    await expect.poll(() => posts.length).toBe(1);
    expect(posts[0].url).toContain("/admin/billing/invoices/inv-draft/lines");
    expect(posts[0].body).toEqual({
      description: "Racquet restring",
      line_type: "equipment",
      quantity: 2,
      unit_amount_cents: 1250,
    });
    await expect(page.getByTestId("add-charge-dialog")).toHaveCount(0);
  });

  test("Bill this month is offered on active classes only and posts the period", async ({
    page,
  }) => {
    const { posts } = await setup(page, { owner: true });
    // The paused class is not billable by hand either.
    await expect(page.getByTestId("enrollment-bill-period-enr-hannah")).toHaveCount(0);

    await page.getByTestId("enrollment-bill-period-enr-arjun").click();
    await expect(page.getByTestId("bill-period-dialog")).toBeVisible();
    await page.getByTestId("bill-period-period").fill("2026-09");
    await page.getByTestId("bill-period-due-date").fill("2026-09-30");
    // #724: the backend prices the period through the monthly generator's
    // resolver (proration, 4-class cap), so the dialog no longer quotes a
    // flat "/mo" figure it cannot know.
    await expect(page.getByTestId("bill-period-subject")).toHaveText(
      "Arjun · Sat 9:00 Beginners · Sep 2026",
    );
    await expect(page.getByTestId("bill-period-draft-warning")).toContainText(
      "skips this class for this month",
    );
    await page.getByTestId("bill-period-submit").click();

    await expect.poll(() => posts.length).toBe(1);
    expect(posts[0].url).toContain("/admin/enrollments/enr-arjun/invoices/bill-period");
    expect(posts[0].body).toEqual({ period: "2026-09", due_date: "2026-09-30" });
    await expect(page.getByTestId("bill-period-dialog")).toHaveCount(0);
    await expect(page.getByTestId("family-toast")).toContainText(
      "Draft invoice created for Arjun · Sat 9:00 Beginners · Sep 2026 · $70.00.",
    );
  });
});
