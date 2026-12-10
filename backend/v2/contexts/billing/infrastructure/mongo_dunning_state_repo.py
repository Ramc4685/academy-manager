"""Tenant-scoped Mongo repository for autopay dunning state."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

from pymongo import ASCENDING, ReturnDocument

from backend.v2.contexts.billing.application.autopay_eligibility import (
    AUTOPAY_ACTIVE_STATUS,
    invoice_is_chargeable,
    ladder_eligibility,
)
from backend.v2.contexts.billing.domain.dunning import (
    AUTOPAY_OFF_OUTCOME_UNKNOWN,
    EXISTING_CHARGE_NEEDS_REVIEW,
    FIRST_ATTEMPT_LOCAL_HOUR,
    NO_SAVED_PAYMENT_METHOD,
    REVIVABLE_SUPPRESSION_REASONS,
    STRIPE_UNAVAILABLE,
    TECHNICAL_FAILURE_CAPPED,
    TECHNICAL_PARK_CAP,
    TECHNICAL_PARK_REASONS,
    DunningState,
    open_initial_dunning_state,
    record_dunning_attempt_result,
)
from backend.v2.contexts.billing.domain.ledger import LedgerInvoice
from backend.v2.contexts.billing.domain.payment_attempt_kinds import (
    exclude_non_charge_attempts,
)
from backend.v2.shared.tenancy import TenantScopedRepository, current_academy_id

#: A ladder still retrying on our schedule. The late-fee pass and the payment
#: reminders both read this, so "no late fee yet" and "no reminder yet" cannot
#: drift apart. Waiting on the parent to add a card is not a retry in flight:
#: the invoice stays due, earns its late fee and gets its reminders (A4-1, L8).
#: A ladder capped after a day of technical failures, or parked for a person to
#: review a charge Stripe already holds, still counts as a retry: the hold-up is
#: on our side, so no late fee or reminder (A7-6). (The autopay key no longer
#: carries the balance, so a late fee would not change it.)
ACTIVE_RETRY_FILTER: dict[str, Any] = {
    "status": {"$in": ["active", "processing"]},
    "suppression_reason": {"$ne": NO_SAVED_PAYMENT_METHOD},
}

#: Stripe caps a metadata value at 500 characters; a family charge's
#: comma-joined ``invoice_ids`` must fit, so a bigger family splits (L8).
MAX_GROUP_INVOICE_IDS_CHARS = 500

#: Lower bound that makes the stamped-invoice query match 0230's partial filter.
_EPOCH = datetime(1970, 1, 1)


class MongoDunningStateRepository(TenantScopedRepository):
    collection_name = "dunning_states"
    # Park reasons a later tick re-claims. A parked state has next_attempt_at=None, so
    # anything missing from this set is parked forever and that invoice is never
    # collected again — every reason ProcessDunningRetries can park with must appear
    # here. checkout_session_open in particular is the release valve for the manual-pay
    # hold: the tick after the session settles or lapses picks the invoice back up on
    # the same rung (issue #434).
    retryable_parked_reasons: ClassVar[set[str]] = {
        "payment_processing",
        "charge_technical_failure",
        "attempt_indeterminate",
        "autopay_not_active",
        "connected_account_not_ready",
        "checkout_session_open",
        "stripe_not_configured",
        STRIPE_UNAVAILABLE,
        # Retried every tick so autopay picks up a card the parent adds (A4-1).
        NO_SAVED_PAYMENT_METHOD,
    }

    #: Parked reasons re-claimed once a day instead of every tick (A7-6). A review
    #: park only runs the stand-down checks on that recheck; it is never charged.
    daily_recheck_parked_reasons: ClassVar[frozenset[str]] = frozenset(
        {TECHNICAL_FAILURE_CAPPED, EXISTING_CHARGE_NEEDS_REVIEW}
    )

    #: Local hour (academy timezone) before which no NEW ladder is prepared on
    #: its due date, so the first autopay attempt lands in the morning of the
    #: due date instead of 00:00 UTC — 7pm the evening before in Chicago (#651).
    #: The value is the domain constant; this alias keeps the existing call
    #: sites working while the rule itself lives with the ladder.
    first_attempt_local_hour: ClassVar[int] = FIRST_ATTEMPT_LOCAL_HOUR

    #: Parked rungs a fresh family charge may pick up: every reason retried by
    #: charging again. A settling debit is answered, never charged; a technical
    #: park may already have charged, so it retries only the way it was charged (L8).
    groupable_parked_reasons: ClassVar[frozenset[str]] = frozenset(
        retryable_parked_reasons - {"payment_processing"} - TECHNICAL_PARK_REASONS
    )

    def __init__(
        self,
        db: Any,
        *,
        academy_timezone: Callable[[str], Awaitable[str | None]] | None = None,
    ) -> None:
        super().__init__(db)
        self._academy_timezone = academy_timezone

    async def _local_now(self, *, academy_id: str, now: datetime) -> datetime:
        """``now`` on the academy's wall clock (UTC when no zone is configured)."""
        aware = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
        if self._academy_timezone is None:
            return aware
        try:
            zone = await self._academy_timezone(academy_id)
            return aware.astimezone(ZoneInfo(zone)) if zone else aware
        except Exception:  # pragma: no cover - defensive: never block collection
            return aware

    @staticmethod
    def _state_from_doc(doc: dict[str, object]) -> DunningState:
        payload = {k: v for k, v in doc.items() if k != "_id"}
        attempts = payload.get("notification_attempts")
        if isinstance(attempts, list):
            payload["notification_attempts"] = tuple(int(a) for a in attempts)
        for field in (
            "first_attempt_at",
            "last_attempt_at",
            "next_attempt_at",
            "last_notification_at",
            "terminal_at",
            "resolved_at",
            "processing_started_at",
            "lease_expires_at",
            "suppressed_at",
            "parked_since",
            "technical_parked_since",
            "autopay_disabled_at",
            "created_at",
            "updated_at",
        ):
            if isinstance(payload.get(field), datetime) and payload[field].tzinfo is None:
                payload[field] = payload[field].replace(tzinfo=UTC)
        return DunningState(**payload)

    @staticmethod
    def _invoice_from_doc(doc: dict[str, object]) -> LedgerInvoice:
        return LedgerInvoice(
            **{k: v for k, v in doc.items() if k not in ("_id", "idempotency_key")}
        )

    # Invoices are streamed and cross-referenced (existing dunning states,
    # autopay enrollment) in pages of this size, so the steady-state hourly
    # tick pays O(open-invoices / page) queries instead of one enrollment
    # find_one per open invoice (issue #513).
    prepare_batch_size: ClassVar[int] = 200

    async def prepare_due_states(self, *, now: datetime, limit: int) -> int:
        academy_id = current_academy_id()
        created = 0
        local_now = await self._local_now(academy_id=academy_id, now=now)
        if local_now.hour < self.first_attempt_local_hour:
            # Too early on the academy's clock: leave today's due invoices
            # for a later tick. Existing ladders still retry on schedule.
            return 0
        # Dates are stored as naive midnights; anything charged (or due) on or
        # before the academy's local calendar day is ready.
        due_cutoff = datetime.combine(local_now.date(), time.max)
        base = {
            "academy_id": academy_id,
            "status": {"$in": ["open", "partially_paid"]},
            "balance_due_cents": {"$gt": 0},
            "enrollment_id": {"$exists": True, "$ne": None},
        }
        projection = {
            "invoice_id": 1,
            "parent_id": 1,
            "enrollment_id": 1,
            "due_date": 1,
            "autopay_charge_date": 1,
            "status": 1,
            "balance_due_cents": 1,
        }
        # Two indexed queries, never one $or: both indexes are partial (0156,
        # 0230) and the planner will not use partial indexes under an $or.
        # Stamped invoices go by their charge day (the $gt matches 0230's
        # partial filter); unstamped ones by their due date, as before (L8).
        queries = (
            (
                {**base, "autopay_charge_date": {"$gt": _EPOCH, "$lte": due_cutoff}},
                [("autopay_charge_date", ASCENDING), ("invoice_id", ASCENDING)],
            ),
            (
                {**base, "due_date": {"$lte": due_cutoff}, "autopay_charge_date": None},
                [("due_date", ASCENDING), ("invoice_id", ASCENDING)],
            ),
        )
        for query, sort in queries:
            batch: list[dict[str, Any]] = []
            async for invoice_doc in self._db["invoices"].find(query, projection).sort(sort):
                batch.append(invoice_doc)
                if len(batch) >= self.prepare_batch_size:
                    created += await self._prepare_batch(
                        batch, academy_id=academy_id, now=now, remaining=limit - created
                    )
                    batch = []
                    if created >= limit:
                        return created
            if batch:
                created += await self._prepare_batch(
                    batch, academy_id=academy_id, now=now, remaining=limit - created
                )
                if created >= limit:
                    return created
        return created

    async def _prepare_batch(
        self,
        batch: list[dict[str, Any]],
        *,
        academy_id: str,
        now: datetime,
        remaining: int,
    ) -> int:
        """Create dunning states for one page of due invoices.

        Invoices that already hold a dunning state are dropped with a single
        ``$in`` query (they never count toward the limit, preserving the
        overfetch-past-existing-rows semantics), and autopay eligibility for
        the rest is resolved with one batched enrollment query rather than a
        per-invoice ``find_one``.
        """
        if remaining <= 0:
            return 0
        invoice_ids = [str(doc["invoice_id"]) for doc in batch]
        # A finished ladder on an invoice that is owed again is re-armed, or it
        # would block autopay for good (C1): resolved, or suppressed only because
        # the invoice was paid or autopay was off when it last looked (a bank
        # return or dispute reopened it; autopay resumed). Any other state stays.
        existing: set[str] = set()
        revivable: dict[str, dict[str, Any]] = {}
        async for doc in self.collection.find(
            {"academy_id": academy_id, "invoice_id": {"$in": invoice_ids}},
            {"invoice_id": 1, "status": 1, "suppression_reason": 1, "rearm_count": 1},
        ):
            if _revivable(doc):
                revivable[str(doc["invoice_id"])] = doc
            else:
                existing.add(str(doc["invoice_id"]))
        candidates = [
            doc
            for doc in batch
            if str(doc["invoice_id"]) not in existing and str(doc.get("enrollment_id") or "")
        ]
        if not candidates:
            return 0
        enrollment_ids = sorted({str(doc["enrollment_id"]) for doc in candidates})
        autopay_active = {
            str(doc["enrollment_id"])
            async for doc in self._db["student_billing_enrollments"].find(
                {
                    "academy_id": academy_id,
                    "enrollment_id": {"$in": enrollment_ids},
                    "autopay_enrollment_status": AUTOPAY_ACTIVE_STATUS,
                },
                {"enrollment_id": 1},
            )
        }
        created = 0
        for invoice_doc in candidates:
            if created >= remaining:
                break
            enrollment_id = str(invoice_doc["enrollment_id"])
            eligibility = ladder_eligibility(
                invoice_status=invoice_doc.get("status"),
                balance_due_cents=int(invoice_doc.get("balance_due_cents") or 0),
                enrollment_id=enrollment_id,
                autopay_enrollment_status=(
                    AUTOPAY_ACTIVE_STATUS if enrollment_id in autopay_active else None
                ),
            )
            if not eligibility.eligible:
                continue
            invoice_id = str(invoice_doc["invoice_id"])
            due_at = _as_datetime(
                invoice_doc.get("autopay_charge_date") or invoice_doc.get("due_date"), now=now
            )
            state = open_initial_dunning_state(
                academy_id=academy_id,
                invoice_id=invoice_id,
                parent_id=str(invoice_doc["parent_id"]),
                enrollment_id=enrollment_id,
                due_at=due_at,
                now=now,
            )
            prior = revivable.get(invoice_id)
            if prior is not None:
                if await self._rearm(prior, state):
                    created += 1
                continue
            result = await self.collection.update_one(
                {"academy_id": academy_id, "invoice_id": invoice_id},
                {"$setOnInsert": _mongo_doc(state)},
                upsert=True,
            )
            if getattr(result, "upserted_id", None) is not None:
                created += 1
        return created

    async def _rearm(self, prior: dict[str, Any], state: DunningState) -> bool:
        """Re-arm one finished ladder as ``state``, once (C1).

        Never while a charge on the invoice may still settle or already did: a
        settling debit or pay link is answered by its webhook, and a latest
        succeeded attempt means the money is in (the claim would only resolve it
        again). The update is a compare-and-set on the prior status, reason and
        re-arm count, so two ticks re-arm it once; the bumped count gives every
        rung of the new ladder a PaymentIntent key no earlier rung used.
        """
        latest = await self._latest_payment_attempt(state.invoice_id)
        if latest is not None and latest.get("status") in {"processing", "succeeded"}:
            return False
        if await self._unanswered_debit_rows(state.invoice_id):
            # An older debit is still settling behind a newer failed row (a
            # pay-link failure after an autopay ACH): a re-armed rung would
            # charge again while that money may still arrive.
            return False
        count = int(prior.get("rearm_count") or 0)
        result = await self.collection.update_one(
            {
                "academy_id": state.academy_id,
                "invoice_id": state.invoice_id,
                "status": prior.get("status"),
                "suppression_reason": prior.get("suppression_reason"),
                "rearm_count": {"$in": [0, None]} if count == 0 else count,
            },
            {"$set": _mongo_doc(state.model_copy(update={"rearm_count": count + 1}))},
        )
        return bool(getattr(result, "modified_count", 0))

    async def claim_next_due(
        self,
        *,
        now: datetime,
        worker_id: str,
        exclude_invoice_ids: Collection[str] = (),
        charge_group_id: str | None = None,
    ) -> tuple[LedgerInvoice, DunningState] | None:
        """Claim the next due rung. ``charge_group_id`` is stamped on a fresh claim
        that will charge, so the worker can gather that family's other due rungs
        into one charge (L8); a stale-lease re-claim keeps the group it had."""
        academy_id = current_academy_id()
        excluded = sorted(exclude_invoice_ids)
        # Due-ness is filtered in the query so we never stream the whole active
        # backlog: an active state is a candidate when its next_attempt_at has
        # passed, or when it is parked (next_attempt_at=None) for a retryable
        # recheck reason; a processing state only when its lease has expired.
        # The Python guards below re-check the same conditions on the decoded
        # state as a race-safe belt-and-braces before the CAS claim.
        cursor = self.collection.find(
            {
                "academy_id": academy_id,
                **({"invoice_id": {"$nin": excluded}} if excluded else {}),
                "$or": [
                    {"status": "active", "next_attempt_at": {"$lte": now}},
                    {
                        "status": "active",
                        "next_attempt_at": None,
                        "suppression_reason": {"$in": sorted(self.retryable_parked_reasons)},
                    },
                    # A capped ladder is rechecked once a day (A7-6), so a paid or
                    # voided invoice stands down and a recovered charge path collects.
                    # A review park is rechecked daily too, never charged: only
                    # the stand-down checks run, so a paid invoice resolves it.
                    {
                        "status": "active",
                        "next_attempt_at": None,
                        "suppression_reason": {"$in": sorted(self.daily_recheck_parked_reasons)},
                        "suppressed_at": {"$lte": now - TECHNICAL_PARK_CAP},
                    },
                    {"status": "processing", "lease_expires_at": {"$lte": now}},
                ],
            }
        ).sort([("next_attempt_at", ASCENDING), ("updated_at", ASCENDING)])
        async for state_doc in cursor:
            claimed = await self._claim_candidate(
                state_doc, now=now, worker_id=worker_id, new_group=charge_group_id
            )
            if claimed is not None:
                return claimed
        return None

    async def claim_group_siblings(
        self,
        *,
        lead: DunningState,
        now: datetime,
        worker_id: str,
        rejoin: bool,
        period: str,
        exclude_invoice_ids: Collection[str] = (),
    ) -> list[tuple[LedgerInvoice, DunningState]]:
        """Claim the lead's family members due now into the lead's charge group (L8).

        A fresh group takes the same parent's other rungs for the same billing
        ``period`` and the lead's rung that will charge now (never a settling debit, a capped ladder
        or a rung still parked in another group), in invoice-id order, while the
        comma-joined ids still fit Stripe's metadata value cap. A ``rejoin`` (a
        retry of a group that may already have charged) takes only the members
        still processing or technically parked under the lead's group, so the
        retry is the same charge, never a bigger one.
        """
        group = lead.charge_group_id
        if group is None:
            return []
        academy_id = current_academy_id()
        base: dict[str, Any] = {
            "academy_id": academy_id,
            "parent_id": lead.parent_id,
            "invoice_id": {"$nin": sorted({*exclude_invoice_ids, lead.invoice_id})},
        }
        technical = sorted(TECHNICAL_PARK_REASONS)
        if rejoin:
            query = {
                **base,
                "charge_group_id": group,
                "$or": [
                    {"status": "processing", "lease_expires_at": {"$lte": now}},
                    {
                        "status": "active",
                        "next_attempt_at": None,
                        "suppression_reason": {"$in": technical},
                    },
                ],
            }
        else:
            same_period = [
                str(doc["invoice_id"])
                async for doc in self._db["invoices"].find(
                    {"academy_id": academy_id, "parent_id": lead.parent_id, "period": period},
                    {"invoice_id": 1},
                )
            ]
            query = {
                **base,
                # Same month and same rung, so one notice speaks for all of them.
                "attempt_count": lead.attempt_count,
                "invoice_id": {
                    "$in": sorted(set(same_period) - {*exclude_invoice_ids, lead.invoice_id})
                },
                "$or": [
                    {"status": "active", "next_attempt_at": {"$lte": now}},
                    {
                        "status": "active",
                        "next_attempt_at": None,
                        "suppression_reason": {"$in": sorted(self.groupable_parked_reasons)},
                    },
                ],
            }
        used = len(lead.invoice_id)
        siblings: list[tuple[LedgerInvoice, DunningState]] = []
        async for state_doc in self.collection.find(query).sort([("invoice_id", ASCENDING)]):
            invoice_id = str(state_doc["invoice_id"])
            if not rejoin and used + 1 + len(invoice_id) > MAX_GROUP_INVOICE_IDS_CHARS:
                break
            claimed = await self._claim_candidate(
                state_doc, now=now, worker_id=worker_id, new_group=group
            )
            if claimed is None:
                continue
            siblings.append(claimed)
            used += 1 + len(invoice_id)
        return siblings

    async def count_group_members(self, charge_group_id: str) -> int:
        """States stamped with this charge group, whatever they have done since."""
        return await self.collection.count_documents(
            {"academy_id": current_academy_id(), "charge_group_id": charge_group_id}
        )

    async def list_group_invoices(self, charge_group_id: str) -> list[LedgerInvoice]:
        """The invoices of one family charge, for its single notice (L8)."""
        academy_id = current_academy_id()
        invoice_ids = [
            str(doc["invoice_id"])
            async for doc in self.collection.find(
                {"academy_id": academy_id, "charge_group_id": charge_group_id},
                {"invoice_id": 1},
            )
        ]
        if not invoice_ids:
            return []
        cursor = (
            self._db["invoices"]
            .find({"academy_id": academy_id, "invoice_id": {"$in": invoice_ids}})
            .sort([("invoice_id", ASCENDING)])
        )
        return [self._invoice_from_doc(doc) async for doc in cursor]

    async def _claim_candidate(
        self,
        state_doc: dict[str, Any],
        *,
        now: datetime,
        worker_id: str,
        new_group: str | None,
    ) -> tuple[LedgerInvoice, DunningState] | None:
        academy_id = current_academy_id()
        state = self._state_from_doc(state_doc)
        daily_recheck_due = (
            state.suppressed_at is not None and state.suppressed_at <= now - TECHNICAL_PARK_CAP
        )
        capped_recheck = state.suppression_reason == TECHNICAL_FAILURE_CAPPED and daily_recheck_due
        review_recheck = (
            state.suppression_reason == EXISTING_CHARGE_NEEDS_REVIEW and daily_recheck_due
        )
        parked_for_retry_recheck = (
            state.status == "active"
            and state.next_attempt_at is None
            and (
                state.suppression_reason in self.retryable_parked_reasons
                or capped_recheck
                or review_recheck
            )
        )
        parked_for_payment_processing = (
            parked_for_retry_recheck and state.suppression_reason == "payment_processing"
        )
        if state.status == "active":
            if state.next_attempt_at is None and not parked_for_retry_recheck:
                return None
            if state.next_attempt_at is not None and state.next_attempt_at > now:
                return None
            attempt_no = state.attempt_count + 1
        elif state.status == "processing":
            if state.lease_expires_at is None or state.lease_expires_at > now:
                return None
            attempt_no = state.processing_attempt_no or state.attempt_count + 1
        else:
            return None

        invoice_doc = await self._db["invoices"].find_one(
            {"academy_id": academy_id, "invoice_id": state.invoice_id}
        )
        if invoice_doc is None or not _invoice_chargeable(invoice_doc):
            await self._store_state(state.suppress(reason="invoice_not_chargeable", now=now))
            return None
        enrollment = await self._db["student_billing_enrollments"].find_one(
            {
                "academy_id": academy_id,
                "enrollment_id": str(invoice_doc.get("enrollment_id") or ""),
            }
        )
        # A review park may mean we already hold the family's money, so turning
        # autopay off must not hide it from billing-health; only paid/void clears it.
        if not review_recheck and (
            enrollment is None
            or enrollment.get("autopay_enrollment_status") != AUTOPAY_ACTIVE_STATUS
        ):
            outcome_unknown = (
                state.status == "processing"
                or state.suppression_reason in TECHNICAL_PARK_REASONS
                or state.suppression_reason == TECHNICAL_FAILURE_CAPPED
            )
            reason = AUTOPAY_OFF_OUTCOME_UNKNOWN if outcome_unknown else "autopay_not_active"
            await self._store_state(state.suppress(reason=reason, now=now))
            return None
        latest = await self._latest_payment_attempt(state.invoice_id)
        latest_status = str(latest.get("status")) if latest else None
        if latest_status == "succeeded":
            await self._store_state(state.resolve(now=now))
            return None
        if review_recheck:
            # Still owed and still awaiting a person: restart the daily clock, never
            # hand it to the worker (no Stripe call, no failure counted).
            await self._store_state(
                state.model_copy(update={"suppressed_at": now, "updated_at": now})
            )
            return None
        if latest_status == "processing" or (
            latest_status == "failed"
            and not parked_for_payment_processing
            and await self._unanswered_debit_rows(state.invoice_id)
        ):
            # A newer failed row (a pay link) can hide an older debit that is
            # still settling; park on that debit instead of charging again.
            parked = state.model_copy(update={"status": "processing"}).park(
                reason="payment_processing",
                now=now,
            )
            await self._store_state(parked)
            return None
        if parked_for_payment_processing and latest_status not in {"failed", "requires_action"}:
            return None

        # The bank debit this rung parked on came back failed: hand the failure to
        # the worker to record, never a fresh debit (A4-2). A stale-lease re-claim
        # keeps the code it was first claimed with.
        settling_failure_code = state.settling_failure_code
        if parked_for_payment_processing and latest_status == "failed" and latest:
            settling_failure_code = await self._parked_debit_failure_code(
                state.invoice_id, latest=latest
            )
            if settling_failure_code is None:
                # A later failure of something else (a pay link) does not
                # answer the debit this rung is waiting on.
                return None
        # A stale lease, a settling debit and a technical park (the charge may
        # have gone through) stay in the group they were charged in, so a retry
        # re-sends the same charge; a capped recheck is charged alone, as L3
        # built it; anything else that will charge joins the worker's new group.
        if (
            state.status == "processing"
            or settling_failure_code is not None
            or state.suppression_reason in TECHNICAL_PARK_REASONS
        ):
            charge_group_id = state.charge_group_id
        elif capped_recheck:
            charge_group_id = None
        else:
            charge_group_id = new_group
        lease_expires_at = now + timedelta(minutes=30)
        claimed = state.claim(
            attempt_no=attempt_no,
            worker_id=worker_id,
            now=now,
            lease_expires_at=lease_expires_at,
            settling_failure_code=settling_failure_code,
            charge_group_id=charge_group_id,
        )
        filter_: dict[str, Any] = {
            "academy_id": academy_id,
            "invoice_id": state.invoice_id,
            "status": state.status,
        }
        if state.status == "active":
            filter_.update(
                {
                    "attempt_count": state.attempt_count,
                    "next_attempt_at": state.next_attempt_at,
                }
            )
        else:
            filter_.update(
                {
                    "processing_attempt_no": state.processing_attempt_no,
                    "lease_expires_at": state.lease_expires_at,
                }
            )
        result = await self.collection.update_one(
            filter_,
            {"$set": _mongo_doc(claimed)},
        )
        if getattr(result, "matched_count", 0) != 1:
            return None
        return self._invoice_from_doc(invoice_doc), claimed

    async def finish_attempt(
        self,
        *,
        state: DunningState,
        succeeded: bool,
        failure_code: str | None,
        now: datetime,
    ) -> DunningState:
        updated = record_dunning_attempt_result(
            state,
            succeeded=succeeded,
            failure_code=failure_code,
            now=now,
        )
        stored = await self._replace_processing_state(state, updated)
        if stored is None:
            raise ValueError("dunning state changed during finish; retry")
        return stored

    async def release_attempt(
        self,
        *,
        state: DunningState,
        next_attempt_at: datetime | None,
        now: datetime,
    ) -> DunningState:
        updated = state.release(next_attempt_at=next_attempt_at, now=now)
        stored = await self._replace_processing_state(state, updated)
        if stored is None:
            raise ValueError("dunning state changed during release; retry")
        return stored

    async def park_attempt(
        self,
        *,
        state: DunningState,
        reason: str,
        now: datetime,
    ) -> DunningState:
        updated = state.park(reason=reason, now=now)
        stored = await self._replace_processing_state(state, updated)
        if stored is None:
            raise ValueError("dunning state changed during park; retry")
        return stored

    async def mark_notification_sent(
        self, *, invoice_id: str, attempt_no: int, sent_at: datetime
    ) -> DunningState:
        academy_id = current_academy_id()
        await self.collection.update_one(
            {"academy_id": academy_id, "invoice_id": invoice_id},
            {
                "$addToSet": {"notification_attempts": attempt_no},
                "$set": {"last_notification_at": sent_at, "updated_at": sent_at},
            },
        )
        doc = await self.collection.find_one({"academy_id": academy_id, "invoice_id": invoice_id})
        if doc is None:
            raise ValueError("dunning state not found")
        return self._state_from_doc(doc)

    async def list_terminal_disable_pending(self, *, limit: int) -> list[DunningState]:
        cursor = (
            self.collection.find(
                {
                    "academy_id": current_academy_id(),
                    "status": "dunned",
                    "autopay_disable_status": {"$in": ["pending", "failed"]},
                }
            )
            .sort([("updated_at", ASCENDING), ("invoice_id", ASCENDING)])
            .limit(limit)
        )
        return [self._state_from_doc(doc) async for doc in cursor]

    async def mark_autopay_disable_result(
        self,
        *,
        invoice_id: str,
        succeeded: bool,
        error: str | None,
        now: datetime,
    ) -> DunningState:
        academy_id = current_academy_id()
        update: dict[str, Any] = {
            "autopay_disable_status": "succeeded" if succeeded else "failed",
            "autopay_disable_error": None if succeeded else error,
            "updated_at": now,
        }
        if succeeded:
            update["autopay_disabled_at"] = now
        doc = await self.collection.find_one_and_update(
            {"academy_id": academy_id, "invoice_id": invoice_id},
            {"$set": update},
            return_document=ReturnDocument.AFTER,
        )
        if doc is None:
            raise ValueError("dunning state not found")
        return self._state_from_doc(doc)

    async def list_autopay_disable_failures(self, *, limit: int = 20) -> dict[str, Any]:
        """Ladders whose terminal autopay switch-off failed (spec 2026-09-07 §4.4).

        When the ladder runs out the worker switches autopay off, and that
        Stripe call can itself fail. Nothing else in the product shows this: a
        failed switch-off means the worker believes autopay is off while the
        card may still be attached in Stripe, so it is plumbing, not family
        work, and it belongs on Billing Health.

        ``count`` is the true count from an aggregate; ``rows`` is capped at
        ``limit`` so a large backlog cannot make the page unusable, and
        ``truncated`` says when the two disagree.
        """
        academy_id = current_academy_id()
        query: dict[str, Any] = {
            "academy_id": academy_id,
            "autopay_disable_status": "failed",
        }
        count = await self.collection.count_documents(query)
        cursor = self.collection.find(
            query,
            sort=[("updated_at", -1), ("invoice_id", 1)],
            limit=max(1, min(int(limit), 100)),
        )
        rows: list[dict[str, Any]] = []
        async for doc in cursor:
            rows.append(
                {
                    "invoice_id": str(doc.get("invoice_id") or ""),
                    "parent_id": str(doc.get("parent_id") or ""),
                    "error": doc.get("autopay_disable_error") or None,
                    "failed_at": doc.get("updated_at"),
                }
            )
        return {"count": int(count), "rows": rows, "truncated": len(rows) < int(count)}

    async def list_admin_rows(self) -> list[dict[str, Any]]:
        academy_id = current_academy_id()
        rows: list[dict[str, Any]] = []
        cursor = self.collection.find(
            {
                "academy_id": academy_id,
                "$or": [
                    {"status": "dunned"},
                    {"status": "active", "attempt_count": {"$gt": 0}},
                    # A first attempt can park for review: still a person's job.
                    {"status": "active", "suppression_reason": EXISTING_CHARGE_NEEDS_REVIEW},
                    {"status": "processing"},
                ],
            },
            sort=[("updated_at", -1)],
        )
        async for state_doc in cursor:
            invoice = await self._db["invoices"].find_one(
                {"academy_id": academy_id, "invoice_id": state_doc["invoice_id"]}
            )
            if invoice is None:
                continue
            # issue #651: a voided or paid invoice has nothing left to collect,
            # so its ladder must not surface as a live autopay failure on
            # billing-health even if the state row was never suppressed.
            if str(invoice.get("status") or "") in {"void", "paid"}:
                continue
            rows.append(
                {
                    "invoice_id": str(state_doc["invoice_id"]),
                    "parent_id": str(state_doc.get("parent_id") or invoice.get("parent_id") or ""),
                    "parent_name": None,
                    "period": str(invoice.get("period") or ""),
                    "status": str(state_doc.get("status") or "active"),
                    "attempt_count": int(state_doc.get("attempt_count") or 0),
                    "next_attempt_at": state_doc.get("next_attempt_at"),
                    "last_attempt_at": state_doc.get("last_attempt_at"),
                    "last_failure_code": state_doc.get("last_failure_code"),
                    "terminal_at": state_doc.get("terminal_at"),
                    "autopay_disable_status": state_doc.get("autopay_disable_status"),
                    "autopay_disable_error": state_doc.get("autopay_disable_error"),
                    "autopay_disabled_at": state_doc.get("autopay_disabled_at"),
                    "balance_due_cents": int(invoice.get("balance_due_cents") or 0),
                    "currency": str(invoice.get("currency") or "usd"),
                }
            )
        return rows

    async def has_active_retry(self, invoice_id: str) -> bool:
        """Is this invoice still being retried by the autopay ladder? (#552)

        Read-only, and deliberately the *only* thing the late-fee pass is
        allowed to ask the dunning store: a family whose card we are still
        charging on our own schedule has not ignored us, so no late fee is due
        until the ladder reaches a terminal status.
        """
        doc = await self.collection.find_one(
            {
                "academy_id": current_academy_id(),
                "invoice_id": invoice_id,
                **ACTIVE_RETRY_FILTER,
            },
            {"_id": 1},
        )
        return doc is not None

    async def list_stale_settling_debits(
        self,
        *,
        parked_before: datetime,
        limit: int,
        checked_before: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Unanswered debits that ladders parked on ``payment_processing`` since
        before ``parked_before`` still wait on (C2), oldest park first, at most
        ``limit`` rows. Reconciliation asks Stripe about each, so a failure whose
        webhook was lost still moves the ladder on.

        With ``checked_before``, a ladder whose debits were last checked after it
        is skipped, so each parked ladder is looked up about once a day rather
        than every run. Each row carries ``settling_alerted``: True when a person
        was already alerted about that PaymentIntent."""
        query: dict[str, Any] = {
            "academy_id": current_academy_id(),
            "status": "active",
            "next_attempt_at": None,
            "suppression_reason": "payment_processing",
            "parked_since": {"$lte": parked_before},
        }
        if checked_before is not None:
            query["$or"] = [
                {"settling_checked_at": None},
                {"settling_checked_at": {"$lte": checked_before}},
            ]
        rows: list[dict[str, Any]] = []
        cursor = self.collection.find(query, {"invoice_id": 1, "settling_alerted_pis": 1}).sort(
            [("parked_since", ASCENDING), ("invoice_id", ASCENDING)]
        )
        async for state_doc in cursor:
            alerted = set(state_doc.get("settling_alerted_pis") or [])
            for doc in await self._unanswered_debit_rows(str(state_doc["invoice_id"])) or []:
                row = {k: v for k, v in doc.items() if k != "_id"}
                row["settling_alerted"] = str(row.get("stripe_payment_intent_id") or "") in alerted
                rows.append(row)
                if len(rows) >= limit:
                    return rows
        return rows

    async def mark_settling_checked(
        self, *, invoice_id: str, now: datetime, alerted_pis: list[str] | None = None
    ) -> None:
        """Stamp the ladder's settling-debit check (and the PaymentIntents a person
        was alerted about), so the next check waits a day and alerts once per PI."""
        update: dict[str, Any] = {"$set": {"settling_checked_at": now}}
        if alerted_pis:
            update["$addToSet"] = {"settling_alerted_pis": {"$each": sorted(alerted_pis)}}
        await self.collection.update_one(
            {"academy_id": current_academy_id(), "invoice_id": invoice_id}, update
        )

    async def suppress_for_invoice(self, *, invoice_id: str, reason: str, now: datetime) -> bool:
        """Stop the ladder for one invoice (voided / no longer collectable).

        Returns True when an active/processing/parked state was suppressed;
        False when the invoice has no ladder or it is already terminal.

        issue #651: a ``dunned`` (exhausted) ladder may still move to
        ``suppressed`` when ``reason == "invoice_voided"`` — voiding removes
        the debt, so the row must stop reading as an outstanding failure.
        ``resolved`` and already-``suppressed`` states are always left alone.
        """
        doc = await self.collection.find_one(
            {"academy_id": current_academy_id(), "invoice_id": invoice_id}
        )
        if doc is None:
            return False
        state = self._state_from_doc(doc)
        if state.status in {"suppressed", "resolved"}:
            return False
        if state.status == "dunned" and reason != "invoice_voided":
            return False
        await self._store_state(state.suppress(reason=reason, now=now))
        return True

    async def _store_state(self, state: DunningState) -> DunningState:
        await self.collection.update_one(
            {"academy_id": current_academy_id(), "invoice_id": state.invoice_id},
            {"$set": _mongo_doc(state)},
        )
        return state

    async def _parked_debit_failure_code(
        self, invoice_id: str, *, latest: dict[str, Any]
    ) -> str | None:
        """The failure code a rung parked on a settling debit records, or None
        while any debit on the invoice is still settling (L1 review, C2).

        A debit is answered once a later row names its PaymentIntent: the
        ``autopay-failed:`` row of an autopay debit, the ``invoice-checkout-failed:``
        row of a pay link, a success or a return. While any is unanswered the rung
        waits, so a pay link failing never hides an autopay debit still in flight.
        Once all are answered, ``latest`` (the newest charge outcome, a failure)
        is the answer: the rung records it and moves on, never debiting again here.
        """
        pending = await self._unanswered_debit_rows(invoice_id)
        if pending is None:
            return str(latest.get("failure_code") or "unknown")
        return None if pending else str(latest.get("failure_code") or "unknown")

    async def _unanswered_debit_rows(self, invoice_id: str) -> list[dict[str, Any]] | None:
        """The ``processing`` attempt rows whose PaymentIntent has no later outcome
        row yet, newest first. None when no processing row carries a PaymentIntent."""
        academy_id = current_academy_id()
        processing = [
            doc
            async for doc in self._db["payment_attempts"].find(
                {"academy_id": academy_id, "invoice_id": invoice_id, "status": "processing"},
                sort=[("created_at", -1), ("attempt_id", -1)],
            )
            if doc.get("stripe_payment_intent_id")
        ]
        if not processing:
            return None
        pi_ids = sorted({str(doc["stripe_payment_intent_id"]) for doc in processing})
        # The webhooks' failure keys name the PaymentIntent too, whatever the row holds.
        failure_keys = {
            f"{prefix}:{invoice_id}:{pi_id}": pi_id
            for pi_id in pi_ids
            for prefix in ("autopay-failed", "invoice-checkout-failed")
        }
        answered: set[str] = set()
        async for doc in self._db["payment_attempts"].find(
            exclude_non_charge_attempts(
                {
                    "academy_id": academy_id,
                    "invoice_id": invoice_id,
                    "$or": [
                        {"stripe_payment_intent_id": {"$in": pi_ids}},
                        {"idempotency_key": {"$in": sorted(failure_keys)}},
                    ],
                }
            ),
            {"stripe_payment_intent_id": 1, "status": 1, "idempotency_key": 1},
        ):
            if doc.get("status") == "processing":
                continue
            answered.add(str(doc.get("stripe_payment_intent_id") or ""))
            answered.add(failure_keys.get(str(doc.get("idempotency_key") or ""), ""))
        pending: list[dict[str, Any]] = []
        seen: set[str] = set()
        for doc in processing:
            pi_id = str(doc["stripe_payment_intent_id"])
            if pi_id not in answered and pi_id not in seen:
                seen.add(pi_id)
                pending.append(doc)
        return pending

    async def _latest_payment_attempt(self, invoice_id: str) -> dict[str, Any] | None:
        """Latest CHARGE attempt row for this invoice, or None.

        Pay-link mint failures (issue #426) share this collection but are not
        charge outcomes: a mint failure landing after a genuine ``succeeded``
        row would stop the sweep resolving an invoice that just paid, and keep
        escalating it toward the terminal autopay-disabled rung. Exclude them.
        """
        doc = await self._db["payment_attempts"].find_one(
            exclude_non_charge_attempts(
                {"academy_id": current_academy_id(), "invoice_id": invoice_id}
            ),
            sort=[("created_at", -1), ("attempt_id", -1)],
        )
        return dict(doc) if doc else None

    async def _replace_processing_state(
        self, current: DunningState, updated: DunningState
    ) -> DunningState | None:
        academy_id = current_academy_id()
        result = await self.collection.update_one(
            {
                "academy_id": academy_id,
                "invoice_id": current.invoice_id,
                "status": "processing",
                "processing_attempt_no": current.processing_attempt_no,
                "processing_worker_id": current.processing_worker_id,
            },
            {"$set": _mongo_doc(updated)},
        )
        if getattr(result, "matched_count", 0) != 1:
            return None
        doc = await self.collection.find_one(
            {"academy_id": academy_id, "invoice_id": current.invoice_id}
        )
        return self._state_from_doc(doc) if doc else None


def _as_datetime(value: object, *, now: datetime) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime.combine(value, time.min, tzinfo=UTC)
    return now


def _mongo_doc(model: DunningState) -> dict[str, Any]:
    doc = model.model_dump(mode="python")
    doc["notification_attempts"] = list(model.notification_attempts)
    return doc


def _revivable(doc: dict[str, Any]) -> bool:
    status = doc.get("status")
    return status == "resolved" or (
        status == "suppressed" and doc.get("suppression_reason") in REVIVABLE_SUPPRESSION_REASONS
    )


def _invoice_chargeable(invoice_doc: dict[str, Any] | None) -> bool:
    if invoice_doc is None:
        return False
    return invoice_is_chargeable(
        invoice_doc.get("status"), int(invoice_doc.get("balance_due_cents") or 0)
    )
