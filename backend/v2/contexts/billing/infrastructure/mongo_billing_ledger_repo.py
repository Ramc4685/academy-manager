"""Mongo billing ledger repository."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from backend.v2.contexts.billing.domain.ledger import (
    InvoiceLine,
    LedgerAllocationResult,
    LedgerInvoice,
    LedgerPayment,
    PaymentAllocation,
    allocate_payment_to_invoice,
    recompute_totals,
)
from backend.v2.contexts.billing.domain.ledger import void_payment as apply_void_payment_rules
from backend.v2.contexts.billing.domain.models import CreditLedgerEntry
from backend.v2.contexts.billing.domain.payment_attempt_kinds import (
    exclude_non_charge_attempts,
)
from backend.v2.shared.ids import new_ulid
from backend.v2.shared.tenancy import TenantScopedRepository, current_academy_id

log = logging.getLogger(__name__)

# #931 allocation claim states (``payment_allocations.allocation_state``).
_ALLOCATION_PENDING = "pending"
_ALLOCATION_COMMITTED = "committed"


def _as_utc(value: datetime) -> datetime:
    """Mongo hands back naive UTC datetimes; compare them as aware ones."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


class MongoBillingLedgerRepository(TenantScopedRepository):
    collection_name = "invoices"
    ledger_payments_collection_name = "ledger_payments"

    # #931: an allocation row is inserted as a PENDING claim and flipped to
    # COMMITTED only by its inserter, after the guarded debit and invoice post
    # both landed. A same-key caller that finds a pending row waits for it
    # instead of repairing around it. Rows written before #931 have no state
    # and count as committed.
    allocation_claim_lease = timedelta(seconds=60)
    allocation_claim_wait_seconds = 10.0
    allocation_claim_poll_seconds = 0.05

    def __init__(self, db: Any, *, clock=lambda: datetime.now(UTC)) -> None:
        super().__init__(db)
        self._clock = clock

    @property
    def ledger_payments(self) -> Any:
        return self._db[self.ledger_payments_collection_name]

    @staticmethod
    def _invoice_from_doc(doc: dict[str, object]) -> LedgerInvoice:
        fields = {k: v for k, v in doc.items() if k not in ("_id", "idempotency_key")}
        # Compared against an aware now by active_checkout_hold; naive raised TypeError.
        hold = fields.get("checkout_hold_started_at")
        if isinstance(hold, datetime):
            fields["checkout_hold_started_at"] = _as_utc(hold)
        return LedgerInvoice(**fields)

    @staticmethod
    def _line_from_doc(doc: dict[str, object]) -> InvoiceLine:
        return InvoiceLine(**{k: v for k, v in doc.items() if k not in ("_id", "idempotency_key")})

    @staticmethod
    def _payment_from_doc(doc: dict[str, object]) -> LedgerPayment:
        return LedgerPayment(
            payment_id=str(doc["payment_id"]),
            academy_id=str(doc["academy_id"]),
            parent_id=str(doc["parent_id"]),
            amount_cents=int(doc.get("amount_cents", 0)),
            unapplied_amount_cents=int(doc.get("unapplied_amount_cents", 0)),
            currency=str(doc.get("currency", "usd")),
            status=doc.get("status", "pending"),
            refunded_cents=int(doc.get("refunded_cents", 0)),
            payment_method=doc.get("payment_method"),
            stripe_payment_intent_id=doc.get("stripe_payment_intent_id"),
            stripe_account_id=doc.get("stripe_account_id"),
            stripe_invoice_id=doc.get("stripe_invoice_id"),
            application_fee_cents=doc.get("application_fee_cents"),
            paid_at=doc.get("paid_at"),
            recorded_by=doc.get("recorded_by"),
            notes=doc.get("notes"),
            metadata=doc.get("metadata"),
            void_reason=doc.get("void_reason"),
            voided_at=doc.get("voided_at"),
            voided_by=doc.get("voided_by"),
            created_at=doc["created_at"],
            updated_at=doc["updated_at"],
        )

    @staticmethod
    def _allocation_from_doc(doc: dict[str, object]) -> PaymentAllocation:
        return PaymentAllocation(**doc)

    @staticmethod
    def _credit_from_doc(doc: dict[str, object]) -> CreditLedgerEntry:
        return CreditLedgerEntry(**doc)

    async def create_invoice(
        self,
        invoice: LedgerInvoice,
        *,
        lines: list[InvoiceLine],
        idempotency_key: str,
    ) -> LedgerInvoice:
        existing = await self._find_one({"idempotency_key": idempotency_key})
        if existing is not None:
            existing_invoice = self._invoice_from_doc(existing)
            repaired_lines = await self._ensure_invoice_lines(
                existing_invoice.invoice_id,
                lines=lines,
                idempotency_key=idempotency_key,
            )
            if repaired_lines:
                stored_lines = await self.get_lines_for_invoice(existing_invoice.invoice_id)
                repaired_invoice = recompute_totals(existing_invoice, stored_lines).model_copy(
                    update={"updated_at": self._clock()}
                )
                await self.save_invoice(repaired_invoice)
                return repaired_invoice
            return existing_invoice

        doc = _mongo_doc(invoice)
        doc["idempotency_key"] = idempotency_key
        try:
            await self._insert_one({k: v for k, v in doc.items() if k != "academy_id"})
        except DuplicateKeyError:
            # Lost a concurrent race on the unique (academy_id, idempotency_key)
            # index — return the winner's invoice so the caller sees a duplicate
            # rather than a 500.
            winner = await self._find_one({"idempotency_key": idempotency_key})
            if winner is None:
                raise  # Collision on invoice_id — genuine duplicate, re-raise.
            return self._invoice_from_doc(winner)
        await self._ensure_invoice_lines(
            invoice.invoice_id,
            lines=lines,
            idempotency_key=idempotency_key,
        )
        stored = await self.get_invoice(invoice.invoice_id)
        if stored is None:
            raise ValueError("invoice insert failed")
        return stored

    async def _ensure_invoice_lines(
        self,
        invoice_id: str,
        *,
        lines: list[InvoiceLine],
        idempotency_key: str,
    ) -> bool:
        academy_id = current_academy_id()
        repaired = False
        for line in lines:
            line_doc = _mongo_doc(line)
            line_doc["idempotency_key"] = idempotency_key
            result = await self._db["invoice_lines"].update_one(
                {
                    "academy_id": academy_id,
                    "invoice_id": invoice_id,
                    "line_id": line.line_id,
                },
                {
                    "$setOnInsert": {
                        **{k: v for k, v in line_doc.items() if k != "academy_id"},
                        "academy_id": academy_id,
                    }
                },
                upsert=True,
            )
            if getattr(result, "upserted_id", None) is not None:
                repaired = True
        return repaired

    async def get_invoice(self, invoice_id: str) -> LedgerInvoice | None:
        doc = await self._find_one({"invoice_id": invoice_id})
        return self._invoice_from_doc(doc) if doc else None

    async def get_invoice_by_stripe_invoice_id(
        self, stripe_invoice_id: str
    ) -> LedgerInvoice | None:
        doc = await self._find_one({"stripe_invoice_id": stripe_invoice_id})
        return self._invoice_from_doc(doc) if doc else None

    async def get_open_invoice_for_student(
        self, student_id: str, period: str
    ) -> LedgerInvoice | None:
        """Return the first open/draft/partially-paid invoice for a student in a period."""
        doc = await self._find_one(
            {
                "student_id": student_id,
                "period": period,
                "status": {"$in": ["open", "draft", "partially_paid"]},
            }
        )
        return self._invoice_from_doc(doc) if doc else None

    async def get_open_invoice_for_enrollment(
        self, enrollment_id: str, period: str
    ) -> LedgerInvoice | None:
        """Return the first open/draft/partially-paid invoice for an enrollment in a period."""
        doc = await self._find_one(
            {
                "enrollment_id": enrollment_id,
                "period": period,
                "status": {"$in": ["open", "draft", "partially_paid"]},
            }
        )
        return self._invoice_from_doc(doc) if doc else None

    async def list_invoices_for_enrollment(self, enrollment_id: str) -> list[LedgerInvoice]:
        """Every invoice ever raised for one enrollment, oldest period first."""
        academy_id = current_academy_id()
        cursor = self.collection.find(
            {"academy_id": academy_id, "enrollment_id": enrollment_id},
            sort=[("period", 1), ("invoice_id", 1)],
        )
        return [self._invoice_from_doc(doc) async for doc in cursor]

    async def get_invoice_for_enrollment_period(
        self,
        enrollment_id: str,
        period: str,
        *,
        statuses: set[str] | None = None,
    ) -> LedgerInvoice | None:
        academy_id = current_academy_id()
        query: dict[str, object] = {
            "academy_id": academy_id,
            "enrollment_id": enrollment_id,
            "period": period,
        }
        if statuses is not None:
            query["status"] = {"$in": sorted(statuses)}
        doc = await self.collection.find_one(
            query,
            sort=[("created_at", -1), ("invoice_id", -1)],
        )
        return self._invoice_from_doc(doc) if doc else None

    async def list_invoices_for_enrollment_period(
        self, enrollment_id: str, period: str, *, statuses: set[str]
    ) -> list[LedgerInvoice]:
        """Every invoice for the enrollment-month, newest first."""
        cursor = self.collection.find(
            {
                "academy_id": current_academy_id(),
                "enrollment_id": enrollment_id,
                "period": period,
                "status": {"$in": sorted(statuses)},
            },
            sort=[("created_at", -1), ("invoice_id", -1)],
        )
        return [self._invoice_from_doc(doc) async for doc in cursor]

    async def list_undelivered_invoices_for_period(
        self, period: str, *, limit: int = 100
    ) -> list[LedgerInvoice]:
        """Invoices for ``period`` that owe money (or were fully waived) and were never sent.

        Drives the post-generation email pass (issue #430). ``delivery_status``
        is the idempotency key: ``sent`` invoices drop out, so a re-run never
        re-emails a parent, while a ``delivery_failed`` one is retried on the
        next tick. Legacy docs written before delivery tracking existed carry
        no ``delivery_status`` field, so null is matched explicitly rather than
        relying on ``$ne: "sent"``.

        Ordered oldest-first so a period holding more invoices than ``limit``
        drains deterministically across ticks instead of starving the tail.
        """
        academy_id = current_academy_id()
        cursor = self.collection.find(
            {
                "academy_id": academy_id,
                "period": period,
                "status": {"$in": ["open", "partially_paid"]},
                # Money owed, or a month minted at net $0 over real tuition
                # whose parent still gets a "no payment required" invoice
                # (#1035). The flag is stamped at mint only, so older $0
                # invoices are never swept up and emailed by surprise.
                "$or": [
                    {"balance_due_cents": {"$gt": 0}},
                    {"total_cents": 0, "zero_net_notice": True},
                ],
                "delivery_status": {"$in": ["not_sent", "delivery_failed", None]},
            },
            sort=[("created_at", 1), ("invoice_id", 1)],
            limit=limit,
        )
        return [self._invoice_from_doc(doc) async for doc in cursor]

    async def list_overdue_invoices(
        self,
        *,
        due_before: date,
        due_on_or_after: date | None = None,
        after: tuple[date, str] | None = None,
        limit: int = 200,
    ) -> list[LedgerInvoice]:
        """Collectable invoices whose due date is strictly before ``due_before``.

        Feeds the automated late-fee pass (issue #552). ``due_date`` is stored
        as a UTC-midnight datetime (see ``_mongo_doc`` at the foot of this
        module), so the
        boundary is compared as one too rather than as a ``date``, which BSON
        cannot order against a stored datetime.

        Oldest-first, one page per call. The pass skips rows that already
        carry a fee only after fetching them, so it walks pages with ``after``
        (the last row's ``(due_date, invoice_id)``). Without the cursor every
        tick re-read the same oldest page and newer invoices starved.
        """
        due_date_filter: dict[str, Any] = {"$lt": _utc_midnight(due_before)}
        if due_on_or_after is not None:
            due_date_filter["$gte"] = _utc_midnight(due_on_or_after)
        query: dict[str, Any] = {
            "academy_id": current_academy_id(),
            "status": {"$in": ["open", "partially_paid"]},
            "balance_due_cents": {"$gt": 0},
            "due_date": due_date_filter,
        }
        if after is not None:
            after_due = _utc_midnight(after[0])
            query["$or"] = [
                {"due_date": {"$gt": after_due}},
                {"due_date": after_due, "invoice_id": {"$gt": after[1]}},
            ]
        cursor = self.collection.find(
            query,
            sort=[("due_date", 1), ("invoice_id", 1)],
            limit=limit,
        )
        return [self._invoice_from_doc(doc) async for doc in cursor]

    async def get_payment_by_stripe_payment_intent_id(
        self, stripe_payment_intent_id: str
    ) -> LedgerPayment | None:
        doc = await self.ledger_payments.find_one(
            {
                "academy_id": current_academy_id(),
                "stripe_payment_intent_id": stripe_payment_intent_id,
            }
        )
        return self._payment_from_doc(doc) if doc else None

    async def arm_legacy_checkout_payment(
        self, payment_id: str, *, paid_at: datetime, now: datetime
    ) -> LedgerPayment | None:
        """Make an unallocated registration checkout row allocatable.

        A checkout written through the legacy payment repository lands here
        as ``payment_origin: legacy_payment`` with ``unapplied_amount_cents``
        0, so nothing could ever be allocated from it. Sets the unapplied
        balance to the charged amount, once: only a succeeded, unrefunded row
        still at 0 matches, and the caller has checked it has no allocations.
        Returns the row as it now stands (None if it is not such a row).
        """
        academy_id = current_academy_id()
        await self.ledger_payments.update_one(
            {
                "academy_id": academy_id,
                "payment_id": payment_id,
                "payment_origin": "legacy_payment",
                "status": "succeeded",
                "refunded_cents": {"$in": [0, None]},
                "unapplied_amount_cents": 0,
            },
            [
                {
                    "$set": {
                        "unapplied_amount_cents": "$amount_cents",
                        "payment_method": {"$ifNull": ["$payment_method", "stripe_checkout"]},
                        "paid_at": {"$ifNull": ["$paid_at", paid_at]},
                        "updated_at": now,
                    }
                }
            ],
        )
        doc = await self.ledger_payments.find_one(
            {
                "academy_id": academy_id,
                "payment_id": payment_id,
                "payment_origin": "legacy_payment",
            }
        )
        return self._payment_from_doc(doc) if doc else None

    async def record_refund_failure(
        self,
        *,
        stripe_payment_intent_id: str,
        refund_id: str,
        reason: str,
        amount_cents: int,
        failed_at: datetime,
    ) -> bool:
        """A refund Stripe could not deliver: the money went back to the Stripe
        balance and the parent was never paid (A4-8). Keyed by refund id, so a
        redelivered event rewrites the same entry."""
        result = await self.ledger_payments.update_one(
            {
                "academy_id": current_academy_id(),
                "stripe_payment_intent_id": stripe_payment_intent_id,
            },
            {
                "$set": {
                    f"refund_failures.{refund_id}": {
                        "refund_id": refund_id,
                        "reason": reason,
                        "amount_cents": amount_cents,
                        "failed_at": failed_at,
                    }
                }
            },
        )
        return bool(getattr(result, "matched_count", 0))

    async def list_refund_failures(self, *, limit: int = 20) -> dict[str, Any]:
        """Failed refunds for the Billing Health panel: count plus newest rows."""
        query = {"academy_id": current_academy_id(), "refund_failures": {"$exists": True}}
        count = await self.ledger_payments.count_documents(query)
        rows: list[dict[str, Any]] = []
        async for doc in self.ledger_payments.find(query).limit(limit):
            for failure in (doc.get("refund_failures") or {}).values():
                rows.append(
                    {
                        "payment_id": str(doc.get("payment_id") or ""),
                        "parent_id": str(doc.get("parent_id") or ""),
                        "currency": str(doc.get("currency") or "usd"),
                        **failure,
                    }
                )
        rows.sort(key=lambda row: row.get("failed_at") or datetime.min, reverse=True)
        return {"count": count, "rows": rows[:limit], "truncated": count > limit}

    async def sum_stripe_settled_cents(self, *, since: datetime) -> int:
        """Succeeded Stripe payments (card or ACH) settled since ``since``, in
        cents, for the academy in scope. The upgrade instrumentation's
        "Stripe volume" number (AI strategy Phase 2, A2)."""
        pipeline = [
            {
                "$match": {
                    "academy_id": current_academy_id(),
                    "status": "succeeded",
                    "stripe_payment_intent_id": {"$type": "string"},
                    "paid_at": {"$gte": since},
                }
            },
            {"$group": {"_id": None, "total": {"$sum": "$amount_cents"}}},
        ]
        async for row in self.ledger_payments.aggregate(pipeline):
            return int(row.get("total") or 0)
        return 0

    async def get_payment_allocation_by_idempotency_key(
        self, idempotency_key: str
    ) -> PaymentAllocation | None:
        doc = await self._db["payment_allocations"].find_one(
            {
                "academy_id": current_academy_id(),
                "idempotency_key": idempotency_key,
            }
        )
        return self._allocation_from_doc(doc) if doc else None

    async def record_payment(
        self,
        payment: LedgerPayment,
        *,
        idempotency_key: str,
    ) -> LedgerPayment:
        academy_id = current_academy_id()
        existing = await self.ledger_payments.find_one(
            {"academy_id": academy_id, "ledger_idempotency_key": idempotency_key}
        )
        if existing is not None:
            if (
                existing.get("application_fee_cents") is None
                and payment.application_fee_cents is not None
            ):
                # A replay that knows the fee (the webhook, after a sync
                # producer wrote the row without it) fills the blank once; a
                # recorded fee is never overwritten.
                existing = (
                    await self.ledger_payments.find_one_and_update(
                        {
                            "academy_id": academy_id,
                            "ledger_idempotency_key": idempotency_key,
                            "application_fee_cents": None,
                        },
                        {"$set": {"application_fee_cents": payment.application_fee_cents}},
                        return_document=ReturnDocument.AFTER,
                    )
                    or existing
                )
            return self._payment_from_doc(existing)

        doc = _mongo_doc(payment)
        if doc.get("stripe_account_id") is None:
            # Platform payment (house academy / legacy destination charge):
            # the row keeps exactly the shape it always had.
            doc.pop("stripe_account_id", None)
        doc["ledger_idempotency_key"] = idempotency_key
        try:
            await self.ledger_payments.insert_one(
                {**{k: v for k, v in doc.items() if k != "academy_id"}, "academy_id": academy_id}
            )
        except DuplicateKeyError:
            # Lost a concurrent race on idempotency_key — return the winner's record.
            winner = await self.ledger_payments.find_one(
                {"academy_id": academy_id, "ledger_idempotency_key": idempotency_key}
            )
            if winner is not None:
                return self._payment_from_doc(winner)
            raise  # Collision on payment_id unique index — genuine duplicate, re-raise.
        stored = await self.ledger_payments.find_one(
            {"academy_id": academy_id, "payment_id": payment.payment_id}
        )
        if stored is None:
            raise ValueError("payment insert failed")
        return self._payment_from_doc(stored)

    async def mark_payment_refunded(
        self,
        payment_id: str,
        *,
        refunded_cents: int,
        status: str,
        updated_at: datetime,
    ) -> LedgerPayment:
        academy_id = current_academy_id()
        current = await self.ledger_payments.find_one(
            {"academy_id": academy_id, "payment_id": payment_id}
        )
        if current is None:
            raise ValueError("ledger payment not found for refund")
        updated = await self._set_refunded(
            academy_id, current, refunded_cents=refunded_cents, status=status, updated_at=updated_at
        )
        if updated is None:
            raise ValueError("ledger payment not found for refund")
        return updated

    async def apply_payment_return(
        self,
        payment_id: str,
        *,
        amount_cents: int,
        source_key: str | None,
        updated_at: datetime,
    ) -> tuple[LedgerPayment, bool]:
        """Take returned money off a payment without ever lowering or doubling it.

        ``source_key=None`` means ``amount_cents`` is Stripe's cumulative
        ``charge.amount_refunded``: it replaces the charge's share of the total.
        A keyed source (a dispute, a payment-intent return) is NOT cumulative: it
        adds once per key, remembered in ``return_sources`` in the same write.
        Returns the payment and whether the total moved."""
        academy_id = current_academy_id()
        current = await self.ledger_payments.find_one(
            {"academy_id": academy_id, "payment_id": payment_id}
        )
        if current is None:
            raise ValueError("ledger payment not found for return")
        total = int(current.get("amount_cents") or 0)
        before = int(current.get("refunded_cents") or 0)
        sources: dict[str, int] = dict(current.get("return_sources") or {})
        if source_key is not None and source_key in sources:
            return self._payment_from_doc(current), False
        keyed = sum(sources.values())
        if source_key is None:
            refunded = min(total, max(before - keyed, amount_cents) + keyed)
        else:
            refunded = min(total, before + amount_cents)
        if refunded == before and source_key is None:
            return self._payment_from_doc(current), False
        # Compare-and-set on the total (and the key) so two returns racing on
        # one payment cannot drop either; the loser raises and the webhook retries.
        updated = await self._set_refunded(
            academy_id,
            current,
            refunded_cents=refunded,
            status="refunded" if refunded >= total else "partially_refunded",
            updated_at=updated_at,
            match={"refunded_cents": current.get("refunded_cents")}
            | ({f"return_sources.{source_key}": {"$exists": False}} if source_key else {}),
            extra_set={f"return_sources.{source_key}": amount_cents} if source_key else {},
        )
        if updated is None:
            raise ValueError("ledger payment changed during a return; retry")
        return updated, refunded != before

    async def _set_refunded(
        self,
        academy_id: str,
        current: dict[str, Any],
        *,
        refunded_cents: int,
        status: str,
        updated_at: datetime,
        match: dict[str, Any] | None = None,
        extra_set: dict[str, Any] | None = None,
    ) -> LedgerPayment | None:
        payment_id = str(current["payment_id"])
        # Refunded money is no longer spendable. Clear it in the same write as the
        # refunded status: a replay skips refunded payments, so a crash between two
        # writes would leave returned money spendable for good.
        unapplied, over_allocated = await self._compute_unapplied(
            academy_id=academy_id,
            payment_id=payment_id,
            amount_cents=int(current.get("amount_cents") or 0),
            refunded_cents=refunded_cents,
        )
        updated = await self.ledger_payments.find_one_and_update(
            {"academy_id": academy_id, "payment_id": payment_id, **(match or {})},
            {
                "$set": {
                    "refunded_cents": refunded_cents,
                    "status": status,
                    "unapplied_amount_cents": unapplied,
                    "over_allocated_cents": over_allocated,
                    "updated_at": updated_at,
                    **(extra_set or {}),
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            return None
        # Recompute once more in case an allocation landed between the read and the write.
        await self._repair_payment_after_allocation_change(
            academy_id=academy_id, payment_id=payment_id, now=updated_at
        )
        repaired = await self.ledger_payments.find_one(
            {"academy_id": academy_id, "payment_id": payment_id}
        )
        return self._payment_from_doc(repaired or updated)

    async def record_payment_attempt(
        self,
        *,
        invoice_id: str,
        parent_id: str,
        amount_cents: int,
        currency: str,
        status: str,
        stripe_payment_intent_id: str | None,
        stripe_checkout_session_id: str | None,
        failure_code: str | None,
        failure_message: str | None,
        idempotency_key: str,
        created_by_event_id: str | None = None,
    ) -> dict[str, Any]:
        academy_id = current_academy_id()
        existing = await self._db["payment_attempts"].find_one(
            {"academy_id": academy_id, "idempotency_key": idempotency_key}
        )
        if existing is not None:
            return {k: v for k, v in existing.items() if k != "_id"}

        now = self._clock()
        doc = {
            "attempt_id": f"attempt-{idempotency_key}",
            "academy_id": academy_id,
            "invoice_id": invoice_id,
            "parent_id": parent_id,
            "amount_cents": amount_cents,
            "currency": currency,
            "status": status,
            "stripe_payment_intent_id": stripe_payment_intent_id,
            "stripe_checkout_session_id": stripe_checkout_session_id,
            "failure_code": failure_code,
            "failure_message": failure_message,
            "idempotency_key": idempotency_key,
            "created_by_event_id": created_by_event_id,
            "created_at": now,
            "updated_at": now,
        }
        try:
            await self._db["payment_attempts"].insert_one(doc)
        except DuplicateKeyError:
            winner = await self._db["payment_attempts"].find_one(
                {"academy_id": academy_id, "idempotency_key": idempotency_key}
            )
            if winner is not None:
                return {k: v for k, v in winner.items() if k != "_id"}
            raise
        return doc

    async def list_payment_attempts(self, invoice_id: str) -> list[dict[str, Any]]:
        """Return all payment attempts for one invoice, newest first (tenant-scoped)."""
        academy_id = current_academy_id()
        cursor = (
            self._db["payment_attempts"]
            .find({"academy_id": academy_id, "invoice_id": invoice_id})
            .sort("created_at", -1)
        )
        return [{k: v for k, v in doc.items() if k != "_id"} async for doc in cursor]

    async def list_open_failed_attempts(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """One row per unpaid invoice whose latest payment attempt failed.

        Includes invoices with status ``open``/``partially_paid`` whose most
        recent attempt is ``failed`` or ``requires_action``. Paid/void invoices
        and invoices whose latest attempt succeeded are excluded. Newest failed
        attempt first. Single aggregation (no per-invoice round-trips), capped
        at ``limit`` rows like the other admin list reads in this module.

        Pay-link mint failures (issue #426) are excluded **before** the group,
        not after: this list drives a Retry button that fires an off-session
        card charge, which is the wrong remedy for a broken pay link and may
        target a parent with no saved card. Filtering before the group also
        keeps a later mint failure from masking a genuine ``card_declined`` as
        the invoice's ``latest_decline_code``. Mint failures get their own
        admin surface in issue #432.
        """
        academy_id = current_academy_id()
        pipeline: list[dict[str, Any]] = [
            {"$match": exclude_non_charge_attempts({"academy_id": academy_id})},
            {"$sort": {"created_at": -1}},
            {
                "$group": {
                    "_id": "$invoice_id",
                    "latest_status": {"$first": "$status"},
                    "latest_attempt_at": {"$first": "$created_at"},
                    "latest_decline_code": {"$first": "$failure_code"},
                    "attempt_count": {"$sum": 1},
                }
            },
            {"$match": {"latest_status": {"$in": ["failed", "requires_action"]}}},
            {
                "$lookup": {
                    "from": self.collection_name,
                    "localField": "_id",
                    "foreignField": "invoice_id",
                    "as": "invoice",
                }
            },
            {"$unwind": "$invoice"},
            {
                "$match": {
                    "invoice.academy_id": academy_id,
                    "invoice.status": {"$in": ["open", "partially_paid"]},
                }
            },
            {"$sort": {"latest_attempt_at": -1}},
            {"$limit": max(1, int(limit))},
        ]
        rows: list[dict[str, Any]] = []
        async for doc in self._db["payment_attempts"].aggregate(pipeline):
            inv = doc.get("invoice") or {}
            invoice_id = str(inv.get("invoice_id") or "")
            if not invoice_id:
                continue
            rows.append(
                {
                    "invoice_id": invoice_id,
                    "parent_id": str(inv.get("parent_id") or ""),
                    "period": str(inv.get("period") or ""),
                    "total_cents": int(inv.get("total_cents", 0)),
                    "balance_due_cents": int(inv.get("balance_due_cents", 0)),
                    "currency": str(inv.get("currency", "usd")),
                    "latest_attempt_at": doc.get("latest_attempt_at"),
                    "latest_decline_code": doc.get("latest_decline_code"),
                    "attempt_count": int(doc.get("attempt_count", 0)),
                }
            )
        return rows

    async def list_unmatched_invoices(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """Open/partially_paid invoices with no payment allocation yet.

        These are the legacy/migrated invoices whose historical Stripe payments
        carry no app metadata, so the reconciler can never auto-match them. They
        are the input to the human-reviewed match queue (issue #242 WI-3). An
        invoice with any ``payment_allocations`` row is considered matched and
        excluded. Newest invoice first. Single aggregation (no per-invoice
        round-trips), capped at ``limit`` rows like the other admin list reads
        in this module.
        """
        academy_id = current_academy_id()
        pipeline: list[dict[str, Any]] = [
            {
                "$match": {
                    "academy_id": academy_id,
                    "status": {"$in": ["open", "partially_paid"]},
                }
            },
            {"$sort": {"created_at": -1}},
            {
                "$lookup": {
                    "from": "payment_allocations",
                    "localField": "invoice_id",
                    "foreignField": "invoice_id",
                    "as": "allocations",
                }
            },
            {"$match": {"allocations": {"$not": {"$elemMatch": {"academy_id": academy_id}}}}},
            {"$limit": max(1, int(limit))},
        ]
        rows: list[dict[str, Any]] = []
        async for inv in self.collection.aggregate(pipeline):
            invoice_id = str(inv.get("invoice_id") or "")
            if not invoice_id:
                continue
            rows.append(
                {
                    "invoice_id": invoice_id,
                    "parent_id": str(inv.get("parent_id") or ""),
                    "period": str(inv.get("period") or ""),
                    "status": str(inv.get("status") or "open"),
                    "total_cents": int(inv.get("total_cents", 0)),
                    "balance_due_cents": int(inv.get("balance_due_cents", 0)),
                    "currency": str(inv.get("currency", "usd")),
                    "due_date": inv.get("due_date"),
                    "created_at": inv.get("created_at"),
                    "stripe_invoice_id": inv.get("stripe_invoice_id"),
                }
            )
        return rows

    async def allocate_payment(
        self,
        *,
        payment_id: str,
        invoice_id: str,
        amount_cents: int,
        idempotency_key: str,
    ) -> LedgerAllocationResult:
        academy_id = current_academy_id()
        # Bounded: each pass either returns, or saw the key's claim vanish
        # (its owner rolled back) and tries to claim it afresh.
        for _ in range(3):
            existing = await self._db["payment_allocations"].find_one(
                {"academy_id": academy_id, "idempotency_key": idempotency_key}
            )
            if existing is not None:
                settled = await self._await_settled_allocation(existing)
                if settled is None:
                    continue
                return await self._existing_allocation_result(settled)
            claimed = await self._claim_and_apply_allocation(
                academy_id=academy_id,
                payment_id=payment_id,
                invoice_id=invoice_id,
                amount_cents=amount_cents,
                idempotency_key=idempotency_key,
            )
            if claimed is not None:
                return claimed
        raise ValueError("allocation claim kept changing; retry")

    async def _claim_and_apply_allocation(
        self,
        *,
        academy_id: str,
        payment_id: str,
        invoice_id: str,
        amount_cents: int,
        idempotency_key: str,
    ) -> LedgerAllocationResult | None:
        """Claim ``idempotency_key`` and apply the allocation it names.

        Returns ``None`` when another caller holds the claim (the caller loops
        back and waits on that claim instead).
        """
        invoice_doc = await self._find_one({"invoice_id": invoice_id})
        payment_doc = await self.ledger_payments.find_one(
            {"academy_id": academy_id, "payment_id": payment_id}
        )
        if invoice_doc is None:
            raise ValueError("invoice not found")
        if payment_doc is None:
            raise ValueError("payment not found")

        lines = [
            self._line_from_doc(doc)
            async for doc in self._db["invoice_lines"].find(
                {"academy_id": academy_id, "invoice_id": invoice_id}
            )
        ]
        try:
            result = allocate_payment_to_invoice(
                invoice=self._invoice_from_doc(invoice_doc),
                payment=self._payment_from_doc(payment_doc),
                lines=lines,
                requested_amount_cents=amount_cents,
                allocation_id=str(new_ulid()),
                now=self._clock(),
            )
        except ValueError:
            # A same-key caller may have claimed and committed between our
            # find_one and the snapshot reads above, spending the balance we
            # were about to compute against (#931). Replay its claim instead
            # of failing; a genuine "nothing payable" still raises.
            if await self._db["payment_allocations"].find_one(
                {"academy_id": academy_id, "idempotency_key": idempotency_key}
            ):
                return None
            raise
        allocation_doc = _mongo_doc(result.allocation)
        allocation_doc["idempotency_key"] = idempotency_key
        # The unique (academy_id, idempotency_key) index (0091) makes this
        # insert the claim. The row stays PENDING until this caller's guarded
        # writes below have landed; a same-key loser must not repair around it
        # meanwhile (#931), see ``_await_settled_allocation``.
        allocation_doc["allocation_state"] = _ALLOCATION_PENDING
        allocation_doc["claimed_at"] = self._clock()
        try:
            await self._db["payment_allocations"].insert_one(allocation_doc)
        except DuplicateKeyError:
            return None
        # ------------------------------------------------------------------
        # Write ordering (#518): DEBIT THE PAYMENT FIRST, then post the invoice.
        #
        # ``result`` was computed from the ``payment_doc`` snapshot read above.
        # A concurrent allocator (webhook worker vs. admin legacy match vs.
        # reconciler — each under its own idempotency key) can consume the same
        # unapplied balance between that read and this write, so the payment
        # side needs the same conditional-write treatment the invoice side
        # already had. A plain ``$set`` from the stale snapshot let both writers
        # spend the same money.
        #
        # The payment's unapplied balance is the scarce resource, so it is
        # reserved before any invoice is marked paid. If the process dies
        # between the two writes the ledger is left with the funds RESERVED but
        # the invoice not yet posted: conservative (the money cannot be spent a
        # second time), and self-healing, because the repair paths re-derive
        # both the invoice balance and the unapplied balance from the
        # authoritative allocation rows. The opposite order would leave an
        # invoice marked paid while the payment still advertises the funds as
        # available — i.e. it would leave the double-spend window open exactly
        # where a human is least likely to look.
        #
        # The overpayment credit is minted BEFORE the debit for the same reason
        # the allocation row is: from the moment a row is visible to a
        # concurrent repair, that repair derives the balance as
        # ``amount - allocated - credits``. A row visible without its credit
        # makes the repair compute an inflated balance and ``$set`` phantom
        # funds that a later allocation can legitimately spend. Row and credit
        # therefore become visible together, ahead of the write that consumes
        # them, and ``_rollback_pending_allocation`` removes both if the
        # allocation does not land.
        # ------------------------------------------------------------------
        if result.overpayment_credit is not None:
            existing_credit = await self._db["account_credit_ledger"].find_one(
                {
                    "academy_id": academy_id,
                    "source_type": "OVERPAYMENT",
                    "source_id": result.allocation.allocation_id,
                }
            )
            if existing_credit is None:
                await self._db["account_credit_ledger"].insert_one(
                    _mongo_doc(result.overpayment_credit)
                )
        snapshot_unapplied = int(payment_doc.get("unapplied_amount_cents", 0))
        consumed_cents = snapshot_unapplied - result.payment.unapplied_amount_cents
        payment_update = await self.ledger_payments.update_one(
            {
                "academy_id": academy_id,
                "payment_id": payment_id,
                "unapplied_amount_cents": {"$gte": consumed_cents},
            },
            {
                "$inc": {"unapplied_amount_cents": -consumed_cents},
                "$set": {"updated_at": result.payment.updated_at},
            },
        )
        if getattr(payment_update, "matched_count", 0) != 1:
            taken_over = await self._rollback_pending_allocation(
                academy_id=academy_id,
                payment_id=payment_id,
                invoice_id=invoice_id,
                allocation_id=result.allocation.allocation_id,
                idempotency_key=idempotency_key,
            )
            if taken_over is not None:
                return await self._existing_allocation_result(taken_over)
            raise ValueError("payment funds changed during allocation; retry")
        invoice_update = await self.collection.update_one(
            {
                "academy_id": academy_id,
                "invoice_id": invoice_id,
                "status": invoice_doc.get("status"),
                "balance_due_cents": invoice_doc.get("balance_due_cents"),
            },
            {
                "$set": {
                    "balance_due_cents": result.invoice.balance_due_cents,
                    "status": result.invoice.status,
                    "updated_at": result.invoice.updated_at,
                }
            },
        )
        if getattr(invoice_update, "matched_count", 0) != 1:
            # The debit landed but the invoice was never posted, so the reserved
            # funds have to go back. Re-derive rather than ``$inc`` them back:
            # see ``_rollback_pending_allocation``.
            taken_over = await self._rollback_pending_allocation(
                academy_id=academy_id,
                payment_id=payment_id,
                invoice_id=invoice_id,
                allocation_id=result.allocation.allocation_id,
                idempotency_key=idempotency_key,
            )
            if taken_over is not None:
                return await self._existing_allocation_result(taken_over)
            raise ValueError("invoice changed during allocation; retry")
        # Both guarded writes landed: publish the claim. A miss means a
        # lease-expired takeover committed it first, which is equally final.
        await self._db["payment_allocations"].update_one(
            {
                "academy_id": academy_id,
                "allocation_id": result.allocation.allocation_id,
                "idempotency_key": idempotency_key,
                "allocation_state": _ALLOCATION_PENDING,
            },
            {"$set": {"allocation_state": _ALLOCATION_COMMITTED}},
        )
        stored_allocation = await self._db["payment_allocations"].find_one(
            {"academy_id": academy_id, "idempotency_key": idempotency_key}
        )
        if stored_allocation is None:
            raise ValueError("allocation insert failed")
        return await self._existing_allocation_result(stored_allocation)

    async def reverse_payment_allocation(
        self,
        *,
        allocation_idempotency_key: str,
        reversal_idempotency_key: str,
        reason: str,
        return_code: str | None,
        reversed_at: datetime,
    ) -> dict[str, Any] | None:
        academy_id = current_academy_id()
        reversals = self._db["payment_allocation_reversals"]
        existing = await reversals.find_one(
            {"academy_id": academy_id, "idempotency_key": reversal_idempotency_key}
        )
        allocation_doc = await self._db["payment_allocations"].find_one(
            {"academy_id": academy_id, "idempotency_key": allocation_idempotency_key}
        )
        if allocation_doc is None:
            if existing is not None:
                await self._repair_reversed(
                    academy_id=academy_id, reversal=existing, reason=reason, now=reversed_at
                )
                return {k: v for k, v in existing.items() if k != "_id"}
            return None

        if existing is None:
            reversal_doc = {
                "reversal_id": str(new_ulid()),
                "academy_id": academy_id,
                "allocation_id": str(allocation_doc["allocation_id"]),
                "payment_id": str(allocation_doc["payment_id"]),
                "invoice_id": str(allocation_doc["invoice_id"]),
                "amount_cents": int(allocation_doc.get("amount_cents") or 0),
                "reason": reason,
                "return_code": return_code,
                "idempotency_key": reversal_idempotency_key,
                "created_at": reversed_at,
            }
            try:
                await reversals.insert_one(reversal_doc)
            except DuplicateKeyError:
                winner = await reversals.find_one(
                    {"academy_id": academy_id, "idempotency_key": reversal_idempotency_key}
                )
                if winner is not None:
                    reversal_doc = {k: v for k, v in winner.items() if k != "_id"}
                else:
                    raise
        else:
            reversal_doc = {k: v for k, v in existing.items() if k != "_id"}

        await self._void_overpayment_credit_for_allocation(
            academy_id=academy_id,
            allocation_id=str(allocation_doc["allocation_id"]),
            reason=reason,
            now=reversed_at,
        )
        await self._db["payment_allocations"].delete_one(
            {
                "academy_id": academy_id,
                "allocation_id": allocation_doc["allocation_id"],
                "idempotency_key": allocation_idempotency_key,
            }
        )
        await self._repair_invoice_after_allocation_change(
            academy_id=academy_id,
            invoice_id=str(allocation_doc["invoice_id"]),
            now=reversed_at,
        )
        await self._repair_payment_after_allocation_change(
            academy_id=academy_id,
            payment_id=str(allocation_doc["payment_id"]),
            now=reversed_at,
        )
        return reversal_doc

    async def void_payment(
        self,
        payment_id: str,
        *,
        reason: str,
        voided_by: str | None,
        now: datetime,
    ) -> LedgerPayment:
        """Soft-void a payment and give back every invoice it had settled (#619).

        Order matters. The allocations are reversed FIRST, through the same
        ``reverse_payment_allocation`` an ACH return uses: it writes a
        ``payment_allocation_reversals`` row (the audit trail), removes the
        allocation, and re-derives both the invoice balance and the payment's
        unapplied funds from the rows that survive. Only then is the payment
        stamped ``voided``. A crash between the two therefore leaves a payment
        that still LOOKS live with its money given back — visible and
        re-runnable — rather than a voided payment still holding an invoice
        hostage, which nothing would ever notice.

        The domain check runs before any write, so a Stripe-settled payment is
        refused with its allocations untouched.
        """
        academy_id = current_academy_id()
        doc = await self.ledger_payments.find_one(
            {"academy_id": academy_id, "payment_id": payment_id}
        )
        if doc is None:
            raise ValueError("ledger payment not found")
        # Raises for an already-voided row or settled Stripe funds.
        apply_void_payment_rules(
            self._payment_from_doc(doc), reason=reason, voided_by=voided_by, now=now
        )

        allocation_docs = [
            allocation
            async for allocation in self._db["payment_allocations"].find(
                {"academy_id": academy_id, "payment_id": payment_id}
            )
        ]
        # Every refusal runs before the first reversal, so a refused void
        # leaves the payment exactly as it was.
        if any(not allocation.get("idempotency_key") for allocation in allocation_docs):
            # Pre-0130 rows carry no idempotency key, which is the handle
            # reverse_payment_allocation reverses by. Refuse rather than
            # void a payment whose invoice would stay wrongly settled.
            raise ValueError("payment has an un-reversible legacy allocation; reconcile first")
        spent = await self._spent_overpayment_credit_cents(
            academy_id=academy_id,
            allocation_ids=[str(a["allocation_id"]) for a in allocation_docs],
        )
        if spent > 0:
            # Voiding would cancel the credit but cannot take back what it
            # already paid, so the family would keep $spent of value for free.
            raise ValueError(
                f"${spent / 100:.2f} of the account credit this payment created was "
                "already used on another invoice; undo that first"
            )
        for allocation in allocation_docs:
            await self.reverse_payment_allocation(
                allocation_idempotency_key=str(allocation["idempotency_key"]),
                reversal_idempotency_key=f"void:{payment_id}:{allocation['allocation_id']}",
                reason=f"payment_voided:{reason}",
                return_code=None,
                reversed_at=now,
            )

        updated = await self.ledger_payments.find_one_and_update(
            {"academy_id": academy_id, "payment_id": payment_id, "status": {"$ne": "voided"}},
            {
                "$set": {
                    "status": "voided",
                    "void_reason": reason,
                    "voided_at": now,
                    "voided_by": voided_by,
                    "unapplied_amount_cents": 0,
                    "updated_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            raise ValueError("payment is already voided")
        return self._payment_from_doc(updated)

    async def sum_allocations_for_invoice(self, invoice_id: str) -> int:
        return await self._sum_allocations(academy_id=current_academy_id(), invoice_id=invoice_id)

    async def list_reversals_for_payment(self, payment_id: str) -> list[dict[str, Any]]:
        academy_id = current_academy_id()
        cursor = self._db["payment_allocation_reversals"].find(
            {"academy_id": academy_id, "payment_id": payment_id}, {"_id": 0}
        )
        return [doc async for doc in cursor]

    async def repair_after_reversal(
        self, *, reversal_idempotency_key: str, reason: str, reversed_at: datetime
    ) -> None:
        academy_id = current_academy_id()
        reversal = await self._db["payment_allocation_reversals"].find_one(
            {"academy_id": academy_id, "idempotency_key": reversal_idempotency_key}
        )
        if reversal is not None:
            await self._repair_reversed(
                academy_id=academy_id, reversal=reversal, reason=reason, now=reversed_at
            )

    async def _repair_reversed(
        self, *, academy_id: str, reversal: dict[str, Any], reason: str, now: datetime
    ) -> None:
        await self._void_overpayment_credit_for_allocation(
            academy_id=academy_id,
            allocation_id=str(reversal["allocation_id"]),
            reason=reason,
            now=now,
        )
        await self._repair_invoice_after_allocation_change(
            academy_id=academy_id, invoice_id=str(reversal["invoice_id"]), now=now
        )
        await self._repair_payment_after_allocation_change(
            academy_id=academy_id, payment_id=str(reversal["payment_id"]), now=now
        )

    async def list_allocations_for_payment(self, payment_id: str) -> list[PaymentAllocation]:
        academy_id = current_academy_id()
        cursor = (
            self._db["payment_allocations"]
            .find({"academy_id": academy_id, "payment_id": payment_id})
            .sort("created_at", 1)
        )
        return [self._allocation_from_doc(doc) async for doc in cursor]

    async def list_invoices_for_academy(self, limit: int = 100) -> list[dict[str, object]]:
        academy_id = current_academy_id()
        invoices = []
        async for inv_doc in self.collection.find(
            {"academy_id": academy_id},
            sort=[("created_at", -1)],
            limit=limit,
        ):
            inv_id = inv_doc.get("invoice_id")
            if inv_id is None:
                lines = []
            else:
                lines_cursor = self._db["invoice_lines"].find(
                    {"academy_id": academy_id, "invoice_id": inv_id}
                )
                lines = [doc async for doc in lines_cursor]
            invoices.append({"invoice": inv_doc, "lines": lines})
        return invoices

    async def get_lines_for_invoice(self, invoice_id: str) -> list[InvoiceLine]:
        academy_id = current_academy_id()
        cursor = self._db["invoice_lines"].find(
            {"academy_id": academy_id, "invoice_id": invoice_id}
        )
        return [self._line_from_doc(doc) async for doc in cursor]

    async def save_invoice(self, invoice: LedgerInvoice) -> LedgerInvoice:
        """Upsert invoice by invoice_id with optimistic concurrency.

        If the invoice already exists, the write is guarded on the in-memory ``version``
        token: a stale write (another writer already bumped the version) is rejected with a
        retryable error rather than silently clobbering the other writer's update. The
        version is incremented on every successful update. New invoices insert at their
        given version. Legacy docs missing a ``version`` field are treated as version 0.
        """
        academy_id = current_academy_id()
        expected_version = int(getattr(invoice, "version", 0) or 0)
        doc = _mongo_doc(invoice)
        set_fields = {k: v for k, v in doc.items() if k not in ("academy_id", "version")}
        # ``invoice_number`` is write-once: once a parent has been shown a
        # number it must never be taken away or changed. A caller holding an
        # invoice read *before* it was numbered (the send path reads, emails —
        # which lazily numbers legacy invoices — then records delivery) would
        # otherwise $set it back to null without tripping the version guard,
        # because clearing it does not change ``version``. Issue #659.
        if set_fields.get("invoice_number") is None:
            set_fields.pop("invoice_number", None)

        existing = await self.collection.find_one(
            {"academy_id": academy_id, "invoice_id": invoice.invoice_id},
            {"_id": 1},
        )
        if existing is None:
            await self.collection.update_one(
                {"academy_id": academy_id, "invoice_id": invoice.invoice_id},
                {"$set": {**set_fields, "version": expected_version}},
                upsert=True,
            )
            stored = await self.get_invoice(invoice.invoice_id)
            if stored is None:
                raise ValueError("invoice save failed")
            return stored
        else:
            # The $exists: False arm covers legacy docs that pre-date migration 0135
            # (which backfills version=0). It becomes a no-op once that migration runs
            # but is kept as a safe fallback for environments where migration order
            # cannot be strictly guaranteed.
            version_match: dict[str, object] = (
                {"$or": [{"version": 0}, {"version": {"$exists": False}}]}
                if expected_version == 0
                else {"version": expected_version}
            )
            result = await self.collection.update_one(
                {
                    "academy_id": academy_id,
                    "invoice_id": invoice.invoice_id,
                    **version_match,
                },
                {"$set": set_fields, "$inc": {"version": 1}},
            )
            if getattr(result, "matched_count", 0) != 1:
                raise ValueError(
                    f"invoice changed during save (stale version {expected_version}); retry"
                )
            return invoice.model_copy(update={"version": expected_version + 1})

    async def save_line(self, line: InvoiceLine) -> InvoiceLine:
        """Upsert line by line_id."""
        academy_id = current_academy_id()
        doc = _mongo_doc(line)
        await self._db["invoice_lines"].update_one(
            {"academy_id": academy_id, "line_id": line.line_id},
            {"$set": {k: v for k, v in doc.items() if k != "academy_id"}},
            upsert=True,
        )
        return line

    async def delete_invoice_line(self, *, invoice_id: str, line_id: str) -> bool:
        """Delete one invoice line within the current tenant scope."""
        result = await self._db["invoice_lines"].delete_one(
            {
                "academy_id": current_academy_id(),
                "invoice_id": invoice_id,
                "line_id": line_id,
            }
        )
        return result.deleted_count > 0

    async def list_invoices_for_parent(
        self, parent_id: str, *, limit: int = 100
    ) -> list[LedgerInvoice]:
        cursor = self._find_many(
            {"parent_id": parent_id},
            sort=[("created_at", -1)],
            limit=limit,
        )
        return [self._invoice_from_doc(doc) async for doc in cursor]

    async def list_invoices_for_parent_aliases(
        self, parent_ids: Sequence[str], *, limit: int = 100
    ) -> list[LedgerInvoice]:
        """Invoices stamped with ANY of one parent's ids, newest first (#932).

        One tenant-scoped equality query per id, each served by the
        ``(academy_id, parent_id, created_at)`` index, merged by ``invoice_id``.
        Deliberately never ``{"parent_id": {"$in": ...}}`` across an ``$or`` of
        fields (#878/#894). Callers pass ids of ONE parent (identity's
        ``resolve_parent_aliases``); this method does no authorization itself.
        """
        merged: dict[str, LedgerInvoice] = {}
        for parent_id in dict.fromkeys(pid for pid in parent_ids if pid):
            cursor = self._find_many(
                {"parent_id": parent_id},
                sort=[("created_at", -1)],
                limit=limit,
            )
            async for doc in cursor:
                invoice = self._invoice_from_doc(doc)
                merged.setdefault(invoice.invoice_id, invoice)
        rows = sorted(merged.values(), key=lambda inv: inv.invoice_id, reverse=True)
        rows.sort(key=lambda inv: _sort_instant(inv.created_at), reverse=True)
        return rows[:limit]

    async def list_invoices_for_student(
        self, student_id: str, *, limit: int = 100
    ) -> list[LedgerInvoice]:
        cursor = self._find_many(
            {"student_id": student_id},
            sort=[("created_at", -1)],
            limit=limit,
        )
        return [self._invoice_from_doc(doc) async for doc in cursor]

    async def list_payments_for_parent(
        self, parent_id: str, *, limit: int = 100
    ) -> list[LedgerPayment]:
        academy_id = current_academy_id()
        cursor = self._db["ledger_payments"].find(
            {"academy_id": academy_id, "parent_id": parent_id},
            sort=[("created_at", -1)],
            limit=limit,
        )
        return [self._payment_from_doc(doc) async for doc in cursor]

    async def outstanding_by_parent(self) -> dict[str, int]:
        """Sum of ``balance_due_cents`` across open invoices, grouped by parent.

        Feeds the Billing Setup admin page's per-parent outstanding-balance
        column and summary total.
        """
        pipeline = [
            {
                "$match": {
                    **self._scoped({}),
                    "status": {"$in": ["open", "partially_paid"]},
                    "balance_due_cents": {"$gt": 0},
                }
            },
            {"$group": {"_id": "$parent_id", "total": {"$sum": "$balance_due_cents"}}},
        ]
        totals: dict[str, int] = {}
        async for doc in self.collection.aggregate(pipeline):
            totals[str(doc["_id"])] = int(doc["total"])
        return totals

    async def billing_setup_by_parent(
        self, *, parent_id: str | None = None
    ) -> dict[str, dict[str, int | str | None]]:
        """Return aggregate balances and a stable, exact next charge target.

        The first invoice is selected after a deterministic oldest-first sort;
        the admin must echo its id and amount back before it can be charged.
        """
        match: dict[str, Any] = {
            **self._scoped({}),
            "status": {"$in": ["open", "partially_paid"]},
            "balance_due_cents": {"$gt": 0},
        }
        if parent_id is not None:
            match["parent_id"] = parent_id
        pipeline = [
            {"$match": match},
            {"$sort": {"created_at": 1, "invoice_id": 1}},
            {
                "$group": {
                    "_id": "$parent_id",
                    "outstanding_cents": {"$sum": "$balance_due_cents"},
                    "charge_invoice_id": {"$first": "$invoice_id"},
                    "charge_enrollment_id": {"$first": "$enrollment_id"},
                    "charge_amount_cents": {"$first": "$balance_due_cents"},
                }
            },
        ]
        rows: dict[str, dict[str, int | str | None]] = {}
        async for doc in self.collection.aggregate(pipeline):
            rows[str(doc["_id"])] = {
                "outstanding_cents": int(doc["outstanding_cents"]),
                "charge_invoice_id": str(doc["charge_invoice_id"]),
                "charge_enrollment_id": (
                    str(doc["charge_enrollment_id"]) if doc.get("charge_enrollment_id") else None
                ),
                "charge_amount_cents": int(doc["charge_amount_cents"]),
            }
        return rows

    async def _rollback_pending_allocation(
        self,
        *,
        academy_id: str,
        payment_id: str,
        invoice_id: str,
        allocation_id: str,
        idempotency_key: str,
    ) -> dict[str, object] | None:
        """Undo a half-applied allocation and RE-DERIVE the payment's balance.

        Only a still-PENDING claim is removed (#931). If a lease-expired
        takeover already committed this row, the allocation stands: nothing is
        deleted and the committed row is returned for the caller to report.
        Otherwise returns ``None`` after the rollback, having re-derived the
        invoice as well as the payment, since a concurrent repair may have
        posted the invoice on this row's behalf.

        Removes the allocation row and any overpayment credit minted alongside
        it, then recomputes ``unapplied_amount_cents`` from the rows that
        actually survive.

        Re-deriving rather than ``$inc``-ing the reserved amount back is what
        makes this safe. An allocation row is visible to concurrent readers from
        the moment it is inserted, and every repair path derives the balance as
        ``amount - refunded - allocated - credits``. So between the insert and
        the guarded debit, another writer's terminal repair can already have
        written the balance down *on this row's behalf*. If the debit then loses
        its CAS and we merely dropped the row, the money that repair deducted
        would be stranded: unspendable, with no flag and no error (the flag only
        catches over-allocation, never a deficit). Conversely, if no repair ran,
        a blind refund ``$inc`` would be right only by luck — and in the
        invoice-CAS branch it would double-refund whatever a repair had already
        restored, minting phantom funds. Recomputing from the surviving rows
        converges to the correct balance in every one of those interleavings.
        """
        deleted = await self._db["payment_allocations"].delete_one(
            {
                "academy_id": academy_id,
                "allocation_id": allocation_id,
                "idempotency_key": idempotency_key,
                "allocation_state": _ALLOCATION_PENDING,
            }
        )
        if getattr(deleted, "deleted_count", 0) != 1:
            survivor: dict[str, object] | None = await self._db["payment_allocations"].find_one(
                {
                    "academy_id": academy_id,
                    "allocation_id": allocation_id,
                    "idempotency_key": idempotency_key,
                }
            )
            if survivor is not None:
                return survivor
        await self._db["account_credit_ledger"].delete_one(
            {
                "academy_id": academy_id,
                "source_type": "OVERPAYMENT",
                "source_id": allocation_id,
            }
        )
        await self._repair_after_claim_removed(
            academy_id=academy_id, payment_id=payment_id, invoice_id=invoice_id
        )
        return None

    async def _repair_after_claim_removed(
        self, *, academy_id: str, payment_id: str, invoice_id: str
    ) -> None:
        """Re-derive the payment AND the invoice from the surviving rows.

        A removed claim row may already have been counted by a concurrent
        repair that posted its invoice; re-deriving only the payment (the
        pre-#931 behaviour) left that invoice paid with no allocation.
        """
        now = self._clock()
        await self._repair_payment_after_allocation_change(
            academy_id=academy_id, payment_id=payment_id, now=now
        )
        await self._repair_invoice_after_allocation_change(
            academy_id=academy_id, invoice_id=invoice_id, now=now
        )

    async def _await_settled_allocation(
        self, allocation_doc: dict[str, object]
    ) -> dict[str, object] | None:
        """Wait for a same-key claim to settle; never repair around a live one.

        Returns the row once it is committed (or predates #931), after taking
        it over if its owner abandoned it past the lease, or ``None`` if the
        owner rolled it back meanwhile (the caller then claims afresh).
        """
        academy_id = current_academy_id()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.allocation_claim_wait_seconds
        doc: dict[str, object] | None = allocation_doc
        while doc is not None:
            if doc.get("allocation_state") != _ALLOCATION_PENDING:
                return doc
            claimed_at = doc.get("claimed_at")
            if not isinstance(claimed_at, datetime) or (
                _as_utc(claimed_at) + self.allocation_claim_lease <= _as_utc(self._clock())
            ):
                return await self._take_over_abandoned_claim(doc)
            if loop.time() >= deadline:
                raise ValueError("allocation already in progress under this key; retry")
            await asyncio.sleep(self.allocation_claim_poll_seconds)
            doc = await self._db["payment_allocations"].find_one(
                {
                    "academy_id": academy_id,
                    "allocation_id": doc["allocation_id"],
                    "idempotency_key": doc["idempotency_key"],
                }
            )
        return None

    async def _take_over_abandoned_claim(
        self, allocation_doc: dict[str, object]
    ) -> dict[str, object] | None:
        """Heal a claim whose owner died after its insert, then commit it.

        The projection is re-derived from the allocation rows (the self-healing
        path the #518 write ordering relies on) and the claim is committed with
        a CAS on PENDING. If the owner turned out to be alive and rolled the
        row back meanwhile, the repair is re-run without it and ``None`` is
        returned so the caller claims afresh.
        """
        academy_id = current_academy_id()
        allocation = self._allocation_from_doc(allocation_doc)
        await self._repair_allocation_projection(allocation=allocation, academy_id=academy_id)
        ref = {
            "academy_id": academy_id,
            "allocation_id": allocation.allocation_id,
            "idempotency_key": allocation_doc["idempotency_key"],
        }
        await self._db["payment_allocations"].update_one(
            {**ref, "allocation_state": _ALLOCATION_PENDING},
            {"$set": {"allocation_state": _ALLOCATION_COMMITTED}},
        )
        committed: dict[str, object] | None = await self._db["payment_allocations"].find_one(ref)
        if committed is None:
            await self._repair_after_claim_removed(
                academy_id=academy_id,
                payment_id=allocation.payment_id,
                invoice_id=allocation.invoice_id,
            )
        return committed

    async def _existing_allocation_result(
        self, allocation_doc: dict[str, object]
    ) -> LedgerAllocationResult:
        academy_id = current_academy_id()
        allocation = self._allocation_from_doc(allocation_doc)
        invoice_doc, payment_doc = await self._repair_allocation_projection(
            allocation=allocation,
            academy_id=academy_id,
        )
        credit_doc = await self._db["account_credit_ledger"].find_one(
            {
                "academy_id": academy_id,
                "source_type": "OVERPAYMENT",
                "source_id": allocation.allocation_id,
            }
        )
        return LedgerAllocationResult(
            invoice=self._invoice_from_doc(invoice_doc),
            payment=self._payment_from_doc(payment_doc),
            allocation=allocation,
            overpayment_credit=self._credit_from_doc(credit_doc) if credit_doc else None,
        )

    def _resolve_unapplied(
        self,
        *,
        academy_id: str,
        payment_id: str,
        payment_amount_cents: int,
        refunded_cents: int,
        allocated_cents: int,
        overpayment_credit_cents: int,
    ) -> tuple[int, int]:
        """Recompute a payment's unapplied balance from its allocation rows.

        Returns ``(unapplied_cents, over_allocated_cents)``.

        The two numbers answer different questions and are deliberately derived
        from different formulas:

        * ``unapplied`` is spendable money: ``amount - refunded - allocated -
          credits``. Refunds reduce it, because refunded money is gone. It is
          floored at 0 — ``LedgerPayment`` declares the field ``ge=0``, so a
          negative value cannot round-trip through the domain model at all.
          (The Mongo validator in migration 0132 types the field as ``MONEY``
          without a minimum; the constraint that actually bites is pydantic's.)

        * ``over_allocated`` is the #518 double-spend signal:
          ``allocated + credits - amount``, floored at 0, and pointedly WITHOUT
          refunds. Allocations survive a refund by design (see
          ``_on_charge_refunded_ledger``: "the payment did happen"), so folding
          refunds in here would flag every refunded-but-allocated payment as a
          double-spend and bury the real ones. Applying more than the payment
          was ever worth, on the other hand, is impossible without the same
          funds having been spent twice — refund or no refund.

        Flooring ``unapplied`` alone was the old behaviour, and it made a
        double-spend indistinguishable from a fully-applied payment. The
        overflow is now surfaced instead: returned for the caller to persist as
        ``over_allocated_cents`` and logged at ERROR.
        """
        unapplied = max(
            0, payment_amount_cents - refunded_cents - allocated_cents - overpayment_credit_cents
        )
        over_allocated = max(0, allocated_cents + overpayment_credit_cents - payment_amount_cents)
        if over_allocated:
            log.error(
                "billing ledger over-allocation detected: academy=%s payment=%s "
                "amount_cents=%d refunded_cents=%d allocated_cents=%d "
                "overpayment_credit_cents=%d over_allocated_cents=%d — more money was "
                "applied than this payment was ever worth, so the same funds were spent "
                "more than once; unapplied_amount_cents is stored as 0 and the payment "
                "is flagged with over_allocated_cents for manual reconciliation. The "
                "flag is re-derived on every repair, so a value that appears while a "
                "concurrent allocation is still in flight clears itself once that "
                "allocation commits or rolls back; alert on the persisted field rather "
                "than on this line",
                academy_id,
                payment_id,
                payment_amount_cents,
                refunded_cents,
                allocated_cents,
                overpayment_credit_cents,
                over_allocated,
            )
        return unapplied, over_allocated

    async def _repair_allocation_projection(
        self,
        *,
        allocation: PaymentAllocation,
        academy_id: str,
    ) -> tuple[dict[str, object], dict[str, object]]:
        invoice_doc = await self._find_one({"invoice_id": allocation.invoice_id})
        payment_doc = await self.ledger_payments.find_one(
            {"academy_id": academy_id, "payment_id": allocation.payment_id}
        )
        if invoice_doc is None or payment_doc is None:
            raise ValueError("ledger allocation points to missing invoice or payment")

        allocated_to_invoice = await self._sum_allocations(
            academy_id=academy_id,
            invoice_id=allocation.invoice_id,
        )
        invoice_total = int(invoice_doc.get("total_cents", 0))
        repaired_balance = max(0, invoice_total - allocated_to_invoice)
        current_status = str(invoice_doc.get("status", "open"))
        if current_status == "void":
            repaired_status = current_status
        elif repaired_balance == 0:
            repaired_status = "paid"
        elif allocated_to_invoice > 0:
            repaired_status = "partially_paid"
        else:
            repaired_status = "open"

        allocated_from_payment = await self._sum_allocations(
            academy_id=academy_id,
            payment_id=allocation.payment_id,
        )
        overpayment_credit = await self._sum_overpayment_credits_for_payment(
            academy_id=academy_id,
            payment_id=allocation.payment_id,
        )
        payment_amount = int(payment_doc.get("amount_cents", 0))
        # Refunds must be subtracted here too. This ``$set`` is the last write
        # to ``unapplied_amount_cents`` on every allocate path, so ignoring
        # ``refunded_cents`` (the old behaviour) re-inflated the balance the
        # guarded debit had just reserved: on a partially refunded payment the
        # refunded money became allocatable again — a double-spend needing no
        # race at all — and it left the two repair paths permanently
        # disagreeing about the same payment.
        repaired_unapplied, over_allocated = self._resolve_unapplied(
            academy_id=academy_id,
            payment_id=allocation.payment_id,
            payment_amount_cents=payment_amount,
            refunded_cents=int(payment_doc.get("refunded_cents") or 0),
            allocated_cents=allocated_from_payment,
            overpayment_credit_cents=overpayment_credit,
        )

        invoice_stale = (
            int(invoice_doc.get("balance_due_cents", 0)) != repaired_balance
            or current_status != repaired_status
        )
        payment_stale = (
            int(payment_doc.get("unapplied_amount_cents", 0)) != repaired_unapplied
            or int(payment_doc.get("over_allocated_cents", 0) or 0) != over_allocated
        )
        if invoice_stale or payment_stale:
            now = self._clock()
            if invoice_stale:
                await self.collection.update_one(
                    {"academy_id": academy_id, "invoice_id": allocation.invoice_id},
                    {
                        "$set": {
                            "balance_due_cents": repaired_balance,
                            "status": repaired_status,
                            "updated_at": now,
                        }
                    },
                )
            if payment_stale:
                await self.ledger_payments.update_one(
                    {"academy_id": academy_id, "payment_id": allocation.payment_id},
                    {
                        "$set": {
                            "unapplied_amount_cents": repaired_unapplied,
                            "over_allocated_cents": over_allocated,
                            "updated_at": now,
                        }
                    },
                )

        repaired_invoice = await self._find_one({"invoice_id": allocation.invoice_id})
        repaired_payment = await self.ledger_payments.find_one(
            {"academy_id": academy_id, "payment_id": allocation.payment_id}
        )
        if repaired_invoice is None or repaired_payment is None:
            raise ValueError("ledger allocation repair failed")
        return repaired_invoice, repaired_payment

    async def _repair_invoice_after_allocation_change(
        self,
        *,
        academy_id: str,
        invoice_id: str,
        now: datetime,
    ) -> None:
        invoice_doc = await self._find_one({"invoice_id": invoice_id})
        if invoice_doc is None:
            raise ValueError("allocation reversal invoice not found")
        allocated_to_invoice = await self._sum_allocations(
            academy_id=academy_id,
            invoice_id=invoice_id,
        )
        total = int(invoice_doc.get("total_cents") or 0)
        balance = max(0, total - allocated_to_invoice)
        current_status = str(invoice_doc.get("status") or "open")
        if current_status == "void":
            status = "void"
        elif balance == 0:
            status = "paid"
        elif allocated_to_invoice > 0:
            status = "partially_paid"
        else:
            status = "open"
        await self.collection.update_one(
            {"academy_id": academy_id, "invoice_id": invoice_id},
            {"$set": {"balance_due_cents": balance, "status": status, "updated_at": now}},
        )

    async def _compute_unapplied(
        self, *, academy_id: str, payment_id: str, amount_cents: int, refunded_cents: int
    ) -> tuple[int, int]:
        allocated_from_payment = await self._sum_allocations(
            academy_id=academy_id,
            payment_id=payment_id,
        )
        overpayment_credit = await self._sum_overpayment_credits_for_payment(
            academy_id=academy_id,
            payment_id=payment_id,
        )
        return self._resolve_unapplied(
            academy_id=academy_id,
            payment_id=payment_id,
            payment_amount_cents=amount_cents,
            refunded_cents=refunded_cents,
            allocated_cents=allocated_from_payment,
            overpayment_credit_cents=overpayment_credit,
        )

    async def _repair_payment_after_allocation_change(
        self,
        *,
        academy_id: str,
        payment_id: str,
        now: datetime,
    ) -> None:
        payment_doc = await self.ledger_payments.find_one(
            {"academy_id": academy_id, "payment_id": payment_id}
        )
        if payment_doc is None:
            raise ValueError("allocation reversal payment not found")
        unapplied, over_allocated = await self._compute_unapplied(
            academy_id=academy_id,
            payment_id=payment_id,
            amount_cents=int(payment_doc.get("amount_cents") or 0),
            refunded_cents=int(payment_doc.get("refunded_cents") or 0),
        )
        await self.ledger_payments.update_one(
            {"academy_id": academy_id, "payment_id": payment_id},
            {
                "$set": {
                    "unapplied_amount_cents": unapplied,
                    "over_allocated_cents": over_allocated,
                    "updated_at": now,
                }
            },
        )

    async def _spent_overpayment_credit_cents(
        self, *, academy_id: str, allocation_ids: list[str]
    ) -> int:
        """Cents already applied from live OVERPAYMENT credits minted by these allocations."""
        if not allocation_ids:
            return 0
        spent = 0
        async for credit_doc in self._db["account_credit_ledger"].find(
            {
                "academy_id": academy_id,
                "source_type": "OVERPAYMENT",
                "source_id": {"$in": allocation_ids},
                "status": {"$ne": "VOIDED"},
            }
        ):
            amount = int(credit_doc.get("amount_cents") or 0)
            remaining = int(credit_doc.get("remaining_amount_cents") or 0)
            spent += max(amount - remaining, 0)
        return spent

    async def _void_overpayment_credit_for_allocation(
        self,
        *,
        academy_id: str,
        allocation_id: str,
        reason: str,
        now: datetime,
    ) -> None:
        """Void the OVERPAYMENT credit minted from a reversed allocation (#533).

        When an ACH debit is returned (R01/R10/...) the money is clawed back, so
        any account credit minted from that settlement must stop being spendable.
        Idempotent: an already-VOIDED credit is left untouched. If part of the
        credit was already applied to another invoice before the return arrived,
        that spent portion cannot be silently recovered here — it is logged for
        manual follow-up.
        """
        credits = self._db["account_credit_ledger"]
        credit_doc = await credits.find_one(
            {
                "academy_id": academy_id,
                "source_type": "OVERPAYMENT",
                "source_id": allocation_id,
            }
        )
        if credit_doc is None or str(credit_doc.get("status") or "") == "VOIDED":
            return
        amount = int(credit_doc.get("amount_cents") or 0)
        remaining = int(credit_doc.get("remaining_amount_cents") or 0)
        await credits.update_one(
            {
                "academy_id": academy_id,
                "credit_id": credit_doc["credit_id"],
                "status": {"$ne": "VOIDED"},
            },
            {
                "$set": {
                    "status": "VOIDED",
                    "remaining_amount_cents": 0,
                    "void_reason": f"allocation_reversed:{reason}",
                    "updated_at": now,
                }
            },
        )
        spent = amount - remaining
        if spent > 0:
            log.warning(
                "reverse_payment_allocation: voided overpayment credit %s but %d cents "
                "were already applied before the reversal (reason=%s allocation=%s); "
                "manual recovery required",
                credit_doc.get("credit_id"),
                spent,
                reason,
                allocation_id,
            )
        else:
            log.info(
                "reverse_payment_allocation: voided unspent overpayment credit %s "
                "(%d cents, reason=%s allocation=%s)",
                credit_doc.get("credit_id"),
                amount,
                reason,
                allocation_id,
            )

    async def _sum_allocations(
        self,
        *,
        academy_id: str,
        invoice_id: str | None = None,
        payment_id: str | None = None,
    ) -> int:
        query: dict[str, object] = {"academy_id": academy_id}
        if invoice_id is not None:
            query["invoice_id"] = invoice_id
        if payment_id is not None:
            query["payment_id"] = payment_id
        total = 0
        async for allocation_doc in self._db["payment_allocations"].find(query):
            total += int(allocation_doc.get("amount_cents", 0))
        return total

    async def _sum_overpayment_credits_for_payment(
        self,
        *,
        academy_id: str,
        payment_id: str,
    ) -> int:
        allocation_ids: list[str] = []
        async for allocation_doc in self._db["payment_allocations"].find(
            {"academy_id": academy_id, "payment_id": payment_id}
        ):
            allocation_ids.append(str(allocation_doc["allocation_id"]))
        if not allocation_ids:
            return 0

        total = 0
        async for credit_doc in self._db["account_credit_ledger"].find(
            {
                "academy_id": academy_id,
                "source_type": "OVERPAYMENT",
                "source_id": {"$in": allocation_ids},
            }
        ):
            total += int(credit_doc.get("amount_cents", 0))
        return total

    async def apply_invoice_refund(self, *, invoice_id: str, amount_cents: int) -> LedgerInvoice:
        """Record a refund against an invoice's ``refunded_cents`` — the single source of
        truth for invoice-level refunds. Uses the optimistic-concurrency guarded write so
        concurrent refunds cannot lose an increment. Replaces the raw ``$inc`` previously
        issued from the admin composition layer.

        Callers use this as the serialization point for refunds: claiming the invoice-level
        refund here (version-guarded) BEFORE issuing the irreversible Stripe refund means a
        concurrent second refund is rejected at ``save_invoice`` before it can double-spend.
        The cumulative refund can never exceed the invoice total.
        """
        if amount_cents <= 0:
            raise ValueError("refund amount must be positive")
        invoice = await self.get_invoice(invoice_id)
        if invoice is None:
            raise ValueError("invoice not found")
        if invoice.refunded_cents + amount_cents > invoice.total_cents:
            raise ValueError(
                f"refund {amount_cents} would exceed invoice total "
                f"{invoice.total_cents} (already refunded {invoice.refunded_cents})"
            )
        updated = invoice.model_copy(
            update={
                "refunded_cents": invoice.refunded_cents + amount_cents,
                "updated_at": self._clock(),
            }
        )
        saved = await self.save_invoice(updated)
        if saved.refunded_cents > 0:
            try:
                await self._ensure_ach_discount_reversal_credit_notes(saved)
            except Exception:
                await self.reverse_invoice_refund(invoice_id=invoice_id, amount_cents=amount_cents)
                raise
        return saved

    async def _ensure_ach_discount_reversal_credit_notes(self, invoice: LedgerInvoice) -> None:
        academy_id = current_academy_id()
        now = self._clock()
        async for line_doc in self._db["invoice_lines"].find(
            {
                "academy_id": academy_id,
                "invoice_id": invoice.invoice_id,
                "line_type": "ach_discount",
            }
        ):
            line_amount_cents = int(line_doc.get("amount_cents", 0))
            if line_amount_cents >= 0:
                continue
            line_id = str(line_doc["line_id"])
            if invoice.total_cents <= 0:
                continue
            # ADR-0013: the discount line is refunded proportionally. Floor keeps the
            # audit note conservative; a full refund yields the exact line amount.
            amount_cents = abs(line_amount_cents) * invoice.refunded_cents // invoice.total_cents
            if amount_cents == 0:
                await self._db["account_credit_ledger"].delete_many(
                    {
                        "academy_id": academy_id,
                        "source_type": "ACH_DISCOUNT_REVERSAL",
                        "source_id": line_id,
                    }
                )
                continue
            reversal = CreditLedgerEntry(
                credit_id=f"credit-ach-discount-reversal-{line_id}",
                academy_id=academy_id,
                parent_id=invoice.parent_id,
                student_id=invoice.student_id,
                enrollment_id=invoice.enrollment_id,
                invoice_id=invoice.invoice_id,
                type="CREDIT_VOIDED",
                status="VOIDED",
                amount_cents=amount_cents,
                remaining_amount_cents=0,
                currency=invoice.currency,
                reason=f"ACH discount reversal audit for invoice {invoice.invoice_id}",
                source_type="ACH_DISCOUNT_REVERSAL",
                source_id=line_id,
                created_at=now,
                updated_at=now,
            )
            reversal_doc = _mongo_doc(reversal)
            set_on_insert = {
                "credit_id": reversal_doc.pop("credit_id"),
                "created_at": reversal_doc.pop("created_at"),
            }
            reversal_doc["refund_invoice_version"] = invoice.version
            try:
                await self._db["account_credit_ledger"].update_one(
                    {
                        "academy_id": academy_id,
                        "source_type": "ACH_DISCOUNT_REVERSAL",
                        "source_id": line_id,
                    },
                    {"$setOnInsert": set_on_insert, "$set": reversal_doc},
                    upsert=True,
                )
            except DuplicateKeyError:
                winner = await self._db["account_credit_ledger"].find_one(
                    {
                        "academy_id": academy_id,
                        "source_type": "ACH_DISCOUNT_REVERSAL",
                        "source_id": line_id,
                    }
                )
                if winner is None:
                    raise

    async def _delete_ach_discount_reversal_credit_notes(
        self, *, invoice_id: str, through_invoice_version: int
    ) -> None:
        await self._db["account_credit_ledger"].delete_many(
            {
                "academy_id": current_academy_id(),
                "invoice_id": invoice_id,
                "source_type": "ACH_DISCOUNT_REVERSAL",
                "$or": [
                    {"refund_invoice_version": {"$lte": through_invoice_version}},
                    {"refund_invoice_version": {"$exists": False}},
                ],
            }
        )

    async def reverse_invoice_refund(self, *, invoice_id: str, amount_cents: int) -> None:
        """Compensating decrement of ``refunded_cents`` when a claimed refund fails downstream
        (e.g. the Stripe call raised after ``apply_invoice_refund`` succeeded). Uses an
        atomic, non-negative-guarded ``$inc`` and bumps ``version`` so stale invoice saves
        cannot resurrect the refunded claim after rollback.
        """
        if amount_cents <= 0:
            return
        updated = await self.collection.find_one_and_update(
            {
                "academy_id": current_academy_id(),
                "invoice_id": invoice_id,
                "refunded_cents": {"$gte": amount_cents},
            },
            {
                "$inc": {"refunded_cents": -amount_cents, "version": 1},
                "$set": {"updated_at": self._clock()},
            },
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            return
        if int(updated.get("refunded_cents", 0)) == 0:
            await self._delete_ach_discount_reversal_credit_notes(
                invoice_id=invoice_id,
                through_invoice_version=int(updated.get("version", 0)),
            )
            return
        # A partial claim was released: shrink the proportional audit notes to the new
        # cumulative refund. Best-effort — the compensating decrement above is the
        # money-truth and must not be undone by a failed audit-note write.
        try:
            invoice = await self.get_invoice(invoice_id)
            if invoice is not None:
                await self._ensure_ach_discount_reversal_credit_notes(invoice)
        except Exception:
            log.warning(
                "ach-discount reversal recompute failed for invoice %s after refund release",
                invoice_id,
                exc_info=True,
            )

    async def sum_overpayment_credits_for_invoice(self, invoice_id: str) -> int:
        """Total APPROVED overpayment credit attributed to an invoice (for admin views)."""
        academy_id = current_academy_id()
        total = 0
        async for credit_doc in self._db["account_credit_ledger"].find(
            {
                "academy_id": academy_id,
                "invoice_id": invoice_id,
                "source_type": "OVERPAYMENT",
                "status": "APPROVED",
            }
        ):
            total += int(credit_doc.get("amount_cents", 0))
        return total


def _mongo_doc(model: Any) -> dict[str, Any]:
    doc = model.model_dump(mode="python")
    for field in ("due_date", "autopay_charge_date"):
        value = doc.get(field)
        if isinstance(value, date) and not isinstance(value, datetime):
            doc[field] = datetime.combine(value, time.min, tzinfo=UTC)
    return doc


def _sort_instant(value: datetime | None) -> datetime:
    """Mongo hands back naive UTC datetimes; compare everything as aware UTC."""
    if value is None:
        return datetime.min.replace(tzinfo=UTC)
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _utc_midnight(day: date) -> datetime:
    """A calendar date as the UTC-midnight datetime ``due_date`` is stored as."""
    return datetime.combine(day, time.min, tzinfo=UTC)
