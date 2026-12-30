"""
Callwise — Voice Engine Scheduled Callback Tool
Enables Maya to schedule callbacks when callers request one, enforcing honesty gates.
"""

import os
from typing import Any, Dict, Optional
import httpx
from pydantic import BaseModel
from app.tools.base import BaseTool, ToolExecutionResult
from app.core.logging import get_logger

logger = get_logger("tools.callback")


class CallbackEventPayload(BaseModel):
    """Structured event emitted when a callback is requested."""
    event: str = "callback.requested"
    session_id: str
    call_id: Optional[str] = None
    organization_id: str
    agent_id: str
    destination_phone: Optional[str] = None
    preferred_time: Optional[str] = None
    reason: str = "customer_requested"
    status: str = "scheduled"


class ScheduleCallbackTool(BaseTool):
    """Tool triggered when caller asks Maya to call them back later or at a specific time."""

    def __init__(self, backend_base_url: Optional[str] = None, service_key: Optional[str] = None):
        if not backend_base_url or not service_key:
            from app.core.config import get_settings
            settings = get_settings()
            if not backend_base_url:
                endpoint = settings.rag_endpoint
                backend_base_url = endpoint.split("/api/v1/")[0] if "/api/v1/" in endpoint else "http://127.0.0.1:8001"
            service_key = service_key or settings.effective_internal_service_key
        self.backend_base_url = backend_base_url.rstrip("/")
        self.service_key = service_key

    @property
    def name(self) -> str:
        return "schedule_callback"

    @property
    def description(self) -> str:
        return (
            "Schedule a phone callback when the caller explicitly asks to be called back later, "
            "mentions they are busy/driving, or requests a specific time. "
            "Do NOT use this for immediate human transfers or general inquiries."
        )

    @property
    def parameters_schema(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "preferred_time": {
                    "type": "string",
                    "description": "The time or delay requested by the caller (e.g., 'in 10 minutes', 'tomorrow at 3 PM', 'after 5 PM', 'malli 10 nimishala tharvatha').",
                },
                "reason": {
                    "type": "string",
                    "description": "Brief reason for callback (e.g., 'caller busy', 'requested specific time').",
                    "default": "customer_requested",
                },
                "destination_phone": {
                    "type": "string",
                    "description": "Alternative phone number if caller explicitly specifies one, otherwise leave blank.",
                },
            },
            "required": ["reason"],
        }

    async def execute(
        self,
        organization_id: str,
        agent_id: str,
        call_id: Optional[str] = None,
        preferred_time: Optional[str] = None,
        reason: str = "customer_requested",
        destination_phone: Optional[str] = None,
        **kwargs,
    ) -> ToolExecutionResult:
        if os.getenv("CALLWISE_DISABLE_CALLBACKS") == "true" or not self.service_key:
            return ToolExecutionResult(tool_name=self.name, success=False, error="Callback service is not configured")
        logger.info(
            f"Scheduling callback for org={organization_id}, call={call_id}, preferred_time='{preferred_time}'"
        )
        url = f"{self.backend_base_url}/api/v1/organizations/{organization_id}/callbacks"
        if call_id:
            url = f"{self.backend_base_url}/api/v1/organizations/{organization_id}/calls/{call_id}/callbacks"

        payload = {
            "destination_phone": destination_phone,
            "callback_reason": "customer_requested",
            "consent_source": "explicit_caller_request",
            "metadata": {
                "preferred_time_raw": preferred_time,
                "agent_id": agent_id,
            },
        }

        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.post(
                    url,
                    json=payload,
                    headers={"X-Internal-Service-Key": self.service_key},
                )

                if resp.status_code in (200, 201):
                    data = resp.json().get("data", {})
                    scheduled_time = data.get("next_attempt_at", "shortly")
                    return ToolExecutionResult(
                        tool_name=self.name,
                        success=True,
                        data={
                            "status": "scheduled",
                            "callback_id": data.get("id"),
                            "scheduled_time": scheduled_time,
                            "message": f"Callback successfully scheduled for {scheduled_time}.",
                        },
                    )
                else:
                    err_msg = resp.text
                    logger.warning(f"Backend rejected callback: {resp.status_code} - {err_msg}")
                    return ToolExecutionResult(
                        tool_name=self.name,
                        success=False,
                        error=f"Unable to schedule callback: {err_msg}",
                        data={"status": "rejected", "code": resp.status_code},
                    )
        except Exception as e:
            logger.error(f"Failed to communicate with callback API: {e}")
            return ToolExecutionResult(
                tool_name=self.name,
                success=False,
                error=f"Connection error scheduling callback: {str(e)}",
            )

