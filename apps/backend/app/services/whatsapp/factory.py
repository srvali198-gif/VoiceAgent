"""
Edu-Voice-Ai - WhatsApp Provider Factory
Instantiates and configures the appropriate WhatsApp provider adapter.
"""

from typing import Optional
from app.core.config import settings
from app.db.models.whatsapp import WhatsAppIntegration
from app.services.whatsapp.base import WhatsAppProvider
from app.services.whatsapp.meta import MetaCloudWhatsAppProvider
from app.services.whatsapp.mock import MockWhatsAppProvider

# Global singleton mock instance for in-memory testing assertions
_default_mock_provider = MockWhatsAppProvider()


def get_whatsapp_provider(
    integration: Optional[WhatsAppIntegration] = None,
    mock_force_failure: bool = False,
) -> WhatsAppProvider:
    """
    Returns configured WhatsAppProvider implementation.
    Prioritizes organization-specific WhatsAppIntegration settings;
    falls back to global application settings.
    """
    if mock_force_failure:
        return MockWhatsAppProvider(force_failure=True)

    provider_type = (integration and integration.provider) or settings.WHATSAPP_PROVIDER or "mock"

    if getattr(settings, "ENVIRONMENT", "").lower() in ("production", "prod") and provider_type != "meta":
        from app.core.exceptions import ConfigurationException
        raise ConfigurationException(
            message="Production environment strictly requires WHATSAPP_PROVIDER='meta'. Mock WhatsApp provider is forbidden in production.",
            details={"configured_provider": provider_type},
        )

    if provider_type == "meta":
        # Check integration metadata for custom per-org access token or phone_number_id
        meta_phone_id = (
            (integration and integration.phone_number_id)
            or (integration and integration.config_metadata.get("phone_number_id"))
            or settings.WHATSAPP_PHONE_NUMBER_ID
        )
        # Per-org token from coexistence signup is stored encrypted; legacy plaintext still accepted.
        from app.services.whatsapp.crypto import get_integration_token
        meta_token = (
            (integration and get_integration_token(integration.config_metadata))
            or settings.WHATSAPP_ACCESS_TOKEN
        )

        return MetaCloudWhatsAppProvider(
            access_token=meta_token or "",
            phone_number_id=meta_phone_id or "",
            api_base_url=settings.WHATSAPP_API_BASE_URL,
            app_secret=settings.WHATSAPP_APP_SECRET,
        )

    # Default: mock provider
    return _default_mock_provider
