"""Call routing and tenant DID resolution abstraction.

NOTE ON UNRESOLVED CONTRACT:
The DID-to-tenant lookup schema and backend database contract belong to
the backend service. This module provides the required clean interface
boundary without fabricating database schemas or internal backend APIs.
"""

import abc
import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("telephony.routing")


@dataclass(frozen=True)
class TenantRoutingResolution:
    """Resolution result associating an inbound DID with an organization and agent."""

    is_resolved: bool
    inbound_did: str
    organization_id: str | None = None
    agent_id: str | None = None
    agent_type: str | None = None
    error_message: str | None = None


class BaseTenantCallRouter(abc.ABC):
    """Abstract interface for DID-to-Tenant routing."""

    @abc.abstractmethod
    async def resolve_did(self, inbound_did: str) -> TenantRoutingResolution:
        """Resolve an incoming phone number (DID) to its tenant organization and AI agent."""


class PhoneAssignmentTenantCallRouter(BaseTenantCallRouter):
    """Router integrating PhoneAssignmentResolver (including BackendPhoneAssignmentResolver) into the webhook flow."""

    def __init__(self, resolver: Any) -> None:
        self.resolver = resolver

    async def resolve_did(self, inbound_did: str) -> TenantRoutingResolution:
        from backend.app.services.telephony.errors import GatewayError
        from backend.app.services.telephony.routing.phone_assignment import (
            PhoneAssignmentRequest,
        )

        try:
            result = await self.resolver.resolve_phone_assignment(
                PhoneAssignmentRequest(phone_number=inbound_did)
            )
            org_id = (result.organization_id or "").strip()
            agt_id = (result.agent_id or "").strip()
            if not result.is_active or not org_id or not agt_id:
                logger.warning(
                    "DID resolution inactive or missing tenant identity for DID '%s'",
                    inbound_did,
                )
                return TenantRoutingResolution(
                    is_resolved=False,
                    inbound_did=inbound_did,
                    error_message="DID assignment inactive or unassigned",
                )
            if result.agent_config and not result.agent_config.is_active:
                logger.warning(
                    "Assigned agent is inactive for DID '%s'",
                    inbound_did,
                )
                return TenantRoutingResolution(
                    is_resolved=False,
                    inbound_did=inbound_did,
                    error_message="Assigned agent is inactive",
                )
            return TenantRoutingResolution(
                is_resolved=True,
                inbound_did=inbound_did,
                organization_id=org_id,
                agent_id=agt_id,
                agent_type=result.agent_type,
            )
        except GatewayError as ge:
            logger.warning(
                "DID resolution rejected for DID '%s': %s",
                inbound_did,
                ge.message,
            )
            return TenantRoutingResolution(
                is_resolved=False,
                inbound_did=inbound_did,
                error_message=ge.message,
            )
        except Exception as exc:
            logger.exception(
                "Unexpected error resolving DID '%s'",
                inbound_did,
            )
            return TenantRoutingResolution(
                is_resolved=False,
                inbound_did=inbound_did,
                error_message=str(exc),
            )


class UnresolvedBackendTenantCallRouter(BaseTenantCallRouter):
    """Safe router rejecting resolution when backend resolver is unconfigured."""

    async def resolve_did(self, inbound_did: str) -> TenantRoutingResolution:
        logger.warning(
            "DID resolution rejected for DID '%s' - Backend DID router is unconfigured",
            inbound_did,
        )
        return TenantRoutingResolution(
            is_resolved=False,
            inbound_did=inbound_did,
            organization_id=None,
            agent_id=None,
            agent_type=None,
            error_message="Backend DID resolver unconfigured",
        )
