# backend/v2/tests/contract/test_family_billing_read_model.py
"""mongomock contract tests for ``MongoFamilyBillingReadModel`` (spec §3, §8)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from backend.v2.contexts.billing.infrastructure.family_billing_read_model import (
    MongoFamilyBillingReadModel,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_audit_log import (
    MongoBillingAuditLogRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_settings_repo import (
    MongoBillingSettingsRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_connected_account_repo import (
    MongoConnectedAccountRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_credit_ledger_repo import (
    MongoCreditLedgerRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_parent_billing_customer_repo import (
    MongoParentBillingCustomerRepository,
)
from backend.v2.contexts.identity.infrastructure.mongo_user_repo import MongoUserRepository
from backend.v2.interfaces.admin.families_views import AdminFamilyBillingView
from backend.v2.shared.time.academy_timezone import academy_timezone_lookup

NOW = datetime(2026, 9, 10, 15, 0, tzinfo=UTC)


def _dt(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time(), tzinfo=UTC)


def _read_model(db) -> MongoFamilyBillingReadModel:
    return MongoFamilyBillingReadModel(
        db,
        academy_timezone=academy_timezone_lookup(db),
        connected_accounts=MongoConnectedAccountRepository(db),
        billing_settings=MongoBillingSettingsRepository(db),
        customers=MongoParentBillingCustomerRepository(db),
        credits=MongoCreditLedgerRepository(db),
        users=MongoUserRepository(db),
        audit=MongoBillingAuditLogRepository(db),
        clock=lambda: NOW,
    )


async def _seed_family(db, acad: str, *, parent_id: str = "p-1") -> None:
    await db["academies"].insert_one({"academy_id": acad, "timezone": "America/Chicago"})
    await db["users"].insert_one(
        {
            "user_id": parent_id,
            "academy_id": acad,
            "display_name": "Sahaya Vinodh",
            "email": "s@example.com",
            "phone": "555-0100",
            "roles": ["parent"],
        }
    )
    await db["students"].insert_many(
        [
            {
                "academy_id": acad,
                "student_id": "s-arjun",
                "parent_id": parent_id,
                "full_name": "Arjun",
                "status": "active",
            },
            {
                "academy_id": acad,
                "student_id": "s-hannah",
                "parent_id": parent_id,
                "full_name": "Hannah",
                "status": "active",
            },
        ]
    )
    await db["sessions"].insert_many(
        [
            {
                "academy_id": acad,
                "session_id": "sess-sat",
                "title": "Sat 9:00 Beginners",
                "days_of_week": ["saturday"],
                "start_time": "09:00",
                "monthly_price_cents": 6000,
            },
            {
                "academy_id": acad,
                "session_id": "sess-wed",
                "title": "Wed 6:15 Intermediate",
                "days_of_week": ["wednesday"],
                "start_time": "18:15",
                "monthly_price_cents": 7000,
            },
        ]
    )
    await db["enrollments"].insert_many(
        [
            {
                "academy_id": acad,
                "enrollment_id": "e-arjun",
                "student_id": "s-arjun",
                "session_id": "sess-sat",
                "status": "active",
            },
            {
                "academy_id": acad,
                "enrollment_id": "e-hannah",
                "student_id": "s-hannah",
                "session_id": "sess-wed",
                "status": "paused",
            },
        ]
    )
    await db["student_billing_enrollments"].insert_many(
        [
            {
                "academy_id": acad,
                "enrollment_id": "e-arjun",
                "student_id": "s-arjun",
                "parent_id": parent_id,
                "status": "active",
                "autopay_enrollment_status": "active",
            },
            {
                "academy_id": acad,
                "enrollment_id": "e-hannah",
                "student_id": "s-hannah",
                "parent_id": parent_id,
                "status": "active",
                "autopay_enrollment_status": "paused",
                "override_price_cents": 6500,
            },
        ]
    )
    await db["enrollment_billing_deferrals"].insert_one(
        {
            "academy_id": acad,
            "enrollment_id": "e-hannah",
            "resume_on": _dt(date(2026, 10, 1)),
            "created_at": NOW,
        }
    )
    await db["parent_billing_customers"].insert_one(
        {
            "academy_id": acad,
            "parent_id": parent_id,
            "stripe_customer_id": "cus_1",
            "payment_method_label": "Visa",
            "payment_method_last4": "4242",
            "stripe_account_id": "acct_1",  # the academy's account, seeded below
        }
    )
    await db["academy_connected_accounts"].insert_one(
        {
            "academy_id": acad,
            "stripe_account_id": "acct_1",
            "status": "active",
            "charges_enabled": True,
            "fees_collector": "stripe",
            "losses_collector": "stripe",
            "payouts_enabled": True,
            "details_submitted": True,
            "capabilities": {},
            "created_at": NOW,
            "updated_at": NOW,
        }
    )


async def _seed_invoices(db, acad: str, parent_id: str = "p-1") -> None:
    await db["invoices"].insert_many(
        [
            {
                "academy_id": acad,
                "invoice_id": "inv-sep-arjun",
                "invoice_number": "INV-3",
                "parent_id": parent_id,
                "student_id": "s-arjun",
                "enrollment_id": "e-arjun",
                "period": "2026-09",
                "status": "open",
                "total_cents": 6000,
                "balance_due_cents": 6000,
                "due_date": _dt(date(2026, 9, 8)),
                "delivery_status": "sent",
                "last_sent_at": datetime(2026, 9, 1, 6, 5, tzinfo=UTC),
                "created_at": datetime(2026, 9, 1, 6, 0, tzinfo=UTC),
            },
            {
                "academy_id": acad,
                "invoice_id": "inv-sep-hannah",
                "invoice_number": "INV-4",
                "parent_id": parent_id,
                "student_id": "s-hannah",
                "enrollment_id": "e-hannah",
                "period": "2026-09",
                "status": "void",
                "total_cents": 7000,
                "balance_due_cents": 0,
                "due_date": _dt(date(2026, 9, 8)),
                "void_reason": "enrollment paused",
                "voided_at": datetime(2026, 9, 4, 20, 0, tzinfo=UTC),
                "created_at": datetime(2026, 9, 1, 6, 0, tzinfo=UTC),
            },
            {
                "academy_id": acad,
                "invoice_id": "inv-aug-arjun",
                "invoice_number": "INV-1",
                "parent_id": parent_id,
                "student_id": "s-arjun",
                "enrollment_id": "e-arjun",
                "period": "2026-08",
                "status": "paid",
                "total_cents": 6000,
                "balance_due_cents": 0,
                "due_date": _dt(date(2026, 8, 8)),
                "paid_at": datetime(2026, 8, 4, 14, 0, tzinfo=UTC),
                "delivery_status": "sent",
                "last_sent_at": datetime(2026, 8, 1, 6, 5, tzinfo=UTC),
                "created_at": datetime(2026, 8, 1, 6, 0, tzinfo=UTC),
            },
        ]
    )
    await db["ledger_payments"].insert_one(
        {
            "academy_id": acad,
            "payment_id": "pay-aug",
            "parent_id": parent_id,
            "amount_cents": 6000,
            "payment_method": "card",
            "stripe_payment_intent_id": "pi_aug",
            "paid_at": datetime(2026, 8, 4, 14, 0, tzinfo=UTC),
            "created_at": NOW,
        }
    )
    await db["payment_allocations"].insert_one(
        {
            "academy_id": acad,
            "payment_id": "pay-aug",
            "invoice_id": "inv-aug-arjun",
            "amount_cents": 6000,
        }
    )
    await db["payment_attempts"].insert_one(
        {
            "academy_id": acad,
            "attempt_id": "at-1",
            "invoice_id": "inv-sep-arjun",
            "parent_id": parent_id,
            "amount_cents": 6000,
            "status": "declined",
            "failure_message": "Your card was declined.",
            "created_at": datetime(2026, 9, 8, 14, 0, tzinfo=UTC),
        }
    )
    await db["dunning_states"].insert_one(
        {
            "academy_id": acad,
            "invoice_id": "inv-sep-arjun",
            "status": "active",
            "attempt_count": 1,
            "last_notification_at": datetime(2026, 9, 8, 14, 1, tzinfo=UTC),
            "next_attempt_at": datetime(2026, 9, 11, 14, 0, tzinfo=UTC),
        }
    )
    await db["billing_audit_log"].insert_one(
        {
            "academy_id": acad,
            "audit_id": "a-1",
            "action": "autopay_paused",
            "actor_id": "admin-1",
            "parent_id": parent_id,
            "at": datetime(2026, 9, 4, 20, 1, tzinfo=UTC),
            "reason": "parent asked",
        }
    )
    await db["enrollment_events"].insert_one(
        {
            "academy_id": acad,
            "event_id": "ev-1",
            "event_type": "paused",
            "enrollment_id": "e-hannah",
            "student_id": "s-hannah",
            "occurred_at": datetime(2026, 9, 4, 19, 59, tzinfo=UTC),
            "actor_id": "admin-1",
            "reason": "travel",
            "effective_at": datetime(2026, 10, 1, 5, 0, tzinfo=UTC),
        }
    )


@pytest.mark.asyncio
async def test_full_family_view(db, acad) -> None:
    await _seed_family(db, acad)
    await _seed_invoices(db, acad)

    view = await _read_model(db).build("p-1")

    assert view is not None
    AdminFamilyBillingView.model_validate(view)
    assert view["parent"] == {
        "parent_id": "p-1",
        "name": "Sahaya Vinodh",
        "email": "s@example.com",
        "phone": "555-0100",
    }
    header = view["header"]
    assert header["balance_cents"] == 6000
    assert header["open_invoice_count"] == 1
    assert header["autopay"]["state"] == "partial"
    assert header["autopay"]["card_last4"] == "4242"
    assert header["autopay"]["next_charge_on"] == "2026-09-08"
    assert header["autopay"]["next_charge_invoice_id"] == "inv-sep-arjun"
    assert header["last_payment"]["amount_cents"] == 6000
    assert header["last_payment"]["invoice_ids"] == ["inv-aug-arjun"]
    assert header["enrollment_counts"] == {
        "active": 1,
        "held": 0,
        "not_billed": 0,
        "paused": 1,
        "cancelled": 0,
    }

    students = {s["name"]: s for s in view["students"]}
    hannah = students["Hannah"]["enrollments"][0]
    assert hannah["session_title"] == "Wed 6:15 Intermediate"
    assert hannah["schedule"] == "Wed 18:15"
    assert hannah["monthly_price_cents"] == 7000
    assert hannah["override_price_cents"] == 6500
    # PR 11b: what the class is billed, not the saved (never charged) override.
    assert hannah["class_fee_cents"] == 7000
    assert hannah["resume_on"] == "2026-10-01"
    assert hannah["autopay_status"] == "paused"

    rows = {i["invoice_id"]: i for i in view["invoices"]}
    assert list(rows) == [
        "inv-sep-arjun",
        "inv-sep-hannah",
        "inv-aug-arjun",
    ]  # period desc, then created desc
    assert rows["inv-aug-arjun"]["paid_cents"] == 6000
    assert rows["inv-aug-arjun"]["allocations"][0]["stripe_payment_intent_id"] == "pi_aug"
    assert rows["inv-aug-arjun"]["actions"] == ["refund"]
    assert rows["inv-sep-hannah"]["actions"] == []
    assert rows["inv-sep-arjun"]["chargeable"] is True

    codes = [e["code"] for e in view["timeline"]]
    assert codes[:3] == ["failure_notice_emailed", "charge_failed", "audit:autopay_paused"]
    assert "enrollment:paused" in codes
    assert "payment_received" in codes
    assert view["actions"] == ["autopay_on", "autopay_off", "send_invoice", "record_payment"]
    assert view["warnings"] == []


@pytest.mark.asyncio
async def test_unknown_or_foreign_parent_is_none(db, acad) -> None:
    await _seed_family(db, "other-acad")
    assert await _read_model(db).build("p-1") is None
    assert await _read_model(db).build("nobody") is None


@pytest.mark.asyncio
async def test_parent_of_another_academy_who_only_coaches_here_is_none(db, acad) -> None:
    """A multi-academy user must not pass this tenant's gate on a role earned
    elsewhere: the global users.roles list carries "parent" from their home
    academy while they are only a coach here."""
    await db["academies"].insert_one({"academy_id": acad, "timezone": "America/Chicago"})
    await db["users"].insert_one(
        {
            "user_id": "u-multi",
            "academy_id": "acad_other",  # home academy, where they DO parent
            "display_name": "Multi Academy",
            "email": "multi@example.com",
            "roles": ["parent", "coach"],
        }
    )
    await db["academy_memberships"].insert_one(
        {"academy_id": acad, "user_id": "u-multi", "roles": ["coach"]}
    )

    assert await _read_model(db).build("u-multi") is None


@pytest.mark.asyncio
async def test_membership_parent_role_admits_even_without_students(db, acad) -> None:
    await db["academies"].insert_one({"academy_id": acad, "timezone": "America/Chicago"})
    await db["users"].insert_one(
        {"user_id": "p-mem", "academy_id": "acad_other", "display_name": "Member Parent"}
    )
    await db["academy_memberships"].insert_one(
        {"academy_id": acad, "user_id": "p-mem", "roles": ["parent"]}
    )

    view = await _read_model(db).build("p-mem")

    assert view is not None
    assert view["parent"]["name"] == "Member Parent"


@pytest.mark.asyncio
async def test_tenant_member_who_is_not_a_parent_is_none(db, acad) -> None:
    """Spec §3: "a user who is not a parent" is a 404, not a page showing their PII.

    Membership alone must not admit a coach/admin/owner — they have an
    ``academy_memberships`` row in this tenant but no student and no parent role.
    """
    await db["academies"].insert_one({"academy_id": acad, "timezone": "America/Chicago"})
    await db["users"].insert_one(
        {
            "user_id": "coach-1",
            "academy_id": acad,
            "display_name": "Coach Ravi",
            "email": "ravi@example.com",
            "roles": ["coach"],
        }
    )
    await db["academy_memberships"].insert_one({"academy_id": acad, "user_id": "coach-1"})

    assert await _read_model(db).build("coach-1") is None


@pytest.mark.asyncio
async def test_parent_without_the_role_but_with_a_student_is_admitted(db, acad) -> None:
    """Legacy parent rows carry no ``roles``; a student in this tenant is proof enough."""
    await db["academies"].insert_one({"academy_id": acad, "timezone": "America/Chicago"})
    await db["users"].insert_one(
        {"user_id": "p-legacy", "academy_id": acad, "display_name": "Legacy Parent"}
    )
    await db["students"].insert_one(
        {"academy_id": acad, "student_id": "s-1", "parent_id": "p-legacy", "full_name": "Kid"}
    )

    view = await _read_model(db).build("p-legacy")

    assert view is not None
    assert view["parent"]["name"] == "Legacy Parent"


@pytest.mark.asyncio
async def test_parent_with_no_students_or_invoices(db, acad) -> None:
    await db["academies"].insert_one({"academy_id": acad, "timezone": "America/Chicago"})
    await db["users"].insert_one(
        {
            "user_id": "p-empty",
            "academy_id": acad,
            "display_name": "New Parent",
            "roles": ["parent"],
        }
    )

    view = await _read_model(db).build("p-empty")

    assert view is not None
    assert view["students"] == []
    assert view["invoices"] == []
    assert view["timeline"] == []
    assert view["header"]["autopay"]["state"] == "needs_consent"
    assert view["header"]["registration"]["state"] == "not_invited"
    assert view["actions"] == ["send_invite"]


@pytest.mark.asyncio
async def test_foreign_tenant_invoices_for_same_parent_id_are_invisible(db, acad) -> None:
    await _seed_family(db, acad)
    await db["invoices"].insert_one(
        {
            "academy_id": "other-acad",
            "invoice_id": "inv-foreign",
            "parent_id": "p-1",
            "period": "2026-09",
            "status": "open",
            "total_cents": 99999,
            "balance_due_cents": 99999,
            "due_date": _dt(date(2026, 9, 8)),
        }
    )

    view = await _read_model(db).build("p-1")

    assert view is not None
    assert [i["invoice_id"] for i in view["invoices"]] == []


@pytest.mark.asyncio
async def test_secondary_source_failure_becomes_a_warning(db, acad, monkeypatch) -> None:
    await _seed_family(db, acad)
    await _seed_invoices(db, acad)
    model = _read_model(db)

    async def boom(*_a, **_k):
        raise RuntimeError("attempts down")

    monkeypatch.setattr(model, "_attempts", boom)

    view = await model.build("p-1")

    assert view is not None
    assert view["warnings"] == ["attempts_unavailable"]
    assert "charge_failed" not in [e["code"] for e in view["timeline"]]


@pytest.mark.asyncio
async def test_suppression_lookup_failure_reaches_the_view_warnings(db, acad) -> None:
    """A failing suppression lookup must degrade to a *visible* warning (#778).

    ``warnings`` is built while ``_email_delivery`` may still append to it, so
    the tuple has to be frozen after that call, not before.
    """

    class BoomSuppressions:
        async def get_active(self, _email: str):
            raise RuntimeError("suppressions down")

    await _seed_family(db, acad)
    model = _read_model(db)
    model._suppressions = BoomSuppressions()

    view = await model.build("p-1")

    assert view is not None
    assert "email_delivery_unavailable" in view["warnings"]


@pytest.mark.asyncio
async def test_display_cap_never_drops_an_open_invoice_from_the_balance(db, acad) -> None:
    """The cap bounds the response, not the money. An old open invoice buried
    under 200 paid ones must still count toward the balance the admin collects on."""
    from backend.v2.contexts.billing.infrastructure.family_billing_read_model import INVOICE_CAP

    await db["academies"].insert_one({"academy_id": acad, "timezone": "America/Chicago"})
    await db["users"].insert_one(
        {"user_id": "p-many", "academy_id": acad, "display_name": "Many", "roles": ["parent"]}
    )
    old_open = {
        "academy_id": acad,
        "invoice_id": "inv-ancient-open",
        "parent_id": "p-many",
        "period": "2020-01",
        "status": "open",
        "total_cents": 7500,
        "balance_due_cents": 7500,
        "created_at": datetime(2020, 1, 1, tzinfo=UTC),
    }
    paid = [
        {
            "academy_id": acad,
            "invoice_id": f"inv-paid-{i:04d}",
            "parent_id": "p-many",
            "period": "2026-09",
            "status": "paid",
            "total_cents": 100,
            "balance_due_cents": 0,
            "created_at": datetime(2026, 9, 1, tzinfo=UTC),
        }
        for i in range(INVOICE_CAP + 25)
    ]
    await db["invoices"].insert_many([old_open, *paid])

    view = await _read_model(db).build("p-many")

    assert view is not None
    assert view["header"]["balance_cents"] == 7500
    assert view["header"]["open_invoice_count"] == 1
    assert "inv-ancient-open" in {inv["invoice_id"] for inv in view["invoices"]}


def test_class_fee_reads_the_fee_the_way_the_monthly_invoice_does() -> None:
    """PR 11b display fix: a v2 class stores ``amount_cents``; the family view
    used to read only the legacy ``monthly_price_cents`` and showed no price."""
    from backend.v2.contexts.billing.infrastructure.family_billing_read_model import (
        MongoFamilyBillingReadModel,
    )

    facts = MongoFamilyBillingReadModel._enrollment_facts(
        {"enrollment_id": "e-1", "student_id": "s-1", "session_id": "sess-1", "status": "active"},
        {"session_id": "sess-1", "title": "Juniors", "amount_cents": 12_000},
        {"override_price_cents": 9_000},
        None,
        None,
    )

    assert facts.class_fee_cents == 12_000
    assert facts.override_price_cents == 9_000
    # Unchanged: the manual-invoice pre-fill still reads this field.
    assert facts.monthly_price_cents is None


def _credit(acad: str, credit_id: str, **fields) -> dict:
    doc = {
        "academy_id": acad,
        "credit_id": credit_id,
        "parent_id": "p-1",
        "type": "CLASS_CANCELLATION_CREDIT",
        "status": "APPROVED",
        "amount_cents": 1500,
        "remaining_amount_cents": 1500,
        "currency": "usd",
        "reason": "Class cancelled on 2026-09-12: gym closed",
        "approved_by": "admin-1",
        "created_at": datetime(2026, 9, 9, tzinfo=UTC),
        "updated_at": datetime(2026, 9, 9, tzinfo=UTC),
    }
    doc.update(fields)
    return doc


@pytest.mark.asyncio
async def test_family_credits_list_who_why_how_much_and_where_it_went(db, acad) -> None:
    """#1207: the owner can answer "did the parents get their money back?"."""
    await _seed_family(db, acad)
    await _seed_invoices(db, acad)
    await db["users"].insert_one(
        {
            "user_id": "admin-1",
            "academy_id": acad,
            "display_name": "Owner Pat",
            "email": "pat@example.com",
            "roles": ["admin"],
        }
    )
    await db["account_credit_ledger"].insert_many(
        [
            _credit(
                acad,
                "cr-applied",
                remaining_amount_cents=0,
                applied_invoice_ids=["inv-sep-arjun"],
                applications=[{"invoice_id": "inv-sep-arjun", "amount_cents": 1500}],
                created_at=datetime(2026, 9, 2, tzinfo=UTC),
            ),
            _credit(
                acad,
                "cr-manual",
                type="MANUAL_CREDIT",
                reason="Goodwill",
                approved_by=None,
                created_at=datetime(2026, 9, 5, tzinfo=UTC),
            ),
            # Projections and voided credits are not credits the family holds.
            _credit(acad, "cr-proj", type="CREDIT_APPLIED", status="APPLIED"),
            _credit(acad, "cr-void", status="VOIDED"),
            # Another family's and another academy's credits never show.
            _credit(acad, "cr-other-parent", parent_id="p-2"),
            _credit("other-acad", "cr-other-tenant"),
        ]
    )

    view = await _read_model(db).build("p-1")

    assert view is not None
    AdminFamilyBillingView.model_validate(view)
    assert view["credits"] == [
        {
            "credit_id": "cr-manual",
            "type": "MANUAL_CREDIT",
            "status": "APPROVED",
            "amount_cents": 1500,
            "remaining_amount_cents": 1500,
            "reason": "Goodwill",
            "created_at": "2026-09-05T00:00:00+00:00",
            "approved_by_name": None,
            "applied_invoices": [],
        },
        {
            "credit_id": "cr-applied",
            "type": "CLASS_CANCELLATION_CREDIT",
            "status": "APPROVED",
            "amount_cents": 1500,
            "remaining_amount_cents": 0,
            "reason": "Class cancelled on 2026-09-12: gym closed",
            "created_at": "2026-09-02T00:00:00+00:00",
            "approved_by_name": "Owner Pat",
            "applied_invoices": ["INV-3"],
        },
    ]


@pytest.mark.asyncio
async def test_pause_timeline_names_the_review_date_from_event_metadata(db, acad) -> None:
    """#1052: the read model must project ``metadata``, or every pause reads "review required"."""
    await _seed_family(db, acad)
    await db["enrollment_events"].delete_many({"academy_id": acad})
    await db["enrollment_events"].insert_many(
        [
            {
                "academy_id": acad,
                "event_id": "ev-review",
                "event_type": "paused",
                "enrollment_id": "e-hannah",
                "student_id": "s-hannah",
                "occurred_at": datetime(2026, 9, 4, 19, 59, tzinfo=UTC),
                "metadata": {"review_on": "2026-10-15"},
            },
            {
                "academy_id": acad,
                "event_id": "ev-legacy",
                "event_type": "paused",
                "enrollment_id": "e-hannah",
                "student_id": "s-hannah",
                "occurred_at": datetime(2026, 8, 4, 19, 59, tzinfo=UTC),
                "metadata": "legacy string, not a dict",
            },
        ]
    )

    view = await _read_model(db).build("p-1")

    assert view is not None
    summaries = [e["summary"] for e in view["timeline"] if e["code"] == "enrollment:paused"]
    assert len(summaries) == 2
    assert summaries[0].endswith("review Oct 15")
    assert summaries[1].endswith("review required")


@pytest.mark.asyncio
async def test_enrollment_dates_read_from_the_rows_as_local_days(db, acad) -> None:
    await _seed_family(db, acad)
    # Arjun: enrolled_at plus a billing start. Hannah: legacy enrolled via
    # created_at only, then withdrawn. A late-evening UTC stamp is the prior
    # Chicago day.
    await db["enrollments"].update_one(
        {"enrollment_id": "e-arjun"},
        {
            "$set": {
                "enrolled_at": datetime(2026, 9, 4, 2, 0, tzinfo=UTC),
                # end_of_academy_month: the last instant of Sep in Chicago.
                "pending_cancellation_at": datetime(2026, 10, 1, 4, 59, 59, tzinfo=UTC),
            }
        },
    )
    await db["student_billing_enrollments"].update_one(
        {"enrollment_id": "e-arjun"},
        {"$set": {"billing_start_date": datetime(2026, 10, 1, 5, 0, tzinfo=UTC)}},
    )
    await db["enrollments"].update_one(
        {"enrollment_id": "e-hannah"},
        {
            "$set": {
                "status": "withdrawn",
                "created_at": datetime(2025, 3, 2, 15, 0, tzinfo=UTC),
                # withdrawal_date wins over the other end stamps.
                "withdrawal_date": datetime(2026, 8, 20, 15, 0, tzinfo=UTC),
                "cancelled_at": datetime(2026, 8, 25, 15, 0, tzinfo=UTC),
                "ended_at": datetime(2026, 8, 26, 15, 0, tzinfo=UTC),
            }
        },
    )

    view = await _read_model(db).build("p-1")

    assert view is not None
    AdminFamilyBillingView.model_validate(view)
    rows = {e["enrollment_id"]: e for s in view["students"] for e in s["enrollments"]}
    arjun, hannah = rows["e-arjun"], rows["e-hannah"]
    assert (arjun["enrolled_on"], arjun["billing_start_on"], arjun["ended_on"]) == (
        "2026-09-03",
        "2026-10-01",
        None,
    )
    assert arjun["leaving_on"] == "2026-09-30"
    assert (hannah["enrolled_on"], hannah["billing_start_on"], hannah["ended_on"]) == (
        "2025-03-02",
        None,
        "2026-08-20",
    )


@pytest.mark.asyncio
async def test_legacy_enrollment_with_no_dates_reads_as_null(db, acad) -> None:
    await _seed_family(db, acad)

    view = await _read_model(db).build("p-1")

    assert view is not None
    for student in view["students"]:
        for e in student["enrollments"]:
            assert (e["enrolled_on"], e["billing_start_on"], e["ended_on"], e["leaving_on"]) == (
                None,
                None,
                None,
                None,
            )
