/**
 * TanStack Query keys (stable, typed).
 *
 * Persisting only coach.* keys to IndexedDB is what scopes offline cache
 * to the coach persona — see lib/query/persistence.ts.
 */

export const queryKeys = {
  coach: {
    all: ["coach"] as const,
    aiStatus: () => ["coach", "ai", "status"] as const,
    dashboard: () => ["coach", "dashboard"] as const,
    dayHub: (date: string) => ["coach", "day-hub", date] as const,
    today: (date: string) => ["coach", "today", date] as const,
    todayPlan: (date: string) => ["coach", "today-plan", date] as const,
    skillBoard: (sessionId: string, programId?: string) =>
      ["coach", "skill-board", sessionId, programId ?? "default"] as const,
    pendingNarratives: (date?: string) =>
      ["coach", "narratives", "pending", date ?? "tonight"] as const,
    studentNarrative: (studentId: string, date?: string) =>
      ["coach", "narratives", "student", studentId, date ?? "tonight"] as const,
    schedule: () => ["coach", "schedule"] as const,
    profile: () => ["coach", "profile"] as const,
    academy: () => ["coach", "academy"] as const,
    pay: (month: string) => ["coach", "pay", month] as const,
    // Health notes (S50, D-14): gcTime 0, never persisted; see health-alert.tsx.
    rosterHealth: (occurrenceId: string) => ["coach", "roster-health", occurrenceId] as const,
    coverRequest: (occurrenceId: string) => ["coach", "cover-request", occurrenceId] as const,
    pathway: () => ["coach", "pathway"] as const,
    session: (sessionId: string) => ["coach", "session", sessionId] as const,
    sessionAnnouncements: (sessionId: string) =>
      ["coach", "session", sessionId, "announcements"] as const,
    sessionSkills: (sessionId: string, date: string, programId?: string) =>
      ["coach", "session", sessionId, "skills", date, programId ?? "default"] as const,
    skillNotes: (studentId: string, skillId: string) =>
      ["coach", "skill-notes", studentId, skillId] as const,
    progressNotes: (sessionId: string) =>
      ["coach", "progress-notes", sessionId] as const,
    messages: () => ["coach", "messages"] as const,
    calendar: () => ["coach", "calendar"] as const,
    billingEnrollments: (sessionId: string) =>
      ["coach", "billing-enrollments", sessionId] as const,
    // Second segment must stay "billing-enrollments": persistence.ts keys its
    // localStorage exclusion off it so proration/pricing never lands on disk.
    billingMovePreview: (enrollmentId: string, toSessionTypeId: string) =>
      ["coach", "billing-enrollments", "preview", enrollmentId, toSessionTypeId] as const,
  },
  // Not under "coach": coach.* is persisted to localStorage for offline use,
  // and a recap carries private after-class report text (persistence.ts).
  classRecap: {
    occurrence: (occurrenceId: string) => ["class-recap", occurrenceId] as const,
    handoffs: () => ["class-recap", "handoffs"] as const,
  },
  admin: {
    all: ["admin"] as const,
    sessions: (date?: string) => ["admin", "sessions", date ?? "all"] as const,
    today: (date?: string) => ["admin", "today", date ?? "current"] as const,
    coverDates: (coachId: string) => ["admin", "coach-cover", "dates", coachId] as const,
    coverOptions: (occurrenceIds: string[]) =>
      ["admin", "coach-cover", "options", ...occurrenceIds] as const,
    cancelPreview: (occurrenceId: string) =>
      ["admin", "coach-cover", "cancel-preview", occurrenceId] as const,
    // Health notes (D-14): gcTime 0, never persisted; see roster-sheet.tsx.
    todayRosterHealth: (occurrenceId: string) =>
      ["admin", "today", "roster-health", occurrenceId] as const,
    phoneSearch: (digits: string) => ["admin", "phone-search", digits] as const,
    coachSessions: (coachId: string) =>
      ["admin", "sessions", "coach", coachId] as const,
    users: (role?: string) => ["admin", "users", role ?? "all"] as const,
    userDetail: (userId: string) => ["admin", "user", userId] as const,
    students: (params?: { search?: string; lifecycle?: string; limit?: number }) =>
      [
        "admin",
        "students",
        params?.search ?? "",
        params?.lifecycle ?? "all",
        params?.limit ?? "default",
      ] as const,
    studentDetail: (studentId: string) =>
      ["admin", "student", studentId] as const,
    sessionDetail: (sessionId: string) =>
      ["admin", "session", sessionId] as const,
    sessionOccurrences: (sessionId: string) =>
      ["admin", "session", sessionId, "occurrences"] as const,
    sessionWelcomePreview: (sessionId: string) =>
      ["admin", "session", sessionId, "welcome-email-preview"] as const,
    sessionAnnouncements: (sessionId: string) =>
      ["admin", "session", sessionId, "announcements"] as const,
    teachingPlan: (occurrenceId: string, programId?: string | null) =>
      ["admin", "teaching-plan", occurrenceId, programId ?? "default"] as const,
    coachEngagement: (startDate: string, endDate: string) =>
      ["admin", "coach-engagement", startDate, endDate] as const,
    enrollments: (sessionId: string) =>
      ["admin", "enrollments", sessionId] as const,
    waitlist: (sessionId: string) => ["admin", "waitlist", sessionId] as const,
    pendingSeats: (sessionId: string) => ["admin", "pending-seats", sessionId] as const,
    globalWaitlist: () => ["admin", "waitlist", "global"] as const,
    families: () => ["admin", "families"] as const,
    // People CRM family index (spec §3.2). Under `families()` so any
    // invalidation of the family pages also refreshes the list.
    familyIndex: (params: Record<string, unknown>) =>
      ["admin", "families", "index", params] as const,
    familyIndexSummary: () => ["admin", "families", "index-summary"] as const,
    // People CRM Pipeline board (L3b). Under `families()` so a families-wide
    // invalidation refreshes it too.
    pipelineBoard: () => ["admin", "families", "pipeline"] as const,
    // AI status (B1): hides the paid AI buttons while AI is off.
    familyBilling: (parentId: string) =>
      ["admin", "families", parentId, "billing"] as const,
    // Under familyBilling so the billing page's refresh after any write refetches it.
    familySiblingDiscount: (parentId: string) =>
      ["admin", "families", parentId, "billing", "sibling-discount"] as const,
    familyRecord: (familyId: string) =>
      ["admin", "families", familyId, "record"] as const,
    // People CRM Phase 5: the unified family timeline (paged).
    familyTimeline: (parentId: string) =>
      ["admin", "families", parentId, "timeline"] as const,
    // People CRM Phase 4a: team notes and follow-ups on a family.
    // People CRM Phase 6: the family Messages tab.
    familyMessages: (parentId: string) =>
      ["admin", "families", parentId, "messages"] as const,
    familyNotes: (parentId: string) =>
      ["admin", "families", parentId, "notes"] as const,
    familyFollowUps: (parentId: string) =>
      ["admin", "families", parentId, "follow-ups"] as const,
    // The signed-in staff member (`/me`), for "you" labels and defaults.
    currentUser: () => ["admin", "current-user"] as const,
    // Every cross-family follow-up queue (the dashboard's "My follow-ups").
    followUpQueueAll: () => ["admin", "families", "follow-up-queue"] as const,
    followUpQueue: (assignee: "me" | "all", bucket: string | null) =>
      ["admin", "families", "follow-up-queue", assignee, bucket ?? "open"] as const,
    studentCoachNotes: (studentId: string) =>
      ["admin", "student", studentId, "coach-notes"] as const,
    registrations: () => ["admin", "registrations"] as const,
    registrationDetail: (applicationId: string) =>
      ["admin", "registrations", applicationId] as const,
    payments: () => ["admin", "payments"] as const,
    paymentFeed: (limit: number) => ["admin", "payments", "feed", limit] as const,
    // Prefix for every collections view (any period, dashboard "current").
    collectionsAll: () => ["admin", "payments", "collections"] as const,
    collections: (period: string) =>
      ["admin", "payments", "collections", period] as const,
    // Under collectionsAll so recording a payment refreshes it too.
    overdueFamilies: () => ["admin", "payments", "collections", "overdue-families"] as const,
    invoiceDetail: (invoiceId: string) =>
      ["admin", "billing", "invoice", invoiceId] as const,
    expenses: () => ["admin", "finance", "expenses"] as const,
    revenue: () => ["admin", "finance", "revenue"] as const,
    enrollmentFunnel: (period?: string) =>
      ["admin", "reports", "funnel", period ?? "all"] as const,
    moneyOwedByAge: () => ["admin", "reports", "people", "money-owed-by-age"] as const,
    inquiryConversion: (from: string, to: string) =>
      ["admin", "reports", "people", "inquiry-conversion", from || "default", to || "default"] as const,
    attendanceRisk: () => ["admin", "reports", "people", "attendance-risk"] as const,
    familiesLost: (from: string, to: string) =>
      ["admin", "reports", "people", "families-lost", from || "default", to || "default"] as const,
    attendanceTrends: (periods: string[]) =>
      ["admin", "reports", "attendance-trends", ...periods] as const,
    coachUtilization: (periods: string[]) =>
      ["admin", "reports", "coach-utilization", ...periods] as const,
    messages: () => ["admin", "messages"] as const,
    waivers: () => ["admin", "waivers"] as const,
    waiverTemplates: () => ["admin", "waivers", "templates"] as const,
    studentWaivers: (studentId: string) => ["admin", "waivers", "student", studentId] as const,
    aiVideoConsents: () => ["admin", "waivers", "ai-video-consents"] as const,
    attention: () => ["admin", "dashboard", "attention"] as const,
    setupChecklist: () => ["admin", "dashboard", "setup-checklist"] as const,
    inboxCounts: () => ["admin", "inbox", "counts"] as const,
    inboxAttendance: () => ["admin", "inbox", "attendance"] as const,
    campaignPreview: (audience: unknown) => ["admin", "campaigns", "preview", audience] as const,
    academy: () => ["admin", "academy"] as const,
    fees: () => ["admin", "academy", "fees"] as const,
    invoiceSchedule: () => ["admin", "billing", "invoice-schedule"] as const,
    billingRules: () => ["admin", "billing", "rules"] as const,
    familyOffers: () => ["admin", "billing", "family-offers"] as const,
    referrals: () => ["admin", "billing", "referrals"] as const,
    referralEmailPreview: () => ["admin", "billing", "referrals", "email-preview"] as const,
    payrollSettings: () => ["admin", "payroll-settings"] as const,
    progressSettings: () => ["admin", "progress-settings"] as const,
    notifications: () => ["admin", "academy", "notifications"] as const,
    // Shared with slice B1's AI status card: both read the same key.
    aiImportSharing: () => ["admin", "ai", "import-sharing"] as const,
    aiControls: () => ["admin", "ai", "controls"] as const,
    aiStatus: () => ["admin", "ai", "status"] as const,
    publicPage: () => ["admin", "academy", "public-page"] as const,
    programs: () => ["admin", "programs"] as const,
    // Under the programs() prefix so a program change refetches it too.
    programsWithArchived: () => ["admin", "programs", "with-archived"] as const,
    classPublicProfiles: () => ["admin", "class-public-profiles"] as const,
    gateway: () => ["admin", "academy", "gateway"] as const,
    aiUsage: () => ["admin", "ai", "usage"] as const,
    // AI strategy Phase 3 C1: the lead nurture sequence editor.
    nurtureSequence: () => ["admin", "crm", "nurture-sequence"] as const,
    plan: () => ["admin", "billing", "plan"] as const,
    paymentMethods: () => ["admin", "academy", "payment-methods"] as const,
    platformFallback: () => ["admin", "billing", "platform-fallback"] as const,
    platformFee: () => ["admin", "billing", "platform-fee"] as const,
    // sessionTypes() is the invalidation prefix; sessionTypesList() is the
    // per-view cache key, since the archived and active lists differ.
    sessionTypes: () => ["admin", "session-types"] as const,
    // Pricing page (Settings overhaul PR 11b): plans + class links + overrides.
    pricing: () => ["admin", "pricing"] as const,
    pricingPriceChangePreview: (planId: string, newPriceCents: number, month: string | null) =>
      ["admin", "pricing", "price-change-preview", planId, newPriceCents, month] as const,
    scheduledClassFees: () => ["admin", "pricing-scheduled-class-fees"] as const,
    sessionTypesList: (includeArchived: boolean) =>
      ["admin", "session-types", { includeArchived }] as const,
    pathwayDashboard: () => ["admin", "pathway", "dashboard"] as const,
    pathwayUnplaced: () => ["admin", "pathway", "unplaced"] as const,
    lessonCards: (programId: string) =>
      ["admin", "pathway", programId, "lesson-cards"] as const,
    coachDigestLog: () => ["admin", "comms", "digests", "log"] as const,
    deliveryProblems: () => ["admin", "comms", "delivery-problems"] as const,
    reconciliationRuns: () =>
      ["admin", "billing", "reconciliation-runs"] as const,
    failedAttempts: () => ["admin", "billing", "failed-attempts"] as const,
    dunningFailures: () => ["admin", "billing", "dunning-failures"] as const,
    quarantinedEvents: () =>
      ["admin", "billing", "quarantined-events"] as const,
    connectReadiness: () =>
      ["admin", "billing", "connect-readiness"] as const,
    ledgerIntegrity: () => ["admin", "billing", "ledger-integrity"] as const,
    invoiceAttempts: (invoiceId: string) =>
      ["admin", "billing", "invoice-attempts", invoiceId] as const,
    billingSetupAll: () => ["admin", "billing", "setup"] as const,
    billingSetup: (params?: { status?: string; q?: string }) =>
      [...queryKeys.admin.billingSetupAll(), params?.status ?? "all", params?.q ?? ""] as const,
    // #865: the shell's people search reads the same families endpoint with a
    // much smaller `limit`, so it must NOT share `billingSetup`'s key — the
    // Families page would otherwise render whichever of the two answered last.
    // The Families page's bulk invite walks every not-invited Billing Setup
    // row; its own key so the list's paging never shares a cache entry.
    familiesNotInvited: () => [...queryKeys.admin.billingSetupAll(), "not-invited-all"] as const,
    peopleSearchFamilies: (q: string) => ["admin", "people-search", "families", q] as const,
    selfServicePolicy: () => ["admin", "self-service", "policy"] as const,
    departurePolicy: () => ["admin", "enrollment", "departure-policy"] as const,
    selfServiceAbsences: () => ["admin", "self-service", "absences"] as const,
    selfServiceMakeupsAll: () => ["admin", "self-service", "makeups"] as const,
    selfServiceMakeups: (status?: string) =>
      [...queryKeys.admin.selfServiceMakeupsAll(), status ?? "all"] as const,
    selfServiceTrialsAll: () => ["admin", "self-service", "trials"] as const,
    selfServiceTrials: (status?: string) =>
      [...queryKeys.admin.selfServiceTrialsAll(), status ?? "all"] as const,
    selfServiceCancellations: () =>
      ["admin", "self-service", "cancellations"] as const,
    tuitionDiscounts: (period: string) =>
      ["admin", "tuition-discounts", period] as const,
    billingEnrollments: (studentId: string) =>
      ["admin", "billing-enrollments", studentId] as const,
  },
  owner: {
    all: ["owner"] as const,
    rollup: (months?: string[]) =>
      ["owner", "rollup", months?.join(",") ?? "all"] as const,
  },
  parent: {
    all: ["parent"] as const,
    absences: () => ["parent", "absences"] as const,
    makeups: () => ["parent", "makeups"] as const,
    makeupCandidates: () => ["parent", "makeups", "candidates"] as const,
    makeupTargets: (studentId: string, missedOccurrenceId: string) =>
      ["parent", "makeups", "targets", studentId, missedOccurrenceId] as const,
    trials: () => ["parent", "trials"] as const,
    waitlist: () => ["parent", "waitlist"] as const,
    registrations: () => ["parent", "registrations"] as const,
    // Same arrays the Requests page and shell already use inline.
    academy: () => ["parent", "academy"] as const,
    children: () => ["parent", "children"] as const,
    childProgressNotes: (studentId: string) => ["parent", "progress", studentId] as const,
    progressJourney: (studentId: string) =>
      ["parent", "progress-journey", studentId] as const,
    childSkillNotes: (studentId: string) => ["parent", "skill-notes", studentId] as const,
    classRecaps: (studentId: string) => ["parent", "class-recaps", studentId] as const,
    cancellationPreview: (enrollmentId: string) =>
      ["parent", "enrollments", enrollmentId, "cancellation-preview"] as const,
    messages: () => ["parent", "messages"] as const,
    calendar: () => ["parent", "calendar"] as const,
    profile: () => ["parent", "profile"] as const,
    referral: () => ["parent", "referral"] as const,
    emailPreferences: () => ["parent", "email-preferences"] as const,
    aiVideoConsent: () => ["parent", "waivers", "ai-video-consent"] as const,
  },
  platform: {
    all: ["platform"] as const,
    tenants: () => ["platform", "tenants"] as const,
    tenantStatus: (academyId: string) =>
      ["platform", "tenant", academyId, "status"] as const,
    tenantHealth: (academyId: string) =>
      ["platform", "tenant", academyId, "health"] as const,
    tenantApplicationFee: (academyId: string) =>
      ["platform", "tenant", academyId, "application-fee"] as const,
    tenantBillingIdentity: (academyId: string) =>
      ["platform", "tenant", academyId, "billing-identity"] as const,
    tenantAiUsage: (academyId: string) =>
      ["platform", "tenant", academyId, "ai-usage"] as const,
  },
  student: {
    all: ["student"] as const,
    me: () => ["student", "me"] as const,
    schedule: () => ["student", "schedule"] as const,
    progress: () => ["student", "progress"] as const,
  },
  hub: {
    directory: (q: string) => ["hub", "directory", q] as const,
  },
} as const;

type QueryKeyFactory = (...args: never[]) => readonly unknown[];
type QueryKeyFrom<T> = T extends QueryKeyFactory ? ReturnType<T> : never;

export type QueryKey =
  | QueryKeyFrom<(typeof queryKeys.coach)[keyof typeof queryKeys.coach]>
  | QueryKeyFrom<(typeof queryKeys.admin)[keyof typeof queryKeys.admin]>
  | QueryKeyFrom<(typeof queryKeys.owner)[keyof typeof queryKeys.owner]>
  | QueryKeyFrom<(typeof queryKeys.parent)[keyof typeof queryKeys.parent]>
  | QueryKeyFrom<(typeof queryKeys.platform)[keyof typeof queryKeys.platform]>
  | QueryKeyFrom<(typeof queryKeys.student)[keyof typeof queryKeys.student]>
  | QueryKeyFrom<(typeof queryKeys.hub)[keyof typeof queryKeys.hub]>;
