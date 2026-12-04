"""Settings fallback tests for existing production deploy variables."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.v2.shared.config.settings import Settings


def _clear_production_env(monkeypatch) -> None:
    for name in (
        "APP_ENV",
        "V2_ENV",
        "MONGO_URL",
        "DB_NAME",
        "V2_MONGO_URL",
        "V2_MONGO_DB",
        "FIREBASE_PROJECT_ID",
        "V2_FIREBASE_PROJECT_ID",
        "STRIPE_API_KEY",
        "STRIPE_WEBHOOK_SECRET",
        "STRIPE_CONNECT_WEBHOOK_SECRET",
        "V2_STRIPE_API_KEY",
        "V2_STRIPE_WEBHOOK_SECRET",
        "V2_STRIPE_CONNECT_WEBHOOK_SECRET",
        "V2_STRIPE_USE_FAKE_GATEWAY",
        "JWT_SECRET",
        "CORS_ORIGINS",
        "V2_CORS_ORIGINS",
        "FRONTEND_URL",
        "V2_FRONTEND_URL",
        "APP_TENANCY_MODE",
        "PRIMARY_ACADEMY_ID",
        "ENABLE_PLATFORM_ROUTES",
        "ENABLE_OWNER_ROLE",
        "ENABLE_STUDENT_LOGIN",
        "EMAIL_DELIVERY_ENABLED",
        "V2_EMAIL_DELIVERY_ENABLED",
        "SENDER_EMAIL",
        "V2_SENDER_EMAIL",
    ):
        monkeypatch.delenv(name, raising=False)


def test_settings_reuse_legacy_deploy_env_names(monkeypatch) -> None:
    monkeypatch.delenv("V2_ENV", raising=False)
    monkeypatch.delenv("V2_MONGO_URL", raising=False)
    monkeypatch.delenv("V2_MONGO_DB", raising=False)
    monkeypatch.delenv("V2_STRIPE_API_KEY", raising=False)
    monkeypatch.delenv("V2_STRIPE_WEBHOOK_SECRET", raising=False)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MONGO_URL", "mongodb+srv://legacy")
    monkeypatch.setenv("DB_NAME", "legacy_db")
    monkeypatch.setenv("FIREBASE_PROJECT_ID", "academy-courtmastr")
    monkeypatch.setenv("V2_STRIPE_USE_FAKE_GATEWAY", "false")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_existing")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_existing")
    monkeypatch.setenv("STRIPE_CONNECT_WEBHOOK_SECRET", "whsec_connect_existing")
    # Production's real launch shape (backend/fly.toml). A prod config with
    # no tenancy mode would resolve every request to "default-academy".
    monkeypatch.setenv("APP_TENANCY_MODE", "single_academy")
    monkeypatch.setenv("PRIMARY_ACADEMY_ID", "acad_blno_badminton")
    monkeypatch.setenv("ENABLE_PLATFORM_ROUTES", "false")

    settings = Settings(_env_file=None)

    assert settings.env == "prod"
    assert settings.mongo_url == "mongodb+srv://legacy"
    assert settings.mongo_db == "legacy_db"
    assert settings.stripe_api_key == "sk_test_existing"
    assert settings.stripe_webhook_secret == "whsec_existing"
    assert settings.stripe_connect_webhook_secret == "whsec_connect_existing"


def test_v2_env_names_win_over_legacy_names(monkeypatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MONGO_URL", "mongodb+srv://legacy")
    monkeypatch.setenv("DB_NAME", "legacy_db")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_legacy")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_legacy")
    monkeypatch.setenv("STRIPE_CONNECT_WEBHOOK_SECRET", "whsec_connect_legacy")
    monkeypatch.setenv("V2_ENV", "staging")
    monkeypatch.setenv("V2_MONGO_URL", "mongodb+srv://v2")
    monkeypatch.setenv("V2_MONGO_DB", "v2_db")
    monkeypatch.setenv("V2_STRIPE_API_KEY", "sk_test_v2")
    monkeypatch.setenv("V2_STRIPE_WEBHOOK_SECRET", "whsec_v2")
    monkeypatch.setenv("V2_STRIPE_CONNECT_WEBHOOK_SECRET", "whsec_connect_v2")

    settings = Settings(_env_file=None)

    assert settings.env == "staging"
    assert settings.mongo_url == "mongodb+srv://v2"
    assert settings.mongo_db == "v2_db"
    assert settings.stripe_api_key == "sk_test_v2"
    assert settings.stripe_webhook_secret == "whsec_v2"
    assert settings.stripe_connect_webhook_secret == "whsec_connect_v2"


def test_saas_mode_defaults_to_false(monkeypatch) -> None:
    monkeypatch.delenv("V2_SAAS_MODE", raising=False)

    settings = Settings(_env_file=None)

    assert settings.saas_mode is False


def test_saas_mode_enabled_via_env(monkeypatch) -> None:
    monkeypatch.setenv("V2_SAAS_MODE", "true")

    settings = Settings(_env_file=None)

    assert settings.saas_mode is True


def test_saas_mode_false_non_saas_config(monkeypatch) -> None:
    monkeypatch.setenv("V2_SAAS_MODE", "false")

    settings = Settings(_env_file=None)

    assert settings.saas_mode is False
    assert settings.default_academy_id != ""


def test_allowed_internal_tenant_header_defaults_to_none(monkeypatch) -> None:
    monkeypatch.delenv("V2_ALLOWED_INTERNAL_TENANT_HEADER", raising=False)

    settings = Settings(_env_file=None)

    assert settings.allowed_internal_tenant_header is None


def test_allowed_internal_tenant_header_set_via_env(monkeypatch) -> None:
    monkeypatch.setenv("V2_ALLOWED_INTERNAL_TENANT_HEADER", "X-Internal-Academy-Id")

    settings = Settings(_env_file=None)

    assert settings.allowed_internal_tenant_header == "X-Internal-Academy-Id"


def test_platform_base_domain_defaults_to_none(monkeypatch) -> None:
    monkeypatch.delenv("V2_PLATFORM_BASE_DOMAIN", raising=False)

    settings = Settings(_env_file=None)

    assert settings.platform_base_domain is None


def test_platform_base_domain_set_via_env(monkeypatch) -> None:
    monkeypatch.setenv("V2_PLATFORM_BASE_DOMAIN", "app.example.com")

    settings = Settings(_env_file=None)

    assert settings.platform_base_domain == "app.example.com"


def test_launch_mode_reads_root_env_names(monkeypatch) -> None:
    monkeypatch.setenv("APP_TENANCY_MODE", "single_academy")
    monkeypatch.setenv("PRIMARY_ACADEMY_ID", "acad_launch")
    monkeypatch.setenv("ENABLE_PLATFORM_ROUTES", "false")
    monkeypatch.setenv("ENABLE_OWNER_ROLE", "false")
    monkeypatch.setenv("ENABLE_STUDENT_LOGIN", "false")

    settings = Settings(_env_file=None)

    assert settings.tenancy_mode == "single_academy"
    assert settings.primary_academy_id == "acad_launch"
    assert settings.enable_platform_routes is False
    assert settings.enable_owner_role is False
    assert settings.enable_student_login is False


def test_single_academy_mode_requires_primary_academy_id(monkeypatch) -> None:
    monkeypatch.setenv("APP_TENANCY_MODE", "single_academy")
    monkeypatch.delenv("PRIMARY_ACADEMY_ID", raising=False)

    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)

    assert "primary_academy_id" in str(exc.value)


def test_prod_settings_require_explicit_mongo_and_firebase_project(monkeypatch) -> None:
    _clear_production_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "production")

    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)

    message = str(exc.value)
    assert "mongo_url" in message
    assert "mongo_db" in message
    assert "firebase_project_id" in message
    assert "jwt" not in message.lower()


def test_prod_settings_allow_missing_jwt_secret(monkeypatch) -> None:
    _clear_production_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MONGO_URL", "mongodb+srv://prod")
    monkeypatch.setenv("DB_NAME", "academy_prod")
    monkeypatch.setenv("FIREBASE_PROJECT_ID", "academy-courtmastr")
    monkeypatch.setenv("V2_STRIPE_USE_FAKE_GATEWAY", "false")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_existing")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_existing")
    monkeypatch.setenv("APP_TENANCY_MODE", "single_academy")
    monkeypatch.setenv("PRIMARY_ACADEMY_ID", "acad_blno_badminton")
    monkeypatch.setenv("ENABLE_PLATFORM_ROUTES", "false")

    settings = Settings(_env_file=None)

    assert settings.env == "prod"
    assert settings.firebase_project_id == "academy-courtmastr"
    assert settings.primary_academy_id == "acad_blno_badminton"


def test_prod_single_academy_requires_platform_routes_disabled(monkeypatch) -> None:
    _clear_production_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MONGO_URL", "mongodb+srv://prod")
    monkeypatch.setenv("DB_NAME", "academy_prod")
    monkeypatch.setenv("FIREBASE_PROJECT_ID", "academy-courtmastr")
    monkeypatch.setenv("V2_STRIPE_USE_FAKE_GATEWAY", "false")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_existing")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_existing")
    monkeypatch.setenv("APP_TENANCY_MODE", "single_academy")
    monkeypatch.setenv("PRIMARY_ACADEMY_ID", "acad_blno_badminton")
    monkeypatch.setenv("ENABLE_PLATFORM_ROUTES", "true")

    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)

    assert "enable_platform_routes" in str(exc.value)


def test_prod_settings_require_stripe_secrets_when_real_gateway_enabled(monkeypatch) -> None:
    _clear_production_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MONGO_URL", "mongodb+srv://prod")
    monkeypatch.setenv("DB_NAME", "academy_prod")
    monkeypatch.setenv("FIREBASE_PROJECT_ID", "academy-courtmastr")
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)

    message = str(exc.value)
    assert "stripe_api_key" in message
    assert "stripe_webhook_secret" in message


def test_cors_origins_reuse_existing_env_and_dedupe(monkeypatch) -> None:
    monkeypatch.delenv("V2_CORS_ORIGINS", raising=False)
    monkeypatch.delenv("V2_FRONTEND_URL", raising=False)
    monkeypatch.setenv("CORS_ORIGINS", "https://a.example, https://b.example")
    monkeypatch.setenv("FRONTEND_URL", "https://a.example")

    settings = Settings(_env_file=None)

    assert settings.cors_allowed_origins() == ["https://a.example", "https://b.example"]


def test_email_delivery_enabled_reuses_existing_env_name(monkeypatch) -> None:
    monkeypatch.delenv("V2_EMAIL_DELIVERY_ENABLED", raising=False)
    monkeypatch.setenv("EMAIL_DELIVERY_ENABLED", "true")

    settings = Settings(_env_file=None)

    assert settings.email_delivery_enabled is True


def test_v2_email_delivery_enabled_wins_over_existing_env_name(monkeypatch) -> None:
    monkeypatch.setenv("EMAIL_DELIVERY_ENABLED", "true")
    monkeypatch.setenv("V2_EMAIL_DELIVERY_ENABLED", "false")

    settings = Settings(_env_file=None)

    assert settings.email_delivery_enabled is False


def test_sender_email_reuses_existing_env_name(monkeypatch) -> None:
    monkeypatch.delenv("V2_SENDER_EMAIL", raising=False)
    monkeypatch.setenv("SENDER_EMAIL", "noreply@courtmastr.com")

    settings = Settings(_env_file=None)

    assert settings.sender_email == "noreply@courtmastr.com"


def test_v2_sender_email_wins_over_existing_env_name(monkeypatch) -> None:
    monkeypatch.setenv("SENDER_EMAIL", "noreply@academy.courtmastr.com")
    monkeypatch.setenv("V2_SENDER_EMAIL", "noreply@courtmastr.com")

    settings = Settings(_env_file=None)

    assert settings.sender_email == "noreply@courtmastr.com"


def _prod_env(monkeypatch) -> None:
    """Minimal env for a valid prod Settings construction (#749)."""
    _clear_production_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MONGO_URL", "mongodb+srv://prod")
    monkeypatch.setenv("DB_NAME", "academy_prod")
    monkeypatch.setenv("FIREBASE_PROJECT_ID", "academy-courtmastr")
    monkeypatch.setenv("V2_STRIPE_USE_FAKE_GATEWAY", "false")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_existing")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_existing")
    monkeypatch.setenv("APP_TENANCY_MODE", "single_academy")
    monkeypatch.setenv("PRIMARY_ACADEMY_ID", "acad_blno_badminton")
    monkeypatch.setenv("ENABLE_PLATFORM_ROUTES", "false")


def test_sentry_traces_sample_rate_defaults_nonzero_in_production(monkeypatch) -> None:
    _prod_env(monkeypatch)
    monkeypatch.delenv("V2_SENTRY_TRACES_SAMPLE_RATE", raising=False)
    monkeypatch.delenv("SENTRY_TRACES_SAMPLE_RATE", raising=False)

    settings = Settings(_env_file=None)

    assert settings.env == "prod"
    assert settings.sentry_traces_sample_rate == 0.1


def test_sentry_traces_sample_rate_stays_zero_outside_production(monkeypatch) -> None:
    monkeypatch.delenv("V2_ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("V2_SENTRY_TRACES_SAMPLE_RATE", raising=False)
    monkeypatch.delenv("SENTRY_TRACES_SAMPLE_RATE", raising=False)

    settings = Settings(_env_file=None)

    assert settings.env != "prod"
    assert settings.sentry_traces_sample_rate == 0.0


def test_sentry_traces_sample_rate_explicit_env_wins_in_production(monkeypatch) -> None:
    _prod_env(monkeypatch)
    monkeypatch.setenv("V2_SENTRY_TRACES_SAMPLE_RATE", "0.5")

    settings = Settings(_env_file=None)

    assert settings.env == "prod"
    assert settings.sentry_traces_sample_rate == 0.5


def test_house_academy_id_reads_root_env_name(monkeypatch) -> None:
    monkeypatch.delenv("V2_HOUSE_ACADEMY_ID", raising=False)
    monkeypatch.setenv("HOUSE_ACADEMY_ID", " acad_blno_badminton ")

    assert Settings(_env_file=None).house_academy_id == "acad_blno_badminton"


def test_house_academy_id_v2_name_wins_and_blank_means_unset(monkeypatch) -> None:
    monkeypatch.setenv("HOUSE_ACADEMY_ID", "acad_root")
    monkeypatch.setenv("V2_HOUSE_ACADEMY_ID", "acad_v2")
    assert Settings(_env_file=None).house_academy_id == "acad_v2"

    monkeypatch.delenv("V2_HOUSE_ACADEMY_ID", raising=False)
    monkeypatch.setenv("HOUSE_ACADEMY_ID", "  ")
    assert Settings(_env_file=None).house_academy_id is None


def test_fly_toml_pins_blno_as_the_house_academy() -> None:
    """Production must name the house academy: unset silently reverts to the
    legacy per-academy flag."""
    from pathlib import Path

    fly = (Path(__file__).resolve().parents[3] / "fly.toml").read_text()
    assert 'HOUSE_ACADEMY_ID = "acad_blno_badminton"' in fly


# -- sender address -----------------------------------------------------------


def _fly_prod_env(monkeypatch) -> None:
    """``_prod_env`` plus the email-relevant lines of backend/fly.toml [env]."""
    _prod_env(monkeypatch)
    monkeypatch.setenv("V2_ENV", "prod")
    monkeypatch.setenv("V2_EMAIL_DELIVERY_ENABLED", "true")
    monkeypatch.setenv("FRONTEND_URL", "https://academy.courtmastr.com")
    monkeypatch.setenv(
        "CORS_ORIGINS", "https://academy.courtmastr.com,https://blno-academy.courtmastr.com"
    )


def test_prod_with_the_fly_toml_env_shape_boots_and_resolves_the_same_sender(
    monkeypatch,
) -> None:
    _fly_prod_env(monkeypatch)

    settings = Settings(_env_file=None)

    assert settings.env == "prod"
    assert settings.resolved_sender_email() == "noreply@academy.courtmastr.com"


def test_prod_sender_email_secret_still_wins(monkeypatch) -> None:
    _fly_prod_env(monkeypatch)
    monkeypatch.setenv("SENDER_EMAIL", "hello@courtmastr.com")

    assert Settings(_env_file=None).resolved_sender_email() == "hello@courtmastr.com"


def test_prod_refuses_to_boot_when_delivery_is_on_and_no_sender_resolves(monkeypatch) -> None:
    _fly_prod_env(monkeypatch)
    monkeypatch.delenv("FRONTEND_URL", raising=False)

    with pytest.raises(ValidationError, match="sender_email_or_frontend_url"):
        Settings(_env_file=None)


def test_prod_without_delivery_does_not_need_a_sender(monkeypatch) -> None:
    _fly_prod_env(monkeypatch)
    monkeypatch.delenv("FRONTEND_URL", raising=False)
    monkeypatch.setenv("V2_EMAIL_DELIVERY_ENABLED", "false")

    assert Settings(_env_file=None).resolved_sender_email() is None


@pytest.mark.parametrize(
    ("sender_email", "frontend_url", "expected"),
    [
        ("a@courtmastr.com", "https://academy.courtmastr.com", "a@courtmastr.com"),
        (None, "https://academy.courtmastr.com", "noreply@academy.courtmastr.com"),
        ("", "https://academy.courtmastr.com/", "noreply@academy.courtmastr.com"),
        (None, "http://localhost:3000", "noreply@localhost:3000"),
        (None, None, None),
        (None, "", None),
        (None, "https://", None),
    ],
)
def test_resolve_sender_address(sender_email, frontend_url, expected) -> None:
    from backend.v2.shared.config.settings import resolve_sender_address

    assert resolve_sender_address(sender_email, frontend_url) == expected


def _prod_multi_academy_env(monkeypatch, **extra: str) -> None:
    _clear_production_env(monkeypatch)
    for name in (
        "V2_SAAS_MODE",
        "V2_PLATFORM_BASE_DOMAIN",
        "V2_PROXY_SHARED_SECRET",
        "PRIMARY_ACADEMY_ID",
        "V2_PRIMARY_ACADEMY_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MONGO_URL", "mongodb+srv://prod")
    monkeypatch.setenv("DB_NAME", "academy_prod")
    monkeypatch.setenv("FIREBASE_PROJECT_ID", "academy-courtmastr")
    monkeypatch.setenv("V2_STRIPE_USE_FAKE_GATEWAY", "false")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_existing")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_existing")
    monkeypatch.setenv("APP_TENANCY_MODE", "multi_academy")
    for name, value in extra.items():
        monkeypatch.setenv(name, value)


def test_prod_multi_academy_without_saas_mode_is_refused(monkeypatch) -> None:
    """multi_academy without saas_mode resolves every request to
    default_academy_id ("default-academy"): a login outage for BLNO, not a
    working second tenant. Refuse the half-switch at boot."""
    _prod_multi_academy_env(monkeypatch)

    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)

    assert "saas_mode" in str(exc.value)


@pytest.mark.parametrize(
    ("missing", "extra"),
    [
        ("platform_base_domain", {"V2_PROXY_SHARED_SECRET": "s3cret"}),
        ("proxy_shared_secret", {"V2_PLATFORM_BASE_DOMAIN": "courtmastr.com"}),
    ],
)
def test_prod_saas_mode_requires_host_trust_settings(monkeypatch, missing, extra) -> None:
    """In SaaS mode the tenant comes from the host. Without a base domain any
    ``<slug>.<anything>`` host resolves by its first label, and without the
    proxy secret a client-supplied x-forwarded-host is trusted."""
    _prod_multi_academy_env(monkeypatch, V2_SAAS_MODE="true", **extra)

    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None)

    assert missing in str(exc.value)


def test_prod_saas_multi_academy_with_host_trust_settings_boots(monkeypatch) -> None:
    _prod_multi_academy_env(
        monkeypatch,
        V2_SAAS_MODE="true",
        V2_PLATFORM_BASE_DOMAIN="courtmastr.com",
        V2_PROXY_SHARED_SECRET="s3cret",
        ENABLE_PLATFORM_ROUTES="true",
    )

    settings = Settings(_env_file=None)

    assert settings.tenancy_mode == "multi_academy"
    assert settings.saas_mode is True


def test_prod_single_academy_saas_mode_boots_without_host_trust_settings(monkeypatch) -> None:
    """Today's prod: single_academy with V2_SAAS_MODE set and neither host-trust
    setting. The middleware pins every request to the primary academy, so the
    host cannot pick a tenant; the release command must still boot."""
    _prod_multi_academy_env(
        monkeypatch,
        V2_SAAS_MODE="true",
        APP_TENANCY_MODE="single_academy",
        PRIMARY_ACADEMY_ID="acad_blno_badminton",
        ENABLE_PLATFORM_ROUTES="false",
    )

    settings = Settings(_env_file=None)

    assert settings.tenancy_mode == "single_academy"
    assert settings.saas_mode is True


def test_production_refuses_to_boot_with_the_firebase_auth_emulator_host(monkeypatch) -> None:
    """With FIREBASE_AUTH_EMULATOR_HOST set the Admin SDK accepts unsigned
    tokens, so anyone could sign in as anyone."""
    monkeypatch.delenv("V2_ENV", raising=False)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MONGO_URL", "mongodb+srv://legacy")
    monkeypatch.setenv("DB_NAME", "legacy_db")
    monkeypatch.setenv("FIREBASE_PROJECT_ID", "academy-courtmastr")
    monkeypatch.setenv("V2_STRIPE_USE_FAKE_GATEWAY", "false")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_existing")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_existing")
    monkeypatch.setenv("STRIPE_CONNECT_WEBHOOK_SECRET", "whsec_connect_existing")
    monkeypatch.setenv("APP_TENANCY_MODE", "single_academy")
    monkeypatch.setenv("PRIMARY_ACADEMY_ID", "acad_blno_badminton")
    monkeypatch.setenv("ENABLE_PLATFORM_ROUTES", "false")
    monkeypatch.setenv("FIREBASE_AUTH_EMULATOR_HOST", "127.0.0.1:9099")

    with pytest.raises(ValueError, match="firebase_auth_emulator_host_unset"):
        Settings(_env_file=None)
