"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { cancelPendingSeat, listPendingSeats, type PendingSeatView } from "@/lib/api/admin";
import { formatInAcademyZone } from "@/lib/format/academy-time";
import { queryKeys } from "@/lib/query/keys";
import { Button } from "@/components/ds/button";
import { ConfirmActionDialog } from "@/components/ds/confirm-action-dialog";
import { Th } from "@/components/ds/dialog-chrome";

import { actionCellClass, actionHeaderClass, formatCurrencyCents } from "./format";

const CANCEL_FAILED = "Could not cancel the payment link. Try again.";

/** Children whose seat is held until the family pays the first month. Hidden
 *  when there are none, so most classes never see it. */
export function PendingPaymentSeats({
  sessionId,
  academyTimezone,
}: {
  sessionId: string;
  academyTimezone?: string | null;
}) {
  const queryClient = useQueryClient();
  const [target, setTarget] = useState<PendingSeatView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const query = useQuery({
    queryKey: queryKeys.admin.pendingSeats(sessionId),
    queryFn: () => listPendingSeats(sessionId),
  });
  const cancel = useMutation({
    mutationFn: (holdId: string) => cancelPendingSeat(holdId),
    meta: { success: "Payment link cancelled" },
    onSuccess: () => {
      setTarget(null);
      void queryClient.invalidateQueries({ queryKey: queryKeys.admin.pendingSeats(sessionId) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.admin.sessionDetail(sessionId) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.admin.waitlist(sessionId) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.admin.sessions("upcoming") });
    },
    // Shown in the dialog, which also turns off the global error toast.
    onError: (err: unknown) => {
      const reason = err instanceof Error ? err.message.trim() : "";
      setError(reason || CANCEL_FAILED);
      void queryClient.invalidateQueries({ queryKey: queryKeys.admin.pendingSeats(sessionId) });
    },
  });

  const holds = query.data?.pending ?? [];
  if (holds.length === 0) return null;

  return (
    <section className="mb-4" aria-labelledby="pending-payment-heading" data-testid="pending-payment-seats">
      <h3
        id="pending-payment-heading"
        className="mb-1 font-mono text-[10px] font-bold uppercase tracking-overline text-rally-muted"
      >
        Waiting on payment
      </h3>
      <p className="mb-2 text-sm text-rally-muted">
        These seats are held until the family pays the first month. Unpaid links expire on their own.
      </p>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[560px] text-sm">
          <thead>
            <tr className="border-b border-rally-line text-left">
              <Th>Name</Th>
              <Th>First month</Th>
              <Th>Expires</Th>
              <Th className={actionHeaderClass}><span className="sr-only">Actions</span></Th>
            </tr>
          </thead>
          <tbody>
            {holds.map((hold) => (
              <tr
                key={hold.hold_id}
                data-testid={`pending-seat-row-${hold.hold_id}`}
                className="border-b border-rally-line/60 last:border-0"
              >
                <td className="px-4 py-3 font-display font-semibold text-rally-ink">{hold.student_name}</td>
                <td className="px-4 py-3 font-mono tabular-nums text-rally-ink">
                  {formatCurrencyCents(hold.amount_cents)}
                </td>
                <td className="px-4 py-3 text-rally-muted">
                  {formatInAcademyZone(hold.expires_at, academyTimezone, {
                    month: "short",
                    day: "numeric",
                    hour: "numeric",
                    minute: "2-digit",
                  })}
                </td>
                <td className={`${actionCellClass} bg-white`}>
                  {hold.status === "pending" && (
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => {
                        setError(null);
                        setTarget(hold);
                      }}
                    >
                      Cancel link
                    </Button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {target && (
        <ConfirmActionDialog
          open
          onOpenChange={(open) => !open && setTarget(null)}
          overline="Cancel payment link"
          title="Cancel this payment link and free the seat?"
          subject={`${target.student_name} · ${formatCurrencyCents(target.amount_cents)} first month`}
          consequence={
            <>
              <p>The invoice is voided and the link stops working, even if the family has it open.</p>
              <p>The seat is released and offered to the next family on the waitlist.</p>
            </>
          }
          confirmLabel="Cancel link"
          cancelLabel="Keep link"
          confirmVariant="danger"
          pending={cancel.isPending}
          error={error}
          onConfirm={() => cancel.mutate(target.hold_id)}
        />
      )}
    </section>
  );
}
