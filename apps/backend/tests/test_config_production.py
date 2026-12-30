"""Production settings fail fast when a secret is missing or still on its public default."""

import pytest
from pydantic import ValidationError

from app.core.config import Settings

GOOD_PRODUCTION = {
    "ENVIRONMENT": "production",
    "SUPABASE_URL": "https://example-project.supabase.co",
    "DATABASE_URL": "postgresql+asyncpg://app:pw@db.example.internal:5432/app",
    "INTERNAL_SERVICE_KEY": "k" * 32,
}


def _settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


def test_development_keeps_local_defaults():
    settings = _settings(ENVIRONMENT="development")
    assert not settings.is_production
    assert "INTERNAL_SERVICE_KEY (at least 16 characters)" in settings.production_config_errors()


def test_production_with_real_values_loads():
    settings = _settings(**GOOD_PRODUCTION)
    assert settings.is_production
    assert settings.production_config_errors() == []


@pytest.mark.parametrize(
    "override, expected_name",
    [
        ({"INTERNAL_SERVICE_KEY": "placeholder_internal_service_key"}, "INTERNAL_SERVICE_KEY"),
        ({"INTERNAL_SERVICE_KEY": "short"}, "INTERNAL_SERVICE_KEY"),
        ({"INTERNAL_SERVICE_KEY": "<SET_IN_ENV>"}, "INTERNAL_SERVICE_KEY"),
        ({"SUPABASE_URL": "https://placeholder.supabase.co"}, "SUPABASE_URL"),
        ({"DATABASE_URL": "postgresql+asyncpg://swaram_app_user:swaram_app_pass@localhost:5432/swaram_local"}, "DATABASE_URL"),
        ({"WHATSAPP_PROVIDER": "meta"}, "WHATSAPP_WEBHOOK_VERIFY_TOKEN"),
        ({"PUBLIC_DEMO_OUTBOUND_ENABLED": True}, "DEMO_CHALLENGE_SECRET"),
        ({"RAZORPAY_KEY_ID": "rzp_test_public_id"}, "RAZORPAY_WEBHOOK_SECRET"),
    ],
)
def test_production_rejects_missing_or_public_default(override, expected_name):
    with pytest.raises(ValidationError) as exc:
        _settings(**{**GOOD_PRODUCTION, **override})
    assert expected_name in str(exc.value)


def test_error_message_names_settings_but_never_values():
    secret_like = "placeholder-" + "x" * 20
    with pytest.raises(ValidationError) as exc:
        _settings(**{**GOOD_PRODUCTION, "INTERNAL_SERVICE_KEY": secret_like})
    assert "INTERNAL_SERVICE_KEY" in str(exc.value)
    assert secret_like not in str(exc.value)


def test_feature_secrets_only_required_when_feature_is_on():
    settings = _settings(**GOOD_PRODUCTION, WHATSAPP_PROVIDER="mock", PUBLIC_DEMO_OUTBOUND_ENABLED=False)
    assert settings.production_config_errors() == []
