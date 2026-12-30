"""
Meta Graph API client for WhatsApp coexistence (Embedded Signup with the WhatsApp Business app).

Unlike MetaCloudWhatsAppProvider this client never simulates success: a missing token or a
Graph error raises GraphAPIError so callers record a real failure.

Docs:
  Embedded Signup / coexistence: developers.facebook.com/docs/whatsapp/embedded-signup/onboarding-business-app-users
  Messages:   POST /{phone_number_id}/messages
  Templates:  GET/POST /{waba_id}/message_templates
"""

import logging
from typing import Any, Dict, List, Optional

import httpx

from app.core.config import settings

logger = logging.getLogger("edu_voice_backend.whatsapp.graph")


class GraphAPIError(RuntimeError):
    def __init__(self, message: str, code: Optional[str] = None, status_code: int = 0, data: Optional[dict] = None):
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.data = data or {}


def graph_base_url() -> str:
    return f"https://graph.facebook.com/{settings.WHATSAPP_GRAPH_VERSION}"


class WhatsAppGraphClient:
    def __init__(self, access_token: str, *, timeout: float = 20.0, transport: Optional[httpx.AsyncBaseTransport] = None):
        if not access_token:
            raise GraphAPIError("WhatsApp is not connected (no access token)", code="NOT_CONNECTED")
        self.access_token = access_token
        self.timeout = timeout
        self._transport = transport  # tests inject httpx.MockTransport

    # -- low level -----------------------------------------------------------------
    async def _request(self, method: str, path: str, *, params: Optional[dict] = None, json: Optional[dict] = None) -> Dict[str, Any]:
        url = f"{graph_base_url()}/{path.lstrip('/')}"
        headers = {"Authorization": f"Bearer {self.access_token}"}
        async with httpx.AsyncClient(timeout=self.timeout, transport=self._transport) as client:
            resp = await client.request(method, url, params=params, json=json, headers=headers)
        try:
            data = resp.json()
        except ValueError:
            data = {"raw": resp.text[:500]}
        if resp.status_code >= 400 or (isinstance(data, dict) and "error" in data):
            err = data.get("error", {}) if isinstance(data, dict) else {}
            raise GraphAPIError(
                err.get("error_user_msg") or err.get("message") or f"Graph API error {resp.status_code}",
                code=str(err.get("code", resp.status_code)),
                status_code=resp.status_code,
                data=data,
            )
        return data

    # -- onboarding ----------------------------------------------------------------
    @staticmethod
    async def exchange_code_for_token(code: str, *, transport: Optional[httpx.AsyncBaseTransport] = None) -> str:
        """Exchanges the Embedded Signup code (valid ~30 s) for a business integration token."""
        if not (settings.META_APP_ID and settings.WHATSAPP_APP_SECRET):
            raise GraphAPIError("META_APP_ID / WHATSAPP_APP_SECRET are not configured", code="NOT_CONFIGURED")
        async with httpx.AsyncClient(timeout=20.0, transport=transport) as client:
            resp = await client.get(
                f"{graph_base_url()}/oauth/access_token",
                params={"client_id": settings.META_APP_ID, "client_secret": settings.WHATSAPP_APP_SECRET, "code": code},
            )
        data = resp.json() if resp.content else {}
        token = data.get("access_token")
        if resp.status_code >= 400 or not token:
            err = data.get("error", {})
            raise GraphAPIError(err.get("message") or "Could not exchange signup code", code=str(err.get("code", resp.status_code)), status_code=resp.status_code)
        return token

    async def subscribe_app(self, waba_id: str) -> Dict[str, Any]:
        """Subscribes our app to the business's WABA webhooks (messages, statuses, echoes, history)."""
        return await self._request("POST", f"{waba_id}/subscribed_apps")

    async def get_phone_number(self, phone_number_id: str) -> Dict[str, Any]:
        return await self._request(
            "GET", phone_number_id,
            params={"fields": "display_phone_number,verified_name,quality_rating,platform_type,throughput,code_verification_status"},
        )

    async def sync_smb_app_data(self, phone_number_id: str, sync_type: str) -> Dict[str, Any]:
        """Coexistence only: sync_type 'smb_app_state_sync' (contacts) or 'history' (last 6 months of chats).
        Must be called within 24 h of onboarding; results arrive as webhooks."""
        if sync_type not in ("smb_app_state_sync", "history"):
            raise ValueError("invalid sync_type")
        return await self._request("POST", f"{phone_number_id}/smb_app_data", json={"messaging_product": "whatsapp", "sync_type": sync_type})

    # -- messaging -----------------------------------------------------------------
    async def _send(self, phone_number_id: str, to_e164: str, body: Dict[str, Any]) -> str:
        payload = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to_e164.lstrip("+"), **body}
        data = await self._request("POST", f"{phone_number_id}/messages", json=payload)
        msgs = data.get("messages") or []
        return msgs[0].get("id") if msgs else ""

    async def send_text(self, phone_number_id: str, to_e164: str, text: str, *, preview_url: bool = True) -> str:
        return await self._send(phone_number_id, to_e164, {"type": "text", "text": {"preview_url": preview_url, "body": text[:4096]}})

    async def send_document(self, phone_number_id: str, to_e164: str, url: str, filename: Optional[str] = None, caption: Optional[str] = None) -> str:
        doc: Dict[str, Any] = {"link": url}
        if filename:
            doc["filename"] = filename
        if caption:
            doc["caption"] = caption[:1024]
        return await self._send(phone_number_id, to_e164, {"type": "document", "document": doc})

    async def send_location(self, phone_number_id: str, to_e164: str, latitude: float, longitude: float, name: str = "", address: str = "") -> str:
        loc = {"latitude": latitude, "longitude": longitude}
        if name:
            loc["name"] = name
        if address:
            loc["address"] = address
        return await self._send(phone_number_id, to_e164, {"type": "location", "location": loc})

    async def send_template(
        self,
        phone_number_id: str,
        to_e164: str,
        name: str,
        language: str,
        body_params: Optional[List[str]] = None,
        header: Optional[Dict[str, Any]] = None,
    ) -> str:
        components: List[Dict[str, Any]] = []
        header_component = build_header_component(header)
        if header_component:
            components.append(header_component)
        if body_params:
            components.append({"type": "body", "parameters": [{"type": "text", "text": str(v)[:1024]} for v in body_params]})
        template: Dict[str, Any] = {"name": name, "language": {"code": language}}
        if components:
            template["components"] = components
        return await self._send(phone_number_id, to_e164, {"type": "template", "template": template})

    async def mark_read(self, phone_number_id: str, message_id: str) -> None:
        try:
            await self._request("POST", f"{phone_number_id}/messages", json={"messaging_product": "whatsapp", "status": "read", "message_id": message_id})
        except GraphAPIError as exc:  # read receipts are best effort
            logger.info("mark_read failed: %s", exc)

    # -- templates -----------------------------------------------------------------
    async def list_templates(self, waba_id: str) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        params: Dict[str, Any] = {"limit": 100, "fields": "id,name,language,status,category,components,rejected_reason"}
        path = f"{waba_id}/message_templates"
        for _ in range(20):  # hard page cap
            data = await self._request("GET", path, params=params)
            out.extend(data.get("data", []))
            after = (data.get("paging") or {}).get("cursors", {}).get("after")
            if not after or not (data.get("paging") or {}).get("next"):
                break
            params["after"] = after
        return out

    async def create_template(self, waba_id: str, name: str, category: str, language: str, components: List[Dict[str, Any]]) -> Dict[str, Any]:
        return await self._request(
            "POST", f"{waba_id}/message_templates",
            json={"name": name, "category": category, "language": language, "components": components},
        )


def build_header_component(header: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """header = {"type": "document"|"image"|"video", "url": ..., "filename": ...}
             or {"type": "location", "latitude": .., "longitude": .., "name": .., "address": ..}
             or {"type": "text", "text": ...}"""
    if not header or not header.get("type"):
        return None
    t = header["type"]
    if t in ("document", "image", "video") and header.get("url"):
        media: Dict[str, Any] = {"link": header["url"]}
        if t == "document" and header.get("filename"):
            media["filename"] = header["filename"]
        return {"type": "header", "parameters": [{"type": t, t: media}]}
    if t == "location" and header.get("latitude") is not None and header.get("longitude") is not None:
        loc = {k: header[k] for k in ("latitude", "longitude", "name", "address") if header.get(k) is not None}
        return {"type": "header", "parameters": [{"type": "location", "location": loc}]}
    if t == "text" and header.get("text"):
        return {"type": "header", "parameters": [{"type": "text", "text": str(header["text"])[:60]}]}
    return None
