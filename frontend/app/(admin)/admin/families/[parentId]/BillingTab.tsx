"use client";

import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { useIsOwner } from "@/components/admin/owner-context";
import {
  siblingFamilySummary,
  useFamilySiblingDiscount,
} from "@/components/admin/sibling-discount";
import { Button, Card, Skeleton } from "@/components/ds";
import {
  addAdminInvoiceLine,
  applyAdminInvoiceAdjustment,
  billEnrollmentPeriod,
  chargeAdminInvoiceAutopay,
  createStudentInvoice,
  enableBillingSetupAutopay,
  fetchInvoiceAudit,
  getInvoiceSchedule,
  inviteBillingSetupParent,
  mintPaymentIdempotencyKey,
  refundAdminInvoice,
  sendAdminInvoice,
  voidAdminInvoice,
} from "@/lib/api/admin";
import {
  fetchAdminFamilyBilling,
  pauseFamilyAutopay,
  type FamilyInvoice,
  type FamilyManualPayment,
  type InvoiceAction,
} from "@/lib/api/admin-families";
import { formatCents } from "@/lib/money";
import { queryKeys } from "@/lib/query/keys";

import { RecordPaymentDialog } from "../../payments/buckets/RecordPaymentDialog";
import { VoidPaymentDialog } from "../../payments/dialogs";
import { CreditsPanel } from "./CreditsPanel";
import { FamilyHeader } from "./FamilyHeader";
import { FixSomethingPanel } from "./FixSomethingPanel";
import { InvoicesPanel } from "./InvoicesPanel";
import { StudentsPanel } from "./StudentsPanel";
import { ReasonDialog, type ReasonDialogKind, type ReasonDialogResult } from "./family-dialogs";
import {
  chargeFailureMessage,
  enrollmentOptions,
  invoiceDueDays,
  manualPaymentSummary,
  mintRequestId,
  periodLabel,
  refundableCents,
  tuitionLineDescription,
  voidPaymentExplainer,
  type EnrollmentOption,
} from "./family-view";
import {
  AddChargeDialog,
  BillPeriodDialog,
  CreateInvoiceDialog,
  type AddChargePrefill,
} from "./invoice-dialogs";

type DialogState = { kind: ReasonDialogKind; invoiceId: string | null };
type ChargeTarget = { invoiceId: string; subject: string; prefill: AddChargePrefill };

const BLANK_PREFILL: AddChargePrefill = {
  description: "",
  line_type: "fee",
  unit_amount_cents: null,
};

/**
 * A charge on a class's invoice is almost always that class's tuition, so the
 * dialog opens with the line the monthly generator would have written.
 */
function chargePrefill(
  period: string,
  enrollmentId: string | null,
  options: EnrollmentOption[],
): AddChargePrefill {
  if (!enrollmentId) return BLANK_PREFILL;
  const option = options.find((o) => o.enrollment_id === enrollmentId);
  return {
    description: tuitionLineDescription(period),
    line_type: "tuition",
    unit_amount_cents: option?.price_cents ?? null,
  };
}

function invoiceSubject(inv: FamilyInvoice, amountCents: number): string {
  return `${periodLabel(inv.period)}${inv.student_name ? ` · ${inv.student_name}` : ""} · ${formatCents(amountCents)}`;
}

/**
 * The family record's Billing tab (People CRM A4): the family billing page
 * (spec 2026-09-05-family-billing) re-homed unchanged. It keeps the
 * `admin-family-billing` test id and every action, dialog and owner gate it
 * had as a page; only the timeline moved to the Timeline tab.
 *
 * Record payment always opens `RecordPaymentDialog` (amount, method, an
 * explicit "Record payment" button); nothing here moves money on one click.
 */
export function BillingTab({
  parentId,
  linkedInvoiceId,
}: {
  parentId: string;
  linkedInvoiceId?: string | null;
}) {
  const queryClient = useQueryClient();
  const isOwner = useIsOwner();
  const [dialog, setDialog] = useState<DialogState | null>(null);
  // #930: one Idempotency-Key per refund attempt. A retry of the SAME refund
  // (same invoice, amount, reason) after a failure reuses it and replays; a
  // success or a different refund gets a fresh key, so a second real refund of
  // the same amount is issued instead of being deduped away.
  const refundAttemptRef = useRef<{ signature: string; key: string } | null>(null);
  // `false` = closed; `null` = open with no preselected invoice; string = preselected.
  const [recordFor, setRecordFor] = useState<string | null | false>(false);
  const [recordKey, setRecordKey] = useState(0);
  const [audit, setAudit] = useState<{ invoice: FamilyInvoice; entries: unknown[] } | null>(
    null,
  );
  const [toast, setToast] = useState<string | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [chargeTarget, setChargeTarget] = useState<ChargeTarget | null>(null);
  const [billEnrollmentId, setBillEnrollmentId] = useState<string | null>(null);
  const [voidPaymentTarget, setVoidPaymentTarget] = useState<FamilyManualPayment | null>(null);

  const query = useQuery({
    queryKey: queryKeys.admin.familyBilling(parentId),
    queryFn: () => fetchAdminFamilyBilling(parentId),
  });
  // Both hand-billing dialogs date their invoice like the monthly run does, so
  // one month never carries two due dates for the same family (#739).
  const schedule = useQuery({
    queryKey: queryKeys.admin.invoiceSchedule(),
    queryFn: getInvoiceSchedule,
  });
  const dueDays = invoiceDueDays(schedule.data);
  const sibling = useFamilySiblingDiscount(parentId);

  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: queryKeys.admin.familyBilling(parentId) });
    await queryClient.invalidateQueries({ queryKey: queryKeys.admin.collectionsAll() });
  };

  const simple = useMutation({
    mutationFn: async (fn: () => Promise<unknown>) => fn(),
    onSuccess: () => void refresh(),
    onError: (err: Error) => setToast(err.message),
  });

  const view = query.data;
  const siblingSummary =
    sibling &&
    siblingFamilySummary(
      sibling,
      (id) => (view?.students ?? []).find((st) => st.student_id === id)?.name ?? "A child",
    );
  const invoiceById = new Map((view?.invoices ?? []).map((inv) => [inv.invoice_id, inv]));
  const target = dialog?.invoiceId ? (invoiceById.get(dialog.invoiceId) ?? null) : null;

  const submitReason = async (r: ReasonDialogResult) => {
    if (!dialog) return;
    const invoiceId = dialog.invoiceId;
    switch (dialog.kind) {
      case "void":
        if (!invoiceId) return;
        await voidAdminInvoice(invoiceId, { reason: r.reason });
        break;
      case "refund":
        if (!invoiceId) return;
        {
          const signature = JSON.stringify([invoiceId, r.amount_cents ?? null, r.reason]);
          if (refundAttemptRef.current?.signature !== signature) {
            refundAttemptRef.current = { signature, key: mintPaymentIdempotencyKey() };
          }
          await refundAdminInvoice(
            invoiceId,
            { amount_cents: r.amount_cents, reason: r.reason },
            { idempotencyKey: refundAttemptRef.current.key },
          );
          refundAttemptRef.current = null;
        }
        break;
      case "discount_once":
        if (!invoiceId) return;
        await applyAdminInvoiceAdjustment(invoiceId, {
          description: r.description ?? "Discount",
          amount_cents: -(r.amount_cents ?? 0),
          reason: r.reason,
        });
        break;
      case "charge_card":
        if (!invoiceId) return;
        {
          const failure = chargeFailureMessage(
            await chargeAdminInvoiceAutopay(invoiceId, r.reason),
          );
          if (failure) {
            // Keep the dialog open on the message; the timeline still gets the attempt.
            await refresh();
            throw new Error(failure);
          }
        }
        break;
      case "send_invoice":
        if (!invoiceId) return;
        await sendAdminInvoice(invoiceId);
        break;
      case "autopay_off":
        await pauseFamilyAutopay(parentId, { reason: r.reason, request_id: mintRequestId() });
        break;
    }
    await refresh();
  };

  const openRecordPayment = (invoiceId: string | null) => {
    setRecordKey((k) => k + 1);
    setRecordFor(invoiceId);
  };

  const onInvoiceAction = (action: InvoiceAction, inv: FamilyInvoice) => {
    if (action === "record_payment") openRecordPayment(inv.invoice_id);
    else if (action === "send") setDialog({ kind: "send_invoice", invoiceId: inv.invoice_id });
    else setDialog({ kind: action, invoiceId: inv.invoice_id });
  };

  if (query.isLoading) {
    return (
      <section data-testid="admin-family-billing" className="space-y-4">
        <Card p={20}>
          <Skeleton lines={3} />
        </Card>
        <Card p={20}>
          <Skeleton lines={4} />
        </Card>
        <Card p={20}>
          <Skeleton lines={6} />
        </Card>
      </section>
    );
  }
  if (query.isError || !view) {
    return (
      <section data-testid="admin-family-billing" className="space-y-4">
        <Card p={20}>
          <p className="text-sm text-rally-ink" data-testid="family-error">
            Could not load this family. {(query.error as Error | null)?.message ?? ""}
          </p>
          <Button
            size="sm"
            variant="secondary"
            className="mt-2"
            data-testid="family-retry"
            onClick={() => void query.refetch()}
          >
            Retry
          </Button>
        </Card>
      </section>
    );
  }

  const options = enrollmentOptions(view.students);
  const billOption = billEnrollmentId
    ? (options.find((o) => o.enrollment_id === billEnrollmentId) ?? null)
    : null;
  const owingInvoices = view.invoices
    .filter((i) => i.actions.includes("record_payment"))
    .map((i) => ({
      invoice_id: i.invoice_id,
      label: invoiceSubject(i, i.balance_due_cents),
      balance_due_cents: i.balance_due_cents,
    }));
  const subject = target
    ? invoiceSubject(target, target.total_cents)
    : `${view.parent.name ?? "This family"} · ${view.header.autopay.active_count} enrollments on autopay`;
  const maxAmount =
    target && dialog?.kind === "refund"
      ? refundableCents(target)
      : target && dialog?.kind === "discount_once"
        ? target.balance_due_cents
        : null;

  return (
    <section data-testid="admin-family-billing" className="space-y-4">
      {toast && (
        <div
          role="status"
          className="rounded-lg border border-rally-line bg-white px-3 py-2 text-sm text-rally-ink"
          data-testid="family-toast"
        >
          {toast}{" "}
          <button
            type="button"
            className="ml-2 text-rally-muted"
            aria-label="Dismiss"
            onClick={() => setToast(null)}
          >
            ×
          </button>
        </div>
      )}
      <FamilyHeader
        view={view}
        busy={simple.isPending}
        onToggleAutopay={(turnOn) => {
          if (turnOn) simple.mutate(() => enableBillingSetupAutopay(parentId, mintRequestId()));
          else setDialog({ kind: "autopay_off", invoiceId: null });
        }}
        onSendInvite={() =>
          simple.mutate(async () => {
            const r = await inviteBillingSetupParent(parentId);
            setToast(r.ok ? "Invite sent." : `Invite failed: ${r.failed_reason ?? "unknown"}`);
          })
        }
        onSendInvoice={() => {
          const first = view.invoices.find((i) => i.actions.includes("send"));
          if (first) setDialog({ kind: "send_invoice", invoiceId: first.invoice_id });
        }}
        onRecordPayment={() => openRecordPayment(null)}
      />
      {siblingSummary && (
        <p className="text-sm text-rally-muted" data-testid="admin-family-sibling-summary">
          {siblingSummary}
        </p>
      )}
      <StudentsPanel
        students={view.students}
        today={view.today}
        isOwner={isOwner}
        onBillPeriod={(enrollmentId) => setBillEnrollmentId(enrollmentId)}
      />
      <InvoicesPanel
        key={linkedInvoiceId}
        linkedInvoiceId={linkedInvoiceId}
        invoices={view.invoices}
        busy={simple.isPending}
        onAction={onInvoiceAction}
        onAddCharge={(inv) =>
          setChargeTarget({
            invoiceId: inv.invoice_id,
            subject: invoiceSubject(inv, inv.total_cents),
            prefill: chargePrefill(inv.period, inv.enrollment_id, options),
          })
        }
        onCreateInvoice={() => setCreateOpen(true)}
        onFullAudit={(inv) =>
          simple.mutate(async () => {
            const r = await fetchInvoiceAudit(inv.invoice_id);
            setAudit({ invoice: inv, entries: r.entries });
          })
        }
      />
      <CreditsPanel credits={view.credits} balanceCents={view.header.available_credit_cents ?? 0} />
      <FixSomethingPanel
        invoices={view.invoices}
        isOwner={isOwner}
        onPick={(kind, invoiceId) => setDialog({ kind, invoiceId })}
        manualPayments={view.manual_payments}
        onVoidPayment={setVoidPaymentTarget}
      />
      <VoidPaymentDialog
        target={
          voidPaymentTarget && {
            paymentId: voidPaymentTarget.payment_id,
            description: manualPaymentSummary(voidPaymentTarget, view.invoices).title,
          }
        }
        explainer={voidPaymentExplainer(voidPaymentTarget)}
        onClose={() => setVoidPaymentTarget(null)}
        onVoided={() => {
          setVoidPaymentTarget(null);
          void refresh();
          void queryClient.invalidateQueries({ queryKey: queryKeys.admin.payments() });
        }}
      />

      {dialog && (
        <ReasonDialog
          kind={dialog.kind}
          open
          subject={subject}
          maxAmountCents={maxAmount}
          onClose={() => setDialog(null)}
          onSubmit={submitReason}
        />
      )}
      <CreateInvoiceDialog
        students={view.students}
        open={createOpen}
        dueDays={dueDays}
        onClose={() => setCreateOpen(false)}
        onSubmit={async (r) => {
          const created = await createStudentInvoice(r.student_id, {
            parent_id: view.parent.parent_id,
            period: r.period,
            due_date: r.due_date,
            enrollment_id: r.enrollment_id,
            request_id: r.request_id,
          });
          await refresh();
          setCreateOpen(false);
          setChargeTarget({
            invoiceId: created.invoice_id,
            subject: `${periodLabel(created.period)} · draft`,
            prefill: chargePrefill(created.period, created.enrollment_id, options),
          });
        }}
      />
      {chargeTarget && (
        <AddChargeDialog
          open
          subject={chargeTarget.subject}
          prefill={chargeTarget.prefill}
          onClose={() => setChargeTarget(null)}
          onSubmit={async (payload) => {
            await addAdminInvoiceLine(chargeTarget.invoiceId, payload);
            await refresh();
            setChargeTarget(null);
          }}
        />
      )}
      {billOption && (
        <BillPeriodDialog
          open
          option={billOption}
          dueDays={dueDays}
          onClose={() => setBillEnrollmentId(null)}
          onSubmit={async (r) => {
            const created = await billEnrollmentPeriod(billOption.enrollment_id, r);
            await refresh();
            setBillEnrollmentId(null);
            setToast(
              `Draft invoice created for ${billOption.label} · ${periodLabel(created.period)} · ${formatCents(created.total_cents)}.`,
            );
          }}
        />
      )}
      <RecordPaymentDialog
        key={recordKey}
        open={recordFor !== false}
        invoices={owingInvoices}
        initialInvoiceId={typeof recordFor === "string" ? recordFor : undefined}
        onClose={() => setRecordFor(false)}
        onSaved={() => {
          setRecordFor(false);
          void refresh();
        }}
      />
      {audit && (
        <Card p={20} data-testid="invoice-audit-drawer">
          <div className="flex items-center justify-between">
            <span className="font-semibold">Full audit · {periodLabel(audit.invoice.period)}</span>
            <Button size="sm" variant="secondary" onClick={() => setAudit(null)}>
              Close
            </Button>
          </div>
          <pre className="mt-2 max-h-80 overflow-auto rounded bg-rally-paper p-2 text-xs">
            {JSON.stringify(audit.entries, null, 2)}
          </pre>
        </Card>
      )}
    </section>
  );
}
