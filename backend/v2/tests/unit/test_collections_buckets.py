from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from urllib.parse import quote

import pytest

from backend.v2.contexts.billing.application.collections_buckets import (
    BUCKET_ACTIONS,
    BUCKET_ORDER,
    MAX_AUTOPAY_ATTEMPTS,
    FamilyFacts,
    FamilyRow,
    InvoiceFacts,
    PauseFacts,
    StudentFacts,
    WhatsAppContext,
    build_collections_view,
    classify_family,
)

TODAY = date(2026, 9, 15)
PERIOD = "2026-09"
GENERATED_AT = datetime(2026, 9, 15, 14, 0, tzinfo=UTC)


def _invoice(**overrides) -> InvoiceFacts:
    kwargs = dict(
        invoice_id="inv-1",
        invoice_number="INV-0001",
        period=PERIOD,
        status="open",
        total_cents=12000,
        balance_due_cents=12000,
        due_date=date(2026, 9, 20),
        delivery_status="sent",
        last_sent_at=datetime(2026, 9, 1, 9, 0, tzinfo=UTC),
        enrollment_id="enr-1",
        student_id="stu-1",
        autopay_enrollment_status=None,
        dunning_status=None,
        dunning_attempt_count=0,
        dunning_next_attempt_at=None,
        latest_attempt_status=None,
        latest_attempt_reason=None,
        paid_cents=0,
        paid_method=None,
        paid_at=None,
    )
    kwargs.update(overrides)
    return InvoiceFacts(**kwargs)


def _student(student_id: str = "stu-1", name: str = "Asha Rao") -> StudentFacts:
    return StudentFacts(student_id=student_id, name=name, session_title="Juniors Tue/Thu")


def _family(**overrides) -> FamilyFacts:
    kwargs = dict(
        parent_id="par-1",
        parent_name="Priya Rao",
        parent_email="priya@example.com",
        students=(_student(),),
        invoices=(_invoice(),),
        leftover_balance_cents=0,
        paused=(),
        has_payment_method=True,
        card_last4="4242",
        connected_account_ready=True,
    )
    kwargs.update(overrides)
    return FamilyFacts(**kwargs)


def _autopay_invoice(**overrides) -> InvoiceFacts:
    return _invoice(autopay_enrollment_status="active", **overrides)


# --------------------------------------------------------------------------- constants


def test_bucket_order_and_actions_match_spec() -> None:
    assert BUCKET_ORDER == (
        "failed_autopay",
        "past_due",
        "awaiting",
        "autopay_scheduled",
        "paused",
        "paid",
    )
    assert BUCKET_ACTIONS == {
        "failed_autopay": ["message", "record_payment"],
        "past_due": ["send_reminder", "record_payment"],
        "awaiting": ["send_reminder", "record_payment"],
        "autopay_scheduled": ["skip_month"],
        "paused": ["resume"],
        "paid": [],
    }
    assert MAX_AUTOPAY_ATTEMPTS == 4


# --------------------------------------------------------------------------- one family per bucket


def test_failed_autopay_bucket_carries_failure_payload() -> None:
    family = _family(
        invoices=(
            _autopay_invoice(
                dunning_status="active",
                dunning_attempt_count=2,
                dunning_next_attempt_at=datetime(2026, 9, 18, 9, 0, tzinfo=UTC),
                latest_attempt_status="failed",
                latest_attempt_reason="card_declined",
            ),
        )
    )
    row = classify_family(family, today=TODAY)
    assert isinstance(row, FamilyRow)
    assert row.bucket == "failed_autopay"
    assert row.payload["failure"] == {
        "reason": "card_declined",
        "attempt_count": 2,
        "max_attempts": 4,
        "next_retry_on": "2026-09-18",
        "disabled": False,
    }
    assert row.payload["actions"] == ["message", "record_payment"]
    assert row.payload["balance_cents"] == 12000
    assert row.payload["parent_id"] == "par-1"
    assert row.payload["parent_name"] == "Priya Rao"
    assert row.payload["parent_email"] == "priya@example.com"


def test_dunned_family_is_failed_autopay_with_disabled_flag() -> None:
    family = _family(
        invoices=(
            _autopay_invoice(
                dunning_status="dunned",
                dunning_attempt_count=4,
                latest_attempt_reason="insufficient_funds",
            ),
        )
    )
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "failed_autopay"
    assert row.payload["failure"]["disabled"] is True
    assert row.payload["failure"]["next_retry_on"] is None
    assert row.payload["failure"]["attempt_count"] == 4


@pytest.mark.parametrize("reason", ["technical_failure_capped", "existing_charge_needs_review"])
def test_a_ladder_parked_on_its_first_attempt_for_our_side_is_failed_autopay(reason: str) -> None:
    """A7-6 review P1: a capped or review-parked ladder spent no rung, but autopay is
    not scheduled."""
    family = _family(
        invoices=(
            _autopay_invoice(
                dunning_status="active",
                dunning_attempt_count=0,
                dunning_suppression_reason=reason,
            ),
        )
    )
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "failed_autopay"


def test_a_ladder_stopped_with_an_unknown_charge_outcome_is_failed_autopay() -> None:
    """Autopay was turned off while a charge's outcome was unknown. The ladder is
    never re-armed, so it must reach a person, not drop off every list."""
    family = _family(
        invoices=(
            _autopay_invoice(
                dunning_status="suppressed",
                dunning_attempt_count=0,
                dunning_suppression_reason="autopay_not_active_outcome_unknown",
            ),
        )
    )
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "failed_autopay"


def test_past_due_bucket_when_not_eligible_and_due_date_passed() -> None:
    family = _family(
        invoices=(
            _invoice(
                due_date=date(2026, 9, 5),
                last_sent_at=datetime(2026, 9, 10, 9, 0, tzinfo=UTC),
            ),
        )
    )
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "past_due"
    assert row.payload["actions"] == ["send_reminder", "record_payment"]
    # days late are computed by the caller from the row's due_date
    assert row.payload["invoices"][0]["due_date"] == "2026-09-05"
    assert row.payload["last_reminder_at"] == "2026-09-10T09:00:00+00:00"
    assert row.payload["autopay"] is None
    assert row.payload["failure"] is None
    assert row.payload["paid"] is None


def test_awaiting_bucket_when_not_eligible_and_due_today_or_later() -> None:
    family = _family(invoices=(_invoice(due_date=TODAY),))
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "awaiting"
    assert row.payload["actions"] == ["send_reminder", "record_payment"]
    assert row.payload["invoices"][0]["delivery_status"] == "sent"


def test_autopay_scheduled_bucket_carries_autopay_payload() -> None:
    family = _family(
        invoices=(
            _autopay_invoice(
                invoice_id="inv-late",
                due_date=date(2026, 9, 25),
                last_sent_at=None,
            ),
            _autopay_invoice(
                invoice_id="inv-early",
                due_date=date(2026, 9, 20),
                last_sent_at=datetime(2026, 9, 2, 9, 0, tzinfo=UTC),
            ),
        )
    )
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "autopay_scheduled"
    assert row.payload["autopay"] == {
        "status": "eligible",
        "card_last4": "4242",
        "charge_on": "2026-09-20",
        "notice_sent_at": "2026-09-02T09:00:00+00:00",
    }
    assert row.payload["actions"] == ["skip_month"]
    assert row.payload["balance_cents"] == 24000


def test_paused_family_with_leftover_balance() -> None:
    family = _family(
        invoices=(),
        leftover_balance_cents=4500,
        paused=(
            PauseFacts(
                enrollment_id="enr-9",
                student_name="Asha Rao",
                session_title="Juniors Tue/Thu",
                resume_on=date(2026, 10, 1),
                review_on=None,
            ),
        ),
    )
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "paused"
    assert row.payload["pause"] == {
        "enrollment_id": "enr-9",
        "resume_on": "2026-10-01",
        "review_on": None,
        "session_title": "Juniors Tue/Thu",
        "student_name": "Asha Rao",
    }
    assert row.payload["leftover_balance_cents"] == 4500
    assert row.payload["balance_cents"] == 0
    assert row.payload["actions"] == ["resume"]


def test_paid_bucket_uses_allocation_facts_when_present() -> None:
    family = _family(
        invoices=(
            _invoice(
                status="paid",
                balance_due_cents=0,
                paid_cents=12000,
                paid_method="card",
                paid_at=datetime(2026, 9, 3, 15, 0, tzinfo=UTC),
            ),
        )
    )
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "paid"
    assert row.payload["paid"] == {
        "amount_cents": 12000,
        "method": "card",
        "paid_at": "2026-09-03T15:00:00+00:00",
    }
    assert row.payload["actions"] == []


def test_paid_bucket_falls_back_to_total_minus_balance_without_allocations() -> None:
    family = _family(invoices=(_invoice(status="paid", balance_due_cents=0),))
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "paid"
    assert row.payload["paid"] == {"amount_cents": 12000, "method": None, "paid_at": None}


def test_paid_summary_identifies_individual_and_family_invoice_allocations() -> None:
    invoices = (
        _invoice(invoice_id="sam", student_id="sam", paid_cents=8000),
        _invoice(invoice_id="alex", student_id="alex", paid_cents=8000),
        _invoice(invoice_id="family", student_id=None, paid_cents=500),
    )
    row = classify_family(
        _family(
            invoices=tuple(
                replace(invoice, status="paid", balance_due_cents=0) for invoice in invoices
            )
        ),
        today=TODAY,
    )
    assert row is not None
    assert row.bucket == "paid"
    assert row.payload["paid"]["amount_cents"] == 16500
    assert [
        (invoice["invoice_id"], invoice["student_id"], invoice["allocated_payment_cents"])
        for invoice in row.payload["invoices"]
    ] == [("sam", "sam", 8000), ("alex", "alex", 8000), ("family", None, 500)]


# --------------------------------------------------------------------------- precedence and edge cases


def test_failed_attempt_beats_autopay_scheduled() -> None:
    family = _family(
        invoices=(
            _autopay_invoice(invoice_id="inv-ok", due_date=date(2026, 9, 25)),
            _autopay_invoice(
                invoice_id="inv-failed",
                dunning_status="processing",
                dunning_attempt_count=1,
                latest_attempt_reason="card_declined",
            ),
        )
    )
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "failed_autopay"
    assert row.payload["failure"]["reason"] == "card_declined"


def test_active_ladder_with_no_attempt_yet_is_not_a_failure() -> None:
    family = _family(invoices=(_autopay_invoice(dunning_status="active", dunning_attempt_count=0),))
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "autopay_scheduled"


def test_two_students_produce_one_family_row() -> None:
    family = _family(
        students=(_student("stu-1", "Asha Rao"), _student("stu-2", "Dev Rao")),
        invoices=(
            _invoice(invoice_id="inv-1", student_id="stu-1", due_date=date(2026, 9, 5)),
            _invoice(
                invoice_id="inv-2",
                student_id="stu-2",
                balance_due_cents=8000,
                total_cents=8000,
                due_date=date(2026, 9, 25),
            ),
        ),
    )
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "past_due"
    assert [s["student_id"] for s in row.payload["students"]] == ["stu-1", "stu-2"]
    assert [i["invoice_id"] for i in row.payload["invoices"]] == ["inv-1", "inv-2"]
    assert row.payload["balance_cents"] == 20000


def test_family_with_only_a_void_invoice_has_no_bucket() -> None:
    family = _family(invoices=(_invoice(status="void", balance_due_cents=0),))
    assert classify_family(family, today=TODAY) is None


def test_family_with_nothing_has_no_bucket() -> None:
    assert classify_family(_family(invoices=()), today=TODAY) is None


def test_paused_beats_paid_when_family_has_paid_invoice_and_pause() -> None:
    family = _family(
        invoices=(_invoice(status="paid", balance_due_cents=0),),
        paused=(
            PauseFacts(
                enrollment_id="enr-9",
                student_name="Asha Rao",
                session_title=None,
                resume_on=None,
                review_on=date(2026, 9, 30),
            ),
        ),
    )
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "paused"


def test_draft_with_balance_owes_nothing_and_chases_nobody() -> None:
    """An unsent draft is the manual-invoicing working state, not a debt (#736)."""
    family = _family(
        invoices=(
            _autopay_invoice(
                status="draft",
                dunning_status="active",
                dunning_attempt_count=2,
                latest_attempt_reason="card_declined",
            ),
        )
    )
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "paid"
    assert row.payload["balance_cents"] == 0


def test_autopay_active_but_no_card_is_awaiting_with_flag() -> None:
    family = _family(has_payment_method=False, card_last4=None, invoices=(_autopay_invoice(),))
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "awaiting"
    assert row.payload["autopay"] == {
        "status": "no_card_on_file",
        "card_last4": None,
        "charge_on": "2026-09-20",
        "notice_sent_at": "2026-09-01T09:00:00+00:00",
    }


def test_autopay_active_but_unknown_card_state_is_awaiting_with_flag() -> None:
    family = _family(has_payment_method=None, card_last4=None, invoices=(_autopay_invoice(),))
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "awaiting"
    assert row.payload["autopay"]["status"] == "card_state_unknown"


def test_autopay_active_but_no_card_and_overdue_is_past_due_with_flag() -> None:
    family = _family(
        has_payment_method=False,
        invoices=(_autopay_invoice(due_date=date(2026, 9, 1)),),
    )
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "past_due"
    assert row.payload["autopay"]["status"] == "no_card_on_file"


def test_owing_row_without_autopay_enrollment_has_no_autopay_payload() -> None:
    row = classify_family(_family(), today=TODAY)
    assert row is not None
    assert row.payload["autopay"] is None


def test_partial_payment_in_owing_bucket_still_reports_paid_facts() -> None:
    family = _family(
        invoices=(
            _invoice(
                status="partially_paid",
                balance_due_cents=7000,
                paid_cents=5000,
                paid_method="cash",
                paid_at=datetime(2026, 9, 4, 12, 0, tzinfo=UTC),
            ),
        )
    )
    row = classify_family(family, today=TODAY)
    assert row is not None
    assert row.bucket == "awaiting"
    assert row.payload["balance_cents"] == 7000
    assert row.payload["paid"] == {
        "amount_cents": 5000,
        "method": "cash",
        "paid_at": "2026-09-04T12:00:00+00:00",
    }


# --------------------------------------------------------------------------- build_collections_view


def _families_one_per_bucket() -> list[FamilyFacts]:
    return [
        _family(
            parent_id="p-failed",
            invoices=(
                _autopay_invoice(
                    dunning_status="active",
                    dunning_attempt_count=1,
                    latest_attempt_reason="card_declined",
                    balance_due_cents=1000,
                    total_cents=1000,
                ),
            ),
        ),
        _family(
            parent_id="p-past",
            invoices=(
                _invoice(due_date=date(2026, 9, 1), balance_due_cents=2000, total_cents=2000),
            ),
        ),
        _family(
            parent_id="p-await",
            invoices=(_invoice(balance_due_cents=3000, total_cents=3000),),
        ),
        _family(
            parent_id="p-auto",
            invoices=(_autopay_invoice(balance_due_cents=4000, total_cents=4000),),
        ),
        _family(
            parent_id="p-paused",
            invoices=(),
            leftover_balance_cents=500,
            paused=(
                PauseFacts(
                    enrollment_id="enr-p",
                    student_name="Asha Rao",
                    session_title=None,
                    resume_on=None,
                    review_on=None,
                ),
            ),
        ),
        _family(
            parent_id="p-paid",
            invoices=(
                _invoice(
                    status="paid",
                    balance_due_cents=0,
                    total_cents=6000,
                    paid_cents=6000,
                    paid_method="card",
                    paid_at=datetime(2026, 9, 2, tzinfo=UTC),
                ),
            ),
        ),
    ]


def test_build_view_orders_buckets_and_computes_totals() -> None:
    view = build_collections_view(
        _families_one_per_bucket(),
        period=PERIOD,
        today=TODAY,
        timezone="America/Chicago",
        generated_at=GENERATED_AT,
    )
    assert view["period"] == PERIOD
    assert view["timezone"] == "America/Chicago"
    assert view["generated_at"] == GENERATED_AT.isoformat()
    assert [b["key"] for b in view["buckets"]] == list(BUCKET_ORDER)
    by_key = {b["key"]: b for b in view["buckets"]}
    assert by_key["failed_autopay"]["count"] == 1
    assert by_key["failed_autopay"]["total_cents"] == 1000
    assert by_key["past_due"]["total_cents"] == 2000
    assert by_key["awaiting"]["total_cents"] == 3000
    assert by_key["autopay_scheduled"]["total_cents"] == 4000
    assert by_key["paused"]["families"][0]["parent_id"] == "p-paused"
    assert by_key["paid"]["families"][0]["paid"]["amount_cents"] == 6000
    assert view["totals"] == {
        "owed_cents": 6000,
        "autopay_scheduled_cents": 4000,
        "autopay_scheduled_count": 1,
        "needs_action_count": 2,
        "collected_cents": 6000,
    }
    assert "unclassified" not in view


def test_build_view_includes_empty_buckets_with_zero_count() -> None:
    view = build_collections_view(
        [], period=PERIOD, today=TODAY, timezone="UTC", generated_at=GENERATED_AT
    )
    assert [b["key"] for b in view["buckets"]] == list(BUCKET_ORDER)
    for bucket in view["buckets"]:
        assert bucket["count"] == 0
        assert bucket["total_cents"] == 0
        assert bucket["families"] == []
    assert view["totals"] == {
        "owed_cents": 0,
        "autopay_scheduled_cents": 0,
        "autopay_scheduled_count": 0,
        "needs_action_count": 0,
        "collected_cents": 0,
    }


def test_build_view_skips_unbucketed_families() -> None:
    view = build_collections_view(
        [_family(invoices=())],
        period=PERIOD,
        today=TODAY,
        timezone="UTC",
        generated_at=GENERATED_AT,
    )
    assert all(b["count"] == 0 for b in view["buckets"])


def test_build_view_collected_counts_partial_payments_in_owing_buckets() -> None:
    family = _family(
        invoices=(
            _invoice(
                status="partially_paid",
                balance_due_cents=7000,
                paid_cents=5000,
                paid_method="cash",
                paid_at=datetime(2026, 9, 4, tzinfo=UTC),
            ),
        )
    )
    view = build_collections_view(
        [family], period=PERIOD, today=TODAY, timezone="UTC", generated_at=GENERATED_AT
    )
    assert view["totals"]["owed_cents"] == 7000
    assert view["totals"]["collected_cents"] == 5000


def test_build_view_only_includes_unclassified_when_passed() -> None:
    unclassified = [{"parent_id": "p-x", "reason": "no_parent_doc"}]
    view = build_collections_view(
        [],
        period=PERIOD,
        today=TODAY,
        timezone="UTC",
        generated_at=GENERATED_AT,
        unclassified=unclassified,
    )
    assert view["unclassified"] == unclassified

    view_empty_list = build_collections_view(
        [],
        period=PERIOD,
        today=TODAY,
        timezone="UTC",
        generated_at=GENERATED_AT,
        unclassified=[],
    )
    assert view_empty_list["unclassified"] == []


def test_next_retry_on_is_read_on_the_academy_clock() -> None:
    from zoneinfo import ZoneInfo

    # 02:30Z on Sep 19 is still the evening of Sep 18 in Chicago.
    family = _family(
        invoices=(
            _autopay_invoice(
                dunning_status="active",
                dunning_attempt_count=1,
                dunning_next_attempt_at=datetime(2026, 9, 19, 2, 30, tzinfo=UTC),
                latest_attempt_status="failed",
                latest_attempt_reason="card_declined",
            ),
        )
    )
    row = classify_family(family, today=TODAY, zone=ZoneInfo("America/Chicago"))
    assert row is not None
    assert row.payload["failure"]["next_retry_on"] == "2026-09-18"
    assert classify_family(family, today=TODAY).payload["failure"]["next_retry_on"] == "2026-09-19"


def test_action_invoice_id_names_the_invoice_the_rule_fired_on() -> None:
    # An open invoice due Sep 1 on an enrollment with no autopay is owing but
    # never eligible, so rule 2 fires on it even though the family also has an
    # eligible autopay invoice.
    manual = _invoice(invoice_id="inv-manual", due_date=date(2026, 9, 1))
    eligible = _autopay_invoice(invoice_id="inv-auto", due_date=date(2026, 9, 20))
    row = classify_family(_family(invoices=(manual, eligible)), today=TODAY)
    assert row is not None
    assert row.bucket == "past_due"
    assert row.payload["action_invoice_id"] == "inv-manual"

    scheduled = classify_family(_family(invoices=(eligible,)), today=TODAY)
    assert scheduled is not None
    assert scheduled.bucket == "autopay_scheduled"
    assert scheduled.payload["action_invoice_id"] == "inv-auto"
    assert scheduled.payload["autopay"]["charge_on"] == "2026-09-20"

    paid_only = classify_family(
        _family(invoices=(_invoice(status="paid", balance_due_cents=0),)), today=TODAY
    )
    assert paid_only is not None and paid_only.payload["action_invoice_id"] is None


# --------------------------------------------------------------- WhatsApp (§7)


_WA = WhatsAppContext(pay_url="https://blno.example.com/parent/payments", academy_name="BLNO")


def test_whatsapp_link_on_past_due_row_carries_the_dues_reminder_text() -> None:
    family = _family(
        parent_phone="(555) 010-0100",
        invoices=(_invoice(due_date=date(2026, 9, 1)),),
    )
    row = classify_family(family, today=TODAY, whatsapp=_WA)
    assert row is not None and row.bucket == "past_due"
    url = row.payload["whatsapp_url"]
    assert url is not None and url.startswith("https://wa.me/15550100100?text=")
    # The message body is the Dues page's, moved not rewritten.
    assert quote("You have 1 open invoice totaling $120.00") in url
    assert quote("https://blno.example.com/parent/payments") in url
    assert "whatsapp" in row.payload["actions"]


def test_whatsapp_link_on_awaiting_row_and_not_on_other_buckets() -> None:
    awaiting = classify_family(
        _family(parent_phone="5550100100", invoices=(_invoice(due_date=date(2026, 9, 20)),)),
        today=TODAY,
        whatsapp=_WA,
    )
    assert awaiting is not None and awaiting.bucket == "awaiting"
    assert awaiting.payload["whatsapp_url"] is not None

    scheduled = classify_family(
        _family(
            parent_phone="5550100100",
            invoices=(_autopay_invoice(due_date=date(2026, 9, 20)),),
        ),
        today=TODAY,
        whatsapp=_WA,
    )
    assert scheduled is not None and scheduled.bucket == "autopay_scheduled"
    assert scheduled.payload["whatsapp_url"] is None
    assert "whatsapp" not in scheduled.payload["actions"]


def test_family_without_a_dialable_phone_simply_gets_no_whatsapp_action() -> None:
    row = classify_family(
        _family(parent_phone=None, invoices=(_invoice(due_date=date(2026, 9, 1)),)),
        today=TODAY,
        whatsapp=_WA,
    )
    assert row is not None and row.bucket == "past_due"
    assert row.payload["whatsapp_url"] is None
    assert "whatsapp" not in row.payload["actions"]


def test_no_whatsapp_context_means_no_link_anywhere() -> None:
    row = classify_family(
        _family(parent_phone="5550100100", invoices=(_invoice(due_date=date(2026, 9, 1)),)),
        today=TODAY,
    )
    assert row is not None
    assert row.payload["whatsapp_url"] is None


def test_whatsapp_link_uses_the_academy_calling_code() -> None:
    """Row 11: the bare national number takes the academy's code (default "1")."""
    family = _family(parent_phone="9876543210", invoices=(_invoice(due_date=date(2026, 9, 1)),))
    assert _WA.country_code == "1"
    default_row = classify_family(family, today=TODAY, whatsapp=_WA)
    assert default_row is not None
    assert default_row.payload["whatsapp_url"].startswith("https://wa.me/19876543210?text=")
    india = WhatsAppContext(pay_url=_WA.pay_url, academy_name="BLNO", country_code="91")
    row = classify_family(family, today=TODAY, whatsapp=india)
    assert row is not None
    assert row.payload["whatsapp_url"].startswith("https://wa.me/919876543210?text=")
