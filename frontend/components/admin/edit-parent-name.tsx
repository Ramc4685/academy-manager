"use client";

import { useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ds/button";
import { DialogActions, DialogError, Field, RallyModal } from "@/components/ds/dialog-chrome";
import { updateAdminUser } from "@/lib/api/admin";
import { markFamilyWrite } from "@/lib/api/admin-families";
import { queryKeys } from "@/lib/query/keys";
import { EDIT_NAME_REASON } from "@/lib/format/parent-name";
import { NAME_MAX_LENGTH, cleanName } from "@/lib/auth/register-form";
import { useIsAdminPersona } from "@/components/admin/owner-context";

const inputClass =
  "w-full rounded-md border border-rally-line bg-white px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-rally-cobalt-600/30";

/**
 * "Add name" / "Edit name": the audited admin user edit
 * (`PATCH /admin/users/{id}`), name and reason only. The email is never
 * editable here.
 */
export function EditParentNameDialog({
  open,
  userId,
  currentName,
  onClose,
  onSaved,
}: {
  open: boolean;
  userId: string;
  /** The stored name, or "" when it is missing (blank or just the email). */
  currentName: string;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [name, setName] = useState(currentName);
  const [reason, setReason] = useState(EDIT_NAME_REASON);

  useEffect(() => {
    if (open) {
      setName(currentName);
      setReason(EDIT_NAME_REASON);
    }
  }, [open, currentName]);

  const mutation = useMutation({
    mutationFn: () =>
      updateAdminUser(userId, {
        display_name: cleanName(name),
        reason: reason.trim() || EDIT_NAME_REASON,
      }),
    onSuccess: () => {
      onSaved();
      onClose();
    },
  });

  useEffect(() => {
    if (!open) mutation.reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const canSave = cleanName(name).length > 0 && !mutation.isPending;
  return (
    <RallyModal
      open={open}
      onOpenChange={(next) => (next ? undefined : onClose())}
      overline="Family"
      title="Edit parent name"
      description="Recorded in the audit log with the reason below."
    >
      <form
        className="mt-3 space-y-3"
        data-testid="edit-parent-name-form"
        onSubmit={(event) => {
          event.preventDefault();
          if (canSave) mutation.mutate();
        }}
      >
        {mutation.isError ? (
          <DialogError
            message={
              mutation.error instanceof Error ? mutation.error.message : "Could not save the name."
            }
          />
        ) : null}
        <Field label="Parent name" required>
          <input
            value={name}
            onChange={(event) => setName(event.target.value)}
            maxLength={NAME_MAX_LENGTH}
            autoComplete="off"
            placeholder="First and last name"
            className={inputClass}
            data-testid="edit-parent-name-input"
          />
        </Field>
        <Field label="Reason">
          <input
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            maxLength={200}
            className={inputClass}
            data-testid="edit-parent-name-reason"
          />
        </Field>
        <DialogActions>
          <Button variant="secondary" size="sm" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            type="submit"
            disabled={!canSave}
            data-testid="edit-parent-name-save"
          >
            {mutation.isPending ? "Saving..." : "Save name"}
          </Button>
        </DialogActions>
      </form>
    </RallyModal>
  );
}

/**
 * The "Add name" / "Edit name" button with its dialog. A save refreshes every
 * family read (list, record, billing) and skips the list's 60s cache.
 */
export function ParentNameButton({
  userId,
  currentName,
  label,
  testId,
}: {
  userId: string;
  currentName: string;
  label: "Add name" | "Edit name";
  testId: string;
}) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  // The save is an admin-persona route; front desk and billing would only get a 404.
  if (!useIsAdminPersona()) return null;
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        data-testid={testId}
        className="inline-flex min-h-[28px] items-center rounded-full border border-rally-cobalt-600/40 px-2.5 text-xs font-semibold text-rally-cobalt-700 hover:bg-rally-cobalt-600/10 focus:outline-none focus:ring-2 focus:ring-rally-cobalt-600"
      >
        {label}
      </button>
      <EditParentNameDialog
        open={open}
        userId={userId}
        currentName={currentName}
        onClose={() => setOpen(false)}
        onSaved={() => {
          markFamilyWrite();
          void queryClient.invalidateQueries({ queryKey: queryKeys.admin.families() });
        }}
      />
    </>
  );
}
