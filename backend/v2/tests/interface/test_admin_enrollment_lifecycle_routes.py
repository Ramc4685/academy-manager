from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend.v2.contexts.enrollment.domain.events import EnrollmentLifecycleEvent


def test_events_route_pages_with_limit_and_cursor(admin_client):
    created = admin_client.post(
        "/api/v2/admin/enrollments",
        json={
            "session_id": "sess-1",
            "student_id": "st-1",
            "parent_id": "p-1",
            "full_name": "Alice",
            "billing_mode": "free",
        },
    )
    enrollment_id = created.json()["enrollment_id"]

    base = datetime(2026, 1, 1, tzinfo=UTC)
    seed = admin_client.seed["enrollment_events"]
    seed.rows = [
        row
        for row in seed.rows
        if row.enrollment_id != enrollment_id  # drop the create-time event for a clean fixture
    ]
    for i in range(5):
        seed.rows.append(
            EnrollmentLifecycleEvent(
                event_id=f"evt-{i}",
                academy_id="acad-1",
                event_type="created",
                enrollment_id=enrollment_id,
                student_id="st-1",
                effective_at=base + timedelta(days=i),
                occurred_at=base + timedelta(days=i),
            )
        )

    first_page = admin_client.get(f"/api/v2/admin/enrollments/{enrollment_id}/events?limit=2")
    assert first_page.status_code == 200, first_page.text
    body = first_page.json()
    assert [e["event_id"] for e in body["events"]] == ["evt-4", "evt-3"]
    assert body["next_cursor"] is not None

    second_page = admin_client.get(
        f"/api/v2/admin/enrollments/{enrollment_id}/events",
        params={"limit": 2, "cursor": body["next_cursor"]},
    )
    assert second_page.status_code == 200, second_page.text
    body2 = second_page.json()
    assert [e["event_id"] for e in body2["events"]] == ["evt-2", "evt-1"]
    assert body2["next_cursor"] is not None

    third_page = admin_client.get(
        f"/api/v2/admin/enrollments/{enrollment_id}/events",
        params={"limit": 2, "cursor": body2["next_cursor"]},
    )
    body3 = third_page.json()
    assert [e["event_id"] for e in body3["events"]] == ["evt-0"]
    assert body3["next_cursor"] is None


def test_events_route_rejects_limit_over_500(admin_client):
    created = admin_client.post(
        "/api/v2/admin/enrollments",
        json={
            "session_id": "sess-1",
            "student_id": "st-1",
            "parent_id": "p-1",
            "full_name": "Alice",
            "billing_mode": "free",
        },
    )
    enrollment_id = created.json()["enrollment_id"]

    response = admin_client.get(f"/api/v2/admin/enrollments/{enrollment_id}/events?limit=1000")
    assert response.status_code == 422


def test_events_route_rejects_a_malformed_cursor(admin_client):
    created = admin_client.post(
        "/api/v2/admin/enrollments",
        json={
            "session_id": "sess-1",
            "student_id": "st-1",
            "parent_id": "p-1",
            "full_name": "Alice",
            "billing_mode": "free",
        },
    )
    enrollment_id = created.json()["enrollment_id"]

    response = admin_client.get(
        f"/api/v2/admin/enrollments/{enrollment_id}/events?cursor=not-a-cursor"
    )
    assert response.status_code == 400


def test_pause_route_rejects_missing_resume_or_review_date(admin_client):
    created = admin_client.post(
        "/api/v2/admin/enrollments",
        json={
            "session_id": "sess-1",
            "student_id": "st-1",
            "parent_id": "p-1",
            "full_name": "Alice",
            "billing_mode": "free",
        },
    )
    enrollment_id = created.json()["enrollment_id"]

    response = admin_client.post(
        f"/api/v2/admin/enrollments/{enrollment_id}/pause",
        json={
            "effective_date": "2026-05-25",
            "reason": "Medical pause",
        },
    )

    assert response.status_code == 422


def test_pause_route_requires_review_date_and_records_default_policy(admin_client):
    created = admin_client.post(
        "/api/v2/admin/enrollments",
        json={
            "session_id": "sess-1",
            "student_id": "st-1",
            "parent_id": "p-1",
            "full_name": "Alice",
            "billing_mode": "free",
        },
    )
    enrollment_id = created.json()["enrollment_id"]

    response = admin_client.post(
        f"/api/v2/admin/enrollments/{enrollment_id}/pause",
        json={
            "effective_date": "2026-05-25",
            "review_on": "2026-06-15",
            "reason": "Medical pause",
        },
    )

    assert response.status_code == 204, response.text
    assert admin_client.seed["enrollments"].rows[enrollment_id].status == "paused"
    assert admin_client.seed["sessions"].reserved["sess-1"] == 0
    waitlist_entries = list(admin_client.seed["waitlist"].entries.values())
    assert len(waitlist_entries) == 1
    assert waitlist_entries[0].student_id == "st-1"
    event = admin_client.seed["enrollment_events"].rows[-1]
    assert event.event_type == "paused"
    assert event.effective_at.date().isoformat() == "2026-05-25"
    assert event.reason == "Medical pause"
    assert event.billing_policy == "release_seat_waitlist_stop_billing"


def test_move_route_accepts_effective_date_and_returns_proration_result(admin_client):
    target = admin_client.post(
        "/api/v2/admin/sessions",
        json={
            "coach_id": "coach-2",
            "title": "Adult B",
            "location": "Court 2",
            "start_at": "2026-05-17T09:00:00Z",
            "end_at": "2026-05-17T10:30:00Z",
            "capacity": 6,
        },
    ).json()["session_id"]
    created = admin_client.post(
        "/api/v2/admin/enrollments",
        json={
            "session_id": "sess-1",
            "student_id": "st-1",
            "parent_id": "p-1",
            "full_name": "Alice",
            "billing_mode": "free",
        },
    )
    enrollment_id = created.json()["enrollment_id"]

    response = admin_client.post(
        f"/api/v2/admin/enrollments/{enrollment_id}/transfer",
        json={
            "target_session_id": target,
            "effective_date": "2026-05-25",
            "reason": "Schedule change",
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["session_id"] == target
    # Issue #669: the move reached billing with the real from/to/effective date...
    calls = admin_client.seed["move_billing_sync"].calls
    assert len(calls) == 1
    assert calls[0]["enrollment_id"] == enrollment_id
    assert calls[0]["from_session_id"] == "sess-1"
    assert calls[0]["to_session_id"] == target
    assert calls[0]["effective_at"].date().isoformat() == "2026-05-25"
    assert calls[0]["reason"] == "Schedule change"
    assert calls[0]["actor_id"]
    # ...and the audit event carries billing's answer, not a dead-port value.
    event = admin_client.seed["enrollment_events"].rows[-1]
    assert event.event_type == "moved"
    assert event.effective_at.date().isoformat() == "2026-05-25"
    assert event.billing_policy == "move_proration_current_period"
    assert event.billing_result == "debit:4000"
    assert event.metadata["invoice_id"] == "inv-move-target"
    assert event.metadata["delta_cents"] == "4000"


def test_withdraw_route_defaults_to_credit_and_accepts_refund_or_adjustment(admin_client):
    created = admin_client.post(
        "/api/v2/admin/enrollments",
        json={
            "session_id": "sess-1",
            "student_id": "st-1",
            "parent_id": "p-1",
            "full_name": "Alice",
            "billing_mode": "free",
        },
    )
    enrollment_id = created.json()["enrollment_id"]

    response = admin_client.post(
        f"/api/v2/admin/enrollments/{enrollment_id}/withdraw",
        json={
            "effective_date": "2026-05-25",
            "reason": "Moving away",
            "outcome": "refund",
        },
    )

    assert response.status_code == 204, response.text
    assert admin_client.seed["enrollments"].rows[enrollment_id].status == "withdrawn"
    event = admin_client.seed["enrollment_events"].rows[-1]
    assert event.event_type == "dropped"  # Issue #699: renamed from "withdrawn"
    assert event.effective_at.date().isoformat() == "2026-05-25"
    assert event.metadata["outcome"] == "refund"
    assert event.billing_policy == "withdrawal_refund"


def test_remove_route_requires_reason_and_records_actor(admin_client):
    created = admin_client.post(
        "/api/v2/admin/enrollments",
        json={
            "session_id": "sess-1",
            "student_id": "st-1",
            "parent_id": "p-1",
            "full_name": "Alice",
            "billing_mode": "free",
        },
    )
    enrollment_id = created.json()["enrollment_id"]

    missing_reason = admin_client.request(
        "DELETE",
        f"/api/v2/admin/enrollments/{enrollment_id}",
        json={"effective_date": "2026-05-25"},
    )
    assert missing_reason.status_code == 422

    removed = admin_client.request(
        "DELETE",
        f"/api/v2/admin/enrollments/{enrollment_id}",
        json={
            "effective_date": "2026-05-25",
            "reason": "Duplicate enrollment",
        },
    )
    assert removed.status_code == 204, removed.text
    event = admin_client.seed["enrollment_events"].rows[-1]
    assert event.event_type == "removed"
    assert event.reason == "Duplicate enrollment"
    assert event.actor_id == "u-admin"
