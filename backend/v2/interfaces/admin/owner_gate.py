"""Owner-only policy for the admin BFF.

Two things live here so there is exactly one place to read the owner/admin
split from:

* :data:`OWNER_ONLY_ROUTE_PATHS` — every ``(METHOD, full_path)`` under
  ``/api/v2/admin`` that is guarded by :func:`require_owner` instead of
  ``require_persona("admin")``. The structural test
  ``tests/structural/test_owner_gate_policy.py`` enumerates the real router
  and asserts that this set and the dependency chain agree in both
  directions, so a route cannot drift onto the wrong side unnoticed.
* :func:`ensure_can_assign_role` — the action-level rule inside the (still
  admin-reachable) role-management routes: granting or revoking ``admin`` or
  ``owner`` needs the caller to hold ``owner``.
* :func:`ensure_can_manage_user` — the rank rule inside every route that
  changes an existing user (X3, 2026-09-25 audit): profile, email, status,
  roles and set-password invites. A caller may only change a user they
  outrank; an owner may change anyone else, including another owner.
* :func:`ensure_owner_for_withdrawal_credit` — the action-level rule inside
  ``POST /enrollments/{id}/withdraw`` (issue #670): the ``credit`` outcome
  issues an account credit, which was owner-only when it had its own route
  (``.../withdrawal-credit/approve``, removed). Same 404 as ``require_owner``
  so the contract a plain admin sees is unchanged.
* :func:`ensure_owner_for_enrollment_delete` — the action-level rule inside
  ``DELETE /enrollments/{id}`` (issue #741): owner-only exactly when the
  academy's ``EnrollmentDeparturePolicy.delete_enrollment_requires_owner``
  says so, which is why the route is not in ``OWNER_ONLY_ROUTE_PATHS``.
* :func:`ensure_owner_for_invoice_void` — the action-level rule inside
  ``POST /billing/invoices/{id}/void`` (issue #726): drafting an invoice is
  admin-reachable (``POST /students/{id}/invoices`` and
  ``.../invoices/bill-period``), so discarding a never-sent draft must be
  too — otherwise a plain admin creates a draft only the owner can clean up.
  Every other void stays owner-only, which is why this route is conditional
  and therefore not in ``OWNER_ONLY_ROUTE_PATHS``.

* :func:`ensure_owner_for_price_change` and
  :func:`ensure_owner_for_timezone_change` — the field-level rules inside the
  mixed forms (Settings overhaul Phase 1 PR 5, "money is owner-only"):
  ``POST /sessions`` and ``PATCH /sessions/{id}`` (the class monthly fee) and
  ``PATCH /academy`` (timezone and currency). Called only when the request
  actually changes one of those values, so an admin resubmitting the whole
  form with them untouched still saves. The routes' other fields stay admin
  work, which is why they are not in ``OWNER_ONLY_ROUTE_PATHS``. The late
  cancellation fee and notice are no longer writable from
  ``PUT /self-service/policy`` at all; ``PUT /billing/rules`` is their only
  write path.

* :func:`ensure_owner_for_payment_instructions` — the action-level rule
  inside ``PUT /self-service/policy`` (Lane C parent self-service switches,
  2026-09-29 owner decision): the offline-payment instructions shown to
  parents are owner-only content, same tier as prices and fees.
  Only refused when the request would actually change the stored text, so a
  plain admin saving the other self-service switches with the instructions
  untouched is not blocked. Not in ``OWNER_ONLY_ROUTE_PATHS`` for the same
  reason as the mixed-form rules above.

Decisions (spec ``2026-09-04-role-model-and-screens-design.md``): admins keep
recording manual payments and seeing balances, expenses, the payments list
and dues; refunds, credits, pricing, payouts/payroll, financial reports,
audit and the Stripe gateway are owner-only. Guards 404 on a missing role,
like every persona guard; the role-grant rule 403s because the caller is
already inside an authorized admin route and the message is the point.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from typing import TYPE_CHECKING, Final

from fastapi import Depends, HTTPException

if TYPE_CHECKING:
    from backend.v2.shared.auth.claims import AuthClaims

_ADMIN = "/api/v2/admin"

#: Roles only an owner may grant or revoke. The staff tiers of #553
#: (``billing``, ``front_desk``) are role management too: granting ``billing``
#: hands out money visibility and payment recording, so only the owner may.
GOVERNANCE_ROLES: Final[frozenset[str]] = frozenset({"admin", "owner", "billing", "front_desk"})

OWNER_ONLY_ROUTE_PATHS: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        # billing_rules_routes.py — the merged Settings panel write
        # (GET /billing/rules stays admin).
        ("PUT", f"{_ADMIN}/billing/rules"),
        # family_offers_routes.py — sibling discount + referral programme
        # (GET /billing/family-offers stays admin).
        ("PUT", f"{_ADMIN}/billing/family-offers"),
        # progress_routes.py — D-10 backlog placement (GET /pathway/unplaced stays admin).
        ("POST", f"{_ADMIN}/pathway/unplaced/place"),
        # referral_routes.py: approving an inquiry-only referral leads to a credit.
        ("POST", f"{_ADMIN}/billing/referrals/{{referral_id}}/approve"),
        # (POST /enrollments/{id}/withdraw stays admin; its `credit` outcome is
        # owner-gated per action by `ensure_owner_for_withdrawal_credit`.
        # The old owner-only .../withdrawal-credit/approve route was removed.)
        ("POST", f"{_ADMIN}/payments/refund"),
        ("POST", f"{_ADMIN}/payments/{{payment_id}}/discount"),
        ("PUT", f"{_ADMIN}/enrollments/{{enrollment_id}}/tuition-discount"),
        ("DELETE", f"{_ADMIN}/enrollments/{{enrollment_id}}/tuition-discount"),
        # enrollment_billing_routes.py — "Not billed" / "Start billing".
        ("PUT", f"{_ADMIN}/enrollments/{{enrollment_id}}/billing"),
        ("POST", f"{_ADMIN}/payments/{{payment_id}}/undo-paid"),
        # Voiding a payment changes every money report it was counted in
        # (issue #619), so it sits at the same tier as refund/discount/undo.
        ("POST", f"{_ADMIN}/payments/{{payment_id}}/void"),
        ("GET", f"{_ADMIN}/finance/revenue"),
        ("GET", f"{_ADMIN}/finance/tuition-discounts"),
        ("POST", f"{_ADMIN}/billing/invoices/{{invoice_id}}/adjustments"),
        # (POST /billing/invoices/{id}/void stays admin; anything past an
        # unsent draft is owner-gated per action by
        # `ensure_owner_for_invoice_void` — issue #726.)
        ("POST", f"{_ADMIN}/billing/invoices/{{invoice_id}}/refund"),
        # Card charges (#928): an off-session charge on the family's saved card
        # moves money, owner-only per the 2026-09-22 staff tiers (roadmap
        # section 6 item 2). The use case refuses a non-owner as well.
        ("POST", f"{_ADMIN}/billing/invoices/{{invoice_id}}/charge-autopay"),
        # billing_setup_routes.py — the Family "Fix something" charge confirm
        ("POST", f"{_ADMIN}/billing/setup/{{parent_id}}/charge"),
        # billing_health_routes.py — Stripe plumbing is governance, the same
        # tier as Reports and Payouts (spec 2026-09-07 §2). Admins who could
        # open Billing Health before this change now get a 404.
        ("GET", f"{_ADMIN}/billing/connect-readiness"),
        ("GET", f"{_ADMIN}/billing/ledger-integrity"),
        # plan_routes.py — what the academy pays CourtMastr (Phase 2 A2).
        ("GET", f"{_ADMIN}/billing/plan"),
        ("POST", f"{_ADMIN}/billing/plan/checkout"),
        ("GET", f"{_ADMIN}/billing/webhooks"),
        ("POST", f"{_ADMIN}/billing/webhook-events/{{event_id}}/replay"),
        ("GET", f"{_ADMIN}/billing/reconciliation-runs"),
        ("POST", f"{_ADMIN}/billing/reconcile-now"),
        ("GET", f"{_ADMIN}/billing/reconciliation"),
        ("POST", f"{_ADMIN}/billing/legacy-match/confirm"),
        # billing_products_routes.py — pricing (GET stays admin)
        ("POST", f"{_ADMIN}/billing/products"),
        ("PATCH", f"{_ADMIN}/billing/products/{{product_id}}"),
        ("DELETE", f"{_ADMIN}/billing/products/{{product_id}}"),
        # payout_period_routes.py — every route
        ("POST", f"{_ADMIN}/payout-periods/generate"),
        ("GET", f"{_ADMIN}/payout-periods/{{period_id}}"),
        ("POST", f"{_ADMIN}/payout-periods/{{period_id}}/approve"),
        ("POST", f"{_ADMIN}/payout-periods/{{period_id}}/mark-paid"),
        ("POST", f"{_ADMIN}/payout-periods/{{period_id}}/recompute"),
        ("POST", f"{_ADMIN}/payout-periods/{{period_id}}/reopen"),
        ("PATCH", f"{_ADMIN}/payout-periods/{{period_id}}/lines/{{occurrence_id}}"),
        ("GET", f"{_ADMIN}/payout-periods/{{period_id}}/audit"),
        ("GET", f"{_ADMIN}/payout-periods/{{period_id}}/export"),
        ("GET", f"{_ADMIN}/payout-periods/{{period_id}}/payslip"),
        # payroll_routes.py — every route
        ("GET", f"{_ADMIN}/payroll/{{month}}"),
        ("POST", f"{_ADMIN}/payroll/{{month}}/generate"),
        ("POST", f"{_ADMIN}/payroll/{{month}}/recompute"),
        ("GET", f"{_ADMIN}/payroll/{{month}}/export"),
        ("GET", f"{_ADMIN}/payroll-settings"),
        ("PUT", f"{_ADMIN}/payroll-settings"),
        # coach_pay_rate_routes.py — every route
        ("GET", f"{_ADMIN}/coaches/{{coach_id}}/pay-rates"),
        ("POST", f"{_ADMIN}/coaches/{{coach_id}}/pay-rates"),
        ("POST", f"{_ADMIN}/coaches/{{coach_id}}/pay-rates/repair"),
        # reports_routes.py — financial reports (dashboard, enrollment-funnel,
        # attendance-trends, coach-utilization stay admin)
        ("GET", f"{_ADMIN}/reports/month-close"),
        ("GET", f"{_ADMIN}/reports/session-economics"),
        ("GET", f"{_ADMIN}/reports/projected-income"),
        ("GET", f"{_ADMIN}/reports/refunds"),
        ("GET", f"{_ADMIN}/reports/revenue-by-category"),
        ("GET", f"{_ADMIN}/reports/deposit-slip"),
        ("GET", f"{_ADMIN}/reports/{{report_name}}.csv"),
        # audit_routes.py
        ("GET", f"{_ADMIN}/audit-logs"),
        # academy_routes.py — the Stripe gateway (reads stay admin; the
        # Stripe callback carries no auth dependency at all)
        # payment_methods_routes.py — which offline methods the payment
        # dialogs offer (Settings -> Billing rules -> Offline payments)
        ("PUT", f"{_ADMIN}/academy/payment-methods"),
        ("POST", f"{_ADMIN}/academy/gateway/stripe/connect-link"),
        ("DELETE", f"{_ADMIN}/academy/gateway/stripe/connect"),
        # session_type_routes.py — per-enrollment price override
        ("POST", f"{_ADMIN}/billing-enrollments/{{enrollment_id}}/override"),
        # session_type_routes.py — the price list (Settings -> Session types).
        # GET stays admin; every write sets what families are charged
        # (Settings overhaul Phase 1 PR 5).
        ("POST", f"{_ADMIN}/session-types"),
        ("PATCH", f"{_ADMIN}/session-types/{{session_type_id}}"),
        ("DELETE", f"{_ADMIN}/session-types/{{session_type_id}}"),
        # sessions_routes.py — ad-hoc enrollment fee
        ("POST", f"{_ADMIN}/enrollments/{{enrollment_id}}/fee"),
        # departure_policy_routes.py — governs delete_enrollment_requires_owner
        # and the drop/reclaim defaults (issue #697 design contract §1.1(2)).
        ("PUT", f"{_ADMIN}/enrollment/departure-policy"),
        # pricing_routes.py — the Pricing page (Settings overhaul PR 11b).
        # Every route, reads included; guarded by require_owner_or_403 so a
        # plain admin gets a plain 403 the page can explain.
        ("GET", f"{_ADMIN}/pricing"),
        ("PUT", f"{_ADMIN}/pricing/classes/{{session_id}}/plan"),
        ("POST", f"{_ADMIN}/pricing/link-matching-classes"),
        # Change a plan price (Settings overhaul PR 26). The admin-readable
        # GET /pricing/scheduled-class-fees is deliberately NOT here.
        ("GET", f"{_ADMIN}/pricing/price-changes/preview"),
        ("POST", f"{_ADMIN}/pricing/price-changes"),
        ("DELETE", f"{_ADMIN}/pricing/price-changes/{{change_id}}"),
        # departures_routes.py — the leaving report is a financial report,
        # same tier as every other route under /reports/* (issue #698).
        ("GET", f"{_ADMIN}/reports/leaving"),
        # ai_win_back_routes.py — the owner's standing approval of AI win-back
        # wording (B6). Read and write both owner-only.
        ("GET", f"{_ADMIN}/ai/win-back-personalised"),
        ("PUT", f"{_ADMIN}/ai/win-back-personalised"),
        # ai_reports_routes.py — B5 month-close narrator (paid AI, owner-only
        # like the month-close view it summarises).
        ("POST", f"{_ADMIN}/reports/month-close/narrative"),
        # ai_import_routes.py (Phase 2 slice B2): whether the roster-import
        # copilot may see real spreadsheet values is the owner's call.
        ("GET", f"{_ADMIN}/ai/import-sharing"),
        ("PUT", f"{_ADMIN}/ai/import-sharing"),
        # ai_controls_routes.py (L13): the AI caps and the coach-review switch.
        ("GET", f"{_ADMIN}/ai/controls"),
        ("PUT", f"{_ADMIN}/ai/controls"),
        # class_report_routes.py: coach reports handed to the owner carry raw
        # private report text, which only the owner may read.
        ("GET", f"{_ADMIN}/class-reports/handoffs"),
    }
)


def ensure_can_assign_role(claims: AuthClaims, role: str) -> None:
    """Refuse to grant or revoke a governance role unless the caller is an owner.

    Governance roles are ``admin``, ``owner`` and the staff tiers ``billing``
    and ``front_desk`` (#553). Called from every role-changing admin route
    (`create_user`, `add_user_role`, `remove_user_role`, `update_user_role`).
    Any other role (coach, parent) is
    ordinary operations work and stays open to admins. 403, not 404: the caller
    already passed the admin guard, so nothing is leaked and the message is
    what the UI needs to show.
    """

    if role in GOVERNANCE_ROLES and "owner" not in claims.roles:
        raise HTTPException(
            status_code=403,
            detail="Only the academy owner can grant or revoke admin, owner and staff roles",
        )


def staff_rank(roles: Iterable[str]) -> int:
    """Rank for user management: owner 2, admin 1, everyone else 0.

    Roles are additive and the highest one wins, so an admin who is also a
    parent ranks as an admin. ``billing`` and ``front_desk`` rank with
    coaches and parents: they are granted by the owner (``GOVERNANCE_ROLES``)
    but hold no user-management power of their own.
    """

    held = set(roles)
    if "owner" in held:
        return 2
    if "admin" in held:
        return 1
    return 0


def ensure_can_manage_user(
    claims: AuthClaims, target_user_id: str, target_roles: Iterable[str]
) -> None:
    """Refuse to change a user the caller does not outrank (X3).

    Before this, a plain admin could ``PATCH /users/{id}`` an owner's email,
    which moved the owner's Firebase login and mailed a set-password link to
    the new address: an account takeover. The rule, applied to every route
    that changes an existing user's profile, email, status, roles or sends
    them a set-password link:

    * an owner may change anyone, including another owner;
    * anyone else may only change a user of strictly lower rank, so a plain
      admin cannot touch an owner **or a peer admin** (owner policy: admins
      do not disable or re-home each other; the owner does);
    * a caller acting on their own account is not ranked here: the self
      rules (no self-disable, no self role change) live in the routes.

    403, like :func:`ensure_can_assign_role`: the caller already passed the
    admin guard and can see the user in the directory, so nothing leaks.
    """

    if target_user_id == claims.user_id or "owner" in claims.roles:
        return
    if staff_rank(target_roles) >= staff_rank(claims.roles):
        raise HTTPException(
            status_code=403,
            detail="Only the academy owner can change an owner's or admin's account",
        )


def ensure_owner_for_withdrawal_credit(claims: AuthClaims, outcome: str) -> None:
    """Only an owner may withdraw with ``outcome="credit"`` (issue #670).

    Refund and adjustment outcomes record nothing automated and stay open to
    admins; the credit outcome writes an account credit, which is money
    governance. Mirrors ``require_owner``: 404, so a plain admin gets exactly
    the answer the old owner-only approve route gave.
    """

    if outcome == "credit" and "owner" not in claims.roles:
        raise HTTPException(status_code=404, detail="Not found")


def ensure_owner_for_enrollment_delete(claims: AuthClaims, requires_owner: bool) -> None:
    """Only an owner may hard-delete an enrollment, when the academy says so (issue #741).

    ``requires_owner`` is the academy's
    ``EnrollmentDeparturePolicy.delete_enrollment_requires_owner`` — the
    toggle the owner sets in Settings (#701). Conditional, so
    ``DELETE /enrollments/{id}`` is deliberately NOT in
    ``OWNER_ONLY_ROUTE_PATHS``: it stays ``require_persona("admin")`` and
    this runs inside the handler, exactly like
    ``ensure_owner_for_withdrawal_credit``. Same 404 as ``require_owner``, so
    a plain admin sees the capability simply not exist.
    """

    if requires_owner and "owner" not in claims.roles:
        raise HTTPException(status_code=404, detail="Not found")


def ensure_owner_for_invoice_void(claims: AuthClaims, *, is_unsent_draft: bool) -> None:
    """Only an owner may void an invoice that is past the draft stage (issue #726).

    A never-sent draft is the manual-invoicing working state: no money has
    moved and no parent has been told about it, and any admin can create one,
    so any admin may discard one. Once a draft is finalized (``send`` turns it
    into ``open``) the void is a money-governance act and stays owner-only.

    Conditional, so ``POST /billing/invoices/{id}/void`` is deliberately NOT in
    ``OWNER_ONLY_ROUTE_PATHS``: it stays ``require_persona("admin")`` and this
    runs inside the handler, exactly like ``ensure_owner_for_enrollment_delete``.
    Same 404 as ``require_owner``, so a plain admin sees no change in the
    contract for the invoices they never could void.
    """

    if not is_unsent_draft and "owner" not in claims.roles:
        raise HTTPException(status_code=404, detail="Not found")


PRICING_FORBIDDEN: Final[str] = "Only the academy owner can see and change pricing."


def require_owner_or_403() -> Callable[..., Awaitable[AuthClaims]]:
    """Owner gate for the Pricing page routes (Settings overhaul PR 11b).

    Like :func:`backend.v2.shared.http.require_owner` (the name keeps it in
    the ``OWNER_ONLY_ROUTE_PATHS`` walk), except that an academy admin
    without ``owner`` gets a **403** with a plain sentence rather than a 404:
    the Pricing page is advertised in the owner's sidebar, the admin already
    knows it exists, and the message is what the page shows. Anyone who is
    not an admin still gets the persona guard's 404.
    """

    from backend.v2.shared.auth.claims import get_auth_claims

    async def _dep(claims: AuthClaims = Depends(get_auth_claims)) -> AuthClaims:
        if "owner" in claims.roles:
            return claims
        if "admin" in claims.roles:
            raise HTTPException(status_code=403, detail=PRICING_FORBIDDEN)
        raise HTTPException(status_code=404, detail="Not found")

    return _dep


#: 403 messages for the field-level money rules. The Settings and class forms
#: show them verbatim, so they are plain sentences.
PRICE_CHANGE_FORBIDDEN: Final[str] = "Only the academy owner can change prices and fees."
TIMEZONE_CHANGE_FORBIDDEN: Final[str] = "Only the academy owner can change the timezone."
CURRENCY_CHANGE_FORBIDDEN: Final[str] = "Only the academy owner can change the currency."


def ensure_owner_for_price_change(claims: AuthClaims) -> None:
    """Only an owner may change what families are charged (Phase 1 PR 5).

    Called only when a request actually changes a price field from its
    stored value (or, on create, sets one), so a full-form resubmit with the
    fee untouched is not refused. 403, not 404, like
    :func:`ensure_can_assign_role`: the caller is inside an admin route whose
    form shows the field, and the message is what the form needs to show.
    """

    if "owner" not in claims.roles:
        raise HTTPException(status_code=403, detail=PRICE_CHANGE_FORBIDDEN)


def ensure_owner_for_timezone_change(claims: AuthClaims) -> None:
    """Only an owner may change the academy timezone (Phase 1 PR 5).

    The timezone decides the local midnight each billing month, due date and
    late fee is counted from, so it is a money setting. Same 403 contract as
    :func:`ensure_owner_for_price_change`.
    """

    if "owner" not in claims.roles:
        raise HTTPException(status_code=403, detail=TIMEZONE_CHANGE_FORBIDDEN)


def ensure_owner_for_currency_change(claims: AuthClaims) -> None:
    """Only an owner may change the academy currency (Phase 1 PR 5).

    Every price is stored in minor units of this currency, so changing it
    changes what every family is charged. Same 403 contract as
    :func:`ensure_owner_for_price_change`.
    """

    if "owner" not in claims.roles:
        raise HTTPException(status_code=403, detail=CURRENCY_CHANGE_FORBIDDEN)


DIRECTORY_LISTING_FORBIDDEN: Final[str] = (
    "Only the academy owner can list the academy in the CourtMastr directory."
)


def ensure_owner_for_directory_listing(claims: AuthClaims) -> None:
    """Only an owner may list (or unlist) the academy in the cross-academy
    directory: it publishes the academy's name and logo to strangers outside
    its own host. Called whenever the request carries the key. Same 403 contract as :func:`ensure_owner_for_price_change`.
    """

    if "owner" not in claims.roles:
        raise HTTPException(status_code=403, detail=DIRECTORY_LISTING_FORBIDDEN)


def ensure_owner_for_payment_instructions(claims: AuthClaims) -> None:
    """Only an owner may change the offline-payment instructions shown to parents.

    Called only when the request actually changes the stored text, so an
    admin saving the other self-service switches with the instructions
    untouched is not refused. Same 403 contract as
    :func:`ensure_owner_for_price_change`.
    """

    if "owner" not in claims.roles:
        raise HTTPException(
            status_code=403,
            detail="Only the academy owner can change payment instructions.",
        )
