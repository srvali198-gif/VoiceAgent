"""Backend WhatsApp HTTP Client communicating with the tenant-scoped whatsapp-intents API."""
import asyncio
from typing import Optional, Dict, Any
import httpx
from app.whatsapp.models import (
    WhatsAppTopic,
    WhatsAppIntentType,
    WhatsAppIntentRequest,
    WhatsAppIntentResult,
    normalize_topic,
    normalize_intent_type,
)
from app.core.logging import get_logger

logger = get_logger("whatsapp.client")


class BackendWhatsAppClient:
    """Asynchronous HTTP client for submitting WhatsApp intents to the Backend."""

    def __init__(
        self,
        endpoint_template: str = "http://127.0.0.1:8001/api/v1/organizations/{organization_id}/calls/{call_id}/whatsapp-intents",
        service_key: Optional[str] = None,
        timeout_seconds: float = 1.5,
        max_retries: int = 1,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.endpoint_template = endpoint_template
        self.service_key = service_key
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(0, min(3, max_retries))
        self.transport = transport

    def build_url(self, organization_id: str, call_id: str) -> str:
        """Construct the organization- and call-scoped endpoint URL."""
        return self.endpoint_template.format(
            organization_id=organization_id.strip(),
            call_id=call_id.strip()
        )

    async def submit_intent(
        self,
        organization_id: str,
        call_id: str,
        topic: Any,
        intent_type: Any = WhatsAppIntentType.EXPLICIT_REQUEST,
        language: Optional[str] = None,
        knowledge_item_id: Optional[str] = None,
        content_reference: Optional[str] = None,
        recipient_phone: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        agent_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> WhatsAppIntentResult:
        """
        Submits an explicit or post-call WhatsApp intent to the Backend.
        
        Requirements:
        - Normalizes topic aliases to the canonical V1 taxonomy (rejecting ambiguous/unrecognized terms).
        - Normalizes intent_type (EXPLICIT_REQUEST, POST_CALL_POLICY_ELIGIBLE).
        - Validates organization_id and call_id provenance strictly without inventing IDs.
        - Includes optional documented fields (content_reference, recipient_phone, idempotency_key) only when valid.
        - Sets a stable idempotency key in headers and payload to prevent duplicate delivery on retries.
        - Accepts HTTP 201 (created), 200 (idempotent success), and 202 (accepted) as success.
        - Employs secure header authentication and safe logging without leaking credentials or PII.
        """
        # 1. Topic normalization
        canonical_topic = normalize_topic(topic)
        if canonical_topic is None:
            raw_topic_str = str(topic.value if hasattr(topic, "value") else topic)
            raw_intent_str = str(intent_type.value if hasattr(intent_type, "value") else intent_type)
            logger.warning(f"[WHATSAPP_CLIENT] Unrecognized or ambiguous topic alias: '{raw_topic_str}'; rejecting intent submission")
            return WhatsAppIntentResult(
                success=False,
                status="invalid_topic",
                topic=raw_topic_str,
                intent_type=raw_intent_str,
                message=f"Topic '{raw_topic_str}' is ambiguous or not in the canonical topic taxonomy"
            )

        # 2. Intent type normalization
        canonical_intent_type = normalize_intent_type(intent_type) or WhatsAppIntentType.EXPLICIT_REQUEST

        # 3. Identity validation
        if not organization_id or not str(organization_id).strip():
            logger.warning("[WHATSAPP_CLIENT] Missing organization_id; rejecting intent submission")
            return WhatsAppIntentResult(
                success=False,
                status="invalid_identity",
                topic=canonical_topic.value,
                intent_type=canonical_intent_type.value,
                message="organization_id is strictly required"
            )

        if not call_id or not str(call_id).strip():
            logger.warning("[WHATSAPP_CLIENT] Missing call_id; rejecting intent submission")
            return WhatsAppIntentResult(
                success=False,
                status="invalid_identity",
                topic=canonical_topic.value,
                intent_type=canonical_intent_type.value,
                message="call_id is strictly required"
            )

        # 4. Idempotency key construction
        clean_call_id = str(call_id).strip()
        clean_org_id = str(organization_id).strip()
        if idempotency_key and isinstance(idempotency_key, str) and idempotency_key.strip():
            stable_idem_key = idempotency_key.strip()
        else:
            stable_idem_key = f"{clean_call_id}:{canonical_topic.value}:{canonical_intent_type.value}"

        # 5. Build verified payload with documented fields
        req_body: Dict[str, Any] = {
            "topic": canonical_topic.value,
            "intent_type": canonical_intent_type.value,
            "source": "voice_call",
            "idempotency_key": stable_idem_key,
        }
        if language and isinstance(language, str) and language.strip():
            req_body["language"] = language.strip()
        if knowledge_item_id and isinstance(knowledge_item_id, str) and knowledge_item_id.strip():
            req_body["knowledge_item_id"] = knowledge_item_id.strip()
        if content_reference:
            if isinstance(content_reference, (dict, str)):
                req_body["content_reference"] = content_reference
        if recipient_phone and isinstance(recipient_phone, str):
            clean_phone = recipient_phone.strip()
            digits = "".join(c for c in clean_phone if c.isdigit())
            if len(digits) >= 8 and all(c.isdigit() or c in "+ -()" for c in clean_phone):
                req_body["recipient_phone"] = clean_phone
            else:
                logger.warning("[WHATSAPP_CLIENT] Invalid recipient_phone format; omitting from payload")

        # 6. Headers & URL
        url = self.build_url(clean_org_id, clean_call_id)
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-Idempotency-Key": stable_idem_key,
        }
        if self.service_key and self.service_key.strip():
            headers["X-Internal-Service-Key"] = self.service_key.strip()

        # 7. Dispatch with bounded retries
        last_error_msg = None
        status_code = None

        for attempt in range(self.max_retries + 1):
            try:
                async with httpx.AsyncClient(timeout=self.timeout_seconds, transport=self.transport) as client:
                    resp = await client.post(url, headers=headers, json=req_body)
                    status_code = resp.status_code

                    # Log safely without secrets or PII
                    logger.info(
                        f"[WHATSAPP_CLIENT] Backend response status={status_code} "
                        f"topic={canonical_topic.value} intent_type={canonical_intent_type.value} attempt={attempt + 1}"
                    )

                    if 200 <= status_code < 300:
                        intent_id = None
                        res_json = None
                        try:
                            res_json = resp.json()
                            if isinstance(res_json, dict):
                                data_obj = res_json.get("data")
                                if isinstance(data_obj, dict):
                                    intent_id = str(data_obj.get("id") or data_obj.get("intent_id") or "") or None
                                elif "id" in res_json:
                                    intent_id = str(res_json.get("id"))
                        except Exception:
                            pass

                        data = res_json.get("data") if isinstance(res_json, dict) else None
                        backend_status = data.get("status") if isinstance(data, dict) else None
                        if backend_status == "failed":
                            # Recorded, but WhatsApp did not take the message.
                            return WhatsAppIntentResult(
                                success=False,
                                status="not_sent",
                                topic=canonical_topic.value,
                                intent_type=canonical_intent_type.value,
                                intent_id=intent_id,
                                status_code=status_code,
                                message="WhatsApp message was not sent"
                            )
                        sent = backend_status == "completed"

                        if status_code == 201:
                            res_status = "created"
                        elif status_code == 200:
                            res_status = "idempotent_success"
                        elif status_code == 202:
                            res_status = "accepted"
                        else:
                            res_status = "queued"

                        return WhatsAppIntentResult(
                            success=True,
                                sent=sent,
                            status=res_status,
                            topic=canonical_topic.value,
                            intent_type=canonical_intent_type.value,
                            intent_id=intent_id,
                            status_code=status_code,
                            message="WhatsApp intent accepted by Backend"
                        )

                    # If 4xx client error (e.g. 400 Bad Request, 403 Forbidden, 404 Call Not Found), do not retry
                    if 400 <= status_code < 500:
                        logger.warning(
                            f"[WHATSAPP_CLIENT] Client error status={status_code}; not retrying"
                        )
                        return WhatsAppIntentResult(
                            success=False,
                            status="rejected",
                            topic=canonical_topic.value,
                            intent_type=canonical_intent_type.value,
                            status_code=status_code,
                            message=f"Backend returned HTTP {status_code}"
                        )

                    # 5xx server error -> candidate for bounded retry
                    last_error_msg = f"Backend returned HTTP {status_code}"

            except httpx.TimeoutException:
                last_error_msg = f"Request timed out after {self.timeout_seconds:.1f}s"
                logger.warning(
                    f"[WHATSAPP_CLIENT] Timeout on attempt {attempt + 1}: {last_error_msg}"
                )
            except httpx.RequestError as req_err:
                last_error_msg = f"Network connection error: {req_err}"
                logger.warning(
                    f"[WHATSAPP_CLIENT] Connection error on attempt {attempt + 1}"
                )
            except Exception as ex:
                last_error_msg = f"Unexpected client error: {ex}"
                logger.error(
                    f"[WHATSAPP_CLIENT] Unexpected error: {ex}"
                )
                break

            # Short exponential backoff if more attempts remain
            if attempt < self.max_retries:
                await asyncio.sleep(0.15 * (attempt + 1))

        return WhatsAppIntentResult(
            success=False,
            status="failed",
            topic=canonical_topic.value,
            intent_type=canonical_intent_type.value,
            status_code=status_code,
            message=last_error_msg or "Failed to submit WhatsApp intent"
        )
