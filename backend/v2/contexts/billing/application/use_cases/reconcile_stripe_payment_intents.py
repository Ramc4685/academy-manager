"""Scheduled reconciliation for app-owned invoices paid through Stripe."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from backend.v2.contexts.billing.application.ports import (
    LedgerRepository,
    StripeGateway,
    StripeResourceNotFound,
)
from backend.v2.contexts.billing.application.use_cases.checkout_allocation import (
    allocate_checkout_payment_across_invoices,
)
from backend.v2.contexts.billing.domain.ledger import LedgerInvoice, LedgerPayment
from backend.v2.shared.ids import new_ulid
from backend.v2.shared.observability.ops_alerts import capture_message
from backend.v2.shared.tenancy import tenant_scope

# ACH debits typically settle within Stripe's standard ~4 business day window.
# A PI still `processing` past this window is not yet a hard error — Stripe
# hasn't told us it failed — but it is worth a human glancing at, so it is
# surfaced in `stale_ach_processing` rather than silently rolled into the
# healthy in-flight count forever.
ACH_PROCESSING_STALE_AFTER = timedelta(days=5)

# A ladder parked this long on a settling debit has Stripe asked directly about
# that debit (C2): a failure webhook that never arrived would otherwise freeze the
# ladder for good. Stripe reports an ACH outcome within ~4 business days, so a
# debit still settling past ACH_PROCESSING_STALE_AFTER is alerted on as well.
SETTLING_DEBIT_CHECK_AFTER = timedelta(days=3)
#: Stripe lookups per academy per run for that check, so a backlog cannot
#: exhaust the API rate limit; the oldest parks go first.
SETTLING_DEBIT_CHECK_LIMIT = 20
#: A parked ladder's debits are looked up at most this often, not every run.
SETTLING_DEBIT_RECHECK_EVERY = timedelta(days=1)


class BillingReconciliationRunRepository(Protocol):
    async def record_run(self, **kwargs: Any) -> None: ...


class SettlingDebitSource(Protocol):
    """Structural subset of the dunning store this use case needs (C2)."""

    async def list_stale_settling_debits(
        self, *, parked_before: datetime, limit: int, checked_before: datetime | None = None
    ) -> list[dict[str, Any]]: ...

    async def mark_settling_checked(
        self, *, invoice_id: str, now: datetime, alerted_pis: list[str] | None = None
    ) -> None: ...


class ConnectedAccountRepositoryPort(Protocol):
    """Structural subset of billing's ConnectedAccountRepository this use case needs."""

    async def get_for_academy(self) -> Any: ...


class ReconcileStripePaymentIntents:
    """Repair missed Stripe webhooks for app-owned invoice PaymentIntents."""

    def __init__(
        self,
        *,
        stripe: StripeGateway,
        ledger: LedgerRepository,
        run_recorder: BillingReconciliationRunRepository | None,
        academy_id: str,
        connected_accounts: ConnectedAccountRepositoryPort | None = None,
        settling_debits: SettlingDebitSource | None = None,
        clock=lambda: datetime.now(UTC),
    ) -> None:
        self._stripe = stripe
        self._ledger = ledger
        self._run_recorder = run_recorder
        self._academy_id = academy_id
        self._connected_accounts = connected_accounts
        self._settling_debits = settling_debits
        self._now = clock

    async def execute(self, *, limit: int = 100) -> dict[str, Any]:
        run_id = str(new_ulid())
        started_at = self._now()
        counts: dict[str, Any] = {
            "run_id": run_id,
            "academy_id": self._academy_id,
            "scanned": 0,
            "repaired": 0,
            "skipped": 0,
            "quarantined": 0,
            "failed": 0,
            # ACH is asynchronous (§7.2): a PI seen `processing` shortly after
            # charge is a known, non-erroring, pending-settlement state. It is
            # counted here — never in `failed`/`quarantined`/`skipped` — so a
            # healthy reconciliation run doesn't look like it's ignoring ACH.
            "ach_processing_count": 0,
            "stale_ach_processing": [],
            "errors": [],
            "notes": [],
            "started_at": started_at,
            "finished_at": None,
        }
        with tenant_scope(self._academy_id):
            try:
                payment_intents = await self._search_all_payment_intents(limit=limit)
            except Exception as exc:
                counts["failed"] += 1
                counts["errors"].append(f"PaymentIntent search failed: {exc}")
                counts["finished_at"] = self._now()
                if self._run_recorder is not None:
                    await self._run_recorder.record_run(**counts)
                return counts
            for payment_intent in payment_intents:
                counts["scanned"] += 1
                try:
                    status = await self._reconcile_one(payment_intent)
                    if status == "ach_processing":
                        counts["ach_processing_count"] += 1
                        stale = self._stale_ach_processing_entry(payment_intent)
                        if stale is not None:
                            counts["stale_ach_processing"].append(stale)
                    else:
                        counts[status] += 1
                except _QuarantineReconciliation as exc:
                    counts["quarantined"] += 1
                    counts["errors"].append(str(exc))
                except Exception as exc:
                    counts["failed"] += 1
                    counts["errors"].append(str(exc))
            if self._settling_debits is not None:
                await self._check_stale_settling_debits(counts)
        if counts["scanned"] == 0:
            counts["notes"].append(
                "Stripe returned no app-owned PaymentIntents. Checkout payments created before "
                "PaymentIntent metadata was deployed require manual review by Stripe id."
            )
        counts["finished_at"] = self._now()
        if self._run_recorder is not None:
            await self._run_recorder.record_run(**counts)
        return counts

    async def _search_all_payment_intents(self, *, limit: int) -> list[dict[str, Any]]:
        """Search platform-level PIs plus, if onboarded, the academy's own
        Stripe Connect account (Slice I) so connected-account money isn't
        invisible to reconciliation."""
        payment_intents = list(
            await self._stripe.search_app_owned_payment_intents(
                academy_id=self._academy_id,
                limit=limit,
            )
        )
        seen_ids = {str(pi.get("id") or "") for pi in payment_intents}

        if self._connected_accounts is not None:
            connected_account = await self._connected_accounts.get_for_academy()
            stripe_account_id = getattr(connected_account, "stripe_account_id", None)
            if stripe_account_id:
                connected_pis = await self._stripe.search_app_owned_payment_intents(
                    academy_id=self._academy_id,
                    limit=limit,
                    stripe_account=stripe_account_id,
                )
                for pi in connected_pis:
                    pi_id = str(pi.get("id") or "")
                    if pi_id and pi_id in seen_ids:
                        continue
                    seen_ids.add(pi_id)
                    # Found ON the connected account: a direct charge. Carry
                    # the account so the recorded payment is refunded there.
                    payment_intents.append({**pi, _ON_ACCOUNT_KEY: stripe_account_id})

        return payment_intents

    async def _check_stale_settling_debits(self, counts: dict[str, Any]) -> None:
        """Ask Stripe about each debit a ladder has waited on too long (C2).

        A failed one gets the failed attempt row its webhook would have written,
        under the same key, so a late webhook converges on it and the ladder's
        next claim records the failure and moves on (retry or dunned). Nothing is
        charged here. One still settling (or succeeded, with the payment missing)
        past ACH_PROCESSING_STALE_AFTER is listed and alerted for a person.
        """
        assert self._settling_debits is not None
        now = self._now()
        try:
            rows = await self._settling_debits.list_stale_settling_debits(
                parked_before=now - SETTLING_DEBIT_CHECK_AFTER,
                limit=SETTLING_DEBIT_CHECK_LIMIT,
                checked_before=now - SETTLING_DEBIT_RECHECK_EVERY,
            )
            accounts = await self._stripe_accounts() if rows else []
        except Exception as exc:
            counts["failed"] += 1
            counts["errors"].append(f"settling debit check failed: {exc}")
            return
        listed = {entry["payment_intent_id"] for entry in counts["stale_ach_processing"]}
        # invoice_id -> PaymentIntents alerted on this run; only invoices whose
        # every lookup succeeded are stamped as checked.
        checked: dict[str, list[str]] = {}
        lookup_failed: set[str] = set()
        for row in rows:
            invoice_id = str(row.get("invoice_id") or "")
            pi_id = str(row.get("stripe_payment_intent_id") or "")
            try:
                payment_intent = await self._retrieve_payment_intent(pi_id, accounts)
                status = str((payment_intent or {}).get("status") or "")
                if status in {"requires_payment_method", "canceled"}:
                    await self._record_settling_failure(row, payment_intent or {})
                    counts["repaired"] += 1
                    checked.setdefault(invoice_id, [])
                    continue
            except Exception as exc:
                counts["failed"] += 1
                counts["errors"].append(f"settling debit {pi_id} lookup failed: {exc}")
                lookup_failed.add(invoice_id)
                continue
            checked.setdefault(invoice_id, [])
            created_at = row.get("created_at")
            if isinstance(created_at, datetime) and created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=UTC)
            if (
                not isinstance(created_at, datetime)
                or now - created_at < ACH_PROCESSING_STALE_AFTER
                or pi_id in listed
            ):
                continue
            listed.add(pi_id)
            counts["stale_ach_processing"].append(
                {
                    "payment_intent_id": pi_id,
                    "created_at": created_at,
                    "age_days": (now - created_at).days,
                    "invoice_id": invoice_id,
                    "stripe_status": status or "not_found",
                }
            )
            if row.get("settling_alerted"):
                continue
            # No day count in the text, so Sentry groups repeats as one issue.
            capture_message(
                f"Autopay ladder stuck on a settling debit: invoice={invoice_id} "
                f"pi={pi_id} stripe_status={status or 'not_found'}; reconcile by hand",
                level="warning",
            )
            checked.setdefault(invoice_id, []).append(pi_id)
        for invoice_id, alerted_pis in checked.items():
            if invoice_id in lookup_failed:
                continue
            try:
                await self._settling_debits.mark_settling_checked(
                    invoice_id=invoice_id, now=now, alerted_pis=alerted_pis
                )
            except Exception as exc:
                counts["errors"].append(f"settling debit {invoice_id} stamp failed: {exc}")

    async def _stripe_accounts(self) -> list[str | None]:
        """Accounts a PaymentIntent may live on: the academy's connected account
        (direct charges) first, then the platform."""
        if self._connected_accounts is None:
            return [None]
        account = await self._connected_accounts.get_for_academy()
        stripe_account_id = getattr(account, "stripe_account_id", None)
        return [stripe_account_id, None] if stripe_account_id else [None]

    async def _retrieve_payment_intent(
        self, pi_id: str, accounts: list[str | None]
    ) -> dict[str, Any] | None:
        for account in accounts:
            kwargs = {"stripe_account": account} if account else {}
            try:
                return await self._stripe.retrieve_payment_intent(pi_id, **kwargs)
            except StripeResourceNotFound:
                continue
        return None

    async def _record_settling_failure(
        self, row: dict[str, Any], payment_intent: dict[str, Any]
    ) -> None:
        """The failed attempt row, keyed exactly as the lost webhook keys it."""
        invoice_id = str(row["invoice_id"])
        pi_id = str(payment_intent.get("id") or row["stripe_payment_intent_id"])
        last_error = payment_intent.get("last_payment_error") or {}
        if not isinstance(last_error, dict):
            last_error = {}
        failure_code = str(
            last_error.get("decline_code")
            or last_error.get("code")
            or ("payment_intent_canceled" if payment_intent.get("status") == "canceled" else "")
            or "unknown"
        )
        pay_link = str(row.get("idempotency_key") or "").startswith("invoice-checkout-")
        prefix = "invoice-checkout-failed" if pay_link else "autopay-failed"
        await self._ledger.record_payment_attempt(
            invoice_id=invoice_id,
            parent_id=str(row.get("parent_id") or "unknown"),
            amount_cents=int(row.get("amount_cents") or payment_intent.get("amount") or 0),
            currency=str(row.get("currency") or payment_intent.get("currency") or "usd").lower(),
            status="failed",
            stripe_payment_intent_id=pi_id,
            stripe_checkout_session_id=row.get("stripe_checkout_session_id") or None,
            failure_code=failure_code,
            failure_message=str(
                last_error.get("message") or "Payment failed (found by reconciliation)"
            ),
            idempotency_key=f"{prefix}:{invoice_id}:{pi_id}",
        )

    def _stale_ach_processing_entry(self, payment_intent: dict[str, Any]) -> dict[str, Any] | None:
        created_ts = payment_intent.get("created")
        if created_ts is None:
            return None
        try:
            created_at = datetime.fromtimestamp(int(created_ts), tz=UTC)
        except (TypeError, ValueError, OSError):
            return None
        age = self._now() - created_at
        if age < ACH_PROCESSING_STALE_AFTER:
            return None
        return {
            "payment_intent_id": str(payment_intent.get("id") or ""),
            "created_at": created_at,
            "age_days": age.days,
        }

    async def _reconcile_one(self, payment_intent: dict[str, Any]) -> str:
        pi_id = str(payment_intent.get("id") or "")
        if not pi_id:
            raise _QuarantineReconciliation("PaymentIntent missing id")
        status = str(payment_intent.get("status") or "").lower()
        if status == "processing":
            if not _payment_intent_is_ach(payment_intent):
                # A non-ACH PI stuck in `processing` is unusual (card intents
                # resolve near-instantly); leave it for the next run rather
                # than guessing at its final state.
                return "skipped"
            metadata = payment_intent.get("metadata") or {}
            if not isinstance(metadata, dict):
                metadata = {}
            metadata_academy_id = str(metadata.get("academy_id") or "")
            if metadata_academy_id and metadata_academy_id != self._academy_id:
                raise _QuarantineReconciliation(
                    f"academy mismatch: payment_intent={metadata_academy_id} "
                    f"expected={self._academy_id}"
                )
            # ACH-in-flight: do NOT create a LedgerPayment or expect the
            # invoice to be paid yet — settlement hasn't happened. Slice G's
            # webhook handler (`_handle_autopay_pi_processing`) already
            # records the attempt; reconciliation only needs to classify this
            # PI as known-pending, not repair anything.
            return "ach_processing"
        if status != "succeeded":
            return "skipped"

        metadata = payment_intent.get("metadata") or {}
        if not isinstance(metadata, dict):
            metadata = {}
        metadata_academy_id = str(metadata.get("academy_id") or "")
        if metadata_academy_id and metadata_academy_id != self._academy_id:
            raise _QuarantineReconciliation(
                f"academy mismatch: payment_intent={metadata_academy_id} expected={self._academy_id}"
            )

        invoice_ids = self._invoice_ids_from_metadata(metadata)
        if invoice_ids:
            return await self._reconcile_balance_payment_intent(payment_intent, invoice_ids)

        invoice = await self._resolve_invoice(metadata)
        if invoice is None:
            raise _QuarantineReconciliation(f"app invoice not found for PaymentIntent {pi_id}")
        if invoice.academy_id != self._academy_id:
            raise _QuarantineReconciliation(
                f"academy mismatch: invoice={invoice.academy_id} expected={self._academy_id}"
            )
        metadata_parent_id = str(metadata.get("parent_id") or "")
        if metadata_parent_id and metadata_parent_id != invoice.parent_id:
            raise _QuarantineReconciliation(
                f"parent mismatch: invoice={invoice.parent_id} payment_intent={metadata_parent_id}"
            )

        amount_cents = int(payment_intent.get("amount") or 0)
        if amount_cents <= 0:
            raise _QuarantineReconciliation(f"PaymentIntent {pi_id} has no positive amount")
        currency = str(payment_intent.get("currency") or invoice.currency).lower()
        if currency != invoice.currency.lower():
            raise _QuarantineReconciliation(
                f"currency mismatch: invoice={invoice.currency} payment_intent={currency}"
            )

        allocation_key = f"stripe-reconcile-alloc:{pi_id}"
        existing_allocation = await self._ledger.get_payment_allocation_by_idempotency_key(
            allocation_key
        )
        if existing_allocation is not None:
            if existing_allocation.invoice_id != invoice.invoice_id:
                raise _QuarantineReconciliation(
                    "duplicate Stripe obligation: PaymentIntent already allocated "
                    f"to {existing_allocation.invoice_id}"
                )
            return "skipped"

        existing_payment = await self._ledger.get_payment_by_stripe_payment_intent_id(pi_id)
        if existing_payment is not None:
            if existing_payment.parent_id != invoice.parent_id:
                raise _QuarantineReconciliation(
                    "duplicate Stripe obligation: PaymentIntent belongs to another parent"
                )
            # A webhook (or a prior reconciliation run) already recorded this
            # PaymentIntent as a ledger payment. Skip to avoid inserting a
            # duplicate, unapplied ledger payment (phantom credit).
            return "skipped"

        now = self._now()
        payment = await self._ledger.record_payment(
            LedgerPayment(
                payment_id=f"ledger-pay-reconcile:{pi_id}",
                academy_id=invoice.academy_id,
                parent_id=invoice.parent_id,
                amount_cents=amount_cents,
                unapplied_amount_cents=amount_cents,
                currency=currency,
                status="succeeded",
                payment_method="stripe_autopay",
                stripe_payment_intent_id=pi_id,
                stripe_account_id=_payment_intent_account(payment_intent),
                stripe_invoice_id=str(metadata.get("stripe_invoice_id") or "") or None,
                paid_at=now,
                recorded_by="stripe_reconciliation",
                created_at=now,
                updated_at=now,
            ),
            idempotency_key=f"stripe-reconcile-pi:{pi_id}",
        )
        await self._ledger.allocate_payment(
            payment_id=payment.payment_id,
            invoice_id=invoice.invoice_id,
            amount_cents=amount_cents,
            idempotency_key=allocation_key,
        )
        return "repaired"

    async def _reconcile_balance_payment_intent(
        self, payment_intent: dict[str, Any], invoice_ids: list[str]
    ) -> str:
        pi_id = str(payment_intent.get("id") or "")
        metadata = payment_intent.get("metadata") or {}
        if not isinstance(metadata, dict):
            metadata = {}
        metadata_parent_id = str(metadata.get("parent_id") or "")

        amount_cents = int(payment_intent.get("amount") or 0)
        if amount_cents <= 0:
            raise _QuarantineReconciliation(f"PaymentIntent {pi_id} has no positive amount")
        currency = str(payment_intent.get("currency") or "usd").lower()

        invoices: list[LedgerInvoice] = []
        for invoice_id in sorted(invoice_ids):
            invoice = await self._ledger.get_invoice(invoice_id)
            if invoice is None:
                raise _QuarantineReconciliation(f"app invoice {invoice_id} not found")
            if invoice.academy_id != self._academy_id:
                raise _QuarantineReconciliation(
                    f"academy mismatch: invoice={invoice.academy_id} expected={self._academy_id}"
                )
            if metadata_parent_id and metadata_parent_id != invoice.parent_id:
                raise _QuarantineReconciliation(
                    f"parent mismatch: invoice={invoice.parent_id} payment_intent={metadata_parent_id}"
                )
            if currency != invoice.currency.lower():
                raise _QuarantineReconciliation(
                    f"currency mismatch: invoice={invoice.currency} payment_intent={currency}"
                )
            invoices.append(invoice)

        existing_payment = await self._ledger.get_payment_by_stripe_payment_intent_id(pi_id)
        if existing_payment is not None:
            if metadata_parent_id and existing_payment.parent_id != metadata_parent_id:
                raise _QuarantineReconciliation(
                    "duplicate Stripe obligation: PaymentIntent belongs to another parent"
                )
            # A webhook (or a prior reconciliation run) already recorded this
            # PaymentIntent as a ledger payment. Skip to avoid inserting a
            # duplicate, unapplied ledger payment (phantom credit).
            return "skipped"

        now = self._now()
        payment = await self._ledger.record_payment(
            LedgerPayment(
                payment_id=f"ledger-pay-reconcile:{pi_id}",
                academy_id=self._academy_id,
                parent_id=metadata_parent_id or invoices[0].parent_id,
                amount_cents=amount_cents,
                unapplied_amount_cents=amount_cents,
                currency=currency,
                status="succeeded",
                # A family autopay charge (L8) names its invoices the same way.
                payment_method=(
                    "stripe_autopay" if metadata.get("charge_group_id") else "stripe_checkout"
                ),
                stripe_payment_intent_id=pi_id,
                stripe_account_id=_payment_intent_account(payment_intent),
                stripe_invoice_id=str(metadata.get("stripe_invoice_id") or "") or None,
                paid_at=now,
                recorded_by="stripe_reconciliation",
                created_at=now,
                updated_at=now,
            ),
            idempotency_key=f"stripe-reconcile-pi:{pi_id}",
        )

        repaired = await allocate_checkout_payment_across_invoices(
            ledger=self._ledger,
            payment=payment,
            invoices=invoices,
            amount_cents=amount_cents,
            allocation_key_prefix=f"stripe-reconcile-alloc:{pi_id}",
            conflict_error=_QuarantineReconciliation,
        )
        return "repaired" if repaired > 0 else "skipped"

    async def _resolve_invoice(self, metadata: dict[Any, Any]) -> LedgerInvoice | None:
        invoice_id = str(metadata.get("invoice_id") or "")
        if invoice_id:
            return await self._ledger.get_invoice(invoice_id)

        enrollment_id = str(metadata.get("enrollment_id") or "")
        period = str(metadata.get("period") or metadata.get("billing_period") or "")
        if enrollment_id and period:
            return await self._ledger.get_invoice_for_enrollment_period(
                enrollment_id,
                period,
                statuses={"open", "partially_paid", "paid"},
            )
        return None

    @staticmethod
    def _invoice_ids_from_metadata(metadata: dict[Any, Any]) -> list[str]:
        raw_invoice_ids = str(metadata.get("invoice_ids") or "")
        if not raw_invoice_ids:
            return []
        invoice_ids = [item.strip() for item in raw_invoice_ids.split(",") if item.strip()]
        return sorted(dict.fromkeys(invoice_ids))


class _QuarantineReconciliation(Exception):
    pass


#: Key the connected-account search adds to each PaymentIntent it found.
_ON_ACCOUNT_KEY = "_stripe_account"


def _payment_intent_account(payment_intent: dict[str, Any]) -> str | None:
    """The connected account a PaymentIntent was found on (None = platform)."""
    return str(payment_intent.get(_ON_ACCOUNT_KEY) or "") or None


def _payment_intent_is_ach(payment_intent: dict[str, Any]) -> bool:
    """Mirror `handle_webhook_event._payment_intent_is_ach` — a `processing`
    PaymentIntent is only the expected ACH in-flight state when it is
    actually funded by `us_bank_account`. Any other funding type left
    `processing` is unusual and should not be silently reclassified."""
    method_types = payment_intent.get("payment_method_types")
    if isinstance(method_types, list) and "us_bank_account" in method_types:
        return True
    details = payment_intent.get("payment_method_details")
    if isinstance(details, dict):
        return details.get("type") == "us_bank_account" or isinstance(
            details.get("us_bank_account"), dict
        )
    return False
