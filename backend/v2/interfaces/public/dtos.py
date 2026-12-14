"""Allow-listed response shapes for the anonymous public page.

Every field a stranger can receive is declared here and nowhere else. No
email, phone, internal id (academy, session, program, coach, student,
parent, user), notes, exact capacity or enrolled count may ever be added:
``tests/structural/test_public_page_dto_no_leak.py`` walks these models
recursively and fails on such a field name.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from backend.v2.contexts.identity.application.public_page_settings import (
    DEFAULT_SEATS_LEFT_THRESHOLD,
    PublicPageTheme,
)


class PublicAgeBandDto(BaseModel):
    min_age: int | None = None
    max_age: int | None = None


class PublicPriceDto(BaseModel):
    amount_cents: int
    #: "month" | "class" | "term": shown next to every price.
    period: str


class PublicSeatsDto(BaseModel):
    #: "open" | "few" | "waitlist" (full, join waitlist). A band, never a count.
    band: str
    #: Only for "few" (3 or fewer left); null otherwise.
    seats_left: int | None = None


class PublicTrialDateDto(BaseModel):
    """One date a family can book a free trial on (L9; only while the academy
    has self-booked trials on). ``slot_key`` is an opaque digest, never the
    occurrence id; send it back with the trial form to book that date."""

    slot_key: str
    starts_at: datetime


class PublicClassDto(BaseModel):
    #: Opaque id; not the internal class id and not reversible to it.
    public_id: str
    title: str
    description: str | None = None
    level: str | None = None
    age_band: PublicAgeBandDto | None = None
    days_of_week: list[str] = []
    start_time: str | None = None
    end_time: str | None = None
    timezone: str | None = None
    #: Date of a one-off class; null for a weekly class.
    starts_on: date | None = None
    location: str | None = None
    venue_address: str | None = None
    #: The class's own "what to bring" line; null when the class has none.
    what_to_bring: str | None = None
    coach_name: str | None = None
    #: Null when the academy hides prices or the class has no price.
    price: PublicPriceDto | None = None
    #: Null when the academy hides availability.
    seats: PublicSeatsDto | None = None
    #: The next bookable trial dates; empty unless self-booked trials are on.
    trial_dates: list[PublicTrialDateDto] = []


class PublicProgramDto(BaseModel):
    public_id: str
    name: str
    description: str | None = None
    level: str | None = None
    age_band: PublicAgeBandDto | None = None
    classes: list[PublicClassDto]


class PublicBrandDto(BaseModel):
    name: str
    logo_url: str | None = None
    #: The academy's own colour, or null when it set none.
    brand_color: str | None = None
    #: Paint buttons and fills with this (the brand colour, nudged only when
    #: needed so ``brand_on_color`` on it clears WCAG AA 4.5:1).
    brand_fill: str
    #: Text colour on ``brand_fill``.
    brand_on_color: str


class PublicVenueDto(BaseModel):
    address: str | None = None
    hours_text: str | None = None


class PublicAcademyDto(PublicBrandDto):
    venue: PublicVenueDto
    timezone: str | None = None
    currency: str
    #: The academy's support email only (owner decision: no phone on the
    #: public page). Null when the academy has not set a contact email.
    support_email: str | None = None


class PublicPageFlagsDto(BaseModel):
    trials_open: bool
    show_price: bool
    show_availability: bool
    price_period_default: str
    privacy_notice_url: str | None = None
    #: "floodlit" | "daylight" | "showcase": the academy's chosen look.
    theme: PublicPageTheme = "floodlit"
    #: The class rows already apply it (a "few" band carries the number only
    #: at or below it); sent so the page and its tests can read the setting.
    seats_left_threshold: int = Field(default=DEFAULT_SEATS_LEFT_THRESHOLD, ge=0, le=20)
    #: Footer legal links; null when the academy has not set them.
    terms_url: str | None = None
    refund_policy_url: str | None = None


class PublicGalleryPhotoDto(BaseModel):
    """A gallery photo: the address and caption only. The consent record and
    who confirmed it stay server-side."""

    url: str
    caption: str = ""


class PublicCoachDto(BaseModel):
    """A coach the academy chose to show, with the photo and short bio the
    academy wrote. Name comes from the membership-gated coach name lookup."""

    name: str
    photo_url: str | None = None
    bio: str = ""


class PublicFaqDto(BaseModel):
    question: str
    answer: str


class PublicAcademyPageDto(BaseModel):
    state: Literal["published"] = "published"
    academy: PublicAcademyDto
    page: PublicPageFlagsDto
    programs: list[PublicProgramDto]
    #: Published classes that belong to no (active) program.
    ungrouped_classes: list[PublicClassDto]
    #: Landing-page content the academy wrote. Every default is today's page.
    hero_photo_url: str | None = None
    about_text: str = ""
    highlights: list[str] = []
    gallery: list[PublicGalleryPhotoDto] = []
    #: Coaches shown with a photo/bio. Coaches with no profile appear only as
    #: the per-class ``coach_name`` (today's behaviour).
    coaches: list[PublicCoachDto] = []
    #: Empty = the page shows its standard questions.
    faqs: list[PublicFaqDto] = []


class PublicAcademyNotPublishedDto(BaseModel):
    """The page exists but the owner has not switched it on: branding only."""

    state: Literal["not_published"] = "not_published"
    academy: PublicBrandDto


class PublicTrialRequestAckDto(BaseModel):
    """The ONE answer to an accepted trial request (Lane B4).

    Identical for a new inquiry, a repeat of one already on file and a
    honeypot hit, so the form cannot be used to learn who has already asked
    (brief section 5). Carries nothing about the stored row.
    """

    state: Literal["received"] = "received"


class PublicTrialFormRequest(BaseModel):
    """What the anonymous trial form may send (Lane B4). Request-only.

    Deliberately absent: any academy, tenant or slug (the host decides), the
    child's name (brief section 5: not collected), ``created_by`` and any
    referrer. Unknown keys are ignored, never stored. Loose types on purpose:
    the route validates and answers with per-field messages, never with the
    submitted values echoed back.
    """

    model_config = {"extra": "ignore"}

    name: str | None = None
    email: str | None = None
    phone: str | None = None
    #: Free text as typed ("9", "5 to 8"); a number is accepted too.
    player_age: str | int | None = None
    #: A class ``public_id`` from the page, or blank for "not sure".
    class_id: str | None = None
    message: str | None = None
    #: Must be true: consent to be contacted about THIS request.
    contact_about_request: bool = False
    #: News and offers; off unless ticked.
    marketing_opt_in: bool = False
    #: Honeypot. Hidden from people and assistive technology; a bot fills it.
    website: str | None = None
    #: L9: a ``trial_dates[].slot_key`` from the page to book that date. An
    #: unknown key is treated as absent (a plain request).
    slot_key: str | None = None
    #: Cloudflare Turnstile token, checked only when booking a date.
    turnstile_token: str | None = None
    #: L9 A6-10 attribution: the "how did you hear about us" choice and the
    #: landing URL's UTM tags. Kept only when short and plain
    #: (``[A-Za-z0-9_.-]``, at most 80 characters); anything else is dropped.
    heard_from: str | None = None
    utm_source: str | None = None
    utm_medium: str | None = None
    utm_campaign: str | None = None
    #: L9 C2: the ``?ref=`` code from a family's shared link (same rule).
    referral_code: str | None = None


class PublicCertificateDto(BaseModel):
    """A certificate a parent chose to share (L5B, ``/c/<token>``).

    The minimum only: the child's first name or initial (the academy's
    choice), the level as it was when issued, the certificate number and
    issue date, and the academy's branding. No surname, no parent, no email,
    no ids, no skills list and no program.
    """

    academy: PublicBrandDto
    recipient_name: str
    level_name: str
    #: From the issue-time snapshot; null on certificates issued before it existed.
    level_number: int | None = None
    level_color: str | None = None
    cert_number: str
    #: The academy-local date it was issued.
    issued_on: date


class PublicDirectoryEntryDto(BaseModel):
    """One academy in the cross-academy directory: name and logo to show,
    ``host`` to open. Never an id, contact detail or setting."""

    slug: str
    name: str
    logo_url: str | None = None
    #: Raw sport value (e.g. ``badminton``); the client capitalises it.
    sport: str
    #: Null until academies carry a city (nothing writes ``academies.city`` yet).
    city: str | None = None
    #: The academy's canonical public host (no scheme), e.g.
    #: ``demo-academy.courtmastr.com``.
    host: str


class PublicDirectoryPageDto(BaseModel):
    items: list[PublicDirectoryEntryDto]
    #: Opaque; pass back as ``cursor`` for the next page. Null on the last page.
    next_cursor: str | None = None


#: Every model the public persona can serialise, for the no-leak test.
PUBLIC_RESPONSE_MODELS: tuple[type[BaseModel], ...] = (
    PublicDirectoryPageDto,
    PublicAcademyPageDto,
    PublicAcademyNotPublishedDto,
    PublicTrialRequestAckDto,
    PublicCertificateDto,
)

#: Every request body the public persona accepts, for the no-leak test's
#: request allow-list (these fields are what a stranger may submit).
PUBLIC_REQUEST_MODELS: tuple[type[BaseModel], ...] = (PublicTrialFormRequest,)
