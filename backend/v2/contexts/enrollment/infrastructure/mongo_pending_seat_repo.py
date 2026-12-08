"""``PendingSeatRepository`` over ``pending_seats`` (migration 0250)."""

from __future__ import annotations

from typing import Any

from backend.v2.contexts.enrollment.domain.pending_seat import PendingSeat
from backend.v2.shared.tenancy import TenantScopedRepository
from backend.v2.shared.time.mongo import ensure_utc

_OPEN = ["pending", "activating"]


class MongoPendingSeatRepository(TenantScopedRepository):
    collection_name = "pending_seats"

    @staticmethod
    def _to_domain(doc: dict[str, Any]) -> PendingSeat:
        data = {k: v for k, v in doc.items() if k != "_id"}
        for key in ("expires_at", "created_at", "activated_at", "ended_at"):
            if data.get(key) is not None:
                data[key] = ensure_utc(data[key])
        return PendingSeat(**data)

    async def add(self, hold: PendingSeat) -> None:
        doc = hold.model_dump(mode="python")
        await self._insert_one({k: v for k, v in doc.items() if k != "academy_id"})

    async def get(self, hold_id: str) -> PendingSeat | None:
        doc = await self._find_one({"hold_id": hold_id})
        return self._to_domain(doc) if doc else None

    async def find_pending_for_session_student(
        self, session_id: str, student_id: str
    ) -> PendingSeat | None:
        doc = await self._find_one(
            {"session_id": session_id, "student_id": student_id, "status": {"$in": _OPEN}}
        )
        return self._to_domain(doc) if doc else None

    async def list_open(self) -> list[PendingSeat]:
        cursor = self._find_many({"status": {"$in": _OPEN}}, sort=[("created_at", 1)])
        return [self._to_domain(doc) async for doc in cursor]

    async def list_for_session(self, session_id: str) -> list[PendingSeat]:
        cursor = self._find_many(
            {"session_id": session_id, "status": {"$in": _OPEN}}, sort=[("created_at", 1)]
        )
        return [self._to_domain(doc) async for doc in cursor]

    async def transition(
        self, hold_id: str, *, expected: str, to: str, updates: dict[str, object] | None = None
    ) -> bool:
        result = await self._update_one(
            {"hold_id": hold_id, "status": expected},
            {"$set": {"status": to, **(updates or {})}},
        )
        return bool(result.modified_count == 1)
