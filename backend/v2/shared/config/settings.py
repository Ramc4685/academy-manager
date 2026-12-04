"""Application configuration for v2.

Sources values from env via pydantic-settings. Single source of truth — no
direct os.environ reads outside this module.
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="V2_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Literal["dev", "staging", "prod", "test"] = Field(default="dev")

    mongo_url: str = Field(
        default="mongodb://localhost:27017",
        description="Mongo connection URI. Reused with the legacy app's cluster.",
    )
    mongo_db: str = Field(default="academy_manager")

    default_academy_id: str = Field(
        default="default-academy",
        description=(
            "Single-tenant academy ID per ADR-0006. Auth claims will carry this "
            "value today; multi-tenancy is a config flip later. "
            "In SaaS mode (saas_mode=True) this value is ignored for tenant resolution."
        ),
    )

    saas_mode: bool = Field(
        default=False,
        description=(
            "SaaS multi-tenant mode per ADR-0007. When True, legacy /api/* routes are "
            "forbidden and default_academy_id is not a valid tenant source."
        ),
    )
    tenancy_mode: Literal["multi_academy", "single_academy"] = Field(
        default="multi_academy",
        description=(
            "Launch tenancy mode. In single_academy mode every resolved request tenant "
            "must match primary_academy_id."
        ),
    )
    primary_academy_id: str | None = Field(default=None)
    allow_static_tenant_parent_wiring: bool = Field(
        default=False,
        description=(
            "Explicit acknowledgment that compose_parent still contains "
            "boot-frozen academy_id wiring (issue #532). Without it, composing "
            "the parent BFF with saas_mode=True and tenancy_mode=multi_academy "
            "fails closed at startup. Set only for environments (e.g. the local "
            "SaaS staging sandbox) that knowingly accept the remaining "
            "static-tenant read paths."
        ),
    )
    enable_platform_routes: bool = Field(default=True)
    enable_owner_role: bool = Field(default=False)
    enable_student_login: bool = Field(default=False)

    allowed_internal_tenant_header: str | None = Field(
        default=None,
        description=(
            "Header name accepted as an internal tenant source. Only honoured when "
            "saas_mode=True, the value is non-None, AND the request also presents "
            "the proxy shared secret via x-cm-proxy-auth (proxy_shared_secret must "
            "be configured — no secret means the header is ignored). The header "
            "value must name a registered academy. Used for internal jobs and "
            "platform admin tooling only; never sent by browsers (not in CORS "
            "allow_headers) and must be stripped from external traffic at the edge."
        ),
    )
    platform_base_domain: str | None = Field(
        default=None,
        description=(
            "Platform base domain for subdomain tenant resolution (e.g. "
            "'app.example.com'). When set, only hosts of the form "
            "<slug>.<platform_base_domain> resolve via slug lookup, preventing "
            "attacker-controlled Hosts like <victim-slug>.attacker.example from "
            "resolving the victim tenant. Unset preserves legacy first-label "
            "behaviour for existing deployments."
        ),
    )

    run_migrations_on_boot: bool = Field(default=False)

    otel_exporter_otlp_endpoint: str | None = Field(default=None)
    otel_sampling_ratio: float = Field(default=0.1, ge=0.0, le=1.0)

    sentry_dsn: str | None = Field(
        default=None,
        description="Sentry DSN. Unset ⇒ error tracking disabled (dev/test/CI default).",
    )
    sentry_traces_sample_rate: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Sentry performance-tracing sample rate. Errors-first: 0.0 by default.",
    )
    sentry_logs_enabled: bool = Field(
        default=True,
        description=(
            "Forward INFO+ application logs to Sentry Logs when a DSN is set. "
            "Free plan: 5 GB/month, 30-day retention; excess is dropped, never billed."
        ),
    )

    sentry_cron_jobs: Annotated[tuple[str, ...], NoDecode] = Field(
        default=("generate_monthly_invoices", "send_past_due_reminders"),
        description=(
            "APScheduler job ids that send Sentry Crons check-ins (comma-separated). "
            "Opt-in per job: the monthly invoice run is the job whose silent failure "
            "costs money, and the past-due reminder sweep (#774) is the one whose "
            "silent failure means nobody chases it."
        ),
    )

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(default="INFO")
    log_format: Literal["json", "console"] = Field(default="json")

    proxy_shared_secret: str | None = Field(
        default=None,
        description="Shared secret the BFF proxy presents via x-cm-proxy-auth; when it matches, CF-Connecting-IP is trusted for rate-limit keying.",
    )
    stripe_api_key: str | None = Field(default=None)
    stripe_webhook_secret: str | None = Field(default=None)
    stripe_connect_webhook_secret: str | None = Field(default=None)
    stripe_connect_client_id: str | None = Field(default=None)
    stripe_connect_callback_uri: str | None = Field(default=None)
    stripe_connect_state_secret: str | None = Field(default=None)
    house_academy_id: str | None = Field(
        default=None,
        description=(
            "The one academy whose parent charges settle on the PLATFORM Stripe "
            "account (BLNO, which is also the platform owner). Every other academy "
            "must charge through its own connected account. Set in fly.toml so a "
            "change is a reviewed commit plus an approved deploy. Unset keeps the "
            "legacy per-academy billing_settings flag (local/staging only)."
        ),
    )
    firebase_project_id: str | None = Field(default=None)
    media_storage_bucket: str | None = Field(
        default=None,
        description=(
            "Firebase Storage bucket for academy media (logo upload). Deliberately "
            "NOT derived from the project id: projects created before Oct 2024 use "
            "<project>.appspot.com and newer ones <project>.firebasestorage.app, so "
            "guessing would point uploads at a bucket that may not exist. Unset => "
            "POST /admin/academy/media answers 503 and the logo URL field still works."
        ),
    )
    cors_origins: str = Field(default="")
    frontend_url: str | None = Field(default=None)
    scheduler_tz: str = Field(default="UTC")
    resend_api_key: str | None = Field(default=None)
    unsubscribe_token_secret: str | None = Field(
        default=None,
        description=(
            "HMAC key for recipient unsubscribe links (#555). Unset ⇒ no one-click "
            "unsubscribe link is rendered (the footer falls back to a portal pointer) "
            "and the unsubscribe endpoints 404. Deliberately has no empty-string "
            "fallback: signing with an empty key would let anyone forge a link."
        ),
    )
    resend_webhook_secret: str | None = Field(
        default=None,
        description=(
            "Svix signing secret (whsec_...) for the Resend bounce/complaint webhook. "
            "Unset ⇒ the webhook route is not mounted and suppression ingestion is off. "
            "There is deliberately no empty-string fallback: verifying with a guessable "
            "key would be worse than not verifying at all (cf. issue #547)."
        ),
    )
    turnstile_secret_key: SecretStr | None = Field(
        default=None,
        description=(
            "Cloudflare Turnstile secret (V2_TURNSTILE_SECRET_KEY) for public self-booked "
            "trials (L9). Set => a booking without a valid token is refused (fail closed). "
            "Unset => the check is skipped (dev, CI)."
        ),
    )
    sender_email: str | None = Field(default=None)
    email_delivery_enabled: bool = Field(
        default=False,
        description="When True and resend_api_key is set, emails are sent via Resend. Stub adapter used otherwise.",
    )
    marketing_sender_email: str | None = Field(
        default=None,
        description=(
            "From address for campaign (marketing) mail (L11). Unset => campaigns leave "
            "from the transactional sender, as before."
        ),
    )
    email_send_max_retries: int = Field(
        default=0,
        ge=0,
        le=5,
        description=(
            "Extra attempts per email after a provider 429, or a 5xx when the send carries "
            "an idempotency key (L11). 0 => one attempt, as before."
        ),
    )
    campaign_background_send_enabled: bool = Field(
        default=False,
        description=(
            "Campaigns are queued by the request and sent by a once-a-minute resumable "
            "job (L11). Off => campaigns send inside the HTTP request, as before."
        ),
    )
    email_list_unsubscribe_enabled: bool = Field(
        default=False,
        description=(
            "Campaign mail carries RFC 8058 List-Unsubscribe headers and the academy's "
            "postal address in its footer (L11). Needs unsubscribe_token_secret."
        ),
    )
    ai_enabled: bool = Field(
        default=False,
        description=(
            "When True and anthropic_api_key is set, composition.ai wires the real "
            "Anthropic LlmPort. Otherwise the disabled port raises AiDisabled."
        ),
    )
    anthropic_api_key: SecretStr | None = Field(default=None)

    push_extra_events: str = Field(
        default="",
        description=(
            "Comma-separated opt-in push events (L11): direct_message, academy_broadcast, "
            "class_announcement. Empty => only the four original events push. "
            "PUSH_DELIVERY_ENABLED stays the global switch."
        ),
    )
    push_delivery_enabled: bool = Field(
        default=False,
        description=(
            "When True, mobile push notifications are sent through Firebase Cloud "
            "Messaging. Off ⇒ an in-memory stub records them and nothing leaves the app."
        ),
    )
    ops_alert_email: str | None = Field(
        default=None,
        description=(
            "Owner address for the daily ops digest (issue #428). Unset ⇒ the digest "
            "job logs and skips; nothing is sent."
        ),
    )
    owner_brief_email: str | None = Field(
        default=None,
        description=(
            "Owner address for the daily academy brief (issue #776). Falls back to "
            "ops_alert_email; unset both ⇒ the brief job logs and skips. Deliberately "
            "separate from the engineering ops digest: same cadence, different audience "
            "and content."
        ),
    )
    coach_digest_enabled: bool = Field(
        default=False,
        description="When True, the daily coach teaching-plan digest cron job is registered.",
    )
    coach_digest_hour: int = Field(
        default=6,
        ge=0,
        le=23,
        description="Hour (scheduler TZ) at which the daily coach digest job runs.",
    )
    parent_digest_enabled: bool = Field(
        default=False,
        description="Deprecated env default for the parent daily digest; per-academy override wins.",
    )
    parent_digest_hour: int = Field(
        default=6,
        ge=0,
        le=23,
        description="Hour (scheduler TZ) at which the daily parent digest job runs.",
    )

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _normalize_cors_origins(cls, value: object) -> str:
        if isinstance(value, list | tuple):
            return ",".join(str(item) for item in value)
        return str(value or "")

    @field_validator("marketing_sender_email", mode="before")
    @classmethod
    def _validate_marketing_sender(cls, value: object) -> str | None:
        """One clean address or ``None``. Checked once, when settings load: a
        typo or a header-breaking newline would otherwise fail every campaign
        at the provider, so it is dropped with an error log and campaigns
        leave from the transactional sender."""
        from backend.v2.shared.comms.sender_identity import InvalidSenderValue, validate_reply_to

        try:
            return validate_reply_to(value if isinstance(value, str) else None)
        except InvalidSenderValue:
            logging.getLogger(__name__).error(
                "marketing_sender_email_invalid: campaigns use the transactional sender"
            )
            return None

    @field_validator("sentry_cron_jobs", mode="before")
    @classmethod
    def _split_sentry_cron_jobs(cls, value: object) -> tuple[str, ...]:
        if isinstance(value, str):
            return _split_csv(value)
        if isinstance(value, list | tuple):
            return tuple(str(item) for item in value)
        return ()

    @model_validator(mode="after")
    def apply_legacy_deploy_fallbacks(self) -> Settings:
        """Reuse existing production deploy env names when V2_* is absent.

        The legacy Fly app already owns MONGO_URL, DB_NAME, STRIPE_API_KEY,
        and STRIPE_WEBHOOK_SECRET. V2-specific names still win when present,
        but these fallbacks let v2 mount in the existing deployment without
        duplicating hidden secrets.
        """

        if "V2_ENV" not in os.environ:
            app_env = os.environ.get("APP_ENV", "").lower()
            if app_env in {"production", "prod"}:
                self.env = "prod"
            elif app_env == "staging":
                self.env = "staging"
            elif app_env == "test":
                self.env = "test"

        if "V2_MONGO_URL" not in os.environ:
            self.mongo_url = os.environ.get("MONGO_URL", self.mongo_url)
        if "V2_MONGO_DB" not in os.environ:
            self.mongo_db = os.environ.get("DB_NAME", self.mongo_db)
        if "V2_STRIPE_API_KEY" not in os.environ:
            self.stripe_api_key = os.environ.get("STRIPE_API_KEY", self.stripe_api_key)
        if "V2_STRIPE_WEBHOOK_SECRET" not in os.environ:
            self.stripe_webhook_secret = os.environ.get(
                "STRIPE_WEBHOOK_SECRET", self.stripe_webhook_secret
            )
        if "V2_STRIPE_CONNECT_WEBHOOK_SECRET" not in os.environ:
            self.stripe_connect_webhook_secret = os.environ.get(
                "STRIPE_CONNECT_WEBHOOK_SECRET",
                self.stripe_connect_webhook_secret,
            )
        if "V2_HOUSE_ACADEMY_ID" not in os.environ:
            self.house_academy_id = (
                os.environ.get("HOUSE_ACADEMY_ID", self.house_academy_id or "") or ""
            ).strip() or None
        if "V2_TENANCY_MODE" not in os.environ and os.environ.get("APP_TENANCY_MODE"):
            self.tenancy_mode = os.environ["APP_TENANCY_MODE"].strip().lower()  # type: ignore[assignment]
        if "V2_PRIMARY_ACADEMY_ID" not in os.environ:
            self.primary_academy_id = os.environ.get("PRIMARY_ACADEMY_ID", self.primary_academy_id)
        if "V2_ENABLE_PLATFORM_ROUTES" not in os.environ:
            self.enable_platform_routes = _env_bool(
                "ENABLE_PLATFORM_ROUTES",
                self.enable_platform_routes,
            )
        if "V2_ENABLE_OWNER_ROLE" not in os.environ:
            self.enable_owner_role = _env_bool("ENABLE_OWNER_ROLE", self.enable_owner_role)
        if "V2_ENABLE_STUDENT_LOGIN" not in os.environ:
            self.enable_student_login = _env_bool(
                "ENABLE_STUDENT_LOGIN",
                self.enable_student_login,
            )
        if "V2_STRIPE_CONNECT_CLIENT_ID" not in os.environ:
            self.stripe_connect_client_id = os.environ.get(
                "STRIPE_CONNECT_CLIENT_ID", self.stripe_connect_client_id
            )
        if "V2_STRIPE_CONNECT_CALLBACK_URI" not in os.environ:
            self.stripe_connect_callback_uri = os.environ.get(
                "STRIPE_CONNECT_CALLBACK_URI", self.stripe_connect_callback_uri
            )
        if "V2_FIREBASE_PROJECT_ID" not in os.environ:
            self.firebase_project_id = os.environ.get(
                "FIREBASE_PROJECT_ID", self.firebase_project_id
            )
        if "V2_SENTRY_DSN" not in os.environ:
            self.sentry_dsn = os.environ.get("SENTRY_DSN", self.sentry_dsn)
        if (
            "V2_SENTRY_TRACES_SAMPLE_RATE" not in os.environ
            and "SENTRY_TRACES_SAMPLE_RATE" not in os.environ
            and self.env == "prod"
        ):
            # #749: nothing in the repo set this secret, so prod tracing was
            # silently 0.0 forever. Default it on in prod only; test/dev/CI
            # keep the errors-first 0.0 default, and an explicit env var
            # (either name) still wins over this.
            self.sentry_traces_sample_rate = 0.1
        if "V2_SENTRY_LOGS_ENABLED" not in os.environ and "SENTRY_LOGS_ENABLED" in os.environ:
            self.sentry_logs_enabled = os.environ["SENTRY_LOGS_ENABLED"].strip().lower() in {
                "1",
                "true",
                "yes",
            }
        if "V2_SENTRY_CRON_JOBS" not in os.environ and "SENTRY_CRON_JOBS" in os.environ:
            self.sentry_cron_jobs = _split_csv(os.environ["SENTRY_CRON_JOBS"])
        if "V2_CORS_ORIGINS" not in os.environ:
            self.cors_origins = os.environ.get("CORS_ORIGINS", self.cors_origins)
        if "V2_FRONTEND_URL" not in os.environ:
            self.frontend_url = os.environ.get("FRONTEND_URL", self.frontend_url)
        if "V2_SCHEDULER_TZ" not in os.environ:
            self.scheduler_tz = os.environ.get("SCHEDULER_TZ", self.scheduler_tz)
        if "V2_UNSUBSCRIBE_TOKEN_SECRET" not in os.environ:
            self.unsubscribe_token_secret = os.environ.get(
                "UNSUBSCRIBE_TOKEN_SECRET", self.unsubscribe_token_secret
            )
        if "V2_RESEND_WEBHOOK_SECRET" not in os.environ:
            self.resend_webhook_secret = os.environ.get(
                "RESEND_WEBHOOK_SECRET", self.resend_webhook_secret
            )
        if "V2_SENDER_EMAIL" not in os.environ:
            self.sender_email = os.environ.get("SENDER_EMAIL", self.sender_email)
        if "V2_OPS_ALERT_EMAIL" not in os.environ:
            self.ops_alert_email = os.environ.get("OPS_ALERT_EMAIL", self.ops_alert_email)
        if "V2_OWNER_BRIEF_EMAIL" not in os.environ:
            self.owner_brief_email = os.environ.get("OWNER_BRIEF_EMAIL", self.owner_brief_email)
        if "V2_EMAIL_DELIVERY_ENABLED" not in os.environ:
            self.email_delivery_enabled = _env_bool(
                "EMAIL_DELIVERY_ENABLED",
                self.email_delivery_enabled,
            )
        if "V2_PUSH_DELIVERY_ENABLED" not in os.environ:
            self.push_delivery_enabled = _env_bool(
                "PUSH_DELIVERY_ENABLED", self.push_delivery_enabled
            )
        self._validate_launch_settings()
        self._validate_production_settings()
        self._validate_production_tenancy()
        return self

    def cors_allowed_origins(self) -> list[str]:
        values = [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]
        if self.frontend_url:
            values.append(self.frontend_url.strip())
        unique: list[str] = []
        seen: set[str] = set()
        for origin in values:
            if origin not in seen:
                unique.append(origin)
                seen.add(origin)
        return unique

    def resolved_sender_email(self) -> str | None:
        """The platform From address for outbound email, or ``None``.

        See :func:`resolve_sender_address` — the one place this is decided.
        """
        return resolve_sender_address(self.sender_email, self.frontend_url)

    def email_config_warnings(self) -> dict[str, str]:
        """Production email that runs without bounce ingestion or one-click
        unsubscribe (L11 item 9), as ``{opaque code: detail}``. Never fatal:
        mail still goes out, it just cannot learn from bounces or honour links.
        The public /healthz shows only the codes; the detail, which names the
        secret, goes to the boot log and Sentry."""
        if self.env != "prod" or not (self.email_delivery_enabled and self.resend_api_key):
            return {}
        warnings: dict[str, str] = {}
        if not self.resend_webhook_secret:
            warnings["email_bounce_ingestion_off"] = (
                "RESEND_WEBHOOK_SECRET is unset: bounces and complaints are not ingested, "
                "so dead addresses keep being mailed"
            )
        if not self.unsubscribe_token_secret:
            warnings["email_unsubscribe_links_off"] = (
                "UNSUBSCRIBE_TOKEN_SECRET is unset: digests and campaigns carry no unsubscribe link"
            )
        return warnings

    def _validate_production_settings(self) -> None:
        if self.env != "prod":
            return

        missing: list[str] = []
        if not _explicit_env_value("V2_MONGO_URL", "MONGO_URL"):
            missing.append("mongo_url")
        if not _explicit_env_value("V2_MONGO_DB", "DB_NAME"):
            missing.append("mongo_db")
        if not _explicit_env_value("V2_FIREBASE_PROJECT_ID", "FIREBASE_PROJECT_ID"):
            missing.append("firebase_project_id")
        if not _explicit_env_value("V2_STRIPE_API_KEY", "STRIPE_API_KEY"):
            missing.append("stripe_api_key")
        if not _explicit_env_value("V2_STRIPE_WEBHOOK_SECRET", "STRIPE_WEBHOOK_SECRET"):
            missing.append("stripe_webhook_secret")
        if "*" in self.cors_allowed_origins():
            missing.append("cors_origins_without_wildcard")
        if os.environ.get("FIREBASE_AUTH_EMULATOR_HOST", "").strip():
            # The Firebase Admin SDK skips token signature checks when this is
            # set, so anyone could mint a token for any user.
            missing.append("firebase_auth_emulator_host_unset")
        if self.email_delivery_enabled and not self.resolved_sender_email():
            # With delivery on and no address, mail would go out From an
            # address that is not ours (or not at all). Refuse to boot instead.
            missing.append("sender_email_or_frontend_url")

        if missing:
            missing_text = ", ".join(missing)
            raise ValueError(f"Missing required production v2 settings: {missing_text}")

    def _validate_launch_settings(self) -> None:
        if self.tenancy_mode not in {"multi_academy", "single_academy"}:
            raise ValueError(f"Unsupported tenancy_mode: {self.tenancy_mode}")
        if self.tenancy_mode == "single_academy" and not (
            self.primary_academy_id and self.primary_academy_id.strip()
        ):
            raise ValueError("primary_academy_id is required when tenancy_mode=single_academy")
        if (
            self.env == "prod"
            and self.tenancy_mode == "single_academy"
            and self.enable_platform_routes
        ):
            raise ValueError(
                "enable_platform_routes must be false for production single_academy launch"
            )
        if self.tenancy_mode == "single_academy" and self.enable_owner_role:
            # The owner rollup spans academies; single_academy mode exists to
            # refuse every tenant but primary_academy_id.
            raise ValueError("enable_owner_role requires tenancy_mode=multi_academy")

    def _validate_production_tenancy(self) -> None:
        """Refuse half-switched multi-academy configs in production.

        Runs after ``_validate_production_settings`` so a missing secret is
        still the first thing an operator sees.
        """
        if self.env == "prod" and self.tenancy_mode == "multi_academy" and not self.saas_mode:
            # Without saas_mode the request resolver maps EVERY request to
            # default_academy_id ("default-academy"), so BLNO's users stop
            # matching and nobody else is served either. Switching on a second
            # academy is the pair of flags, never one of them
            # (docs/runbooks/enable-multi-academy.md).
            raise ValueError(
                "tenancy_mode=multi_academy in production requires saas_mode=true "
                "(V2_SAAS_MODE); see docs/runbooks/enable-multi-academy.md"
            )
        if self.env == "prod" and self.saas_mode and self.tenancy_mode == "multi_academy":
            # SaaS mode takes the tenant from the request host. Without a base
            # domain any "<slug>.<anything>" host resolves by its first label,
            # and without the proxy secret a client-supplied x-forwarded-host
            # picks the tenant. In single_academy mode the middleware refuses
            # every tenant but the primary, so a spoofed host cannot pick one;
            # prod runs that way today with V2_SAAS_MODE set.
            missing = [
                name
                for name, value in (
                    ("platform_base_domain", self.platform_base_domain),
                    ("proxy_shared_secret", self.proxy_shared_secret),
                )
                if not (value and value.strip())
            ]
            if missing:
                raise ValueError("saas_mode in production requires " + ", ".join(missing))


def resolve_sender_address(sender_email: str | None, frontend_url: str | None) -> str | None:
    """Platform From address: ``sender_email``, else ``noreply@<frontend host>``.

    Returns ``None`` when neither resolves; callers decide whether that is
    fatal (prod settings validation, the real Resend sender) or harmless (the
    dev/test stub). The host derivation is kept exactly as it was in
    ``composition.digests._build_email_sender`` so production's resolved
    address does not move (``FRONTEND_URL=https://academy.courtmastr.com`` ->
    ``noreply@academy.courtmastr.com``).

    A plain function (not only a ``Settings`` method) because composition is
    also handed settings-shaped objects in tests.
    """
    if sender_email:
        return sender_email
    if not frontend_url:
        return None
    host = frontend_url.replace("https://", "").replace("http://", "").split("/")[0]
    return f"noreply@{host}" if host else None


def _explicit_env_value(*names: str) -> str | None:
    for name in names:
        value = os.environ.get(name)
        if value is not None and value.strip():
            return value
    return None


def _split_csv(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(",") if item.strip())


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
