"""Adapter: record a registration checkout's first month in the ledger.

Wired onto registration approval and pay-first waitlist activation from
``main.py`` (``composition/admin.py`` is at its line budget). Every repository
resolves the tenant at call time, so nothing tenant-specific is captured.
"""

from __future__ import annotations

import logging
from typing import Any

from backend.v2.contexts.billing.application.use_cases.add_invoice_line import AddInvoiceLine
from backend.v2.contexts.billing.application.use_cases.record_registration_checkout import (
    RecordRegistrationCheckoutCommand,
    RecordRegistrationCheckoutPayment,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_audit_log import (
    MongoBillingAuditLogRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_counter_repo import (
    MongoBillingCounterRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_ledger_repo import (
    MongoBillingLedgerRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_billing_settings_repo import (
    MongoBillingSettingsRepository,
)
from backend.v2.contexts.billing.infrastructure.mongo_payment_repo import MongoPaymentRepository

log = logging.getLogger(__name__)


def compose_record_registration_checkout(db: Any) -> RecordRegistrationCheckoutPayment:
    ledger = MongoBillingLedgerRepository(db)
    return RecordRegistrationCheckoutPayment(
        payments=MongoPaymentRepository(db),
        ledger=ledger,
        add_line=AddInvoiceLine(
            ledger=ledger,
            counters=MongoBillingCounterRepository(db),
            settings=MongoBillingSettingsRepository(db),
        ),
        audit=MongoBillingAuditLogRepository(db),
    )


class LedgerRegistrationCheckout:
    """``RegistrationCheckoutLedger`` over the billing use case."""

    def __init__(self, record: RecordRegistrationCheckoutPayment) -> None:
        self._record = record

    async def record_first_month(
        self,
        *,
        payment_ids: list[str],
        enrollment_id: str,
        student_id: str,
        parent_id: str,
        actor_id: str,
    ) -> None:
        """Try each of the registration's checkout payments (newest first);
        the first one that paid owns the month. Never raises: the enrollment
        is committed, and the integrity check lists any miss."""
        for payment_id in dict.fromkeys(pid for pid in payment_ids if pid):
            try:
                result = await self._record.execute(
                    RecordRegistrationCheckoutCommand(
                        payment_id=payment_id,
                        enrollment_id=enrollment_id,
                        student_id=student_id,
                        parent_id=parent_id,
                        actor_id=actor_id,
                    )
                )
            except Exception:
                log.exception(
                    "registration_checkout_ledger_failed",
                    extra={"payment_id": payment_id, "enrollment_id": enrollment_id},
                )
                return
            if result.outcome != "skipped":
                log.info(
                    "registration_checkout_ledger_%s payment=%s invoice=%s period=%s",
                    result.outcome,
                    payment_id,
                    result.invoice_id,
                    result.period,
                )
                return
            log.info(
                "registration_checkout_ledger_skipped payment=%s reason=%s",
                payment_id,
                result.reason,
            )
