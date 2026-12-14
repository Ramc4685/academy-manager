"""Dunning ladders that finish must come back when the invoice is owed again
(C1), and ladders parked on a settling debit must move on once it fails (C2).

Real Mongo (``real_db``): the re-arm is a compare-and-set and the settling
check reads ``payment_attempts`` across idempotency keys, both of which the
in-memory fakes would only approximate.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from backend.v2.contexts.billing.application.use_cases.reconcile_stripe_payment_intents import (
    ReconcileStripePaymentIntents,
)
from backend.v2.contexts.billing.domain.dunning import dunning_retry_scope
from backend.v2.contexts.billing.infrastructure.mongo_billing_ledger_repo import (
    MongoBillingLedgerRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_dunning_state_repo import (
    MongoDunningStateRepository,
)
from backend.v2.tests.contract.test_dunning_state_repo import NOW, _seed_invoice

INVOICE = "inv-c1"


async def _seed_ladder(db, acad: str, **fields) -> None:
    await db["dunning_states"].insert_one(
        {
            "academy_id": acad,
            "invoice_id": INVOICE,
            "parent_id": f"parent-{INVOICE}",
            "enrollment_id": "enr-c1",
            "attempt_count": 1,
            "created_at": NOW - timedelta(days=10),
            "updated_at": NOW - timedelta(days=10),
            **fields,
        }
    )


async def _attempt(db, acad: str, key: str, status: str, *, minutes: int, **fields) -> None:
    await db["payment_attempts"].insert_one(
        {
            "academy_id": acad,
            "attempt_id": f"attempt-{key}",
            "invoice_id": INVOICE,
            "parent_id": f"parent-{INVOICE}",
            "amount_cents": 10_000,
            "currency": "usd",
            "status": status,
            "idempotency_key": key,
            "created_at": NOW - timedelta(days=10) + timedelta(minutes=minutes),
            "updated_at": NOW - timedelta(days=10) + timedelta(minutes=minutes),
            **fields,
        }
    )


async def _returned_ach_history(db, acad: str) -> None:
    """Debit submitted, settled (invoice paid, ladder suppressed), then returned."""
    await _attempt(
        db, acad, f"autopay-processing:{INVOICE}:pi_a", "processing", minutes=0,
        stripe_payment_intent_id="pi_a",
    )  # fmt: skip
    await _attempt(
        db, acad, "autopay-pi:pi_a", "succeeded", minutes=1, stripe_payment_intent_id="pi_a"
    )
    await _attempt(
        db, acad, f"autopay-ach-return:{INVOICE}:pi_a:R01:10000", "returned", minutes=2,
        stripe_payment_intent_id="pi_a", failure_code="R01",
    )  # fmt: skip


@pytest.mark.asyncio
async def test_suppressed_ladder_reopened_by_a_return_is_re_armed_once_with_a_fresh_key(
    real_db, acad
) -> None:
    repo = MongoDunningStateRepository(real_db)
    await _seed_invoice(real_db, academy_id=acad, invoice_id=INVOICE, enrollment_id="enr-c1")
    await _seed_ladder(
        real_db, acad, status="suppressed", suppression_reason="invoice_not_chargeable"
    )
    await _returned_ach_history(real_db, acad)

    assert await repo.prepare_due_states(now=NOW, limit=10) == 1
    assert await repo.prepare_due_states(now=NOW, limit=10) == 0  # exactly once

    claimed = await repo.claim_next_due(now=NOW, worker_id="w")
    assert claimed is not None
    state = claimed[1]
    assert (state.attempt_count, state.processing_attempt_no, state.rearm_count) == (0, 1, 1)
    # The original rung 1 key named the PaymentIntent that was taken back.
    assert dunning_retry_scope(state) == "dunning-attempt:1:rearm:1"
    assert await real_db["dunning_states"].count_documents({"academy_id": acad}) == 1


@pytest.mark.asyncio
async def test_first_arming_keeps_the_original_rung_keys(real_db, acad) -> None:
    repo = MongoDunningStateRepository(real_db)
    await _seed_invoice(real_db, academy_id=acad, invoice_id=INVOICE, enrollment_id="enr-c1")
    await repo.prepare_due_states(now=NOW, limit=10)

    claimed = await repo.claim_next_due(now=NOW, worker_id="w")

    assert claimed is not None
    assert dunning_retry_scope(claimed[1]) == "dunning-attempt:1"


@pytest.mark.asyncio
@pytest.mark.parametrize("latest_status", ["processing", "succeeded"])
async def test_finished_ladder_is_not_re_armed_while_a_charge_is_in_flight_or_in(
    real_db, acad, latest_status: str
) -> None:
    repo = MongoDunningStateRepository(real_db)
    await _seed_invoice(real_db, academy_id=acad, invoice_id=INVOICE, enrollment_id="enr-c1")
    await _seed_ladder(real_db, acad, status="suppressed", suppression_reason="autopay_not_active")
    await _attempt(
        real_db, acad, f"x:{latest_status}", latest_status, minutes=0,
        stripe_payment_intent_id="pi_live",
    )  # fmt: skip

    assert await repo.prepare_due_states(now=NOW, limit=10) == 0
    doc = await real_db["dunning_states"].find_one({"invoice_id": INVOICE})
    assert doc["status"] == "suppressed"


@pytest.mark.asyncio
async def test_finished_ladder_is_not_re_armed_while_an_older_debit_is_unanswered(
    real_db, acad
) -> None:
    """A newer pay-link failure must not re-arm while an autopay debit settles."""
    repo = MongoDunningStateRepository(real_db)
    await _seed_invoice(real_db, academy_id=acad, invoice_id=INVOICE, enrollment_id="enr-c1")
    await _seed_ladder(real_db, acad, status="suppressed", suppression_reason="autopay_not_active")
    await _attempt(
        real_db, acad, f"autopay-processing:{INVOICE}:pi_auto", "processing", minutes=0,
        stripe_payment_intent_id="pi_auto",
    )  # fmt: skip
    await _attempt(
        real_db, acad, f"invoice-checkout-failed:{INVOICE}:pi_pl", "failed", minutes=5,
        stripe_payment_intent_id="pi_pl", failure_code="insufficient_funds",
    )  # fmt: skip

    assert await repo.prepare_due_states(now=NOW, limit=10) == 0
    doc = await real_db["dunning_states"].find_one({"invoice_id": INVOICE})
    assert doc["status"] == "suppressed"


@pytest.mark.asyncio
async def test_ladder_suppressed_by_a_pause_revives_only_once_autopay_resumes(
    real_db, acad
) -> None:
    repo = MongoDunningStateRepository(real_db)
    await _seed_invoice(
        real_db, academy_id=acad, invoice_id=INVOICE, enrollment_id="enr-c1",
        autopay_status="paused",
    )  # fmt: skip
    await _seed_ladder(real_db, acad, status="suppressed", suppression_reason="autopay_not_active")

    assert await repo.prepare_due_states(now=NOW, limit=10) == 0

    await real_db["student_billing_enrollments"].update_one(
        {"academy_id": acad, "enrollment_id": "enr-c1"},
        {"$set": {"autopay_enrollment_status": "active"}},
    )
    assert await repo.prepare_due_states(now=NOW, limit=10) == 1
    doc = await real_db["dunning_states"].find_one({"invoice_id": INVOICE})
    assert (doc["status"], doc["attempt_count"], doc["rearm_count"]) == ("active", 0, 1)


@pytest.mark.asyncio
async def test_a_rung_with_an_unknown_outcome_is_not_revived_by_a_pause_and_resume(
    real_db, acad
) -> None:
    """A lost Stripe response parks the rung as indeterminate. Pausing autopay
    then resuming must not re-arm it under a fresh PaymentIntent key: the
    original charge may have gone through."""
    repo = MongoDunningStateRepository(real_db)
    await _seed_invoice(
        real_db, academy_id=acad, invoice_id=INVOICE, enrollment_id="enr-c1",
        autopay_status="paused",
    )  # fmt: skip
    await _seed_ladder(
        real_db, acad, status="active", next_attempt_at=None,
        suppression_reason="attempt_indeterminate", technical_parked_since=NOW,
    )  # fmt: skip

    assert await repo.claim_next_due(now=NOW, worker_id="worker-1") is None
    doc = await real_db["dunning_states"].find_one({"invoice_id": INVOICE})
    assert (doc["status"], doc["suppression_reason"]) == (
        "suppressed",
        "autopay_not_active_outcome_unknown",
    )

    await real_db["student_billing_enrollments"].update_one(
        {"academy_id": acad, "enrollment_id": "enr-c1"},
        {"$set": {"autopay_enrollment_status": "active"}},
    )
    assert await repo.prepare_due_states(now=NOW, limit=10) == 0
    doc = await real_db["dunning_states"].find_one({"invoice_id": INVOICE})
    assert doc["status"] == "suppressed" and not doc.get("rearm_count")


@pytest.mark.asyncio
async def test_voided_or_dunned_ladders_are_not_revived(real_db, acad) -> None:
    repo = MongoDunningStateRepository(real_db)
    await _seed_invoice(real_db, academy_id=acad, invoice_id=INVOICE, enrollment_id="enr-c1")
    await _seed_ladder(real_db, acad, status="suppressed", suppression_reason="invoice_voided")
    await _seed_invoice(real_db, academy_id=acad, invoice_id="inv-dunned", enrollment_id="enr-d")
    await real_db["dunning_states"].insert_one(
        {
            "academy_id": acad,
            "invoice_id": "inv-dunned",
            "parent_id": "parent-inv-dunned",
            "status": "dunned",
            "attempt_count": 4,
            "created_at": NOW,
            "updated_at": NOW,
        }
    )

    assert await repo.prepare_due_states(now=NOW, limit=10) == 0


async def _parked_on_pay_link(db, acad: str) -> MongoDunningStateRepository:
    """A rung that parked because the parent's pay-link bank debit was settling."""
    repo = MongoDunningStateRepository(db)
    await _seed_invoice(db, academy_id=acad, invoice_id=INVOICE, enrollment_id="enr-c1")
    await repo.prepare_due_states(now=NOW, limit=10)
    await _attempt(
        db, acad, f"invoice-checkout-processing:{INVOICE}:cs_1", "processing", minutes=0,
        stripe_payment_intent_id="pi_pl", stripe_checkout_session_id="cs_1",
    )  # fmt: skip
    assert await repo.claim_next_due(now=NOW, worker_id="w") is None
    doc = await db["dunning_states"].find_one({"invoice_id": INVOICE})
    assert doc["suppression_reason"] == "payment_processing"
    return repo


@pytest.mark.asyncio
async def test_failed_pay_link_debit_moves_the_parked_rung_to_its_failure(real_db, acad) -> None:
    repo = await _parked_on_pay_link(real_db, acad)
    await _attempt(
        real_db, acad, f"invoice-checkout-failed:{INVOICE}:pi_pl", "failed", minutes=5,
        stripe_payment_intent_id="pi_pl", failure_code="insufficient_funds",
    )  # fmt: skip

    claimed = await repo.claim_next_due(now=NOW + timedelta(minutes=5), worker_id="w")

    assert claimed is not None
    assert claimed[1].settling_failure_code == "insufficient_funds"


@pytest.mark.asyncio
async def test_pay_link_failure_waits_while_an_autopay_debit_is_still_settling(
    real_db, acad
) -> None:
    repo = await _parked_on_pay_link(real_db, acad)
    await _attempt(
        real_db, acad, f"autopay-processing:{INVOICE}:pi_auto", "processing", minutes=1,
        stripe_payment_intent_id="pi_auto",
    )  # fmt: skip
    await _attempt(
        real_db, acad, f"invoice-checkout-failed:{INVOICE}:pi_pl", "failed", minutes=5,
        stripe_payment_intent_id="pi_pl", failure_code="insufficient_funds",
    )  # fmt: skip

    assert await repo.claim_next_due(now=NOW + timedelta(minutes=5), worker_id="w") is None


class _Stripe:
    def __init__(self, payment_intents: dict[str, dict]) -> None:
        self.payment_intents = payment_intents
        self.retrieved: list[str] = []

    async def search_app_owned_payment_intents(self, **_kwargs) -> list[dict]:
        return []

    async def retrieve_payment_intent(self, pi_id: str, **_kwargs) -> dict:
        self.retrieved.append(pi_id)
        return self.payment_intents[pi_id]


def _reconciler(db, acad: str, stripe: _Stripe, now: datetime) -> ReconcileStripePaymentIntents:
    return ReconcileStripePaymentIntents(
        stripe=stripe,  # type: ignore[arg-type]
        ledger=MongoBillingLedgerRepository(db, clock=lambda: now),
        run_recorder=None,
        academy_id=acad,
        settling_debits=MongoDunningStateRepository(db),
        clock=lambda: now,
    )


@pytest.mark.asyncio
async def test_reconcile_records_a_lost_ach_failure_and_the_ladder_moves_on(real_db, acad) -> None:
    repo = await _parked_on_pay_link(real_db, acad)
    later = NOW + timedelta(days=4)
    stripe = _Stripe(
        {
            "pi_pl": {
                "id": "pi_pl",
                "status": "requires_payment_method",
                "last_payment_error": {"code": "insufficient_funds", "message": "NSF"},
            }
        }
    )

    result = await _reconciler(real_db, acad, stripe, later).execute()
    again = await _reconciler(real_db, acad, stripe, later).execute()

    assert (result["repaired"], result["failed"]) == (1, 0)
    assert again["repaired"] == 0  # answered now: no further Stripe calls
    assert stripe.retrieved == ["pi_pl"]
    failed = await real_db["payment_attempts"].find_one(
        {"idempotency_key": f"invoice-checkout-failed:{INVOICE}:pi_pl"}
    )
    assert failed is not None and failed["status"] == "failed"
    claimed = await repo.claim_next_due(now=later, worker_id="w")
    assert claimed is not None
    assert claimed[1].settling_failure_code == "insufficient_funds"


@pytest.mark.asyncio
async def test_reconcile_leaves_a_settling_debit_alone_until_stale_then_alerts(
    real_db, acad
) -> None:
    await _parked_on_pay_link(real_db, acad)
    stripe = _Stripe({"pi_pl": {"id": "pi_pl", "status": "processing"}})

    early = await _reconciler(real_db, acad, stripe, NOW + timedelta(days=1)).execute()
    assert stripe.retrieved == [] and early["stale_ach_processing"] == []

    # The attempt row is dated ten days before NOW, so it is stale by now.
    stale = await _reconciler(real_db, acad, stripe, NOW + timedelta(days=4)).execute()

    assert stripe.retrieved == ["pi_pl"]
    assert stale["repaired"] == 0
    assert [row["payment_intent_id"] for row in stale["stale_ach_processing"]] == ["pi_pl"]
    assert await real_db["payment_attempts"].count_documents({"status": "failed"}) == 0


@pytest.mark.asyncio
async def test_settling_debit_is_checked_once_a_day_and_alerted_once(
    real_db, acad, monkeypatch
) -> None:
    from backend.v2.contexts.billing.application.use_cases import (
        reconcile_stripe_payment_intents as module,
    )

    alerts: list[str] = []
    monkeypatch.setattr(module, "capture_message", lambda msg, **_k: alerts.append(msg))
    await _parked_on_pay_link(real_db, acad)
    stripe = _Stripe({"pi_pl": {"id": "pi_pl", "status": "processing"}})
    day4 = NOW + timedelta(days=4)

    await _reconciler(real_db, acad, stripe, day4).execute()
    # The job runs every few minutes: the same day asks Stripe no more.
    await _reconciler(real_db, acad, stripe, day4 + timedelta(minutes=10)).execute()
    assert stripe.retrieved == ["pi_pl"]
    assert len(alerts) == 1 and "days" not in alerts[0]

    # A day later it asks again, still lists it, but does not alert again.
    later = await _reconciler(real_db, acad, stripe, day4 + timedelta(days=1, minutes=1)).execute()
    assert stripe.retrieved == ["pi_pl", "pi_pl"]
    assert [row["payment_intent_id"] for row in later["stale_ach_processing"]] == ["pi_pl"]
    assert len(alerts) == 1


@pytest.mark.asyncio
async def test_failed_settling_lookup_is_retried_next_run(real_db, acad) -> None:
    await _parked_on_pay_link(real_db, acad)

    class _Flaky(_Stripe):
        async def retrieve_payment_intent(self, pi_id: str, **_kwargs) -> dict:
            self.retrieved.append(pi_id)
            raise RuntimeError("stripe down")

    stripe = _Flaky({})
    day4 = NOW + timedelta(days=4)
    first = await _reconciler(real_db, acad, stripe, day4).execute()
    await _reconciler(real_db, acad, stripe, day4 + timedelta(minutes=10)).execute()

    assert first["failed"] == 1
    assert stripe.retrieved == ["pi_pl", "pi_pl"]
