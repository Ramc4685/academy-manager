"use client";

import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ds/button";
import { FormField, fieldDescribedBy } from "@/components/ds/form-field";
import { Skeleton } from "@/components/ds/skeleton";
import { useToast } from "@/components/ds/toast";
import { ContactAcademyCard } from "@/components/parent/contact-academy-card";
import { ChildWaiverStatus } from "@/components/parent/child-waiver-status";
import { ReferralCard } from "@/components/parent/referral-card";
import { SwitchAcademyLink } from "@/components/academy-hub/switch-academy-link";
import { AppLockSetting } from "@/components/persona/app-lock-setting";
import { DeleteAccountSection } from "@/components/persona/delete-account-section";
import { queryKeys } from "@/lib/query/keys";
import {
  confirmParentEmail,
  getParentEmailPreferences,
  getParentProfile,
  updateParentChild,
  updateParentEmailPreferences,
  updateParentProfile,
  type ParentSelfChild,
  type ParentSelfProfile,
} from "@/lib/api/parent";
import {
  ALWAYS_ON_NOTICE,
  NOTIFICATION_CHANNELS,
  isChannelOn,
  setChannel,
  type NotificationChannelKey,
  type ParentEmailPreferences,
} from "@/lib/parent/notification-preferences";
import { localIsoDate } from "@/lib/parent/onboarding-copy";
import { childGapLabels, gapBadgeText, parentGapLabels } from "@/lib/parent/profile-gaps";

const NO_MEDICAL_SENTINEL = "__none_declared__";

const inputClass = "mt-1 w-full rounded-lg border border-rally-line px-3 py-2 text-sm";

function errorMessage(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback;
}

export default function ParentProfilePage() {
  const { data, isLoading, isError } = useQuery({
    queryKey: queryKeys.parent.profile(),
    queryFn: getParentProfile,
  });

  return (
    <section data-testid="parent-profile">
      <div className="mb-4 animate-fade-in-up">
        <h1 className="font-display text-2xl font-bold tracking-tight text-rally-ink">My profile</h1>
        <p className="text-sm mt-0.5 text-rally-muted">Keep your details and your children&apos;s up to date</p>
      </div>

      <div className="mb-4">
        <ContactAcademyCard />
      </div>

      {isError ? (
        <p className="text-sm text-status-red-600">Could not load your profile.</p>
      ) : isLoading || !data ? (
        <div className="space-y-4">
          <div className="rounded-2xl border border-rally-line bg-white p-4">
            <Skeleton variant="line" width="8rem" />
            <Skeleton variant="line" width="12rem" />
          </div>
        </div>
      ) : (
        <div className="space-y-4 stagger-children">
          <AboutYouCard profile={data} />
          <NotificationsCard />
          <ReferralCard />
          {data.children.map((child) => (
            <ChildCard key={child.student_id} child={child} />
          ))}
          <AppLockSetting />
          <SwitchAcademyLink className="flex min-h-touch w-full items-center justify-center rounded-xl border border-rally-line bg-white px-4 text-sm font-semibold text-rally-ink hover:bg-rally-paper" />
          <DeleteAccountSection />
        </div>
      )}
    </section>
  );
}

/** S23: names the missing fields ("Missing: your phone number"), not a bare count. */
function GapBadge({ labels }: { labels: string[] }) {
  const text = gapBadgeText(labels);
  if (!text) return null;
  return (
    <span
      className="inline-block rounded-full px-2 py-0.5 text-right text-xs font-semibold bg-amber-100 text-amber-800"
      data-testid="profile-gap-badge"
    >
      {text}
    </span>
  );
}

function AboutYouCard({ profile }: { profile: ParentSelfProfile }) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const [displayName, setDisplayName] = useState(profile.display_name);
  const [phone, setPhone] = useState(profile.phone ?? "");

  useEffect(() => {
    setDisplayName(profile.display_name);
    setPhone(profile.phone ?? "");
  }, [profile.display_name, profile.phone]);

  const saveMutation = useMutation({
    meta: { success: "Profile saved" },
    mutationFn: () => updateParentProfile({ display_name: displayName, phone }),
    onSuccess: (updated) => {
      queryClient.setQueryData(queryKeys.parent.profile(), updated);
    },
  });

  const confirmMutation = useMutation({
    mutationFn: confirmParentEmail,
    onSuccess: (updated) => {
      queryClient.setQueryData(queryKeys.parent.profile(), updated);
      toast({ kind: "success", title: "Email confirmed" });
    },
  });

  const saveError = saveMutation.isError
    ? errorMessage(saveMutation.error, "Could not save your details.")
    : null;

  return (
    <article className="rounded-2xl border border-rally-line bg-white p-4 animate-fade-in-up">
      <div className="mb-3 flex items-center justify-between">
        <h2 className="font-bold text-rally-ink text-[15px]">About you</h2>
        <GapBadge labels={parentGapLabels(profile.gaps.parent)} />
      </div>

      <form
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          saveMutation.mutate();
        }}
      >
        <FormField label="Your name" htmlFor="profile-name" error={saveError}>
          <input
            id="profile-name"
            className={inputClass}
            aria-describedby={fieldDescribedBy("profile-name", { error: saveError })}
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
            required
          />
        </FormField>
        <FormField label="Phone" htmlFor="profile-phone">
          <input
            id="profile-phone"
            type="tel"
            className={inputClass}
            value={phone}
            onChange={(e) => setPhone(e.target.value)}
          />
        </FormField>

        <div className="rounded-lg border border-rally-line bg-rally-paper px-3 py-2">
          <p className="text-xs font-semibold text-rally-muted">Login email</p>
          <p className="text-sm text-rally-ink">{profile.email}</p>
          {profile.email_confirmed ? (
            <p className="mt-1 text-xs font-medium text-status-green-700">Confirmed</p>
          ) : (
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <span className="text-xs text-rally-muted">Is this still your email?</span>
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={() => confirmMutation.mutate()}
                disabled={confirmMutation.isPending}
              >
                Yes, that&apos;s right
              </Button>
            </div>
          )}
        </div>

        <div className="flex justify-end">
          <Button type="submit" variant="primary" size="sm" disabled={saveMutation.isPending}>
            Save
          </Button>
        </div>
      </form>
    </article>
  );
}

/**
 * Issue #778: the email-preferences endpoint has existed since #555 with no
 * portal surface, so the only way to change these was the unsubscribe link at
 * the foot of an email a family may well have deleted.
 *
 * Saving is per-switch and optimistic-free: one PUT, then the server's own
 * answer becomes the cache. The card keeps rendering (and stays usable) even
 * if the read fails, because a parent who cannot load their current settings
 * still needs to be able to switch something off.
 */
function NotificationsCard() {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const { data, isLoading, isError } = useQuery({
    queryKey: queryKeys.parent.emailPreferences(),
    queryFn: getParentEmailPreferences,
  });

  const saveMutation = useMutation({
    mutationFn: (next: ParentEmailPreferences) => updateParentEmailPreferences(next),
    onSuccess: (saved) => {
      queryClient.setQueryData(queryKeys.parent.emailPreferences(), saved);
      toast({ kind: "success", title: "Notification settings saved" });
    },
    onError: (err) => {
      toast({
        kind: "error",
        title: errorMessage(err, "Could not save your notification settings."),
      });
    },
  });

  function onToggle(key: NotificationChannelKey, on: boolean) {
    if (!data) return;
    saveMutation.mutate(setChannel(data, key, on));
  }

  return (
    <article
      className="rounded-2xl border border-rally-line bg-white p-4 animate-fade-in-up"
      data-testid="parent-notifications-card"
    >
      <h2 className="mb-3 font-bold text-rally-ink text-[15px]">Notifications</h2>

      {isError ? (
        <p className="text-sm text-status-red-600">Could not load your notification settings.</p>
      ) : isLoading || !data ? (
        <div className="space-y-2">
          <Skeleton variant="line" width="10rem" />
          <Skeleton variant="line" width="14rem" />
        </div>
      ) : (
        <div className="space-y-3">
          {NOTIFICATION_CHANNELS.map((channel) => {
            const inputId = `notify-${channel.key}`;
            return (
              <label
                key={channel.key}
                htmlFor={inputId}
                className="flex items-start gap-3 rounded-lg border border-rally-line px-3 py-2"
              >
                <input
                  id={inputId}
                  type="checkbox"
                  className="mt-1"
                  checked={isChannelOn(data, channel.key)}
                  disabled={saveMutation.isPending}
                  onChange={(e) => onToggle(channel.key, e.target.checked)}
                />
                <span>
                  <span className="block text-sm font-medium text-rally-ink">{channel.label}</span>
                  <span className="block text-xs text-rally-muted">{channel.description}</span>
                </span>
              </label>
            );
          })}
          <p className="rounded-lg bg-rally-paper px-3 py-2 text-xs text-rally-muted">
            {ALWAYS_ON_NOTICE}
          </p>
        </div>
      )}
    </article>
  );
}

function ChildCard({ child }: { child: ParentSelfChild }) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const [dateOfBirth, setDateOfBirth] = useState(child.date_of_birth ?? "");
  const [emergencyContactName, setEmergencyContactName] = useState(child.emergency_contact_name ?? "");
  const [emergencyContactPhone, setEmergencyContactPhone] = useState(child.emergency_contact_phone ?? "");
  const [medicalNotes, setMedicalNotes] = useState(child.medical_notes ?? "");
  const [noMedicalConditions, setNoMedicalConditions] = useState(child.no_medical_conditions);

  // Live from the form, so the badge clears as the parent fills each field.
  const gapLabels = childGapLabels(
    [
      dateOfBirth ? null : "date_of_birth",
      emergencyContactName ? null : "emergency_contact_name",
      emergencyContactPhone ? null : "emergency_contact_phone",
      noMedicalConditions || medicalNotes ? null : "medical_notes",
    ].filter((key): key is string => key !== null),
  );

  const saveMutation = useMutation({
    mutationFn: () =>
      updateParentChild(child.student_id, {
        date_of_birth: dateOfBirth || undefined,
        emergency_contact_name: emergencyContactName,
        emergency_contact_phone: emergencyContactPhone,
        medical_notes: noMedicalConditions ? NO_MEDICAL_SENTINEL : medicalNotes,
        no_medical_conditions: noMedicalConditions,
      }),
    onSuccess: (updated) => {
      queryClient.setQueryData(queryKeys.parent.profile(), updated);
      toast({ kind: "success", title: `Saved ${child.full_name}` });
    },
  });

  const saveError = saveMutation.isError
    ? errorMessage(saveMutation.error, "Could not save these details.")
    : null;

  return (
    <article
      id={`child-${child.student_id}`}
      className="scroll-mt-20 rounded-2xl border border-rally-line bg-white p-4 animate-fade-in-up"
    >
      <div className="mb-3 flex items-center justify-between">
        <h2 className="font-bold text-rally-ink text-[15px]">{child.full_name}</h2>
        <GapBadge labels={gapLabels} />
      </div>
      <div className="mb-3">
        <ChildWaiverStatus studentId={child.student_id} />
      </div>

      <form
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          saveMutation.mutate();
        }}
      >
        <FormField label="Date of birth" htmlFor={`dob-${child.student_id}`} error={saveError}>
          <input
            id={`dob-${child.student_id}`}
            className={inputClass}
            aria-describedby={fieldDescribedBy(`dob-${child.student_id}`, { error: saveError })}
            type="date"
            max={localIsoDate(new Date())}
            value={dateOfBirth}
            onChange={(e) => setDateOfBirth(e.target.value)}
          />
        </FormField>
        <FormField label="Emergency contact name" htmlFor={`ecn-${child.student_id}`}>
          <input
            id={`ecn-${child.student_id}`}
            className={inputClass}
            value={emergencyContactName}
            onChange={(e) => setEmergencyContactName(e.target.value)}
          />
        </FormField>
        <FormField label="Emergency contact phone" htmlFor={`ecp-${child.student_id}`}>
          <input
            id={`ecp-${child.student_id}`}
            type="tel"
            className={inputClass}
            value={emergencyContactPhone}
            onChange={(e) => setEmergencyContactPhone(e.target.value)}
          />
        </FormField>
        <FormField label="Medical notes" htmlFor={`med-${child.student_id}`}>
          <textarea
            id={`med-${child.student_id}`}
            className={inputClass}
            rows={2}
            placeholder="Allergies, conditions, or anything a coach should know"
            disabled={noMedicalConditions}
            value={noMedicalConditions ? "" : medicalNotes}
            onChange={(e) => setMedicalNotes(e.target.value)}
          />
        </FormField>
        <label className="flex items-center gap-2 text-sm text-rally-ink">
          <input
            type="checkbox"
            checked={noMedicalConditions}
            onChange={(e) => {
              setNoMedicalConditions(e.target.checked);
              if (e.target.checked) setMedicalNotes("");
            }}
          />
          No known conditions or allergies
        </label>

        <div className="flex justify-end">
          <Button type="submit" variant="primary" size="sm" disabled={saveMutation.isPending}>
            Save
          </Button>
        </div>
      </form>
    </article>
  );
}
