"use client";

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";
import type { Route } from "next";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";

import { SiblingsChip } from "@/components/admin/siblings";
import { ArrowLeft } from "lucide-react";

import { Card, Chip, Skeleton } from "@/components/ds";
import { ErrorNotice } from "@/components/ds/error-notice";
import { fetchAdminFamilyBilling, fetchFamilyRecord } from "@/lib/api/admin-families";
import { effectiveMoneyView, familyMoneyDisplay, serverMoneyView } from "@/lib/family-money-view";
import { AccountDeletionBanner } from "@/components/admin/account-deletions";
import { FamilyOwesFlag } from "@/components/admin/family-money";
import { ViewingAsToggle, useViewingAs } from "@/components/admin/viewing-as";
import { atRiskTitle } from "@/lib/admin/family-index-view";
import { lifecycleLabel, lifecycleVariant } from "@/lib/format/lifecycle-copy";
import { queryKeys } from "@/lib/query/keys";

import { BillingTab } from "./BillingTab";
import { ChildDrawer } from "./ChildDrawer";
import { ParentNameButton } from "@/components/admin/edit-parent-name";
import { NAME_MISSING, isParentNameMissing } from "@/lib/format/parent-name";

import { DetailsTab } from "./DetailsTab";
import { MessagesTab } from "./MessagesTab";
import { NotesTab } from "./NotesTab";
import { OverviewTab } from "./OverviewTab";
import { TimelinePanel } from "./TimelinePanel";
import {
  FAMILY_TABS,
  adjacentFamilyTab,
  childTriggerId,
  canonicalFamilyHref,
  familyTabQuery,
  overviewChildren,
  resolveFamilyTab,
  type FamilyTab,
} from "./family-record";

/**
 * The People CRM family record (spec §4, Lane A4): Overview, Notes &
 * follow-ups (Phase 4a), Details, Billing, Messages (Phase 6) and Timeline (the unified feed, Phase 5) tabs on the existing /admin/families/[parentId] route,
 * with the tab in `?tab=` so a link to a family's Billing is a link to it.
 */
export default function FamilyRecordPage() {
  const params = useParams<{ parentId: string }>();
  const parentId = params.parentId;
  const router = useRouter();
  const searchParams = useSearchParams();
  const activeTab = resolveFamilyTab(searchParams.get("tab"));
  const tabRefs = useRef<Partial<Record<FamilyTab, HTMLButtonElement | null>>>({});
  const [openChildId, setOpenChildId] = useState<string | null>(null);

  const record = useQuery({
    queryKey: queryKeys.admin.familyRecord(parentId),
    queryFn: () => fetchFamilyRecord(parentId),
    retry: false,
  });
  // The same query (and cache entry) the Billing tab reads.
  const billing = useQuery({
    queryKey: queryKeys.admin.familyBilling(parentId),
    queryFn: () => fetchAdminFamilyBilling(parentId),
  });

  // Student pages link by the child's stored parent id, which may be an
  // alias (firebase uid, users _id). The record answers with the canonical
  // family id; swap the URL for it, keeping the tab, so every tab, cache key
  // and later link agree.
  const canonicalId = record.data?.family_id ?? record.data?.family.family_id;
  const query = searchParams.toString();
  useEffect(() => {
    const href = canonicalFamilyHref(parentId, canonicalId, query);
    if (href) router.replace(href as Route, { scroll: false });
  }, [canonicalId, parentId, query, router]);

  const setTab = (next: FamilyTab) => {
    router.replace(familyTabQuery(searchParams.toString(), next) as Route, { scroll: false });
  };

  const onTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    const next = adjacentFamilyTab(activeTab, event.key);
    if (!next) return;
    event.preventDefault();
    setTab(next);
    tabRefs.current[next]?.focus();
  };

  const family = record.data?.family ?? null;
  // L2b: the server decides what money this caller sees; the owner's
  // "Viewing as" preview can only narrow it.
  const [viewingAs] = useViewingAs();
  const moneyView = record.data
    ? effectiveMoneyView(serverMoneyView(record.data), viewingAs)
    : "none";
  const kids = overviewChildren(family, billing.data?.students ?? []);
  const openChild = kids.find((k) => k.studentId === openChildId) ?? null;
  const storedName = family?.parent_name ?? billing.data?.parent.name ?? null;
  const parentEmail = family?.email ?? billing.data?.parent.email ?? null;
  const nameMissing = Boolean(family || billing.data) && isParentNameMissing(storedName, parentEmail);
  const title = nameMissing ? NAME_MISSING : (storedName ?? "Family");

  const closeDrawer = useCallback(() => {
    const id = openChildId;
    setOpenChildId(null);
    // Focus goes back to the row that opened the drawer, never to <body>.
    if (id) requestAnimationFrame(() => document.getElementById(childTriggerId(id))?.focus());
  }, [openChildId]);

  return (
    <section data-testid="admin-family-record" className="space-y-4">
      <div className="space-y-2">
        <Link
          href={"/admin/families" as Route}
          className="inline-flex items-center gap-1.5 rounded text-sm text-rally-muted hover:text-rally-ink focus:outline-none focus:ring-2 focus:ring-rally-cobalt-600"
        >
          <ArrowLeft className="size-4" aria-hidden="true" />
          <span>Families</span>
        </Link>
        <div className="flex flex-wrap items-center gap-3">
          <h1
            className={`font-display text-2xl font-semibold ${
              nameMissing ? "italic text-rally-muted" : "text-rally-ink"
            }`}
            data-testid="family-record-name"
          >
            {title}
          </h1>
          {nameMissing && family?.has_account && (
            <ParentNameButton
              userId={canonicalId ?? parentId}
              currentName=""
              label="Add name"
              testId="family-record-add-name"
            />
          )}
          {family && (
            <span data-testid="family-record-stage">
              <Chip variant={lifecycleVariant(family.stage)} label={lifecycleLabel(family.stage)} />
            </span>
          )}
          {family && <SiblingsChip family={family} />}
          {family && atRiskTitle(family) && (
            <span title={atRiskTitle(family) ?? undefined} data-testid="family-record-at-risk">
              <Chip variant="approval" label="AT RISK" />
            </span>
          )}
          {family && moneyView === "flag" && (
            <FamilyOwesFlag display={familyMoneyDisplay(family, moneyView)} />
          )}
        </div>
        <AccountDeletionBanner familyIds={[parentId, canonicalId]} />
        <ViewingAsToggle />
      </div>

      <div
        role="tablist"
        aria-label="Family record sections"
        data-testid="family-record-tabs"
        className="flex gap-1 overflow-x-auto border-b border-neutral-200"
      >
        {FAMILY_TABS.map((tab) => {
          const selected = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              ref={(el) => {
                tabRefs.current[tab.id] = el;
              }}
              type="button"
              role="tab"
              id={`family-tab-${tab.id}`}
              aria-selected={selected}
              aria-controls={`family-tabpanel-${tab.id}`}
              tabIndex={selected ? 0 : -1}
              data-testid={`family-tab-${tab.id}`}
              className={`min-h-11 whitespace-nowrap border-b-2 px-3 py-2 text-sm font-medium transition-colors focus:outline-none focus:ring-2 focus:ring-rally-cobalt-600 ${
                selected
                  ? "border-rally-cobalt-600 text-rally-ink"
                  : "border-transparent text-rally-muted hover:text-rally-ink"
              }`}
              onClick={() => setTab(tab.id)}
              onKeyDown={onTabKeyDown}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      <div
        role="tabpanel"
        id={`family-tabpanel-${activeTab}`}
        aria-labelledby={`family-tab-${activeTab}`}
        className="min-w-0"
      >
        {record.isError && (activeTab === "overview" || activeTab === "details") && (
          <ErrorNotice
            testId="family-record-load-error"
            className="mb-4"
            message="Could not load this family's stage, balance and contact details. They are unknown, not blank."
            onRetry={() => void record.refetch()}
            retrying={record.isFetching}
          />
        )}
        {activeTab === "billing" && viewingAs === "front_desk" ? (
          <Card p={20}>
            <p className="text-sm text-rally-muted" data-testid="family-billing-front-desk-preview">
              Front desk cannot open Billing. They see only whether this family owes money.
            </p>
          </Card>
        ) : activeTab === "billing" ? (
          <BillingTab parentId={parentId} linkedInvoiceId={searchParams.get("invoice")} />
        ) : activeTab === "notes" ? (
          <NotesTab parentId={parentId} />
        ) : activeTab === "messages" ? (
          <MessagesTab
            parentId={parentId}
            phone={family?.phone ?? billing.data?.parent.phone ?? null}
            email={family?.email ?? billing.data?.parent.email ?? null}
          />
        ) : activeTab === "timeline" ? (
          <TimelinePanel parentId={parentId} />
        ) : record.isLoading && billing.isLoading ? (
          <Card p={20}>
            <Skeleton lines={4} />
          </Card>
        ) : activeTab === "details" ? (
          <DetailsTab
            parentId={parentId}
            family={family}
            parent={billing.data?.parent ?? null}
            kids={kids}
          />
        ) : (
          <OverviewTab
            record={record.data ?? null}
            moneyView={moneyView}
            billing={billing.data ?? null}
            kids={kids}
            onOpenChild={setOpenChildId}
          />
        )}
      </div>

      {openChild && <ChildDrawer child={openChild} onClose={closeDrawer} />}
    </section>
  );
}
