"""Standalone local seed for BLno Badminton Academy.

Drops all transactional collections, keeps only the configured admin user,
then re-seeds coaches, sessions, parents, students, enrollments, payments,
attendance, expenses and payout rules from the real Apr/May 2026 roster.

All documents are written in v2-compatible schema:
  - academy_id on every document
  - session_id / student_id / enrollment_id / payment_id / expense_id string keys
  - title / capacity / amount_cents on sessions
  - parent_id / full_name on students
  - status: "succeeded" on paid payments
  - categories matching v2 Literal on expenses

Run from repo root:
    source backend/.venv/bin/activate
    python3 backend/scripts/seed_local.py

Firebase emulator mode (requires emulator running on :9099):
    FIREBASE_AUTH_ENABLED=true python3 backend/scripts/seed_local.py

No Excel file required.
"""

import asyncio
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import UTC, date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parent
sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

import bcrypt
import firebase_admin
from firebase_admin import auth as firebase_admin_auth, credentials as firebase_admin_credentials
from motor.motor_asyncio import AsyncIOMotorClient
from backend.scripts.backfill_p4_legacy_payments import map_legacy_payment
from backend.v2.shared.ids import new_ulid


def _init_firebase_admin() -> None:
    if firebase_admin._apps:
        return
    options = {"projectId": FIREBASE_PROJECT}
    try:
        cred = firebase_admin_credentials.ApplicationDefault()
        firebase_admin.initialize_app(cred, options)
    except Exception:
        firebase_admin.initialize_app(options=options)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
ADMIN_PASSWORD = os.environ.get("SEED_ADMIN_PASSWORD", "CHANGE_ME")
COACH_PASSWORD = os.environ.get("SEED_COACH_PASSWORD", "CHANGE_ME")
PARENT_PASSWORD = os.environ.get("SEED_PARENT_PASSWORD", "CHANGE_ME")
FIREBASE_MODE = os.environ.get("FIREBASE_AUTH_ENABLED", "").lower() in ("1", "true", "yes")
FIREBASE_PROJECT = os.environ.get("FIREBASE_PROJECT_ID", "academy-courtmastr")
FIREBASE_EMULATOR = os.environ.get("FIREBASE_AUTH_EMULATOR_HOST", "127.0.0.1:9099")
ACADEMY_ID = "blno"
ACADEMY_NAME = "BLno Badminton Academy"
ACADEMY_TZ = "America/Chicago"

# Day-of-week abbreviation → Python weekday() int.
DOW_MAP: dict[str, int] = {"Mon": 0, "Tue": 1, "Wed": 2, "Thu": 3, "Fri": 4, "Sat": 5, "Sun": 6}


def expand_template_to_dated_sessions(
    template: dict,
    today: date,
    weeks_back: int = 4,
    weeks_forward: int = 12,
) -> list[tuple[datetime, datetime]]:
    """Expand a weekly recurring template into legacy dated session pairs."""
    dow_strs: list[str] = list(template.get("days_of_week") or [])
    dow_ints = {DOW_MAP[d] for d in dow_strs if d in DOW_MAP}
    if not dow_ints:
        return []
    sh, sm = int(template["start_time"][:2]), int(template["start_time"][3:5])
    eh, em = int(template["end_time"][:2]), int(template["end_time"][3:5])
    start = today - timedelta(weeks=weeks_back)
    end = today + timedelta(weeks=weeks_forward)
    dated: list[tuple[datetime, datetime]] = []
    cursor = start
    while cursor <= end:
        if cursor.weekday() in dow_ints:
            dated.append(
                (
                    datetime.combine(cursor, time(sh, sm), tzinfo=timezone.utc),
                    datetime.combine(cursor, time(eh, em), tzinfo=timezone.utc),
                )
            )
        cursor += timedelta(days=1)
    return dated


def _template_date(value: object) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value)
    return None


def _first_matching_template_date(template: dict[str, object], fallback: date) -> date:
    start_date = _template_date(template.get("start_date")) or fallback
    end_date = _template_date(template.get("end_date"))
    dow_ints = {
        DOW_MAP[str(day)[:3].title()]
        for day in list(template.get("days_of_week") or [])
        if str(day)[:3].title() in DOW_MAP
    }
    if not dow_ints:
        return start_date

    current = start_date
    while end_date is None or current <= end_date:
        if current.weekday() in dow_ints:
            return current
        current += timedelta(days=1)
    return start_date


def _local_datetime(
    local_date: date,
    value: object,
    timezone_name: str,
) -> datetime:
    parsed_time = time.fromisoformat(str(value))
    return datetime.combine(local_date, parsed_time, tzinfo=ZoneInfo(timezone_name)).astimezone(UTC)


def build_recurring_session_doc(
    template: dict[str, object],
    *,
    session_id: str,
    coach_id: str,
    amount_cents: int,
    created_at: datetime,
) -> dict[str, object]:
    """Build the canonical local seed session document for a weekly class."""
    timezone_name = str(template.get("timezone") or ACADEMY_TZ)
    representative_date = _first_matching_template_date(template, created_at.date())
    start_time_value = str(template["start_time"])
    end_time_value = str(template["end_time"])
    return {
        "academy_id": ACADEMY_ID,
        "session_id": session_id,
        "coach_id": coach_id,
        "title": template["name"],
        "location": template["location"],
        "capacity": template["max_students"],
        "amount_cents": amount_cents,
        "start_at": _local_datetime(representative_date, start_time_value, timezone_name),
        "end_at": _local_datetime(representative_date, end_time_value, timezone_name),
        "status": "scheduled",
        "is_deleted": False,
        "created_at": created_at,
        "days_of_week": list(template.get("days_of_week") or []),
        "start_time": start_time_value,
        "end_time": end_time_value,
        "timezone": timezone_name,
        "start_date": str(template.get("start_date") or representative_date.isoformat()),
        "end_date": str(template.get("end_date") or "2026-12-31"),
        "skill_level": template["skill_level"],
        "age_group": template["age_group"],
        "monthly_price": template["monthly_price"],
    }


def build_session_occurrence_docs(
    session_doc: dict[str, object],
    *,
    window_start: date,
    days_forward: int = 60,
    days_back: int = 0,
) -> list[dict[str, object]]:
    timezone_name = str(session_doc.get("timezone") or ACADEMY_TZ)
    active_start = _template_date(session_doc.get("start_date"))
    active_end = _template_date(session_doc.get("end_date"))
    current = window_start - timedelta(days=days_back)
    final = window_start + timedelta(days=days_forward)
    if active_start is not None:
        current = max(current, active_start)
    if active_end is not None:
        final = min(final, active_end)

    dow_ints = {
        DOW_MAP[str(day)[:3].title()]
        for day in list(session_doc.get("days_of_week") or [])
        if str(day)[:3].title() in DOW_MAP
    }
    if not dow_ints:
        return []

    session_id = str(session_doc["session_id"])
    start_time_value = str(session_doc["start_time"])
    end_time_value = str(session_doc["end_time"])
    rows: list[dict[str, object]] = []
    while current <= final:
        if current.weekday() in dow_ints:
            rows.append(
                {
                    "occurrence_id": f"{session_id}:{current.isoformat()}:{start_time_value[:5]}",
                    "academy_id": str(session_doc["academy_id"]),
                    "session_id": session_id,
                    "template_session_id": session_id,
                    "start_at": _local_datetime(current, start_time_value, timezone_name),
                    "end_at": _local_datetime(current, end_time_value, timezone_name),
                    "status": "scheduled",
                    "scheduled_coach_id": str(session_doc["coach_id"]),
                    "is_billable": True,
                    "is_payable": True,
                    # Assistant coaches ride along only when the template
                    # names some, so plain templates keep their exact shape.
                    **(
                        {"assistant_coach_ids": list(session_doc["assistant_coach_ids"])}
                        if session_doc.get("assistant_coach_ids")
                        else {}
                    ),
                }
            )
        current += timedelta(days=1)
    return rows


def is_concrete_session_for_completion(session_doc: dict[str, object]) -> bool:
    return not bool(session_doc.get("days_of_week"))


def hp(p: str) -> str:
    return bcrypt.hashpw(p.encode(), bcrypt.gensalt()).decode()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def now_str() -> str:
    return utcnow().isoformat()


def new_id() -> str:
    return str(new_ulid())


# ---------------------------------------------------------------------------
# Firebase emulator helpers
# ---------------------------------------------------------------------------


def _emulator_base() -> str:
    host = FIREBASE_EMULATOR.rstrip("/")
    if not host.startswith("http"):
        host = f"http://{host}"
    return host


def _emulator_request(path: str, payload: dict | None = None, method: str = "POST") -> dict:
    url = f"{_emulator_base()}{path}"
    data = json.dumps(payload).encode() if payload else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = json.loads(e.read())
        raise RuntimeError(body.get("error", {}).get("message", str(e))) from e


def firebase_clear_users() -> None:
    try:
        _emulator_request(
            f"/emulator/v1/projects/{FIREBASE_PROJECT}/accounts",
            method="DELETE",
            payload={},
        )
        print("  Firebase auth: cleared all users")
    except Exception as e:
        print(f"  Firebase auth clear skipped: {e}")


def firebase_create_user(email: str, password: str, display_name: str = "") -> str:
    """Create user in emulator with email pre-verified. Returns localId (Firebase UID)."""
    try:
        resp = _emulator_request(
            "/identitytoolkit.googleapis.com/v1/accounts:signUp?key=emulator-local",
            {
                "email": email,
                "password": password,
                "displayName": display_name,
                "returnSecureToken": True,
            },
        )
    except RuntimeError as e:
        if "EMAIL_EXISTS" in str(e):
            resp = _emulator_request(
                "/identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key=emulator-local",
                {"email": email, "password": password, "returnSecureToken": True},
            )
        else:
            raise
    uid = resp["localId"]
    # Mark email verified via Admin SDK so backend password-provider email check passes.
    _init_firebase_admin()
    firebase_admin_auth.update_user(uid, email_verified=True)
    return uid


def firebase_available() -> bool:
    try:
        urllib.request.urlopen(
            f"{_emulator_base()}/identitytoolkit.googleapis.com/v1/accounts:lookup?key=emulator-local",
            timeout=2,
        )
    except urllib.error.HTTPError:
        return True  # reachable, just 400/403 on bad payload
    except Exception:
        return False
    return True


# ---------------------------------------------------------------------------
# Static data
# ---------------------------------------------------------------------------

SESSIONS = [
    {
        "name": "Thursday 6:00 PM – 6:45 PM Beginner(Coach - Gowtham)",
        "skill_level": "beginner",
        "age_group": "All",
        "start_date": "2026-04-01",
        "end_date": "2026-12-31",
        "days_of_week": ["Thu"],
        "start_time": "18:00",
        "end_time": "18:45",
        "location": "Court",
        "max_students": 15,
        "monthly_price": 60.0,
        "coach_key": "Gowtham",
    },
    {
        "name": "Wednesday 6:15 PM – 7:00 PM Intermediate(Coach - Kishore)",
        "skill_level": "intermediate",
        "age_group": "All",
        "start_date": "2026-04-01",
        "end_date": "2026-12-31",
        "days_of_week": ["Wed"],
        "start_time": "18:15",
        "end_time": "19:00",
        "location": "Court",
        "max_students": 15,
        "monthly_price": 70.0,
        "coach_key": "Kishore",
    },
    {
        "name": "Thursday 6:45 PM – 7:30 PM Intermediate(Coach - Gowtham)",
        "skill_level": "intermediate",
        "age_group": "All",
        "start_date": "2026-04-01",
        "end_date": "2026-12-31",
        "days_of_week": ["Thu"],
        "start_time": "18:45",
        "end_time": "19:30",
        "location": "Court",
        "max_students": 15,
        "monthly_price": 70.0,
        "coach_key": "Gowtham",
    },
    {
        "name": "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "skill_level": "beginner",
        "age_group": "All",
        "start_date": "2026-04-01",
        "end_date": "2026-12-31",
        "days_of_week": ["Wed"],
        "start_time": "17:45",
        "end_time": "18:30",
        "location": "Court",
        "max_students": 15,
        "monthly_price": 60.0,
        "coach_key": "Kishore",
    },
]

# (child_name, parent_name, parent_email, parent_phone,
#  age, skill, session_name, billing_type, student_status,
#  emergency_contact, medical, tshirt, prev_exp,
#  apr_enrolled, apr_paid, may_enrolled, may_paid)
ROSTER = [
    (
        "Asha Example",
        "Alex Example",
        "parent01@example.com",
        "3095550100",
        6,
        "beginner",
        "Thursday 6:00 PM – 6:45 PM Beginner(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 004: 3095552004",
        "Emergency Contact 229: 3095552229",
        "S",
        "Emergency Contact 229: 3095552229",
        True,
        60.0,
        True,
        60.0,
    ),
    (
        "Ben Sample",
        "Blake Sample",
        "parent02@example.com",
        "3095550101",
        9,
        "beginner",
        "Wednesday 6:15 PM – 7:00 PM Intermediate(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 009: 3095552009",
        "",
        "",
        "",
        True,
        None,
        True,
        None,
    ),
    (
        "Chloe Tester",
        "Casey Tester",
        "parent03@example.com",
        "3095550102",
        12,
        "intermediate",
        "Wednesday 6:15 PM – 7:00 PM Intermediate(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 014: 3095552014",
        "No",
        "M",
        "",
        True,
        70.0,
        True,
        70.0,
    ),
    (
        "Dev Demo",
        "Drew Demo",
        "parent04@example.com",
        "3095550103",
        12,
        "intermediate",
        "Thursday 6:45 PM – 7:30 PM Intermediate(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 019: 3095552019",
        "NA",
        "L",
        "Some prior coaching",
        True,
        70.0,
        True,
        None,
    ),
    (
        "Elena Placeholder",
        "Emery Placeholder",
        "parent05@example.com",
        "3095550104",
        13,
        "beginner",
        "Thursday 6:45 PM – 7:30 PM Intermediate(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 025: 3095552025",
        "",
        "",
        "Some prior coaching",
        True,
        70.0,
        True,
        70.0,
    ),
    (
        "Farid Placeholder",
        "Emery Placeholder",
        "parent05@example.com",
        "3095550104",
        10,
        "beginner",
        "Thursday 6:45 PM – 7:30 PM Intermediate(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 028: 3095552028",
        "",
        "",
        "Some prior coaching",
        True,
        70.0,
        True,
        70.0,
    ),
    (
        "Grace Fixture",
        "Finley Fixture",
        "parent06@example.com",
        "3095550105",
        7,
        "beginner",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 034: 3095552034",
        "Nil",
        "",
        "Nil",
        True,
        60.0,
        True,
        60.0,
    ),
    (
        "Hari Mock",
        "Gray Mock",
        "parent07@example.com",
        "3095550106",
        11,
        "intermediate",
        "Wednesday 6:15 PM – 7:00 PM Intermediate(Coach - Kishore)",
        "Standard",
        "hold",
        "Emergency Contact 039: 3095552039",
        "",
        "",
        "Some prior coaching",
        True,
        70.0,
        False,
        None,
    ),
    (
        "Isla Seed",
        "Harper Seed",
        "parent08@example.com",
        "3095550107",
        6,
        "beginner",
        "Thursday 6:00 PM – 6:45 PM Beginner(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 045: 3095552045",
        "",
        "",
        "Emergency Contact 229: 3095552229",
        True,
        60.0,
        True,
        60.0,
    ),
    (
        "Jon Seed",
        "Harper Seed",
        "parent08@example.com",
        "3095550107",
        6,
        "beginner",
        "Thursday 6:00 PM – 6:45 PM Beginner(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 047: 3095552047",
        "",
        "",
        "Emergency Contact 229: 3095552229",
        True,
        60.0,
        True,
        60.0,
    ),
    (
        "Kavya Synthetic",
        "Indigo Synthetic",
        "parent09@example.com",
        "3095550108",
        11,
        "beginner",
        "Wednesday 6:15 PM – 7:00 PM Intermediate(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 052: 3095552052",
        "",
        "",
        "No",
        True,
        60.0,
        True,
        70.0,
    ),
    (
        "Liam Fictional",
        "Jordan Fictional",
        "parent10@example.com",
        "3095550109",
        11,
        "beginner",
        "Thursday 6:45 PM – 7:30 PM Intermediate(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 057: 3095552057",
        "",
        "",
        "Some prior coaching",
        True,
        70.0,
        True,
        70.0,
    ),
    (
        "Maya Specimen",
        "Kai Specimen",
        "parent11@example.com",
        "3095550110",
        8,
        "beginner",
        "Thursday 6:45 PM – 7:30 PM Intermediate(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 063: 3095552063",
        "",
        "",
        "Some prior coaching",
        True,
        60.0,
        True,
        None,
    ),
    (
        "Noah Trial",
        "Logan Trial",
        "parent12@example.com",
        "3095550111",
        6,
        "beginner",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 069: 3095552069",
        "",
        "",
        "Yes",
        True,
        60.0,
        True,
        60.0,
    ),
    (
        "Olivia Pattern",
        "Morgan Pattern",
        "parent13@example.com",
        "3095550112",
        12,
        "beginner",
        "Wednesday 6:15 PM – 7:00 PM Intermediate(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 074: 3095552074",
        "",
        "",
        "Some prior coaching",
        True,
        60.0,
        True,
        70.0,
    ),
    (
        "Priya Template",
        "Nova Template",
        "parent14@example.com",
        "3095550113",
        12,
        "intermediate",
        "Wednesday 6:15 PM – 7:00 PM Intermediate(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 080: 3095552080",
        "",
        "",
        "Yes",
        True,
        70.0,
        True,
        None,
    ),
    (
        "Quinn Proxy",
        "Oakley Proxy",
        "parent15@example.com",
        "3095550114",
        11,
        "beginner",
        "Thursday 6:45 PM – 7:30 PM Intermediate(Coach - Gowtham)",
        "NoCharge",
        "active",
        "Emergency Contact 085: 3095552085",
        "",
        "",
        "Some prior coaching",
        True,
        None,
        True,
        None,
    ),
    (
        "Ravi Proxy",
        "Oakley Proxy",
        "parent15@example.com",
        "3095550114",
        7,
        "beginner",
        "Wednesday 6:15 PM – 7:00 PM Intermediate(Coach - Kishore)",
        "NoCharge",
        "active",
        "Emergency Contact 085: 3095552085",
        "",
        "",
        "Some prior coaching",
        True,
        None,
        True,
        None,
    ),
    (
        "Sara Standin",
        "Parker Standin",
        "parent16@example.com",
        "3095550115",
        10,
        "beginner",
        "Thursday 6:00 PM – 6:45 PM Beginner(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 092: 3095552092",
        "",
        "",
        "No",
        True,
        60.0,
        True,
        60.0,
    ),
    (
        "Theo Dummy",
        "Reese Dummy",
        "ramchand4685@gmail.com",
        "3095550116",
        10,
        "beginner",
        "Wednesday 6:15 PM – 7:00 PM Intermediate(Coach - Kishore)",
        "NoCharge",
        "active",
        "Emergency Contact 096: 3095552096",
        "",
        "",
        "Some prior coaching",
        True,
        None,
        True,
        None,
    ),
    (
        "Uma Model",
        "Riley Model",
        "parent18@example.com",
        "3095550117",
        6,
        "beginner",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 102: 3095552102",
        "",
        "",
        "Emergency Contact 229: 3095552229",
        True,
        60.0,
        True,
        None,
    ),
    (
        "Victor Script",
        "Sage Script",
        "parent19@example.com",
        "3095550118",
        7,
        "beginner",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 107: 3095552107",
        "",
        "",
        "",
        True,
        None,
        True,
        60.0,
    ),
    (
        "Wren Stub",
        "Taylor Stub",
        "parent20@example.com",
        "3095550119",
        8,
        "intermediate",
        "Wednesday 6:15 PM – 7:00 PM Intermediate(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 112: 3095552112",
        "",
        "",
        "Yes",
        True,
        70.0,
        True,
        70.0,
    ),
    (
        "Xavier Shadow",
        "Umber Shadow",
        "parent21@example.com",
        "3095550120",
        6,
        "beginner",
        "Thursday 6:00 PM – 6:45 PM Beginner(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 117: 3095552117",
        "",
        "",
        "Emergency Contact 229: 3095552229",
        True,
        60.0,
        True,
        None,
    ),
    (
        "Yara Drill",
        "Val Drill",
        "parent22@example.com",
        "3095550121",
        6,
        "beginner",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Standard",
        "dropped",
        "Val Drill",
        "",
        "",
        "Emergency Contact 229: 3095552229",
        True,
        60.0,
        False,
        None,
    ),
    (
        "Zane Rehearsal",
        "Winter Rehearsal",
        "parent23@example.com",
        "3095550122",
        9,
        "beginner",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 126: 3095552126",
        "",
        "",
        "Emergency Contact 229: 3095552229",
        True,
        60.0,
        True,
        60.0,
    ),
    (
        "Anika Pilot",
        "Yael Pilot",
        "parent24@example.com",
        "3095550123",
        10,
        "beginner",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 131: 3095552131",
        "",
        "",
        "No",
        True,
        60.0,
        True,
        None,
    ),
    (
        "Bodhi Probe",
        "Zion Probe",
        "parent25@example.com",
        "3095550124",
        10,
        "beginner",
        "Thursday 6:45 PM – 7:30 PM Intermediate(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 136: 3095552136",
        "",
        "",
        "",
        True,
        None,
        True,
        None,
    ),
    (
        "Clara Canary",
        "Arden Canary",
        "parent26@example.com",
        "3095550125",
        6,
        "beginner",
        "Thursday 6:00 PM – 6:45 PM Beginner(Coach - Gowtham)",
        "Standard",
        "dropped",
        "Emergency Contact 141: 3095552141",
        "",
        "",
        "No",
        False,
        None,
        False,
        None,
    ),
    (
        "Dylan Sandbox",
        "Bellamy Sandbox",
        "parent27@example.com",
        "3095550126",
        6,
        "beginner",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 146: 3095552146",
        "",
        "",
        "Some prior coaching",
        True,
        60.0,
        True,
        60.0,
    ),
    (
        "Esha Staging",
        "Cameron Staging",
        "parent28@example.com",
        "3095550127",
        14,
        "intermediate",
        "Thursday 6:45 PM – 7:30 PM Intermediate(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 152: 3095552152",
        "",
        "",
        "Yes",
        True,
        70.0,
        True,
        70.0,
    ),
    (
        "Felix Preview",
        "Dakota Preview",
        "parent29@example.com",
        "3095550128",
        14,
        "intermediate",
        "Thursday 6:45 PM – 7:30 PM Intermediate(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 157: 3095552157",
        "",
        "",
        "",
        True,
        60.0,
        True,
        None,
    ),
    (
        "Gia Draft",
        "Ellis Draft",
        "parent30@example.com",
        "3095550129",
        8,
        "beginner",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 162: 3095552162",
        "",
        "",
        "",
        True,
        35.0,
        True,
        60.0,
    ),
    (
        "Hugo Outline",
        "Frankie Outline",
        "parent31@example.com",
        "3095550130",
        10,
        "intermediate",
        "Thursday 6:45 PM – 7:30 PM Intermediate(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 167: 3095552167",
        "",
        "",
        "Yes",
        True,
        70.0,
        True,
        None,
    ),
    (
        "Ines Sketch",
        "Greer Sketch",
        "parent32@example.com",
        "3095550131",
        7,
        "beginner",
        "Thursday 6:00 PM – 6:45 PM Beginner(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 172: 3095552172",
        "",
        "",
        "Emergency Contact 229: 3095552229",
        True,
        60.0,
        True,
        60.0,
    ),
    (
        "Jai Scratch",
        "Hollis Scratch",
        "parent33@example.com",
        "3095550132",
        15,
        "intermediate",
        "Thursday 6:45 PM – 7:30 PM Intermediate(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 177: 3095552177",
        "",
        "",
        "Yes",
        True,
        70.0,
        True,
        None,
    ),
    (
        "Kira Mockup",
        "Jules Mockup",
        "parent34@example.com",
        "3095550133",
        13,
        "beginner",
        "Thursday 6:00 PM – 6:45 PM Beginner(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 182: 3095552182",
        "",
        "",
        "No",
        False,
        None,
        True,
        70.0,
    ),
    (
        "Leo Paper",
        "Kendall Paper",
        "parent35@example.com",
        "3095550134",
        6,
        "beginner",
        "Thursday 6:00 PM – 6:45 PM Beginner(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 187: 3095552187",
        "",
        "",
        "",
        True,
        None,
        True,
        80.0,
    ),
    (
        "Mira Practice",
        "Lane Practice",
        "parent36@example.com",
        "3095550135",
        14,
        "beginner",
        "Wednesday 6:15 PM – 7:00 PM Intermediate(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 192: 3095552192",
        "",
        "",
        "Some prior coaching",
        False,
        None,
        True,
        70.0,
    ),
    (
        "Nico Simulated",
        "Marlow Simulated",
        "parent37@example.com",
        "3095550136",
        11,
        "beginner",
        "Wednesday 6:15 PM – 7:00 PM Intermediate(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 198: 3095552198",
        "",
        "",
        "No",
        False,
        None,
        True,
        60.0,
    ),
    (
        "Opal Notional",
        "Noel Notional",
        "parent38@example.com",
        "3095550137",
        13,
        "intermediate",
        "Wednesday 6:15 PM – 7:00 PM Intermediate(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 203: 3095552203",
        "",
        "",
        "",
        False,
        None,
        True,
        70.0,
    ),
    (
        "Pia Nominal",
        "Onyx Nominal",
        "parent39@example.com",
        "3095550138",
        12,
        "beginner",
        "Thursday 6:00 PM – 6:45 PM Beginner(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 208: 3095552208",
        "",
        "",
        "Nil",
        False,
        None,
        True,
        None,
    ),
    (
        "Rhea Nominal",
        "Onyx Nominal",
        "parent39@example.com",
        "3095550138",
        10,
        "beginner",
        "Thursday 6:00 PM – 6:45 PM Beginner(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 208: 3095552208",
        "",
        "",
        "Nil",
        False,
        None,
        True,
        None,
    ),
    (
        "Sam Generic",
        "Peyton Generic",
        "parent40@example.com",
        "3095550139",
        7,
        "beginner",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 214: 3095552214",
        "",
        "",
        "Some prior coaching",
        False,
        None,
        True,
        60.0,
    ),
    (
        "Tara Ersatz",
        "Quincy Ersatz",
        "parent41@example.com",
        "3095550140",
        7,
        "beginner",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Standard",
        "active",
        "Emergency Contact 220: 3095552220",
        "",
        "",
        "Emergency Contact 229: 3095552229",
        False,
        None,
        True,
        60.0,
    ),
    (
        "Veda Decoy",
        "Rowan Decoy",
        "parent42@example.com",
        "3095550141",
        8,
        "beginner",
        "Thursday 6:00 PM – 6:45 PM Beginner(Coach - Gowtham)",
        "Standard",
        "active",
        "Emergency Contact 225: 3095552225",
        "",
        "",
        "Some prior coaching",
        False,
        None,
        True,
        None,
    ),
]

ATTENDANCE_LOG = [
    # (date, session_name, student_name, status)
    (
        "2026-05-07",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Grace Fixture",
        "present",
    ),
    (
        "2026-05-07",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Noah Trial",
        "present",
    ),
    (
        "2026-05-07",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Uma Model",
        "present",
    ),
    (
        "2026-05-07",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Victor Script",
        "present",
    ),
    (
        "2026-05-07",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Zane Rehearsal",
        "present",
    ),
    (
        "2026-05-07",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Anika Pilot",
        "present",
    ),
    (
        "2026-05-07",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Dylan Sandbox",
        "present",
    ),
    (
        "2026-05-07",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "Gia Draft",
        "present",
    ),
]

MOVE_LOG = [
    # (kid, from_session, to_session, effective_period, permanent)
    (
        "Kira Mockup",
        "Thursday 6:00 PM – 6:45 PM Beginner(Coach - Gowtham)",
        "Thursday 6:45 PM – 7:30 PM Intermediate(Coach - Gowtham)",
        "2026-05",
        True,
    ),
    (
        "Noah Trial",
        "Thursday 6:00 PM – 6:45 PM Beginner(Coach - Gowtham)",
        "Wednesday 5:45 PM – 6:30 PM Beginner(Coach - Kishore)",
        "2026-05",
        True,
    ),
    (
        "Elena Placeholder",
        "Thursday 6:45 PM – 7:30 PM Intermediate(Coach - Gowtham)",
        "Thursday 6:45 PM – 7:30 PM Intermediate(Coach - Gowtham)",
        "2026-04",
        True,
    ),
]

# category must match v2 Expense Literal["rent","equipment","salary","marketing","other"]
EXPENSES = [
    {
        "category": "rent",
        "note": "Monthly rent – Apr 2026",
        "amount_cents": 80000,
        "date": "2026-04-01",
    },
    {
        "category": "rent",
        "note": "Monthly rent – May 2026",
        "amount_cents": 80000,
        "date": "2026-05-01",
    },
    {
        "category": "other",
        "note": "Other expenses – Apr 2026",
        "amount_cents": 15000,
        "date": "2026-04-01",
    },
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def split_name(full: str) -> tuple[str, str]:
    parts = full.strip().split()
    if len(parts) <= 1:
        return (parts[0] if parts else ""), ""
    return parts[0], " ".join(parts[1:])


def age_to_dob(age: int) -> str:
    if not age:
        return ""
    return (datetime.now() - timedelta(days=365 * age)).strftime("%Y-%m-%d")


def _parse_emergency_phone(raw: str) -> str:
    found = re.findall(r"\d[\d\s\-]{7,}", raw)
    return found[0].strip() if found else raw


async def _upsert_seed_ledger_records(db, payment_doc: dict) -> None:
    mapped = map_legacy_payment(payment_doc)
    if mapped is None:
        return

    invoice = mapped["invoice"]
    line = mapped["line"]
    ledger_payment = mapped["ledger_payment"]
    allocation = mapped["allocation"]

    await db.invoices.update_one(
        {"academy_id": invoice["academy_id"], "invoice_id": invoice["invoice_id"]},
        {"$set": invoice},
        upsert=True,
    )
    await db.invoice_lines.update_one(
        {"academy_id": line["academy_id"], "line_id": line["line_id"]},
        {"$set": line},
        upsert=True,
    )
    if ledger_payment:
        await db.ledger_payments.update_one(
            {
                "academy_id": ledger_payment["academy_id"],
                "payment_id": ledger_payment["payment_id"],
            },
            {"$set": ledger_payment},
            upsert=True,
        )
    if allocation:
        await db.payment_allocations.update_one(
            {
                "academy_id": allocation["academy_id"],
                "allocation_id": allocation["allocation_id"],
            },
            {"$set": allocation},
            upsert=True,
        )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


async def main() -> None:
    mongo_url = os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017")
    db_name = os.environ.get("DB_NAME", "academy_manager_local")
    db = AsyncIOMotorClient(mongo_url)[db_name]

    print(f"Seeding {db_name} at {mongo_url}")
    print(f"Firebase mode: {FIREBASE_MODE}  |  Academy: {ACADEMY_ID}")

    # ── Firebase emulator: clear & recreate users ──────────────────────────
    firebase_uid_map: dict[str, str] = {}  # email → firebase_uid
    if FIREBASE_MODE:
        if firebase_available():
            print("Firebase emulator reachable — clearing users")
            firebase_clear_users()
        else:
            print("WARNING: Firebase emulator not reachable; skipping auth user creation")

    admin_email = os.environ.get("ADMIN_EMAIL", "ramchand4685@gmail.com").lower()

    # ── 1. Drop transactional collections; keep admin user ─────────────────
    for col in (
        "academies",
        "academy_settings",
        "academy_memberships",
        "sessions",
        "session_occurrences",
        "students",
        "enrollments",
        "payments",
        "invoices",
        "invoice_lines",
        "ledger_payments",
        "payment_allocations",
        "account_credit_ledger",
        "credit_applications",
        "payment_attempts",
        "parent_billing_customers",
        "legacy_payments_archive",
        "expenses",
        "attendance",
        "lesson_plans",
        "progress_notes",
        "coach_payouts",
        "payout_rules",
        "move_log",
        "messages",
        "notifications",
        "invites",
        "audit_logs",
        "waivers",
        "waiver_versions",
        "waiver_acceptances",
        "platform_roles",
        "skill_programs",
        "skill_levels",
        "skills",
        "skill_criteria",
        "external_lesson_refs",
        "student_level_progress",
        "student_skill_progress",
        "test_attempts",
        "level_up_recommendations",
        "skill_certificates",
    ):
        await db[col].drop()
    await db.users.delete_many({"email": {"$ne": admin_email}})
    print("Cleared collections.")

    # ── 1a. Academy doc (Settings panels read/write this) ─────────────────
    await db.academies.update_one(
        {"_id": ACADEMY_ID},
        {
            "$set": {
                "_id": ACADEMY_ID,
                "slug": ACADEMY_ID,
                "academy_id": ACADEMY_ID,
                "display_name": ACADEMY_NAME,
                "timezone": ACADEMY_TZ,
                "contact_email": admin_email,
                "contact_phone": None,
                "hours_text": "Wed 6:15pm–7:30pm · Thu 6:00pm–9:30pm",
                "address": None,
                "created_at": utcnow(),
                "updated_at": utcnow(),
            }
        },
        upsert=True,
    )
    print(f"Academy: {ACADEMY_NAME!r} ({ACADEMY_ID}, tz={ACADEMY_TZ})")

    await db.academy_settings.update_one(
        {"academy_id": ACADEMY_ID},
        {
            "$set": {
                "settings_id": f"set_{ACADEMY_ID}",
                "academy_id": ACADEMY_ID,
                "display_name": ACADEMY_NAME,
                "timezone": ACADEMY_TZ,
                "fees": {
                    "late_fee_cents": 500,
                    "grace_days": 5,
                },
                "manual_methods": ["cash", "check", "zelle"],
                "notifications": {
                    "daily_digest_to_admin": True,
                },
                "created_at": utcnow(),
                "updated_at": utcnow(),
            }
        },
        upsert=True,
    )

    # ── Ensure admin user has v2 fields ────────────────────────────────────
    admin_firebase_uid = ""
    if FIREBASE_MODE and firebase_available():
        admin_firebase_uid = firebase_create_user(admin_email, ADMIN_PASSWORD, "Admin")
        firebase_uid_map[admin_email] = admin_firebase_uid
        print(f"  Firebase admin uid: {admin_firebase_uid[:16]}...")
    admin_doc = await db.users.find_one({"email": admin_email})
    if admin_doc:
        await db.users.update_one(
            {"_id": admin_doc["_id"]},
            {
                "$set": {
                    "academy_id": ACADEMY_ID,
                    # Owner/admin split: the seeded admin is the academy owner.
                    "role": "admin",
                    "roles": ["admin", "owner"],
                    "display_name": admin_doc.get("display_name")
                    or admin_doc.get("name")
                    or "Admin",
                    "user_id": admin_firebase_uid or str(admin_doc["_id"]),
                    "firebase_uid": admin_firebase_uid or str(admin_doc["_id"]),
                },
                "$unset": {"stripe_customer_id": ""},
            },
        )
    else:
        doc: dict = {
            "academy_id": ACADEMY_ID,
            "email": admin_email,
            "display_name": "Admin",
            "name": "Admin",
            "role": "admin",
            "roles": ["admin", "owner"],
            "status": "active",
            "is_active": True,
            "stripe_customer_id": None,
            "created_at": utcnow(),
            "updated_at": utcnow(),
        }
        if admin_firebase_uid:
            doc["user_id"] = admin_firebase_uid
            doc["firebase_uid"] = admin_firebase_uid
        else:
            doc["password_hash"] = hp(ADMIN_PASSWORD)
        r = await db.users.insert_one(doc)
        if not admin_firebase_uid:
            await db.users.update_one(
                {"_id": r.inserted_id},
                {"$set": {"user_id": str(r.inserted_id), "firebase_uid": str(r.inserted_id)}},
            )

    # ── 1b. Grant platform_admin to admin user ─────────────────────────────
    admin_doc_fresh = await db.users.find_one({"email": admin_email})
    if admin_doc_fresh:
        admin_uid_final = str(
            admin_doc_fresh.get("user_id")
            or admin_doc_fresh.get("firebase_uid")
            or admin_doc_fresh["_id"]
        )
        await db.platform_roles.update_one(
            {"user_id": admin_uid_final, "role": "platform_admin"},
            {
                "$set": {
                    "user_id": admin_uid_final,
                    "role": "platform_admin",
                    "status": "active",
                    "granted_at": utcnow(),
                },
                "$setOnInsert": {"platform_role_id": new_ulid(), "created_at": utcnow()},
            },
            upsert=True,
        )
        print(f"  Platform admin: {admin_email} -> platform_roles.platform_admin")

    # ── 1c. Admin-only operations user ─────────────────────────────────────
    # A post-split admin: holds `admin` but not `owner`, so locally you can
    # see the operations view (no refunds, pricing, payouts, reports, audit,
    # or admin/owner grants) next to the owner account above. Step 10 turns
    # `roles` into the academy_memberships row.
    ops_email = "ops@blno.academy"
    if not await db.users.find_one({"email": ops_email}):
        ops_uid = ""
        if FIREBASE_MODE and firebase_available():
            ops_uid = firebase_create_user(ops_email, ADMIN_PASSWORD, "Ops Admin")
            firebase_uid_map[ops_email] = ops_uid
        ops_doc: dict = {
            "academy_id": ACADEMY_ID,
            "email": ops_email,
            "display_name": "Ops Admin",
            "name": "Ops Admin",
            "role": "admin",
            "roles": ["admin"],
            "status": "active",
            "is_active": True,
            "stripe_customer_id": None,
            "created_at": utcnow(),
            "updated_at": utcnow(),
        }
        if ops_uid:
            ops_doc["user_id"] = ops_uid
            ops_doc["firebase_uid"] = ops_uid
        else:
            ops_doc["password_hash"] = hp(ADMIN_PASSWORD)
        r = await db.users.insert_one(ops_doc)
        if not ops_uid:
            await db.users.update_one(
                {"_id": r.inserted_id},
                {"$set": {"user_id": str(r.inserted_id), "firebase_uid": str(r.inserted_id)}},
            )
        print(f"  Admin-only user: {ops_email} (roles=['admin'], no owner)")

    # ── 2. Coaches ──────────────────────────────────────────────────────────
    coach_info = {
        "Gowtham": {"email": "gowtham@blno.academy", "display_name": "Gowtham"},
        "Kishore": {"email": "kishore@blno.academy", "display_name": "Kishore"},
    }
    coach_ids: dict[str, str] = {}
    for cname, cinfo in coach_info.items():
        cemail = cinfo["email"]
        firebase_uid = ""
        if FIREBASE_MODE and firebase_available():
            firebase_uid = firebase_create_user(cemail, COACH_PASSWORD, cname)
            firebase_uid_map[cemail] = firebase_uid
        doc = {
            "academy_id": ACADEMY_ID,
            "email": cemail,
            "display_name": cname,
            "name": cname,
            "role": "coach",
            "roles": ["coach"],
            "status": "active",
            "is_active": True,
            "stripe_customer_id": None,
            "created_at": utcnow(),
            "updated_at": utcnow(),
        }
        if firebase_uid:
            doc["user_id"] = firebase_uid
            doc["firebase_uid"] = firebase_uid
        else:
            doc["password_hash"] = hp(COACH_PASSWORD)
        r = await db.users.insert_one(doc)
        uid = firebase_uid or str(r.inserted_id)
        if not firebase_uid:
            await db.users.update_one(
                {"_id": r.inserted_id}, {"$set": {"user_id": uid, "firebase_uid": uid}}
            )
        coach_ids[cname] = uid
    print(f"Coaches: {list(coach_ids.keys())}")

    # ── 2b. Assistant coach ─────────────────────────────────────────────────
    # Role `assistant_coach`: per-session helper. Listed on the first seeded
    # session below; deliberately NO coach_rates / payout_rules row — assistants
    # are never paid through payroll (promote to coach instead).
    helper_email = "helper@blno.academy"
    helper_uid = ""
    if not await db.users.find_one({"email": helper_email}):
        if FIREBASE_MODE and firebase_available():
            helper_uid = firebase_create_user(helper_email, COACH_PASSWORD, "Helper Coach")
            firebase_uid_map[helper_email] = helper_uid
        helper_doc: dict = {
            "academy_id": ACADEMY_ID,
            "email": helper_email,
            "display_name": "Helper Coach",
            "name": "Helper Coach",
            "role": "assistant_coach",
            "roles": ["assistant_coach"],
            "status": "active",
            "is_active": True,
            "stripe_customer_id": None,
            "created_at": utcnow(),
            "updated_at": utcnow(),
        }
        if helper_uid:
            helper_doc["user_id"] = helper_uid
            helper_doc["firebase_uid"] = helper_uid
        else:
            helper_doc["password_hash"] = hp(COACH_PASSWORD)
        r = await db.users.insert_one(helper_doc)
        helper_uid = helper_uid or str(r.inserted_id)
        if not helper_doc.get("user_id"):
            await db.users.update_one(
                {"_id": r.inserted_id},
                {"$set": {"user_id": helper_uid, "firebase_uid": helper_uid}},
            )
        print(f"  Assistant coach: {helper_email} (roles=['assistant_coach'], no pay rate)")

    # ── 3. Payout rules ─────────────────────────────────────────────────────
    for cid in coach_ids.values():
        await db.payout_rules.insert_one(
            {
                "academy_id": ACADEMY_ID,
                "coach_id": cid,
                "rule_type": "revenue_percentage",
                "value": 30,
                "is_active": True,
                "created_at": utcnow(),
            }
        )

    # ── 4. Waiver ────────────────────────────────────────────────────────────
    # MongoRegistrationWaiverRepository reads waiver_templates where
    # status=="active" and assigned_to_registration==True.
    _waiver_text = "I, the parent/guardian, have read and agree to the BlNo Badminton Academy Liability Waiver."
    _waiver_template_id = new_id()
    _waiver_hash = hashlib.sha256(_waiver_text.encode()).hexdigest()
    _waiver_published_at = datetime(2026, 4, 1, tzinfo=timezone.utc)
    waiver_r = await db.waiver_templates.insert_one(
        {
            "academy_id": ACADEMY_ID,
            "waiver_template_id": _waiver_template_id,
            "name": "Standard Liability Waiver",
            "version": "2026.1",
            "body": _waiver_text,
            "content_hash": _waiver_hash,
            "effective_from": _waiver_published_at,
            "status": "active",
            "assigned_to_registration": True,
            "assigned_at": _waiver_published_at,
            "published_at": _waiver_published_at,
            "updated_at": utcnow(),
            "created_at": utcnow(),
        }
    )
    waiver_version_id = str(waiver_r.inserted_id)

    # ── 5. Sessions ─────────────────────────────────────────────────────────
    # Weekly classes are stored as recurring templates. Dated class instances
    # live in session_occurrences for the maintained local testing window.
    today = datetime.now(timezone.utc).date()
    session_ids: dict[str, str] = {}
    total_occurrences = 0
    for s in SESSIONS:
        coach_id = coach_ids[s["coach_key"]]
        amount_cents = int(s["monthly_price"] * 100)
        session_id = new_id()
        doc = build_recurring_session_doc(
            s,
            session_id=session_id,
            coach_id=coach_id,
            amount_cents=amount_cents,
            created_at=utcnow(),
        )
        if helper_uid and not session_ids:
            # The helper assists on the first seeded session only.
            doc["assistant_coach_ids"] = [helper_uid]
        await db.sessions.insert_one(doc)
        session_ids[s["name"]] = session_id

        for occurrence in build_session_occurrence_docs(
            doc,
            window_start=today,
            days_back=35,
            days_forward=60,
        ):
            await db.session_occurrences.update_one(
                {"occurrence_id": occurrence["occurrence_id"], "academy_id": ACADEMY_ID},
                {"$setOnInsert": occurrence},
                upsert=True,
            )
            total_occurrences += 1
    print(f"Sessions: {len(session_ids)} recurring templates, {total_occurrences} occurrences")

    # ── Past sessions: mark completed + seed occurrences for payout ──────────
    today_dt = datetime.now(timezone.utc)
    past_sessions = await db.sessions.find(
        {
            "academy_id": ACADEMY_ID,
            "start_at": {"$lt": today_dt},
            "$or": [{"days_of_week": {"$exists": False}}, {"days_of_week": []}],
        }
    ).to_list(length=None)

    occurrence_count = 0
    for sess in past_sessions:
        if not is_concrete_session_for_completion(sess):
            continue
        sid = str(sess.get("session_id") or sess["_id"])
        coach_id = str(sess.get("coach_id", ""))
        await db.sessions.update_one(
            {"_id": sess["_id"]},
            {"$set": {"status": "completed", "is_payable": True}},
        )
        await db.session_occurrences.update_one(
            {"occurrence_id": sid, "academy_id": ACADEMY_ID},
            {
                "$set": {
                    "start_at": sess.get("start_at"),
                    "end_at": sess.get("end_at", sess.get("start_at")),
                    "status": "completed",
                    "scheduled_coach_id": coach_id,
                    "is_billable": True,
                    "is_payable": True,
                },
                "$setOnInsert": {
                    "occurrence_id": sid,
                    "academy_id": ACADEMY_ID,
                    "session_id": sid,
                    "template_session_id": sid,
                },
            },
            upsert=True,
        )
        occurrence_count += 1
    completed_occurrences = await db.session_occurrences.update_many(
        {"academy_id": ACADEMY_ID, "start_at": {"$lt": today_dt}},
        {"$set": {"status": "completed", "is_billable": True, "is_payable": True}},
    )
    print(
        "  Past occurrences completed+seeded: "
        f"{occurrence_count + completed_occurrences.modified_count}"
    )

    # ── Coach rates (per-session billing) ────────────────────────────────────
    effective_from_dt = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rates_seeded = 0
    for cname, coach_uid in coach_ids.items():
        if not coach_uid:
            continue
        await db.coach_rates.update_one(
            {"academy_id": ACADEMY_ID, "coach_id": coach_uid, "status": "active"},
            {
                "$setOnInsert": {
                    "rate_id": new_id(),
                    "academy_id": ACADEMY_ID,
                    "coach_id": coach_uid,
                    "billing_unit": "per_session",
                    "amount_minor": 2500,
                    "currency": "usd",
                    "effective_from": effective_from_dt,
                    "effective_until": None,
                    "status": "active",
                }
            },
            upsert=True,
        )
        rates_seeded += 1
    print(f"  Coach rates seeded: {rates_seeded}")

    # ── 6. Parents / Students / Enrollments / Payments ─────────────────────
    parent_id_by_email: dict[str, str] = {}
    student_id_by_name: dict[str, str] = {}
    enrollment_count = payment_count = 0

    for row in ROSTER:
        (
            child,
            parent_display,
            email,
            phone,
            age,
            skill,
            session_name,
            billing_type,
            stu_status,
            emergency,
            medical,
            tshirt,
            prev_exp,
            apr_enr,
            apr_paid,
            may_enr,
            may_paid,
        ) = row

        email = email.lower()

        # ── Parent user ──
        if email not in parent_id_by_email:
            existing = await db.users.find_one({"email": email})
            if existing:
                # Backfill v2 fields if missing
                parent_id_by_email[email] = str(existing.get("user_id") or existing["_id"])
                await db.users.update_one(
                    {"_id": existing["_id"]},
                    {
                        "$set": {
                            "academy_id": ACADEMY_ID,
                            "display_name": existing.get("display_name")
                            or existing.get("name")
                            or parent_display,
                        },
                        "$unset": {"stripe_customer_id": ""},
                    },
                )
            else:
                firebase_uid = ""
                if FIREBASE_MODE and firebase_available():
                    firebase_uid = firebase_create_user(email, PARENT_PASSWORD, parent_display)
                    firebase_uid_map[email] = firebase_uid
                doc = {
                    "academy_id": ACADEMY_ID,
                    "email": email,
                    "display_name": parent_display,
                    "name": parent_display,
                    "phone": phone,
                    "role": "parent",
                    "roles": ["parent"],
                    "status": "active",
                    "is_active": True,
                    "stripe_customer_id": None,
                    "created_at": utcnow(),
                    "updated_at": utcnow(),
                }
                if firebase_uid:
                    doc["user_id"] = firebase_uid
                    doc["firebase_uid"] = firebase_uid
                else:
                    doc["password_hash"] = hp(PARENT_PASSWORD)
                r = await db.users.insert_one(doc)
                uid = firebase_uid or str(r.inserted_id)
                if not firebase_uid:
                    await db.users.update_one(
                        {"_id": r.inserted_id}, {"$set": {"user_id": uid, "firebase_uid": uid}}
                    )
                parent_id_by_email[email] = uid
        parent_id = parent_id_by_email[email]
        await db.parent_billing_customers.update_one(
            {"academy_id": ACADEMY_ID, "parent_id": parent_id},
            {
                "$setOnInsert": {
                    "academy_id": ACADEMY_ID,
                    "parent_id": parent_id,
                    "created_at": utcnow(),
                },
                "$set": {"updated_at": utcnow()},
            },
            upsert=True,
        )

        # ── Student ──
        first, last = split_name(child)
        full_name = f"{first} {last}".strip()
        student_id = new_id()
        stu_doc = {
            "academy_id": ACADEMY_ID,
            "student_id": student_id,
            "first_name": first,
            "last_name": last,
            "full_name": full_name,
            "dob": age_to_dob(age),
            "age": age,
            "skill_level": skill,
            "emergency_contact_name": emergency.split(":")[0].split("-")[0].strip()[:80],
            "emergency_contact_phone": _parse_emergency_phone(emergency),
            "medical_notes": medical or "",
            "t_shirt_size": tshirt or "",
            "previous_experience": prev_exp or "",
            "waiver_accepted": True,
            "waiver_date": utcnow(),
            "parent_id": parent_id,
            "parent_user_id": parent_id,
            "status": stu_status,
            "is_deleted": False,
            "created_at": utcnow(),
        }
        await db.students.insert_one(stu_doc)
        student_id_by_name[child.lower()] = student_id

        await db.waiver_acceptances.insert_one(
            {
                "academy_id": ACADEMY_ID,
                "student_id": student_id,
                "parent_id": parent_id,
                "parent_user_id": parent_id,
                "accepted_by_user_id": parent_id,
                "waiver_version_id": waiver_version_id,
                "accepted_at": utcnow(),
                "ip_address": "127.0.0.1",
            }
        )

        # ── Enrollment ──
        sid = session_ids.get(session_name)
        if not sid:
            print(f"  WARN: session not found for {child!r}: {session_name!r}")
            continue

        enrollment_id = new_id()
        en_doc = {
            "academy_id": ACADEMY_ID,
            "enrollment_id": enrollment_id,
            "session_id": sid,
            "student_id": student_id,
            "parent_id": parent_id,
            "parent_user_id": parent_id,
            "billing_type": billing_type,
            "approval_status": "approved",
            "status": "active",
            "enrolled_at": utcnow(),
            "is_deleted": False,
        }
        await db.enrollments.insert_one(en_doc)
        enrollment_count += 1

        # ── Billing ledger ──
        session_price_cents = int(
            next(s["monthly_price"] for s in SESSIONS if s["name"] == session_name) * 100
        )
        if billing_type == "Standard":
            for enrolled, paid_raw, period in (
                (apr_enr, apr_paid, "2026-04"),
                (may_enr, may_paid, "2026-05"),
            ):
                if not enrolled:
                    continue
                paid_cents = int(paid_raw * 100) if paid_raw else 0
                is_paid = paid_cents >= session_price_cents
                partial = 0 < paid_cents < session_price_cents
                payment_id = new_id()
                pay_doc = {
                    "academy_id": ACADEMY_ID,
                    "payment_id": payment_id,
                    "parent_id": parent_id,
                    "parent_user_id": parent_id,
                    "student_id": student_id,
                    "enrollment_id": enrollment_id,
                    "session_id": sid,
                    "period": period,
                    "amount_cents": session_price_cents,
                    "discount_cents": 0,
                    "final_amount_cents": session_price_cents,
                    "currency": "usd",
                    "status": "succeeded" if is_paid else "pending",
                    "refunded_cents": 0,
                    "payment_method": "Zelle" if is_paid else None,
                    "partial_paid_cents": paid_cents if partial else None,
                    "notes": "seeded",
                    "is_deleted": False,
                    "invoice_number": f"INV-{period.replace('-', '')}-{payment_id[-6:]}",
                    "created_at": utcnow(),
                    "updated_at": utcnow(),
                }
                if is_paid:
                    pay_doc["paid_at"] = utcnow()
                    pay_doc["payment_date"] = utcnow()
                await _upsert_seed_ledger_records(db, pay_doc)
                payment_count += 1

    print(
        f"Parents: {len(parent_id_by_email)}, Students: {len(student_id_by_name)}, "
        f"Enrollments: {enrollment_count}, Invoices: {payment_count}"
    )

    # ── 7. Attendance ───────────────────────────────────────────────────────
    attn_count = 0
    for attn_date, session_name, student_name, status in ATTENDANCE_LOG:
        stu_id = student_id_by_name.get(student_name.lower())
        sid = session_ids.get(session_name)
        if not (stu_id and sid):
            print(f"  WARN: attendance skip – {student_name!r}")
            continue
        coach_key = next(s["coach_key"] for s in SESSIONS if s["name"] == session_name)
        await db.attendance.update_one(
            {"session_id": sid, "student_id": stu_id, "date": attn_date},
            {
                "$set": {
                    "academy_id": ACADEMY_ID,
                    "session_id": sid,
                    "student_id": stu_id,
                    "date": attn_date,
                    "status": status,
                    "notes": "",
                    "marked_by": coach_ids.get(coach_key),
                    "marked_at": utcnow(),
                }
            },
            upsert=True,
        )
        attn_count += 1
    print(f"Attendance: {attn_count}")

    # ── 8. Move log ─────────────────────────────────────────────────────────
    for kid, from_name, to_name, period, permanent in MOVE_LOG:
        stu_id = student_id_by_name.get(kid.lower())
        from_sid = session_ids.get(from_name)
        to_sid = session_ids.get(to_name)
        if not (stu_id and from_sid and to_sid):
            continue
        await db.move_log.insert_one(
            {
                "academy_id": ACADEMY_ID,
                "student_id": stu_id,
                "from_session_id": from_sid,
                "to_session_id": to_sid,
                "effective_month": period,
                "permanent": permanent,
                "note": "seeded",
                "moved_by": None,
                "moved_at": utcnow(),
            }
        )
    print(f"Move log: {len(MOVE_LOG)}")

    # ── 9. Expenses ─────────────────────────────────────────────────────────
    for e in EXPENSES:
        expense_id = new_id()
        incurred = datetime.fromisoformat(e["date"]).replace(tzinfo=timezone.utc)
        await db.expenses.insert_one(
            {
                "academy_id": ACADEMY_ID,
                "expense_id": expense_id,
                "category": e["category"],
                "amount_cents": e["amount_cents"],
                "note": e["note"],
                "incurred_on": incurred,
                "is_deleted": False,
                "created_at": utcnow(),
            }
        )
    print(f"Expenses: {len(EXPENSES)}")

    # ── 10. Academy memberships ──────────────────────────────────────────────
    # Required by the SaaS auth middleware: every user needs an active
    # academy_memberships row or login returns MembershipNotFound (401).
    all_users = await db.users.find({"academy_id": ACADEMY_ID}).to_list(None)
    membership_count = 0
    now = utcnow()
    for u in all_users:
        uid = u.get("user_id") or u.get("firebase_uid") or str(u["_id"])
        raw_roles = u.get("roles", [])
        roles = list(raw_roles) if raw_roles else ["parent"]
        await db["academy_memberships"].update_one(
            {"academy_id": ACADEMY_ID, "user_id": uid},
            {
                "$set": {"roles": roles, "status": "active", "updated_at": now},
                "$setOnInsert": {
                    "membership_id": new_ulid(),
                    "academy_id": ACADEMY_ID,
                    "user_id": uid,
                    "invited_by": uid,
                    "invited_at": now,
                    "accepted_at": now,
                    "created_at": now,
                },
            },
            upsert=True,
        )
        membership_count += 1
    print(f"Memberships: {membership_count}")

    print("\n✓ Seed complete.")
    # Passwords come from SEED_*_PASSWORD env vars; name them, never echo the values.
    print("\nLogin credentials:")
    print(f"  Admin (platform_admin):  {admin_email} / $SEED_ADMIN_PASSWORD")
    print("  Coach:  gowtham@blno.academy | kishore@blno.academy  /  $SEED_COACH_PASSWORD")
    print("  Parent: <any parent email>  /  $SEED_PARENT_PASSWORD")


if __name__ == "__main__":
    asyncio.run(main())
